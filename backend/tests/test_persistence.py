from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from factory_rfq.application.ports import RepositoryVersionConflict
from factory_rfq.domain.model import (
    ActorRole,
    ArchivedAttachmentRef,
    AuditEvent,
    CustomerAcceptance,
    FormalQuote,
    Inquiry,
    InquiryStatus,
    ProductionRelease,
    QuoteDraft,
    QuoteMode,
    RequirementSet,
    ReviewDecision,
    ReviewKind,
    ReviewRecord,
    RiskAssessment,
    RiskLevel,
)
from factory_rfq.domain.process import ProductionReleaseRevocation
from factory_rfq.persistence import (
    AppendOnlyAuditViolation,
    Base,
    CommandIdConflict,
    SqlAlchemyPersistence,
    SqlAlchemyUnitOfWork,
)
from factory_rfq.persistence.codec import inquiry_from_snapshot, inquiry_to_snapshot


class PersistenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine("sqlite+pysqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.session_factory = sessionmaker(bind=self.engine, expire_on_commit=False)

    def tearDown(self) -> None:
        self.engine.dispose()

    @staticmethod
    def _received_inquiry(
        inquiry_id: str = "inquiry-001",
        source_ref: str = "wecom:message-001",
    ) -> Inquiry:
        now = datetime(2026, 7, 13, 10, 0, tzinfo=UTC)
        return Inquiry(
            id=inquiry_id,
            customer_ref="customer-001",
            source_ref=source_ref,
            initial_message="铝件 100 件",
            status=InquiryStatus.RECEIVED,
            version=1,
            created_at=now,
            updated_at=now,
            audit_events=[
                AuditEvent(
                    id=f"audit-{inquiry_id}",
                    action="receive_inquiry",
                    actor_id="customer-001",
                    actor_role=ActorRole.CUSTOMER,
                    occurred_at=now,
                    inquiry_version=1,
                )
            ],
        )

    def test_unit_of_work_commits_inquiry_and_audit_together(self) -> None:
        inquiry = self._received_inquiry()

        with SqlAlchemyUnitOfWork(self.session_factory) as uow:
            uow.inquiries.add(inquiry)
            uow.commit()

        with SqlAlchemyUnitOfWork(self.session_factory) as uow:
            restored = uow.inquiries.get(inquiry.id)
            audit = uow.audit.list_for_inquiry(inquiry.id)

        self.assertIsNotNone(restored)
        self.assertEqual(restored.id, "inquiry-001")
        self.assertEqual(restored.source_ref, "wecom:message-001")
        self.assertEqual(restored.status, InquiryStatus.RECEIVED)
        self.assertEqual(restored.version, 1)
        self.assertEqual(restored.audit_events, inquiry.audit_events)
        self.assertEqual(audit, tuple(inquiry.audit_events))

    def test_historical_requirement_fields_do_not_break_snapshot_replay(self) -> None:
        inquiry = self._received_inquiry()
        snapshot = inquiry_to_snapshot(inquiry)
        snapshot["requirements"] = {
            "material": "6061",
            "quantity": 100,
            "drawing_unit": "mm",
            "weight_unit": "g",
            "thread_spec": "M11x1",
            "inspection_requirement": "镀后检验",
            "customer_clarifications": {"coating_thickness": "50±10μm"},
        }

        restored = inquiry_from_snapshot(snapshot, tuple(inquiry.audit_events))

        self.assertEqual(restored.requirements.material, "6061")
        self.assertEqual(restored.requirements.quantity, 100)
        self.assertEqual(restored.requirements.drawing_unit, "mm")
        self.assertEqual(restored.requirements.weight_unit, "g")
        self.assertEqual(restored.requirements.thread_spec, "M11x1")

    def test_snapshot_round_trip_preserves_current_requirement_fields(self) -> None:
        inquiry = replace(
            self._received_inquiry(),
            requirements=RequirementSet(
                material="6061",
                quantity=100,
                drawing_unit="mm",
                weight_unit="g",
                thread_spec="M11x1",
            ),
        )

        restored = inquiry_from_snapshot(
            inquiry_to_snapshot(inquiry),
            tuple(inquiry.audit_events),
        )

        self.assertEqual(restored.requirements, inquiry.requirements)

    def test_command_inbox_replays_completed_result_and_rejects_conflicting_reuse(self) -> None:
        received_at = datetime(2026, 7, 13, 10, 1, tzinfo=UTC)
        request = {"inquiry_id": "inquiry-001", "quote_version": 1}

        with SqlAlchemyUnitOfWork(self.session_factory) as uow:
            claim = uow.commands.claim(
                command_id="owner-review-001",
                command_name="DecideQuoteReview",
                request_payload=request,
                actor_id="owner-001",
                actor_role=ActorRole.OWNER,
                expected_version=4,
                received_at=received_at,
            )
            self.assertTrue(claim.is_new)
            uow.commands.complete(
                "owner-review-001",
                result_kind="applied",
                result_payload={"inquiry_id": "inquiry-001", "version": 5},
                completed_at=received_at,
            )
            uow.commit()

        with SqlAlchemyUnitOfWork(self.session_factory) as uow:
            replay = uow.commands.claim(
                command_id="owner-review-001",
                command_name="DecideQuoteReview",
                request_payload=request,
                actor_id="owner-001",
                actor_role=ActorRole.OWNER,
                expected_version=4,
                received_at=received_at,
            )

            self.assertFalse(replay.is_new)
            self.assertEqual(replay.status, "completed")
            self.assertEqual(
                replay.result_payload,
                {"inquiry_id": "inquiry-001", "version": 5},
            )

            with self.assertRaises(CommandIdConflict):
                uow.commands.claim(
                    command_id="owner-review-001",
                    command_name="DecideQuoteReview",
                    request_payload={"inquiry_id": "inquiry-002", "quote_version": 1},
                    actor_id="owner-001",
                    actor_role=ActorRole.OWNER,
                    expected_version=4,
                    received_at=received_at,
                )

    def test_inquiry_inbox_audit_and_outbox_commit_or_rollback_as_one_unit(self) -> None:
        now = datetime(2026, 7, 13, 10, 2, tzinfo=UTC)
        inquiry = self._received_inquiry()

        with SqlAlchemyUnitOfWork(self.session_factory) as uow:
            uow.commands.claim(
                command_id="receive-001",
                command_name="ReceiveInquiry",
                request_payload={"source_ref": inquiry.source_ref},
                actor_id="customer-001",
                actor_role=ActorRole.CUSTOMER,
                expected_version=None,
                received_at=now,
            )
            uow.inquiries.add(inquiry)
            uow.commands.complete(
                "receive-001",
                result_kind="applied",
                result_payload={"inquiry_id": inquiry.id, "version": 1},
                completed_at=now,
            )
            uow.outbox.enqueue(
                message_id="outbox-001",
                topic="inquiry.received",
                payload={"inquiry_id": inquiry.id},
                occurred_at=now,
            )
            uow.commit()

        with SqlAlchemyUnitOfWork(self.session_factory) as uow:
            pending = uow.outbox.pending(limit=10)
            self.assertIsNotNone(uow.inquiries.get(inquiry.id))
            self.assertEqual(uow.commands.get("receive-001").status, "completed")
            self.assertEqual([item.message_id for item in pending], ["outbox-001"])
            uow.outbox.mark_published("outbox-001", published_at=now)
            uow.commit()

        rolled_back = self._received_inquiry("inquiry-002", "wecom:message-002")
        with (
            self.assertRaisesRegex(RuntimeError, "simulated crash"),
            SqlAlchemyUnitOfWork(self.session_factory) as uow,
        ):
            uow.commands.claim(
                command_id="receive-002",
                command_name="ReceiveInquiry",
                request_payload={"source_ref": rolled_back.source_ref},
                actor_id="customer-002",
                actor_role=ActorRole.CUSTOMER,
                expected_version=None,
                received_at=now,
            )
            uow.inquiries.add(rolled_back)
            uow.outbox.enqueue(
                message_id="outbox-002",
                topic="inquiry.received",
                payload={"inquiry_id": rolled_back.id},
                occurred_at=now,
            )
            raise RuntimeError("simulated crash")

        with SqlAlchemyUnitOfWork(self.session_factory) as uow:
            self.assertIsNone(uow.inquiries.get("inquiry-002"))
            self.assertIsNone(uow.commands.get("receive-002"))
            self.assertEqual(uow.audit.list_for_inquiry("inquiry-002"), ())
            self.assertEqual(uow.outbox.pending(limit=10), ())

    def test_persistence_facade_is_repository_and_replays_across_module_instances(self) -> None:
        now = datetime(2026, 7, 13, 10, 3, tzinfo=UTC)
        first_process = SqlAlchemyPersistence(self.session_factory)
        second_process = SqlAlchemyPersistence(self.session_factory)
        request = {"source_ref": "wecom:message-003"}

        with first_process.transaction():
            claim = first_process.get_command_result(
                command_id="receive-003",
                command_name="ReceiveInquiry",
                request_payload=request,
                actor_id="customer-003",
                actor_role=ActorRole.CUSTOMER,
                expected_version=None,
                received_at=now,
            )
            self.assertTrue(claim.is_new)
            inquiry = self._received_inquiry("inquiry-003", "wecom:message-003")
            first_process.add(inquiry)
            first_process.record_command_result(
                "receive-003",
                result_kind="applied",
                result_payload={"inquiry_id": inquiry.id, "version": 1},
                completed_at=now,
            )
            first_process.enqueue_outbox(
                message_id="outbox-003",
                topic="inquiry.received",
                payload={"inquiry_id": inquiry.id},
                occurred_at=now,
            )

        with second_process.transaction():
            replay = second_process.get_command_result(
                command_id="receive-003",
                command_name="ReceiveInquiry",
                request_payload=request,
                actor_id="customer-003",
                actor_role=ActorRole.CUSTOMER,
                expected_version=None,
                received_at=now,
            )
            restored = second_process.get("inquiry-003")

        self.assertFalse(replay.is_new)
        self.assertEqual(replay.status, "completed")
        self.assertEqual(replay.result_payload["inquiry_id"], "inquiry-003")
        self.assertIsNotNone(restored)

    def test_alembic_migration_creates_portable_schema_and_append_only_guards(self) -> None:
        backend_dir = Path(__file__).resolve().parents[1]
        config = Config(str(backend_dir / "alembic.ini"))

        with TemporaryDirectory() as directory:
            database_path = Path(directory) / "persistence.db"
            database_url = f"sqlite+pysqlite:///{database_path.as_posix()}"
            config.set_main_option("sqlalchemy.url", database_url)
            command.upgrade(config, "head")

            engine = create_engine(database_url)
            try:
                self.assertEqual(
                    {
                        "alembic_version",
                        "archived_attachments",
                        "audit_events",
                        "command_inbox",
                        "drawing_analysis_reports",
                        "drawing_analysis_tasks",
                        "inquiries",
                        "knowledge_chunks",
                        "knowledge_document_versions",
                        "knowledge_documents",
                        "knowledge_processing_jobs",
                        "machine_capabilities",
                        "material_prices",
                        "materials",
                        "outbox_events",
                        "process_capabilities",
                        "process_events",
                        "process_instances",
                        "quality_boundaries",
                        "structured_fact_candidates",
                    },
                    set(inspect(engine).get_table_names()),
                )
                with engine.connect() as connection:
                    trigger_names = set(
                        connection.scalars(
                            text(
                                "SELECT name FROM sqlite_master "
                                "WHERE type = 'trigger' AND tbl_name = 'audit_events'"
                            )
                        )
                    )
                self.assertEqual(
                    {"audit_events_no_delete", "audit_events_no_update"},
                    trigger_names,
                )
                with engine.connect() as connection:
                    process_trigger_names = set(
                        connection.scalars(
                            text(
                                "SELECT name FROM sqlite_master "
                                "WHERE type = 'trigger' AND tbl_name = 'process_events'"
                            )
                        )
                    )
                self.assertEqual(
                    {"process_events_no_delete", "process_events_no_update"},
                    process_trigger_names,
                )
                with engine.connect() as connection:
                    attachment_trigger_names = set(
                        connection.scalars(
                            text(
                                "SELECT name FROM sqlite_master "
                                "WHERE type = 'trigger' AND tbl_name = 'archived_attachments'"
                            )
                        )
                    )
                self.assertEqual(
                    {
                        "archived_attachments_no_delete",
                        "archived_attachments_no_update",
                    },
                    attachment_trigger_names,
                )
                with engine.connect() as connection:
                    drawing_report_trigger_names = set(
                        connection.scalars(
                            text(
                                "SELECT name FROM sqlite_master "
                                "WHERE type = 'trigger' "
                                "AND tbl_name = 'drawing_analysis_reports'"
                            )
                        )
                    )
                self.assertEqual(
                    {
                        "drawing_analysis_reports_no_delete",
                        "drawing_analysis_reports_no_update",
                    },
                    drawing_report_trigger_names,
                )
            finally:
                engine.dispose()

    def test_complete_inquiry_aggregate_round_trips_without_losing_version_facts(self) -> None:
        now = datetime(2026, 7, 13, 10, 4, tzinfo=UTC)
        quote = QuoteDraft(
            id="quote-001",
            version=1,
            total_minor=128_800,
            currency="CNY",
            mode=QuoteMode.MANUAL,
            pricing_rule_version="pricing-v1",
            based_on_inquiry_version=3,
            created_at=now,
            note="老板说明：交期较紧，已计入加急核价。",
        )
        quote_review = ReviewRecord(
            id="review-quote-001",
            kind=ReviewKind.QUOTE,
            decision=ReviewDecision.APPROVED,
            quote_version=1,
            reviewer_id="owner-001",
            note="approved",
            decided_at=now,
        )
        production_review = ReviewRecord(
            id="review-production-001",
            kind=ReviewKind.PRODUCTION,
            decision=ReviewDecision.APPROVED,
            quote_version=1,
            reviewer_id="owner-001",
            note="released",
            decided_at=now,
        )
        inquiry = Inquiry(
            id="inquiry-complete",
            customer_ref="customer-001",
            source_ref="wecom:message-complete",
            initial_message="按图加工",
            status=InquiryStatus.PRODUCTION_RELEASE_REVOKED,
            version=10,
            created_at=now,
            updated_at=now,
            attachments=(
                ArchivedAttachmentRef(
                    id="attachment-001",
                    filename="part.unknown",
                    media_type="application/octet-stream",
                    size_bytes=1024,
                    sha256="a" * 64,
                    storage_key="archive/attachment-001",
                ),
            ),
            requirements=RequirementSet(
                material="6061-T6",
                quantity=100,
                process="3-axis-milling",
                tolerance="0.02 mm",
                requested_delivery_date="2026-08-20",
            ),
            risk_assessment=RiskAssessment(
                level=RiskLevel.LOW,
                reasons=("standard_requirements",),
                ruleset_version="risk-v1",
                inquiry_version=3,
                assessed_at=now,
            ),
            quote_draft=quote,
            quote_history=[quote],
            formal_quote=FormalQuote(
                quote_draft=quote,
                approved_review_id=quote_review.id,
                approved_at=now,
            ),
            formal_quote_version=1,
            sent_quote_version=1,
            sent_quote_delivery_ref="wecom:delivery-001",
            customer_acceptance=CustomerAcceptance(
                quote_version=1,
                evidence_ref="wecom:acceptance-001",
                recorded_by="customer-001",
                accepted_at=now,
            ),
            production_release=ProductionRelease(
                id="release-001",
                quote_version=1,
                authorized_by="owner-001",
                released_at=now,
            ),
            production_release_revocations=[
                ProductionReleaseRevocation.record(
                    id="revocation-001",
                    inquiry_id="inquiry-complete",
                    production_release_id="release-001",
                    quote_version=1,
                    revoked_by="owner-001",
                    reason_code="customer_cancelled",
                    evidence_ref="wecom:message-cancelled",
                    revoked_at=now,
                )
            ],
            reviews=[quote_review, production_review],
            audit_events=[
                AuditEvent(
                    id="audit-complete-001",
                    action="receive_inquiry",
                    actor_id="customer-001",
                    actor_role=ActorRole.CUSTOMER,
                    occurred_at=now,
                    inquiry_version=1,
                ),
                AuditEvent(
                    id="audit-complete-002",
                    action="decide_production_review",
                    actor_id="owner-001",
                    actor_role=ActorRole.OWNER,
                    occurred_at=now,
                    inquiry_version=9,
                ),
                AuditEvent(
                    id="audit-complete-003",
                    action="revoke_production_release",
                    actor_id="owner-001",
                    actor_role=ActorRole.OWNER,
                    occurred_at=now,
                    inquiry_version=10,
                ),
            ],
        )

        with SqlAlchemyUnitOfWork(self.session_factory) as uow:
            uow.inquiries.add(inquiry)
            uow.commit()
        with SqlAlchemyUnitOfWork(self.session_factory) as uow:
            restored = uow.inquiries.get(inquiry.id)

        self.assertEqual(restored, inquiry)

    def test_stale_aggregate_cannot_overwrite_a_committed_version(self) -> None:
        inquiry = self._received_inquiry("inquiry-cas", "wecom:message-cas")
        with SqlAlchemyUnitOfWork(self.session_factory) as uow:
            uow.inquiries.add(inquiry)
            uow.commit()

        with SqlAlchemyUnitOfWork(self.session_factory) as uow:
            stale_copy = uow.inquiries.get(inquiry.id)

        with SqlAlchemyUnitOfWork(self.session_factory) as uow:
            current = uow.inquiries.get(inquiry.id)
            current.version = 2
            current.audit_events.append(
                replace(
                    current.audit_events[0],
                    id="audit-cas-winner",
                    action="confirm_requirements",
                    inquiry_version=2,
                )
            )
            uow.inquiries.save(current, expected_version=1)
            uow.commit()

        stale_copy.version = 2
        stale_copy.audit_events.append(
            replace(
                stale_copy.audit_events[0],
                id="audit-cas-loser",
                action="confirm_requirements",
                inquiry_version=2,
            )
        )
        with (
            SqlAlchemyUnitOfWork(self.session_factory) as uow,
            self.assertRaises(RepositoryVersionConflict),
        ):
            uow.inquiries.save(stale_copy, expected_version=1)

        with SqlAlchemyUnitOfWork(self.session_factory) as uow:
            restored = uow.inquiries.get(inquiry.id)
        self.assertEqual(restored.version, 2)
        self.assertEqual(
            [event.id for event in restored.audit_events],
            ["audit-inquiry-cas", "audit-cas-winner"],
        )

    def test_repository_refuses_to_rewrite_or_remove_audit_history(self) -> None:
        inquiry = self._received_inquiry("inquiry-audit", "wecom:message-audit")
        with SqlAlchemyUnitOfWork(self.session_factory) as uow:
            uow.inquiries.add(inquiry)
            uow.commit()

        with SqlAlchemyUnitOfWork(self.session_factory) as uow:
            tampered = uow.inquiries.get(inquiry.id)
            tampered.version = 2
            tampered.audit_events[0] = replace(tampered.audit_events[0], action="rewritten_action")
            with self.assertRaises(AppendOnlyAuditViolation):
                uow.inquiries.save(tampered, expected_version=1)

        with SqlAlchemyUnitOfWork(self.session_factory) as uow:
            restored = uow.inquiries.get(inquiry.id)
        self.assertEqual(restored.version, 1)
        self.assertEqual(restored.audit_events[0].action, "receive_inquiry")

    def test_failed_save_is_atomic_even_when_caller_handles_the_error(self) -> None:
        persistence = SqlAlchemyPersistence(self.session_factory)
        inquiry = self._received_inquiry("inquiry-atomic", "wecom:message-atomic")
        with persistence.transaction():
            persistence.add(inquiry)

        with persistence.transaction():
            tampered = persistence.get(inquiry.id)
            tampered.version = 2
            tampered.audit_events[0] = replace(tampered.audit_events[0], action="rewritten_action")
            with self.assertRaises(AppendOnlyAuditViolation):
                persistence.save(tampered, expected_version=1)

        with persistence.transaction():
            restored = persistence.get(inquiry.id)
        self.assertEqual(restored.version, 1)
        self.assertEqual(restored.audit_events[0].action, "receive_inquiry")


if __name__ == "__main__":
    unittest.main()
