from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta
from hashlib import sha256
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
from factory_rfq.api.app import create_app
from factory_rfq.application.inquiry_module import InquiryModule
from factory_rfq.demo.api import create_demo_app
from factory_rfq.demo.drawing import DemoDrawingAnalysis
from factory_rfq.demo.trial_channel import WorkspaceDemoChannel
from factory_rfq.domain.model import Actor, ActorRole
from factory_rfq.domain.risk import ManualOnlyRiskPolicy
from factory_rfq.files import (
    FileArchive,
    InMemoryAttachmentRegistry,
    LocalObjectStore,
    ScanResult,
    ScanVerdict,
)
from factory_rfq.knowledge import ReferenceDataModule
from factory_rfq.trial.flow import (
    ConversationReplayRunner,
    InboundMessagePolicy,
    TrialOwnerOperations,
    TrialWorker,
    TrialWorkerVersions,
)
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


class OwnerAuthenticator:
    def authenticate(self, token: str) -> Actor:
        if token != "owner-token":
            raise KeyError(token)
        return Actor(id="owner-001", role=ActorRole.OWNER)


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


class NoFactsDrawingAnalyzer:
    def analyze(self, _attachment):  # type: ignore[no-untyped-def]
        return DemoDrawingAnalysis(
            disposition="review_required",
            facts=(),
            blocker_codes=("owner_drawing_review_required",),
            warnings=(),
            parser_version="e2e-no-facts",
            pages_processed=1,
        )


class TrialTracerBulletTests(unittest.TestCase):
    def test_http_queue_and_separate_worker_share_one_observable_text_loop(self) -> None:
        with TemporaryDirectory() as directory:
            event_path = Path(directory) / "trial-events.jsonl"
            api_workspace = TrialWorkspace(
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
                    code="e2e-test",
                ),
                worker_id="worker-e2e",
                inbound_policy=policy,
            )
            owner_operations = TrialOwnerOperations(
                workspace=api_workspace,
                inquiries=inquiries,
                clock=clock,
                owner_actor_id="owner-001",
                quote_delivery_actor_id="trial-quote-delivery",
            )
            app = create_app(
                module=inquiries,
                authenticator=OwnerAuthenticator(),
                trial_workspace=api_workspace,
                trial_owner_operations=owner_operations,
                trial_replay_runner=ConversationReplayRunner(agent=agent, clock=clock),
                trial_inbound_policy=policy,
                trial_owner_actor_id="owner-001",
                trial_clock=clock,
            )
            client = TestClient(app)
            headers = {
                "Authorization": "Bearer owner-token",
                "Idempotency-Key": "message-001",
            }

            queued = client.post(
                "/api/v1/trial/messages",
                headers=headers,
                json={
                    "conversation_id": None,
                    "body": "需要加工100件6061铝合金定位块。",
                },
            )

            self.assertEqual(queued.status_code, 202, queued.text)
            self.assertEqual(queued.json()["runs"], [])
            self.assertEqual(queued.json()["worker_state"], "offline")
            processed = worker.run_once()
            self.assertIsNotNone(processed)
            assert processed is not None
            self.assertEqual(processed.status, "completed")

            snapshot_response = client.get(
                "/api/v1/trial/workspace",
                headers={"Authorization": "Bearer owner-token"},
            )
            self.assertEqual(snapshot_response.status_code, 200, snapshot_response.text)
            snapshot = snapshot_response.json()
            self.assertEqual(snapshot["worker_state"], "online")
            self.assertEqual(snapshot["runs"][0]["status"], "completed")
            self.assertEqual(snapshot["runs"][0]["versions"]["model"], "local-rule-fallback")
            self.assertEqual(
                [node["node_name"] for node in snapshot["runs"][0]["nodes"]],
                [
                    "work_claimed",
                    "authoritative_inquiry_linked",
                    "conversation_context_assembled",
                    "customer_message_received",
                    "input_risk_evaluated",
                    "drawing_context_validated",
                    "model_input_minimized",
                    "model_requested",
                    "model_completed",
                    "model_response_validated",
                    "factory_tool_route_evaluated",
                    "factory_tool_requested",
                    "factory_tool_completed",
                    "factory_tool_result_validated",
                    "send_policy_evaluated",
                    "conversation_outcome_produced",
                    "test_channel_response_committed",
                ],
            )
            candidate_fields = {
                candidate["field"] for candidate in snapshot["inquiry"]["candidates"]
            }
            self.assertTrue({"material", "quantity"}.issubset(candidate_fields))
            self.assertEqual(len(snapshot["inquiry"]["messages"]), 2)
            self.assertNotIn("api_key", event_path.read_text(encoding="utf-8").casefold())

    def test_demo_channel_message_becomes_the_same_inquiry_in_owner_workspace(self) -> None:
        with TemporaryDirectory() as directory:
            event_path = Path(directory) / "trial-events.jsonl"
            demo_workspace = TrialWorkspace(
                event_store=JsonlTrialEventStore(event_path),
            )
            owner_workspace = TrialWorkspace(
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
            owner_operations = TrialOwnerOperations(
                workspace=owner_workspace,
                inquiries=inquiries,
                clock=clock,
                owner_actor_id="owner-001",
                quote_delivery_actor_id="trial-quote-delivery",
            )
            formal_archive = FileArchive(
                object_store=LocalObjectStore(Path(directory) / "formal-attachments"),
                scanner=CleanScanner(),
                id_factory=lambda: "formal-attachment-001",
            )
            attachment_registry = InMemoryAttachmentRegistry(clock=clock)
            owner_client = TestClient(
                create_app(
                    module=inquiries,
                    authenticator=OwnerAuthenticator(),
                    trial_workspace=owner_workspace,
                    trial_owner_operations=owner_operations,
                    trial_replay_runner=ConversationReplayRunner(agent=agent, clock=clock),
                    trial_inbound_policy=policy,
                    trial_owner_actor_id="owner-001",
                    trial_clock=clock,
                )
            )
            demo_client = TestClient(
                create_demo_app(
                    trial_channel=WorkspaceDemoChannel(
                        workspace=demo_workspace,
                        clock=clock,
                        file_archive=formal_archive,
                        attachment_registry=attachment_registry,
                    ),
                    data_dir=Path(directory) / "demo",
                    scanner=CleanScanner(),
                    drawing_analyzer=NoFactsDrawingAnalyzer(),
                    clock=clock,
                )
            )
            created = demo_client.post("/api/v1/demo/sessions").json()
            token = created["session_token"]
            drawing = b"%PDF-1.4\nsynthetic machining drawing"
            uploaded = demo_client.post(
                "/api/v1/demo/attachments",
                headers={
                    "Authorization": f"Bearer {token}",
                    "X-Content-SHA256": sha256(drawing).hexdigest(),
                },
                files={"file": ("定位块.pdf", drawing, "application/pdf")},
            )
            self.assertEqual(uploaded.status_code, 201, uploaded.text)

            queued = demo_client.post(
                "/api/v1/demo/messages",
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "client_message_id": "client-message-001",
                    "body": "需要加工100件6061铝合金定位块。",
                    "attachment_ids": [uploaded.json()["id"]],
                },
            )

            self.assertEqual(queued.status_code, 202, queued.text)
            queued_snapshot = queued.json()
            conversation_id = queued_snapshot["linked_conversation_id"]
            message_id = queued_snapshot["linked_message_id"]
            self.assertEqual(queued_snapshot["processing_status"], "pending")
            self.assertIsNone(queued_snapshot["linked_inquiry_id"])
            self.assertEqual(
                queued_snapshot["messages"][0]["body"],
                "需要加工100件6061铝合金定位块。",
            )

            processed = worker.run_once()
            self.assertIsNotNone(processed)
            assert processed is not None
            self.assertEqual(processed.status, "completed")

            demo_snapshot = demo_client.get(
                "/api/v1/demo/session",
                headers={"Authorization": f"Bearer {token}"},
            )
            owner_snapshot = owner_client.get(
                "/api/v1/trial/workspace",
                headers={"Authorization": "Bearer owner-token"},
                params={"conversation_id": conversation_id},
            )

            self.assertEqual(demo_snapshot.status_code, 200, demo_snapshot.text)
            self.assertEqual(owner_snapshot.status_code, 200, owner_snapshot.text)
            demo_body = demo_snapshot.json()
            owner_body = owner_snapshot.json()
            self.assertEqual(demo_body["processing_status"], "completed")
            self.assertEqual(demo_body["linked_conversation_id"], conversation_id)
            self.assertEqual(demo_body["linked_message_id"], message_id)
            self.assertEqual(
                demo_body["linked_inquiry_id"],
                owner_body["inquiry"]["id"],
            )
            self.assertEqual(owner_body["inquiry"]["conversation_id"], conversation_id)
            self.assertEqual(owner_body["inquiry"]["source_channel"], "customer_demo")
            self.assertEqual(owner_body["inquiry"]["operating_mode"], "simulation")
            self.assertTrue(
                owner_body["inquiry"]["customer_label"].startswith("测试渠道客户")
            )
            self.assertEqual(
                owner_body["inquiry"]["messages"][0]["body"],
                "需要加工100件6061铝合金定位块。",
            )
            self.assertEqual(demo_body["messages"][-1]["run_id"], processed.run_id)
            self.assertEqual(owner_body["runs"][0]["id"], processed.run_id)
            inquiry = inquiries.get(owner_body["inquiry"]["id"])
            self.assertEqual(len(inquiry.attachments), 1)
            self.assertEqual(inquiry.attachments[0].id, "formal-attachment-001")
            self.assertNotEqual(inquiry.attachments[0].id, uploaded.json()["id"])
            with formal_archive.open_read(inquiry.attachments[0].storage_key) as archived:
                self.assertEqual(archived.read(), drawing)


if __name__ == "__main__":
    unittest.main()
