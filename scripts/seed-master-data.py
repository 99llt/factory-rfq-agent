"""Seed a curated machining-factory master dataset into the knowledge base.

Goes through the real knowledge pipeline (archive -> submit -> process -> review
-> publish) so documents, chunks, structured fact candidates and published
ledger records all look exactly as if they were uploaded and approved through
the UI. The only difference is that DeepSeek extraction is replaced by a
deterministic analyzer that reads the curated CSV rows directly.

Usage (from the repository root, where ./factory-rfq.db lives):

    python scripts/seed-master-data.py

The script loads .env.demo for configuration when present (values are never
printed) and falls back to plain environment defaults otherwise.
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO, StringIO
from pathlib import Path
from uuid import uuid4

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from factory_rfq.bootstrap import AppSettings, build_runtime
from factory_rfq.files.archive import ArchiveStatus
from factory_rfq.knowledge.ai_adapters import LocalBgeSmallZhEmbedder
from factory_rfq.knowledge.file_processing import (
    KnowledgeAnalysis,
    KnowledgeFileProcessor,
    ParsedSection,
    UniversalDocumentParser,
)
from factory_rfq.knowledge.model import (
    ArchivedKnowledgeFile,
    CandidateDecision,
    CandidateDecisionAction,
    KnowledgeCategory,
    KnowledgeChunkDecision,
    KnowledgeChunkDecisionAction,
    SourceLocator,
    StructuredFactDraft,
    StructuredRecordType,
)
from factory_rfq.knowledge.module import DuplicateKnowledgeFile, ReferenceDataModule
from factory_rfq.knowledge.processing import KnowledgeProcessingWorker
from factory_rfq.persistence.knowledge_repository import SqlAlchemyKnowledgeRepository

_INT_FIELDS = {"axis_count", "price_minor"}
_FLOAT_FIELDS = {
    "x_travel_mm",
    "y_travel_mm",
    "z_travel_mm",
    "accuracy_mm",
    "min_dimension_mm",
    "max_dimension_mm",
    "tolerance_mm",
    "roughness_ra_um",
    "limit_value",
    "upper_value",
}

_HEADER_RECORD_TYPE = {
    "standard": StructuredRecordType.MATERIAL,
    "price_minor": StructuredRecordType.MATERIAL_PRICE,
    "machine_code": StructuredRecordType.MACHINE,
    "capability_code": StructuredRecordType.PROCESS_CAPABILITY,
    "boundary_code": StructuredRecordType.QUALITY_BOUNDARY,
}


class CuratedCsvAnalyzer:
    """Deterministic KnowledgeAnalyzer for hand-curated ledger CSV files.

    Markdown and other non-ledger documents return all sections as RAG-only
    content with no structured facts, matching the design rule that commercial
    prose stays in RAG instead of being forced into the five ledgers.
    """

    model_id = "curated-csv-v1"

    def analyze(
        self,
        *,
        category: KnowledgeCategory,
        sections: tuple[ParsedSection, ...],
    ) -> KnowledgeAnalysis:
        if not sections:
            return KnowledgeAnalysis((category.value,), (), ())
        first_line = sections[0].content.split("\n", 1)[0]
        header = [cell.strip() for cell in first_line.split("\t")]
        record_type = next(
            (_HEADER_RECORD_TYPE[column] for column in header if column in _HEADER_RECORD_TYPE),
            None,
        )
        rag_indexes = tuple(range(len(sections)))
        if record_type is None:
            return KnowledgeAnalysis((category.value,), rag_indexes, ())
        facts: list[StructuredFactDraft] = []
        for section in sections:
            rows = list(csv.reader(StringIO(section.content), delimiter="\t"))
            columns = [cell.strip() for cell in rows[0]] if rows else []
            if "record_key" not in columns:
                raise ValueError("Curated ledger CSV requires a record_key column.")
            for offset, row in enumerate(rows[1:], start=2):
                if not any(cell.strip() for cell in row):
                    continue
                values = {columns[i]: row[i].strip() for i in range(min(len(columns), len(row)))}
                record_key = values.pop("record_key")
                payload = {
                    key: self._convert(key, value)
                    for key, value in values.items()
                    if value or key not in _INT_FIELDS | _FLOAT_FIELDS
                }
                facts.append(
                    StructuredFactDraft(
                        record_type=record_type,
                        record_key=record_key,
                        payload=payload,
                        source=SourceLocator(line_start=offset, line_end=offset),
                        confidence=1.0,
                    )
                )
        return KnowledgeAnalysis((category.value,), rag_indexes, tuple(facts))

    @staticmethod
    def _convert(key: str, value: str) -> object:
        if not value:
            return None
        if key in _INT_FIELDS:
            return int(value)
        if key in _FLOAT_FIELDS:
            return float(value)
        return value


def _load_env_file(path: Path) -> None:
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _load_embedder() -> LocalBgeSmallZhEmbedder:
    embedder = LocalBgeSmallZhEmbedder()
    try:
        embedder.embed(("预热",))
    except Exception:
        os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
        embedder = LocalBgeSmallZhEmbedder()
        embedder.embed(("预热",))
    return embedder


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default="data/seed-knowledge")
    args = parser.parse_args()
    data_dir = Path(args.data_dir)
    if not data_dir.is_dir():
        print(f"数据目录不存在: {data_dir}", file=sys.stderr)
        return 1

    _load_env_file(Path(".env.demo"))
    settings = AppSettings.from_environment()
    runtime = build_runtime(settings)
    try:
        if runtime.file_archive is None:
            print("知识文件归档未配置,无法注入。", file=sys.stderr)
            return 1
        sessions = sessionmaker(bind=runtime.engine, expire_on_commit=False)
        repository = SqlAlchemyKnowledgeRepository(sessions)
        print("加载 BGE 嵌入模型(首次需下载约 100MB)...", flush=True)
        embedder = _load_embedder()
        worker = KnowledgeProcessingWorker(
            repository=repository,
            processor=KnowledgeFileProcessor(
                files=runtime.file_archive,
                parser=UniversalDocumentParser(),
                analyzer=CuratedCsvAnalyzer(),
                embedder=embedder,
            ),
            clock=lambda: datetime.now(UTC),
            id_factory=lambda: str(uuid4()),
        )

        documents = (
            ("materials.csv", KnowledgeCategory.EQUIPMENT_MATERIAL, "常用材料台账(2026-07)", "text/csv"),
            ("material-prices.csv", KnowledgeCategory.QUOTING_COMMERCIAL, "材料价格台账(2026-07)", "text/csv"),
            ("machine-capabilities.csv", KnowledgeCategory.EQUIPMENT_MATERIAL, "设备能力台账", "text/csv"),
            ("process-capabilities.csv", KnowledgeCategory.PROCESS_TECHNOLOGY, "工艺能力台账", "text/csv"),
            ("quality-boundaries.csv", KnowledgeCategory.QUALITY_STANDARD, "质量边界台账", "text/csv"),
            ("quoting-rules.md", KnowledgeCategory.QUOTING_COMMERCIAL, "报价商务规则(2026-07)", "text/markdown"),
        )
        for filename, category, title, media_type in documents:
            _seed_document(
                runtime=runtime,
                worker=worker,
                path=data_dir / filename,
                category=category,
                title=title,
                media_type=media_type,
            )

        _verify(repository, embedder)
    finally:
        runtime.close()
    return 0


def _seed_document(*, runtime, worker, path: Path, category, title, media_type) -> None:  # noqa: ANN001
    data = path.read_bytes()
    result = runtime.file_archive.archive(
        BytesIO(data),
        declared_sha256=sha256(data).hexdigest(),
        filename=path.name,
        media_type=media_type,
    )
    if result.status is ArchiveStatus.REJECTED:
        print(f"[拒绝] {title}: 归档被扫描器拒绝")
        return
    archived = ArchivedKnowledgeFile(
        filename=result.filename,
        media_type=result.media_type,
        size_bytes=result.size_bytes,
        sha256=result.sha256,
        storage_key=result.storage_key,
    )
    try:
        document = runtime.knowledge_documents.submit(
            file=archived,
            category=category,
            title=title,
            notes="脚本注入的 curated 主数据",
            cloud_ai_allowed=True,
        )
    except DuplicateKnowledgeFile:
        print(f"[跳过] {title}: 相同文件已提交过")
        return
    processed = worker.run_once()
    if processed is None or processed.id != document.id:
        print(f"[失败] {title}: 处理队列异常", file=sys.stderr)
        return
    if processed.status != "review_required":
        print(f"[失败] {title}: 处理后状态为 {processed.status}", file=sys.stderr)
        return
    review = runtime.knowledge_documents.review(document.id)
    decisions = tuple(
        CandidateDecision(
            candidate_id=fact.id,
            action=CandidateDecisionAction.ACCEPT,
        )
        for fact in review.structured_facts
    )
    chunk_decisions = tuple(
        KnowledgeChunkDecision(chunk_id=chunk.id, action=KnowledgeChunkDecisionAction.ACCEPT)
        for chunk in review.chunks
    )
    published = runtime.knowledge_documents.publish(
        document.id,
        decisions=decisions,
        chunk_decisions=chunk_decisions,
        factory_generic_confirmed=True,
    )
    print(
        f"[发布] {title} ({category.value}): "
        f"{len(decisions)} 条台账记录, {len(chunk_decisions)} 个 RAG 片段"
    )


def _verify(repository, embedder) -> None:  # noqa: ANN001
    reference = ReferenceDataModule(repository)
    checks = (
        ("材料 6061-T6", len(reference.materials(material_grade="6061-T6"))),
        ("材料 45", len(reference.materials(material_grade="45"))),
        ("材料价 6061-T6", len(reference.material_prices(material_grade="6061-T6"))),
        ("材料价 304", len(reference.material_prices(material_grade="304"))),
        ("机台 VMC850-01", len(reference.machines(machine_code="VMC850-01"))),
        ("工艺 3-axis-milling", len(reference.process_capabilities(process="3-axis-milling"))),
        ("工艺 turning", len(reference.process_capabilities(process="turning"))),
        ("质量边界 tolerance", len(reference.quality_boundaries(characteristic="tolerance"))),
    )
    print("\n台账验证:")
    for label, count in checks:
        flag = "OK " if count > 0 else "缺失"
        print(f"  [{flag}] {label}: {count} 条")
    hits = repository.search_chunks(
        query_embedding=embedder.embed_query("三轴加工中心一小时多少钱"),
        limit=3,
    )
    print("\nRAG 检索验证(问题: 三轴加工中心一小时多少钱):")
    for hit in hits:
        print(f"  similarity={hit.similarity:.3f} 《{hit.document_title}》 {hit.content[:40]}...")


if __name__ == "__main__":
    raise SystemExit(main())
