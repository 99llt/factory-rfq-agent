from __future__ import annotations

import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from io import BytesIO
from itertools import count
from typing import BinaryIO

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from factory_rfq.adapters.memory import InMemoryInquiryRepository
from factory_rfq.api.app import create_app
from factory_rfq.application.inquiry_module import InquiryModule
from factory_rfq.files import FileArchive, ScanResult, ScanVerdict
from factory_rfq.knowledge import (
    KnowledgeAnalysis,
    KnowledgeDocumentModule,
    KnowledgeFileProcessor,
    KnowledgeProcessingWorker,
    KnowledgeSearchModule,
    UniversalDocumentParser,
)
from factory_rfq.persistence import Base, SqlAlchemyKnowledgeRepository


class MemoryObjectStore:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def put_stream(self, key: str, stream, *, media_type: str) -> None:  # type: ignore[no-untyped-def]
        self.objects[key] = stream.read()

    @contextmanager
    def open_read(self, key: str) -> Iterator[BinaryIO]:
        yield BytesIO(self.objects[key])

    def move(self, source_key: str, destination_key: str) -> None:
        self.objects[destination_key] = self.objects.pop(source_key)


class CleanScanner:
    def scan(self, stream: BinaryIO) -> ScanResult:
        stream.read()
        return ScanResult(ScanVerdict.CLEAN)


class Analyzer:
    model_id = "deepseek-v4-flash"

    def analyze(self, *, category, sections) -> KnowledgeAnalysis:  # type: ignore[no-untyped-def]
        return KnowledgeAnalysis(
            fine_categories=("process_sop",),
            rag_section_indexes=tuple(range(len(sections))),
            structured_facts=(),
        )


class Embedder:
    model_id = "BAAI/bge-small-zh-v1.5"
    dimensions = 512

    def embed(self, texts: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
        return tuple(tuple([1.0] + [0.0] * 511) for _ in texts)

    def embed_query(self, query: str) -> tuple[float, ...]:
        return tuple([1.0] + [0.0] * 511)


class Answerer:
    model_id = "deepseek-v4-flash"

    def answer(self, *, question, evidence) -> str:  # type: ignore[no-untyped-def]
        return evidence[0].content


class FailingProcessor:
    def process(self, document) -> None:  # type: ignore[no-untyped-def]
        raise RuntimeError("synthetic parser failure")


class KnowledgeApiTests(unittest.TestCase):
    def setUp(self) -> None:
        engine = create_engine(
            "sqlite+pysqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(engine)
        self.engine = engine
        sessions = sessionmaker(bind=engine, expire_on_commit=False)
        repository = SqlAlchemyKnowledgeRepository(sessions)
        ids = count(1)
        now = datetime(2026, 7, 14, 15, 0, tzinfo=UTC)
        knowledge = KnowledgeDocumentModule(
            repository=repository,
            clock=lambda: now,
            id_factory=lambda: f"api-knowledge-{next(ids):03d}",
        )
        archive = FileArchive(
            object_store=MemoryObjectStore(),
            scanner=CleanScanner(),
            id_factory=lambda: f"file-{next(ids):03d}",
        )
        embedder = Embedder()
        worker = KnowledgeProcessingWorker(
            repository=repository,
            processor=KnowledgeFileProcessor(
                files=archive,
                parser=UniversalDocumentParser(),
                analyzer=Analyzer(),
                embedder=embedder,
            ),
            clock=lambda: now,
            id_factory=lambda: f"api-knowledge-{next(ids):03d}",
        )
        search = KnowledgeSearchModule(
            repository=repository,
            embedder=embedder,
            answerer=Answerer(),
            minimum_similarity=0.5,
        )
        inquiry = InquiryModule(
            repository=InMemoryInquiryRepository(),
            clock=lambda: now,
            id_factory=lambda: f"inquiry-{next(ids):03d}",
            owner_actor_id="owner-001",
            quote_delivery_actor_id="delivery-001",
        )
        self.worker = worker
        self.repository = repository
        self.knowledge = knowledge
        self.now = now
        self.ids = ids
        self.client = TestClient(
            create_app(
                module=inquiry,
                file_archive=archive,
                knowledge_module=knowledge,
                knowledge_worker=worker,
                knowledge_search=search,
            )
        )

    def tearDown(self) -> None:
        self.engine.dispose()

    def test_no_login_upload_review_publish_and_cited_answer_flow(self) -> None:
        upload = self.client.post(
            "/api/v1/knowledge/documents",
            data={
                "category": "process_technology",
                "title": "去毛刺作业指导书",
                "notes": "内测",
                "cloud_ai_allowed": "true",
            },
            files={"file": ("deburr.md", "所有锐边均需去毛刺。".encode(), "text/markdown")},
        )

        self.assertEqual(upload.status_code, 201, upload.text)
        document_id = upload.json()["id"]
        self.assertEqual(upload.json()["status"], "queued")
        self.assertIsNotNone(self.worker.run_once())

        review = self.client.get(f"/api/v1/knowledge/documents/{document_id}/review")
        self.assertEqual(review.status_code, 200, review.text)
        self.assertEqual(review.json()["document"]["status"], "review_required")
        self.assertEqual(review.json()["structured_facts"], [])

        published = self.client.post(
            f"/api/v1/knowledge/documents/{document_id}/publish",
            json={
                "decisions": [],
                "chunk_decisions": [
                    {
                        "chunk_id": review.json()["chunks"][0]["id"],
                        "action": "accept",
                    }
                ],
                "factory_generic_confirmed": True,
            },
        )
        self.assertEqual(published.status_code, 200, published.text)
        self.assertEqual(published.json()["status"], "published")

        answer = self.client.post(
            "/api/v1/knowledge/answers/preview",
            json={"question": "锐边如何处理？"},
        )
        self.assertEqual(answer.status_code, 200, answer.text)
        self.assertFalse(answer.json()["refused"])
        self.assertIn("去毛刺", answer.json()["answer"])
        self.assertEqual(answer.json()["citations"][0]["document_id"], document_id)

        deactivated = self.client.post(f"/api/v1/knowledge/documents/{document_id}/deactivate")
        self.assertEqual(deactivated.status_code, 200, deactivated.text)
        refused = self.client.post(
            "/api/v1/knowledge/answers/preview",
            json={"question": "锐边如何处理？"},
        )
        self.assertTrue(refused.json()["refused"])

    def test_failed_background_job_can_be_requeued_through_the_api(self) -> None:
        upload = self.client.post(
            "/api/v1/knowledge/documents",
            data={"category": "other", "title": "失败重试样本"},
            files={"file": ("retry.txt", b"retry", "text/plain")},
        )
        document_id = upload.json()["id"]
        failing_worker = KnowledgeProcessingWorker(
            repository=self.repository,
            processor=FailingProcessor(),
            clock=lambda: self.now,
            id_factory=lambda: f"failure-{next(self.ids):03d}",
        )

        with self.assertRaisesRegex(RuntimeError, "synthetic parser failure"):
            failing_worker.run_once()
        self.assertEqual(
            self.client.get(f"/api/v1/knowledge/documents/{document_id}").json()["status"],
            "failed",
        )

        retried = self.client.post(f"/api/v1/knowledge/documents/{document_id}/retry")
        self.assertEqual(retried.status_code, 200, retried.text)
        self.assertEqual(retried.json()["status"], "queued")

    def test_uploaded_documents_can_be_listed_after_a_page_reload(self) -> None:
        first = self.client.post(
            "/api/v1/knowledge/documents",
            data={"category": "quality_standard", "title": "来料检验规范"},
            files={"file": ("incoming.md", "来料需要复检。".encode(), "text/markdown")},
        )
        second = self.client.post(
            "/api/v1/knowledge/documents",
            data={"category": "equipment_material", "title": "设备能力表"},
            files={"file": ("machines.csv", b"machine,travel\nVMC-01,800", "text/csv")},
        )

        response = self.client.get("/api/v1/knowledge/documents")

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            [item["id"] for item in response.json()],
            [second.json()["id"], first.json()["id"]],
        )
        self.assertEqual(response.json()[0]["status"], "queued")


if __name__ == "__main__":
    unittest.main()
