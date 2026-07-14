from __future__ import annotations

import unittest
from datetime import UTC, datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from factory_rfq.domain.model import ActorRole, AuditEvent, Inquiry, InquiryStatus
from factory_rfq.domain.process import ManualWorkItem
from factory_rfq.persistence import Base, SqlAlchemyPersistence

NOW = datetime(2026, 7, 13, 10, 0, tzinfo=UTC)


class ProcessPersistenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine("sqlite+pysqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        sessions = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.persistence = SqlAlchemyPersistence(sessions)
        inquiry = Inquiry(
            id="inquiry-001",
            customer_ref="customer-001",
            source_ref="api:message-001",
            initial_message="请报价",
            status=InquiryStatus.MANUAL_HANDLING,
            version=1,
            created_at=NOW,
            updated_at=NOW,
            audit_events=[
                AuditEvent(
                    id="audit-001",
                    action="receive_inquiry",
                    actor_id="customer-001",
                    actor_role=ActorRole.CUSTOMER,
                    occurred_at=NOW,
                    inquiry_version=1,
                )
            ],
        )
        with self.persistence.transaction():
            self.persistence.add(inquiry)

    def tearDown(self) -> None:
        self.engine.dispose()

    def test_each_process_transition_is_preserved_as_an_append_only_snapshot(self) -> None:
        opened = ManualWorkItem.open(
            id="work-001",
            inquiry_id="inquiry-001",
            based_on_requirement_revision=1,
            reason_codes=("tight_tolerance",),
            evidence_refs=("risk-001",),
            created_at=NOW,
            due_at=None,
        )
        with self.persistence.transaction():
            self.persistence.record_process(opened, expected_version=None)

        assigned = opened.assign(assignee_id="staff-001", at=NOW)
        with self.persistence.transaction():
            self.persistence.record_process(assigned, expected_version=opened.version)

        with self.persistence.transaction():
            current = self.persistence.get_process("work-001")
            history = self.persistence.process_history("work-001")

        self.assertEqual(current.status, "in_progress")
        self.assertEqual(current.version, 2)
        self.assertEqual(current.payload["assignee_id"], "staff-001")
        self.assertEqual([item.status for item in history], ["open", "in_progress"])
        self.assertEqual([item.version for item in history], [1, 2])


if __name__ == "__main__":
    unittest.main()
