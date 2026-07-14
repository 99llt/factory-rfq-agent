from __future__ import annotations

import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from io import BytesIO
from typing import BinaryIO

from factory_rfq.knowledge import (
    ArchivedKnowledgeFile,
    ClaimedKnowledgeJob,
    KnowledgeAnalysis,
    KnowledgeCategory,
    KnowledgeFileProcessor,
    SourceLocator,
    StructuredFactDraft,
    StructuredRecordType,
    UniversalDocumentParser,
)


class MemoryKnowledgeFiles:
    def __init__(self, files: dict[str, bytes]) -> None:
        self.files = files

    @contextmanager
    def open_read(self, storage_key: str) -> Iterator[BinaryIO]:
        yield BytesIO(self.files[storage_key])


class StaticAnalyzer:
    def __init__(self) -> None:
        self.calls = 0

    def analyze(self, *, category, sections) -> KnowledgeAnalysis:  # type: ignore[no-untyped-def]
        self.calls += 1
        return KnowledgeAnalysis(
            fine_categories=("material_price_list",),
            rag_section_indexes=(0,),
            structured_facts=(
                StructuredFactDraft(
                    record_type=StructuredRecordType.MATERIAL_PRICE,
                    record_key="6061-T6|plate",
                    payload={
                        "material_grade": "6061-T6",
                        "form": "plate",
                        "price_minor": 2850,
                        "currency": "CNY",
                        "price_unit": "kg",
                    },
                    source=SourceLocator(line_start=2, line_end=2),
                    confidence=0.95,
                ),
            ),
            warnings=(),
        )


class DeterministicEmbedder:
    model_id = "BAAI/bge-small-zh-v1.5"
    dimensions = 512

    def embed(self, texts: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
        return tuple(tuple([float(index + 1)] + [0.0] * 511) for index, _ in enumerate(texts))


class KnowledgeFileProcessingTests(unittest.TestCase):
    def test_text_document_is_cleaned_classified_routed_and_embedded(self) -> None:
        analyzer = StaticAnalyzer()
        processor = KnowledgeFileProcessor(
            files=MemoryKnowledgeFiles(
                {"accepted/price": "材料牌号,价格\n6061-T6,28.5 元/kg\n".encode()}
            ),
            parser=UniversalDocumentParser(),
            analyzer=analyzer,
            embedder=DeterministicEmbedder(),
        )

        result = processor.process(
            _job(
                filename="材料价格.csv",
                storage_key="accepted/price",
                cloud_ai_allowed=True,
            )
        )

        self.assertEqual(result.disposition, "parsed")
        self.assertEqual(result.analyzer_model, "deepseek-v4-flash")
        self.assertEqual(result.embedding_model, "BAAI/bge-small-zh-v1.5")
        self.assertEqual(result.embedding_dimensions, 512)
        self.assertEqual(result.fine_categories, ("material_price_list",))
        self.assertEqual(len(result.chunks), 1)
        self.assertEqual(len(result.chunks[0].embedding), 512)
        self.assertEqual(result.structured_facts[0].record_key, "6061-T6|plate")

    def test_cloud_disabled_document_still_enters_rag_without_leaving_the_factory(self) -> None:
        analyzer = StaticAnalyzer()
        processor = KnowledgeFileProcessor(
            files=MemoryKnowledgeFiles({"accepted/sop": b"Deburr every sharp edge."}),
            parser=UniversalDocumentParser(),
            analyzer=analyzer,
            embedder=DeterministicEmbedder(),
        )

        result = processor.process(
            _job(
                filename="deburr.md",
                storage_key="accepted/sop",
                cloud_ai_allowed=False,
                category=KnowledgeCategory.PROCESS_TECHNOLOGY,
            )
        )

        self.assertEqual(result.disposition, "parsed")
        self.assertEqual(result.structured_facts, ())
        self.assertEqual(result.fine_categories, ("process_technology",))
        self.assertEqual(analyzer.calls, 0)
        self.assertIn("cloud_ai_disabled", result.warnings)

    def test_cad_file_is_archived_without_text_or_vector_processing(self) -> None:
        analyzer = StaticAnalyzer()
        processor = KnowledgeFileProcessor(
            files=MemoryKnowledgeFiles({"accepted/part": b"ISO-10303-21"}),
            parser=UniversalDocumentParser(),
            analyzer=analyzer,
            embedder=DeterministicEmbedder(),
        )

        result = processor.process(
            _job(filename="part.step", storage_key="accepted/part", cloud_ai_allowed=True)
        )

        self.assertEqual(result.disposition, "archive_only")
        self.assertEqual(result.chunks, ())
        self.assertEqual(result.structured_facts, ())
        self.assertEqual(analyzer.calls, 0)


def _job(
    *,
    filename: str,
    storage_key: str,
    cloud_ai_allowed: bool,
    category: KnowledgeCategory = KnowledgeCategory.EQUIPMENT_MATERIAL,
) -> ClaimedKnowledgeJob:
    return ClaimedKnowledgeJob(
        job_id="job-001",
        document_id="document-001",
        document_version_id="version-001",
        category=category,
        file=ArchivedKnowledgeFile(
            filename=filename,
            media_type="application/octet-stream",
            size_bytes=32,
            sha256="a" * 64,
            storage_key=storage_key,
        ),
        cloud_ai_allowed=cloud_ai_allowed,
    )


if __name__ == "__main__":
    unittest.main()
