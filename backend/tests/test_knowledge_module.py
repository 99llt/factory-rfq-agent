from __future__ import annotations

import unittest
from datetime import UTC, datetime
from itertools import count

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from factory_rfq.knowledge import (
    ArchivedKnowledgeFile,
    CandidateDecision,
    CandidateDecisionAction,
    KnowledgeCategory,
    KnowledgeChunkDraft,
    KnowledgeDocumentModule,
    KnowledgeDocumentStatus,
    KnowledgeProcessingPlan,
    KnowledgeProcessingWorker,
    ReferenceDataModule,
    SourceLocator,
    StructuredFactDraft,
    StructuredRecordType,
    UnresolvedStructuredConflict,
)
from factory_rfq.persistence import Base, SqlAlchemyKnowledgeRepository


class KnowledgeDocumentModuleTests(unittest.TestCase):
    def test_submitted_factory_document_is_durable_and_queued_for_processing(self) -> None:
        engine = create_engine(
            "sqlite+pysqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(engine)
        sessions = sessionmaker(bind=engine, expire_on_commit=False)
        ids = count(1)
        now = datetime(2026, 7, 14, 9, 30, tzinfo=UTC)
        first = KnowledgeDocumentModule(
            repository=SqlAlchemyKnowledgeRepository(sessions),
            clock=lambda: now,
            id_factory=lambda: f"knowledge-{next(ids):03d}",
        )

        submitted = first.submit(
            file=ArchivedKnowledgeFile(
                filename="设备能力表.xlsx",
                media_type=("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
                size_bytes=2048,
                sha256="a" * 64,
                storage_key="accepted/knowledge-file-001",
            ),
            category=KnowledgeCategory.EQUIPMENT_MATERIAL,
            title="2026 设备能力表",
            notes="首批内测资料",
            cloud_ai_allowed=True,
        )

        second = KnowledgeDocumentModule(
            repository=SqlAlchemyKnowledgeRepository(sessions),
            clock=lambda: now,
            id_factory=lambda: f"knowledge-{next(ids):03d}",
        )
        loaded = second.get(submitted.id)

        self.assertEqual(loaded, submitted)
        self.assertEqual(loaded.version, 1)
        self.assertEqual(loaded.status, KnowledgeDocumentStatus.QUEUED)
        self.assertEqual(loaded.category, KnowledgeCategory.EQUIPMENT_MATERIAL)
        self.assertEqual(loaded.title, "2026 设备能力表")
        self.assertEqual(loaded.filename, "设备能力表.xlsx")
        self.assertTrue(loaded.cloud_ai_allowed)
        self.assertIsNone(loaded.active_version)

        engine.dispose()

    def test_worker_persists_ai_drafts_and_moves_document_to_review(self) -> None:
        engine = create_engine(
            "sqlite+pysqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(engine)
        sessions = sessionmaker(bind=engine, expire_on_commit=False)
        ids = count(1)
        now = datetime(2026, 7, 14, 10, 0, tzinfo=UTC)
        repository = SqlAlchemyKnowledgeRepository(sessions)
        module = KnowledgeDocumentModule(
            repository=repository,
            clock=lambda: now,
            id_factory=lambda: f"knowledge-{next(ids):03d}",
        )
        submitted = module.submit(
            file=ArchivedKnowledgeFile(
                filename="材料价格.csv",
                media_type="text/csv",
                size_bytes=128,
                sha256="b" * 64,
                storage_key="accepted/knowledge-file-002",
            ),
            category=KnowledgeCategory.EQUIPMENT_MATERIAL,
            title="材料价格",
        )
        plan = KnowledgeProcessingPlan(
            disposition="parsed",
            fine_categories=("material_price_list",),
            parser_version="csv-v1",
            analyzer_model="deepseek-v4-flash",
            prompt_version="knowledge-extraction-v1",
            chunks=(
                KnowledgeChunkDraft(
                    content="6061-T6 铝板参考价为 28.5 元/kg。",
                    source=SourceLocator(sheet="价格表", cell_range="A2:F2"),
                    embedding=(0.1, 0.2, 0.3),
                ),
            ),
            structured_facts=(
                StructuredFactDraft(
                    record_type=StructuredRecordType.MATERIAL_PRICE,
                    record_key="6061-T6|铝板|20mm",
                    payload={
                        "material_grade": "6061-T6",
                        "form": "铝板",
                        "thickness_mm": 20,
                        "price_minor": 2850,
                        "currency": "CNY",
                        "price_unit": "kg",
                    },
                    source=SourceLocator(sheet="价格表", cell_range="A2:F2"),
                    confidence=0.96,
                ),
            ),
            warnings=(),
        )
        worker = KnowledgeProcessingWorker(
            repository=repository,
            processor=StaticProcessor(plan),
            clock=lambda: now,
            id_factory=lambda: f"knowledge-{next(ids):03d}",
        )

        outcome = worker.run_once()
        reviewed = module.get(submitted.id)

        self.assertIsNotNone(outcome)
        self.assertEqual(reviewed.status, KnowledgeDocumentStatus.REVIEW_REQUIRED)
        self.assertEqual(reviewed.fine_categories, ("material_price_list",))
        self.assertEqual(reviewed.chunk_count, 1)
        self.assertEqual(reviewed.structured_fact_count, 1)
        self.assertEqual(reviewed.warnings, ())

        engine.dispose()

    def test_owner_review_publishes_edited_material_price_to_typed_ledger(self) -> None:
        engine = create_engine(
            "sqlite+pysqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(engine)
        sessions = sessionmaker(bind=engine, expire_on_commit=False)
        ids = count(1)
        now = datetime(2026, 7, 14, 11, 0, tzinfo=UTC)
        repository = SqlAlchemyKnowledgeRepository(sessions)
        module = KnowledgeDocumentModule(
            repository=repository,
            clock=lambda: now,
            id_factory=lambda: f"publish-{next(ids):03d}",
        )
        submitted = module.submit(
            file=ArchivedKnowledgeFile(
                filename="铝材价格.csv",
                media_type="text/csv",
                size_bytes=128,
                sha256="c" * 64,
                storage_key="accepted/knowledge-file-003",
            ),
            category=KnowledgeCategory.EQUIPMENT_MATERIAL,
            title="铝材价格",
        )
        plan = KnowledgeProcessingPlan(
            disposition="parsed",
            fine_categories=("material_price_list",),
            parser_version="csv-v1",
            analyzer_model="deepseek-v4-flash",
            prompt_version="knowledge-extraction-v1",
            chunks=(),
            structured_facts=(
                StructuredFactDraft(
                    record_type=StructuredRecordType.MATERIAL_PRICE,
                    record_key="6061-T6|铝板|20mm",
                    payload={
                        "material_grade": "6061-T6",
                        "form": "铝板",
                        "specification": "20mm",
                        "price_minor": 2850,
                        "currency": "CNY",
                        "price_unit": "kg",
                    },
                    source=SourceLocator(sheet="价格表", cell_range="A2:F2"),
                    confidence=0.91,
                ),
            ),
            warnings=(),
        )
        KnowledgeProcessingWorker(
            repository=repository,
            processor=StaticProcessor(plan),
            clock=lambda: now,
            id_factory=lambda: f"publish-{next(ids):03d}",
        ).run_once()
        review = module.review(submitted.id)
        candidate = review.structured_facts[0]

        published = module.publish(
            submitted.id,
            factory_generic_confirmed=True,
            decisions=(
                CandidateDecision(
                    candidate_id=candidate.id,
                    action=CandidateDecisionAction.ACCEPT,
                    payload={**candidate.payload, "price_minor": 2990},
                ),
            ),
        )
        prices = ReferenceDataModule(repository).material_prices(material_grade="6061-T6")

        self.assertEqual(published.status, KnowledgeDocumentStatus.PUBLISHED)
        self.assertTrue(published.factory_generic_confirmed)
        self.assertEqual(published.published_at, now)
        self.assertEqual(published.active_version, 1)
        self.assertEqual(len(prices), 1)
        self.assertEqual(prices[0].price_minor, 2990)
        self.assertEqual(prices[0].currency, "CNY")
        self.assertEqual(prices[0].price_unit, "kg")
        self.assertEqual(prices[0].source_document_id, submitted.id)
        audit_candidate = module.review(submitted.id).structured_facts[0]
        self.assertEqual(audit_candidate.payload["price_minor"], 2850)
        self.assertEqual(audit_candidate.reviewed_payload["price_minor"], 2990)
        self.assertEqual(audit_candidate.reviewed_record_key, "6061-T6|铝板|20mm")
        self.assertEqual(audit_candidate.review_action, CandidateDecisionAction.ACCEPT)
        self.assertEqual(audit_candidate.reviewed_at, now)

        replacement = module.submit(
            file=ArchivedKnowledgeFile(
                filename="铝材价格-更新.csv",
                media_type="text/csv",
                size_bytes=132,
                sha256="f" * 64,
                storage_key="accepted/knowledge-file-006",
            ),
            category=KnowledgeCategory.EQUIPMENT_MATERIAL,
            title="铝材价格更新",
        )
        updated_plan = KnowledgeProcessingPlan(
            disposition="parsed",
            fine_categories=("material_price_list",),
            parser_version="csv-v1",
            analyzer_model="deepseek-v4-flash",
            prompt_version="knowledge-extraction-v1",
            chunks=(),
            structured_facts=(
                StructuredFactDraft(
                    record_type=StructuredRecordType.MATERIAL_PRICE,
                    record_key="ai-generated-wrong-key",
                    payload={**candidate.payload, "price_minor": 3100},
                    source=SourceLocator(sheet="价格表", cell_range="A2:F2"),
                    confidence=0.95,
                ),
            ),
            warnings=(),
        )
        KnowledgeProcessingWorker(
            repository=repository,
            processor=StaticProcessor(updated_plan),
            clock=lambda: now,
            id_factory=lambda: f"publish-{next(ids):03d}",
        ).run_once()
        conflict = module.review(replacement.id).structured_facts[0]

        self.assertEqual(conflict.review_status, "conflict")
        self.assertEqual(conflict.conflict_record_id, prices[0].id)
        with self.assertRaises(UnresolvedStructuredConflict) as stale_review:
            module.publish(
                replacement.id,
                factory_generic_confirmed=True,
                decisions=(
                    CandidateDecision(
                        candidate_id=conflict.id,
                        action=CandidateDecisionAction.ACCEPT,
                    ),
                ),
            )
        self.assertEqual(
            stale_review.exception.current_conflict_record_id,
            conflict.conflict_record_id,
        )
        self.assertEqual(stale_review.exception.candidate_id, conflict.id)

        module.publish(
            replacement.id,
            factory_generic_confirmed=True,
            decisions=(
                CandidateDecision(
                    candidate_id=conflict.id,
                    action=CandidateDecisionAction.REPLACE,
                    conflict_record_id=conflict.conflict_record_id,
                ),
            ),
        )
        current = ReferenceDataModule(repository).material_prices(material_grade="6061-T6")
        self.assertEqual(len(current), 1)
        self.assertEqual(current[0].price_minor, 3100)
        self.assertEqual(current[0].version, 2)

        engine.dispose()

    def test_new_version_is_queued_without_deactivating_published_version(self) -> None:
        engine = create_engine(
            "sqlite+pysqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(engine)
        sessions = sessionmaker(bind=engine, expire_on_commit=False)
        ids = count(1)
        now = datetime(2026, 7, 14, 12, 0, tzinfo=UTC)
        repository = SqlAlchemyKnowledgeRepository(sessions)
        module = KnowledgeDocumentModule(
            repository=repository,
            clock=lambda: now,
            id_factory=lambda: f"version-{next(ids):03d}",
        )
        first = module.submit(
            file=ArchivedKnowledgeFile(
                filename="包装规范-v1.md",
                media_type="text/markdown",
                size_bytes=64,
                sha256="d" * 64,
                storage_key="accepted/knowledge-file-004",
            ),
            category=KnowledgeCategory.PACKAGING_LOGISTICS,
            title="包装规范",
        )
        empty_plan = KnowledgeProcessingPlan(
            disposition="parsed",
            fine_categories=("packaging_standard",),
            parser_version="markdown-v1",
            analyzer_model="deepseek-v4-flash",
            prompt_version="knowledge-extraction-v1",
            chunks=(),
            structured_facts=(),
            warnings=(),
        )
        worker = KnowledgeProcessingWorker(
            repository=repository,
            processor=StaticProcessor(empty_plan),
            clock=lambda: now,
            id_factory=lambda: f"version-{next(ids):03d}",
        )
        worker.run_once()
        published = module.publish(
            first.id,
            decisions=(),
            factory_generic_confirmed=True,
        )

        second = module.add_version(
            first.id,
            file=ArchivedKnowledgeFile(
                filename="包装规范-v2.md",
                media_type="text/markdown",
                size_bytes=72,
                sha256="e" * 64,
                storage_key="accepted/knowledge-file-005",
            ),
            notes="更新纸箱承重要求",
        )

        self.assertEqual(published.active_version, 1)
        self.assertEqual(second.version, 2)
        self.assertEqual(second.status, KnowledgeDocumentStatus.QUEUED)
        self.assertEqual(second.active_version, 1)
        self.assertEqual(second.filename, "包装规范-v2.md")

        engine.dispose()

    def test_review_publishes_all_supported_typed_reference_records(self) -> None:
        engine = create_engine(
            "sqlite+pysqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(engine)
        sessions = sessionmaker(bind=engine, expire_on_commit=False)
        ids = count(1)
        now = datetime(2026, 7, 14, 13, 0, tzinfo=UTC)
        repository = SqlAlchemyKnowledgeRepository(sessions)
        module = KnowledgeDocumentModule(
            repository=repository,
            clock=lambda: now,
            id_factory=lambda: f"typed-{next(ids):03d}",
        )
        submitted = module.submit(
            file=ArchivedKnowledgeFile(
                filename="工厂能力.xlsx",
                media_type=("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
                size_bytes=4096,
                sha256="1" * 64,
                storage_key="accepted/knowledge-file-007",
            ),
            category=KnowledgeCategory.EQUIPMENT_MATERIAL,
            title="工厂能力",
        )
        source = SourceLocator(sheet="能力表", cell_range="A2:H5")
        plan = KnowledgeProcessingPlan(
            disposition="parsed",
            fine_categories=("factory_capability",),
            parser_version="xlsx-v1",
            analyzer_model="deepseek-v4-flash",
            prompt_version="knowledge-extraction-v1",
            chunks=(),
            structured_facts=(
                StructuredFactDraft(
                    record_type=StructuredRecordType.MATERIAL,
                    record_key="6061-T6|铝板",
                    payload={
                        "material_grade": "6061-T6",
                        "standard": "GB/T 3190",
                        "form": "铝板",
                    },
                    source=source,
                    confidence=0.98,
                ),
                StructuredFactDraft(
                    record_type=StructuredRecordType.MACHINE,
                    record_key="VMC850-01",
                    payload={
                        "machine_code": "VMC850-01",
                        "model": "VMC850",
                        "process": "milling",
                        "axis_count": 3,
                        "x_travel_mm": 800,
                        "y_travel_mm": 500,
                        "z_travel_mm": 500,
                        "accuracy_mm": 0.008,
                    },
                    source=source,
                    confidence=0.97,
                ),
                StructuredFactDraft(
                    record_type=StructuredRecordType.PROCESS_CAPABILITY,
                    record_key="3-axis-milling|6061-T6",
                    payload={
                        "capability_code": "3-axis-milling-aluminum",
                        "process": "3-axis-milling",
                        "material_grade": "6061-T6",
                        "max_dimension_mm": 750,
                        "tolerance_mm": 0.05,
                    },
                    source=source,
                    confidence=0.94,
                ),
                StructuredFactDraft(
                    record_type=StructuredRecordType.QUALITY_BOUNDARY,
                    record_key="flatness|manual-review|0.02mm",
                    payload={
                        "boundary_code": "flatness-manual-review",
                        "characteristic": "flatness",
                        "operator": "less_than",
                        "limit_value": 0.02,
                        "unit": "mm",
                        "decision": "manual_review",
                    },
                    source=source,
                    confidence=0.93,
                ),
            ),
            warnings=(),
        )
        KnowledgeProcessingWorker(
            repository=repository,
            processor=StaticProcessor(plan),
            clock=lambda: now,
            id_factory=lambda: f"typed-{next(ids):03d}",
        ).run_once()
        review = module.review(submitted.id)
        module.publish(
            submitted.id,
            factory_generic_confirmed=True,
            decisions=tuple(
                CandidateDecision(
                    candidate_id=fact.id,
                    action=CandidateDecisionAction.ACCEPT,
                )
                for fact in review.structured_facts
            ),
        )
        references = ReferenceDataModule(repository)

        self.assertEqual(references.materials(material_grade="6061-T6")[0].form, "铝板")
        self.assertEqual(references.machines(machine_code="VMC850-01")[0].axis_count, 3)
        self.assertEqual(
            references.process_capabilities(process="3-axis-milling")[0].tolerance_mm,
            0.05,
        )
        self.assertEqual(
            references.quality_boundaries(characteristic="flatness")[0].decision,
            "manual_review",
        )

        engine.dispose()


class StaticProcessor:
    def __init__(self, plan: KnowledgeProcessingPlan) -> None:
        self._plan = plan

    def process(self, document) -> KnowledgeProcessingPlan:  # type: ignore[no-untyped-def]
        return self._plan


if __name__ == "__main__":
    unittest.main()
