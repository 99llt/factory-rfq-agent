from __future__ import annotations

import unittest
from datetime import UTC, datetime
from itertools import count

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from factory_rfq.knowledge import (
    ArchivedKnowledgeFile,
    KnowledgeCategory,
    KnowledgeChunkDecision,
    KnowledgeChunkDecisionAction,
    KnowledgeChunkDraft,
    KnowledgeDocumentModule,
    KnowledgeProcessingPlan,
    KnowledgeProcessingWorker,
    KnowledgeSearchModule,
    SourceLocator,
)
from factory_rfq.persistence import Base, SqlAlchemyKnowledgeRepository


class QueryEmbedder:
    def embed_query(self, query: str) -> tuple[float, ...]:
        return (1.0, 0.0, 0.0)


class ReviewEmbedder:
    def __init__(self) -> None:
        self.texts: tuple[str, ...] = ()

    def embed(self, texts: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
        self.texts = texts
        return tuple((1.0, 0.0, 0.0) for _ in texts)


class GroundedAnswerer:
    model_id = "deepseek-v4-flash"

    def answer(self, *, question, evidence) -> str:  # type: ignore[no-untyped-def]
        return f"根据已发布资料：{evidence[0].content}"


class RefusingAnswerer:
    model_id = "deepseek-v4-flash"

    def answer(self, *, question, evidence) -> str:  # type: ignore[no-untyped-def]
        return "证据不足，无法确认。"


class StaticProcessor:
    def __init__(self, content: str, embedding: tuple[float, ...]) -> None:
        self.content = content
        self.embedding = embedding

    def process(self, document) -> KnowledgeProcessingPlan:  # type: ignore[no-untyped-def]
        return KnowledgeProcessingPlan(
            disposition="parsed",
            fine_categories=("machine_capability",),
            parser_version="md-v1",
            analyzer_model="deepseek-v4-flash",
            prompt_version="knowledge-extraction-v1",
            chunks=(
                KnowledgeChunkDraft(
                    content=self.content,
                    source=SourceLocator(section="设备行程"),
                    embedding=self.embedding,
                ),
            ),
            structured_facts=(),
            warnings=(),
        )


class KnowledgeSearchTests(unittest.TestCase):
    def test_answer_uses_only_published_chunks_and_returns_traceable_citation(self) -> None:
        engine = create_engine(
            "sqlite+pysqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(engine)
        sessions = sessionmaker(bind=engine, expire_on_commit=False)
        ids = count(1)
        now = datetime(2026, 7, 14, 14, 0, tzinfo=UTC)
        repository = SqlAlchemyKnowledgeRepository(sessions)
        review_embedder = ReviewEmbedder()
        module = KnowledgeDocumentModule(
            repository=repository,
            clock=lambda: now,
            id_factory=lambda: f"search-{next(ids):03d}",
            review_embedder=review_embedder,
        )
        published = module.submit(
            file=_file("published.md", "2" * 64),
            category=KnowledgeCategory.EQUIPMENT_MATERIAL,
            title="VMC850 设备能力",
        )
        KnowledgeProcessingWorker(
            repository=repository,
            processor=StaticProcessor("VMC850 的 X 轴行程为 800 mm。", (1.0, 0.0, 0.0)),
            clock=lambda: now,
            id_factory=lambda: f"search-{next(ids):03d}",
        ).run_once()
        chunk = module.review(published.id).chunks[0]
        module.publish(
            published.id,
            decisions=(),
            chunk_decisions=(
                KnowledgeChunkDecision(
                    chunk_id=chunk.id,
                    action=KnowledgeChunkDecisionAction.ACCEPT,
                    content="经老板审核：VMC850 的 X 轴行程为 800 mm。",
                ),
            ),
            factory_generic_confirmed=True,
        )

        module.submit(
            file=_file("draft.md", "3" * 64),
            category=KnowledgeCategory.EQUIPMENT_MATERIAL,
            title="尚未发布的错误资料",
        )
        KnowledgeProcessingWorker(
            repository=repository,
            processor=StaticProcessor("VMC850 的 X 轴行程为 9999 mm。", (1.0, 0.0, 0.0)),
            clock=lambda: now,
            id_factory=lambda: f"search-{next(ids):03d}",
        ).run_once()

        preview = KnowledgeSearchModule(
            repository=repository,
            embedder=QueryEmbedder(),
            answerer=GroundedAnswerer(),
            minimum_similarity=0.5,
        ).answer("VMC850 的 X 轴行程是多少？")

        self.assertFalse(preview.refused)
        self.assertIn("800 mm", preview.answer)
        self.assertNotIn("9999", preview.answer)
        self.assertEqual(preview.citations[0].document_id, published.id)
        self.assertEqual(preview.citations[0].document_title, "VMC850 设备能力")
        self.assertEqual(preview.citations[0].source.section, "设备行程")
        self.assertEqual(
            review_embedder.texts,
            ("经老板审核：VMC850 的 X 轴行程为 800 mm。",),
        )

        model_refusal = KnowledgeSearchModule(
            repository=repository,
            embedder=QueryEmbedder(),
            answerer=RefusingAnswerer(),
            minimum_similarity=0.5,
        ).answer("资料没有明确说明的能力是什么？")
        self.assertTrue(model_refusal.refused)
        self.assertEqual(model_refusal.citations, ())

        engine.dispose()

    def test_answer_refuses_when_no_published_evidence_meets_threshold(self) -> None:
        engine = create_engine("sqlite+pysqlite://")
        Base.metadata.create_all(engine)
        repository = SqlAlchemyKnowledgeRepository(sessionmaker(bind=engine))

        preview = KnowledgeSearchModule(
            repository=repository,
            embedder=QueryEmbedder(),
            answerer=GroundedAnswerer(),
            minimum_similarity=0.5,
        ).answer("未知能力")

        self.assertTrue(preview.refused)
        self.assertEqual(preview.citations, ())
        engine.dispose()


def _file(filename: str, digest: str) -> ArchivedKnowledgeFile:
    return ArchivedKnowledgeFile(
        filename=filename,
        media_type="text/markdown",
        size_bytes=32,
        sha256=digest,
        storage_key=f"accepted/{digest[:8]}",
    )


if __name__ == "__main__":
    unittest.main()
