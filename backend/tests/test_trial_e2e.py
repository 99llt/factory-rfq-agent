from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast

from fastapi.testclient import TestClient

from factory_rfq.adapters.memory import InMemoryInquiryRepository
from factory_rfq.agent.main import ConversationAgent
from factory_rfq.agent.skills.conversation_intake import ConversationIntakeSkill
from factory_rfq.agent.skills.factory_inquiry_routing import FactoryInquiryRoutingSkill
from factory_rfq.agent.tools.deepseek import LocalRuleConversationModel
from factory_rfq.agent.tools.factory_inquiry import LiveFactoryInquiryTool
from factory_rfq.application.inquiry_module import InquiryModule
from factory_rfq.demo.api import create_demo_app
from factory_rfq.demo.trial_channel import WorkspaceDemoChannel
from factory_rfq.domain.model import OperatingMode
from factory_rfq.domain.risk import ManualOnlyRiskPolicy
from factory_rfq.files import ScanResult, ScanVerdict
from factory_rfq.knowledge import ReferenceDataModule
from factory_rfq.trial.contracts import InboundChannel
from factory_rfq.trial.flow import InboundMessagePolicy, TrialWorker, TrialWorkerVersions
from factory_rfq.trial.jsonl import JsonlTrialEventStore
from factory_rfq.trial.workspace import TrialWorkspace


class MutableClock:
    def __init__(self) -> None:
        self._now = datetime(2026, 7, 14, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        self._now += timedelta(milliseconds=5)
        return self._now


class SequenceIds:
    def __init__(self) -> None:
        self._next = 0

    def __call__(self) -> str:
        self._next += 1
        return f"domain-{self._next:04d}"


class EmptyReferenceData:
    def materials(self, *, material_grade: str) -> tuple[object, ...]:
        return ()

    def material_prices(self, *, material_grade: str) -> tuple[object, ...]:
        return ()

    def machines(self, *, machine_code: str) -> tuple[object, ...]:
        return ()

    def process_capabilities(self, *, process: str) -> tuple[object, ...]:
        return ()

    def quality_boundaries(self, *, characteristic: str) -> tuple[object, ...]:
        return ()


class CleanScanner:
    def scan(self, stream):  # type: ignore[no-untyped-def]
        stream.read()
        return ScanResult(ScanVerdict.CLEAN)


class StandaloneDemoTracerBulletTests(unittest.TestCase):
    def test_demo_message_becomes_the_same_inquiry_in_shared_worker_workspace(self) -> None:
        with TemporaryDirectory() as directory:
            event_path = Path(directory) / "trial-events.jsonl"
            demo_workspace = TrialWorkspace(
                event_store=JsonlTrialEventStore(event_path),
            )
            observer_workspace = TrialWorkspace(
                event_store=JsonlTrialEventStore(event_path),
            )
            worker_workspace = TrialWorkspace(
                event_store=JsonlTrialEventStore(event_path),
            )
            clock = MutableClock()
            ids = SequenceIds()
            inquiries = InquiryModule(
                repository=InMemoryInquiryRepository(),
                clock=clock,
                id_factory=ids,
                owner_actor_id="owner-001",
                quote_delivery_actor_id="trial-quote-delivery",
                risk_policy=ManualOnlyRiskPolicy(),
            )
            model = LocalRuleConversationModel()
            skill = ConversationIntakeSkill()
            factory_routing = FactoryInquiryRoutingSkill()
            agent = ConversationAgent(
                model=model,
                skill=skill,
                factory_tool=LiveFactoryInquiryTool(
                    reference_data=cast(ReferenceDataModule, EmptyReferenceData())
                ),
                factory_routing=factory_routing,
                clock=clock,
            )
            policy = InboundMessagePolicy()
            worker = TrialWorker(
                workspace=worker_workspace,
                inquiries=inquiries,
                agent=agent,
                clock=clock,
                versions=TrialWorkerVersions(
                    model=model.model_id,
                    prompt=skill.prompt_version,
                    skills=(skill.skill_id, factory_routing.skill_id),
                    rules=agent.policy_version,
                    code="demo-channel-e2e",
                ),
                worker_id="worker-demo-e2e",
                inbound_policy=policy,
            )
            demo_client = TestClient(
                create_demo_app(
                    trial_channel=WorkspaceDemoChannel(
                        workspace=demo_workspace,
                        clock=clock,
                    ),
                    data_dir=Path(directory) / "demo",
                    scanner=CleanScanner(),
                    clock=clock,
                )
            )
            created = demo_client.post("/api/v1/demo/sessions").json()
            token = created["session_token"]

            queued = demo_client.post(
                "/api/v1/demo/messages",
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "client_message_id": "client-message-001",
                    "body": "需要加工100件6061铝合金定位块。",
                    "attachment_ids": [],
                },
            )

            self.assertEqual(queued.status_code, 202, queued.text)
            queued_snapshot = queued.json()
            conversation_id = queued_snapshot["linked_conversation_id"]
            message_id = queued_snapshot["linked_message_id"]
            self.assertEqual(queued_snapshot["processing_status"], "pending")
            self.assertIsNone(queued_snapshot["linked_inquiry_id"])

            processed = worker.run_once()
            self.assertIsNotNone(processed)
            assert processed is not None
            self.assertEqual(processed.status, "completed")

            demo_snapshot = demo_client.get(
                "/api/v1/demo/session",
                headers={"Authorization": f"Bearer {token}"},
            )
            self.assertEqual(demo_snapshot.status_code, 200, demo_snapshot.text)
            demo_body = demo_snapshot.json()
            conversation = observer_workspace.view_conversation(conversation_id)
            self.assertIsNotNone(conversation.inquiry_id)
            assert conversation.inquiry_id is not None
            inquiry = inquiries.get(conversation.inquiry_id)

            self.assertEqual(demo_body["processing_status"], "completed")
            self.assertEqual(demo_body["linked_conversation_id"], conversation_id)
            self.assertEqual(demo_body["linked_message_id"], message_id)
            self.assertEqual(demo_body["linked_inquiry_id"], inquiry.id)
            self.assertEqual(conversation.channel, InboundChannel.CUSTOMER_DEMO)
            self.assertTrue(conversation.customer_ref.startswith("demo-test:"))
            self.assertEqual(
                conversation.messages[0].redacted_text,
                "需要加工100件6061铝合金定位块。",
            )
            self.assertEqual(demo_body["messages"][-1]["run_id"], processed.run_id)
            self.assertEqual(inquiry.source_ref, f"trial:{conversation_id}")
            self.assertEqual(inquiry.operating_mode, OperatingMode.SIMULATION)
            self.assertEqual(inquiry.attachments, ())
            self.assertNotIn("api_key", event_path.read_text(encoding="utf-8").casefold())


if __name__ == "__main__":
    unittest.main()
