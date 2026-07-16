from __future__ import annotations

import unittest
from datetime import UTC, datetime
from itertools import count

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from factory_rfq.application.durable_inquiry_module import DurableInquiryModule
from factory_rfq.application.inquiry_module import InquiryModule
from factory_rfq.domain.commands import ReceiveInquiry
from factory_rfq.domain.model import Actor, ActorRole, Applied, OperatingMode, Rejected
from factory_rfq.persistence import Base, SqlAlchemyPersistence


class DurableInquiryModuleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine("sqlite+pysqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.session_factory = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.now = datetime(2026, 7, 13, 10, 0, tzinfo=UTC)
        self.ids = count(1)

    def tearDown(self) -> None:
        self.engine.dispose()

    def _module(self) -> tuple[DurableInquiryModule, SqlAlchemyPersistence]:
        persistence = SqlAlchemyPersistence(self.session_factory)
        core = InquiryModule(
            repository=persistence,
            clock=lambda: self.now,
            id_factory=lambda: f"id-{next(self.ids):03d}",
            owner_actor_id="owner-001",
            quote_delivery_actor_id="quote-delivery-adapter",
            remember_command_results=False,
        )
        return (
            DurableInquiryModule(
                core=core,
                persistence=persistence,
                clock=lambda: self.now,
                event_id_factory=lambda: f"event-{next(self.ids):03d}",
            ),
            persistence,
        )

    def test_completed_command_replays_the_original_result_in_another_process(self) -> None:
        first_process, first_persistence = self._module()
        command = ReceiveInquiry(
            customer_ref="customer-001",
            source_ref="wecom:message-001",
            message="请按图报价",
        )
        actor = Actor("customer-001", ActorRole.CUSTOMER)

        first = first_process.execute(
            command,
            actor=actor,
            command_id="wecom:message-001",
        )

        second_process, _ = self._module()
        replay = second_process.execute(
            command,
            actor=actor,
            command_id="wecom:message-001",
        )

        self.assertIsInstance(first, Applied)
        self.assertEqual(replay, first)
        self.assertEqual(second_process.get(first.inquiry.id), first.inquiry)
        with first_persistence.transaction():
            messages = first_persistence.pending_outbox(limit=10)
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0].topic, "inquiry.command.applied")
        self.assertEqual(messages[0].payload["command_id"], "wecom:message-001")

    def test_reusing_a_persistent_command_id_with_different_content_is_rejected(self) -> None:
        module, _ = self._module()
        actor = Actor("customer-001", ActorRole.CUSTOMER)
        first = module.execute(
            ReceiveInquiry("customer-001", "wecom:message-001", "第一条消息"),
            actor=actor,
            command_id="duplicate-key-001",
        )

        conflict = module.execute(
            ReceiveInquiry("customer-001", "wecom:message-002", "不同内容"),
            actor=actor,
            command_id="duplicate-key-001",
        )

        self.assertIsInstance(first, Applied)
        self.assertIsInstance(conflict, Rejected)
        self.assertEqual(conflict.error.code, "command_id_conflict")
        self.assertIsNone(conflict.inquiry)

    def test_simulation_commands_use_an_isolated_outbox_topic(self) -> None:
        module, persistence = self._module()

        result = module.execute(
            ReceiveInquiry(
                "demo-test:session-1",
                "web-demo:session-1:message-1",
                "测试询盘",
                operating_mode=OperatingMode.SIMULATION,
            ),
            actor=Actor("trial-worker", ActorRole.SYSTEM),
            command_id="simulation-message-1",
        )

        self.assertIsInstance(result, Applied)
        with persistence.transaction():
            messages = persistence.pending_outbox(limit=10)
        self.assertEqual(messages[0].topic, "inquiry.simulation.command.applied")
        self.assertEqual(messages[0].payload["operating_mode"], "simulation")


if __name__ == "__main__":
    unittest.main()
