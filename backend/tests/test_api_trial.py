from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import count

from fastapi.testclient import TestClient

from factory_rfq.adapters.memory import InMemoryInquiryRepository
from factory_rfq.api.app import create_app
from factory_rfq.application.inquiry_module import InquiryModule
from factory_rfq.domain.commands import ReceiveInquiry
from factory_rfq.domain.model import Actor, ActorRole, Applied
from factory_rfq.domain.risk import ManualOnlyRiskPolicy
from factory_rfq.manufacturing import (
    ManualWorkItem,
    ManualWorkState,
    ManualWorkType,
    ManufacturingAnalysisModule,
    QuoteAnalysisStatus,
)
from factory_rfq.trial.application import (
    TrialCommandService,
    TrialReplayRequiresEvaluation,
)
from factory_rfq.trial.contracts import (
    AgentRunSpec,
    CandidateRequirementInput,
    CompleteAgentRun,
    CustomerIntent,
    InboundChannel,
    NodeObservation,
    NodeStatus,
    ReceiveCustomerMessage,
    ReplayInput,
    ReplayOutput,
    TrialAgentAction,
    WorkStatus,
    WorkTrigger,
)
from factory_rfq.trial.flow import InboundMessagePolicy, TrialOwnerOperations
from factory_rfq.trial.inquiry_case import build_inquiry_case_snapshot
from factory_rfq.trial.memory import InMemoryTrialEventStore
from factory_rfq.trial.workspace import TrialWorkspace

NOW = datetime(2026, 7, 14, 11, 0, tzinfo=UTC)


class SequenceIds:
    def __init__(self) -> None:
        self._values = count(1)

    def __call__(self) -> str:
        return f"id-{next(self._values):04d}"


class TrialAuthenticator:
    def authenticate(self, token: str) -> Actor:
        actors = {
            "owner": Actor("owner-001", ActorRole.OWNER),
            "other-owner": Actor("owner-999", ActorRole.OWNER),
            "staff": Actor("staff-001", ActorRole.STAFF),
        }
        return actors[token]


class MatchingReplayRunner:
    def __init__(self) -> None:
        self.inputs: list[ReplayInput] = []

    def run(self, replay_input: ReplayInput) -> ReplayOutput:
        self.inputs.append(replay_input)
        evaluation = replay_input.reference_evaluation
        return ReplayOutput(
            action=evaluation.expected_action or TrialAgentAction.REPLY,
            extracted_fields=evaluation.expected_fields,
            requested_fields=evaluation.expected_fields,
            redacted_response_text="dry-run only",
            extracted_candidates=evaluation.expected_candidates,
        )


class ApiTrialTests(unittest.TestCase):
    def setUp(self) -> None:
        ids = SequenceIds()
        self.workspace = TrialWorkspace(
            event_store=InMemoryTrialEventStore(),
            id_factory=ids,
        )
        self.inquiries = InquiryModule(
            repository=InMemoryInquiryRepository(),
            clock=lambda: NOW,
            id_factory=ids,
            owner_actor_id="owner-001",
            quote_delivery_actor_id="trial-quote-delivery",
            risk_policy=ManualOnlyRiskPolicy(),
        )
        operations = TrialOwnerOperations(
            workspace=self.workspace,
            inquiries=self.inquiries,
            clock=lambda: NOW,
            owner_actor_id="owner-001",
            quote_delivery_actor_id="trial-quote-delivery",
        )
        self.replay_runner = MatchingReplayRunner()
        self.commands = TrialCommandService(
            workspace=self.workspace,
            owner_operations=operations,
            replay_runner=self.replay_runner,
            inbound_policy=InboundMessagePolicy(),
            clock=lambda: NOW + timedelta(seconds=1),
        )
        self.client = TestClient(
            create_app(
                module=self.inquiries,
                authenticator=TrialAuthenticator(),
                trial_workspace=self.workspace,
                trial_owner_operations=operations,
                trial_inbound_policy=InboundMessagePolicy(),
                owner_actor_id="owner-001",
                trial_replay_runner=self.replay_runner,
                trial_clock=lambda: NOW + timedelta(seconds=1),
            )
        )

    def _headers(self, command_id: str = "command-001", *, token: str = "owner") -> dict[str, str]:
        return {
            "Authorization": f"Bearer {token}",
            "Idempotency-Key": command_id,
        }

    def _seed_candidate_conversation(self) -> tuple[str, str, str, int, str]:
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-seed",
                customer_ref="trial-customer",
                redacted_text="需要加工 100 个 6061 铝支架。",
                received_at=NOW,
            )
        )
        created = self.inquiries.execute(
            ReceiveInquiry(
                customer_ref="trial-customer",
                source_ref=f"trial:{receipt.conversation_id}",
                message="需要加工 100 个 6061 铝支架。",
            ),
            actor=Actor("trial-customer", ActorRole.CUSTOMER),
            command_id="seed-inquiry",
        )
        self.assertIsInstance(created, Applied)
        assert isinstance(created, Applied)
        self.workspace.link_inquiry(receipt.conversation_id, created.inquiry.id)
        work = self.workspace.claim_next(worker_id="worker-001", claimed_at=NOW)
        self.assertIsNotNone(work)
        assert work is not None
        run = self.workspace.begin_agent_run(
            AgentRunSpec(
                work_item_id=work.id,
                model_name="deepseek-v4-pro",
                prompt_version="prompt-v1",
                skill_versions=("intake-v1",),
                rule_version="rules-v1",
                code_version="code-v1",
                started_at=NOW,
            )
        )
        self.workspace.record_node(
            NodeObservation(
                run_id=run.id,
                name="model_completed",
                status=NodeStatus.SUCCEEDED,
                duration_ms=25,
                input_summary=(("message_kind", "customer_text"),),
                output_summary=(
                    ("model_id", "deepseek-v4-pro"),
                    ("input_tokens", "80"),
                    ("output_tokens", "20"),
                ),
                evidence_refs=(f"message:{receipt.message_id}",),
                observed_at=NOW,
                input_tokens=80,
                output_tokens=20,
                estimated_cost_micros=12_000,
            )
        )
        self.workspace.complete_agent_run(
            CompleteAgentRun(
                run_id=run.id,
                action=TrialAgentAction.REQUEST_INFORMATION,
                redacted_response_text="请补充公差、表面处理和交期。",
                candidates=(
                    CandidateRequirementInput(
                        field="quantity",
                        value="100",
                        source_message_id=receipt.message_id,
                    ),
                ),
                requested_fields=("tolerance", "surface_treatment", "requested_delivery_date"),
                guided_fields=(),
                completed_at=NOW,
            )
        )
        conversation = self.workspace.view_conversation(receipt.conversation_id)
        candidate_id = conversation.requirements[0].history[0].id
        return conversation.id, created.inquiry.id, candidate_id, created.inquiry.version, run.id

    def _seed_complete_requirements(self) -> tuple[str, str, dict[str, str], int]:
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-complete",
                customer_ref="trial-customer",
                redacted_text="定位块，6061 铝，100 件，公差 ±0.02，阳极氧化，8 月 1 日交。",
                received_at=NOW,
            )
        )
        created = self.inquiries.execute(
            ReceiveInquiry(
                customer_ref="trial-customer",
                source_ref=f"trial:{receipt.conversation_id}",
                message="完整资料",
            ),
            actor=Actor("trial-customer", ActorRole.CUSTOMER),
            command_id="seed-complete-inquiry",
        )
        self.assertIsInstance(created, Applied)
        assert isinstance(created, Applied)
        self.workspace.link_inquiry(receipt.conversation_id, created.inquiry.id)
        fields = (
            ("part_name_or_use", "定位块"),
            ("material", "6061 铝"),
            ("quantity", "100"),
            ("tolerance", "±0.02mm"),
            ("surface_treatment", "阳极氧化"),
            ("requested_delivery_date", "2026-08-01"),
        )
        self._complete_next_work(
            candidates=tuple(
                CandidateRequirementInput(field, value, receipt.message_id)
                for field, value in fields
            ),
            action=TrialAgentAction.READY_FOR_MANUAL_QUOTE,
            response_text="资料候选已整理，等待老板确认。",
        )
        conversation = self.workspace.view_conversation(receipt.conversation_id)
        candidate_ids = {
            requirement.field: requirement.history[-1].id
            for requirement in conversation.requirements
        }
        return conversation.id, created.inquiry.id, candidate_ids, created.inquiry.version

    def _complete_next_work(
        self,
        *,
        candidates: tuple[CandidateRequirementInput, ...] = (),
        action: TrialAgentAction = TrialAgentAction.REPLY,
        response_text: str = "已收到。",
        customer_intent: CustomerIntent | None = None,
    ) -> str:
        work = self.workspace.claim_next(worker_id="worker-owner-flow", claimed_at=NOW)
        self.assertIsNotNone(work)
        assert work is not None
        run = self.workspace.begin_agent_run(
            AgentRunSpec(
                work_item_id=work.id,
                model_name="deepseek-v4-pro",
                prompt_version="prompt-v1",
                skill_versions=("intake-v1",),
                rule_version="rules-v1",
                code_version="code-v1",
                started_at=NOW,
            )
        )
        self.workspace.complete_agent_run(
            CompleteAgentRun(
                run_id=run.id,
                action=action,
                redacted_response_text=response_text,
                candidates=candidates,
                requested_fields=(),
                guided_fields=(),
                completed_at=NOW,
                customer_intent=customer_intent,
            )
        )
        return run.id

    def test_owner_can_resolve_grouped_internal_engineering_work(self) -> None:
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-internal-review",
                customer_ref="trial-customer",
                redacted_text="6061 铝件，100件，请报价。",
                received_at=NOW,
            )
        )
        case = build_inquiry_case_snapshot(
            conversation=self.workspace.view_conversation(receipt.conversation_id),
            drawing_package=None,
            model_version="deepseek-v4-pro",
            rule_version="rules-v1",
            knowledge_version="knowledge-v1",
            captured_at=NOW,
        )
        base = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)
        work = ManualWorkItem(
            key="internal-engineering:fixture",
            work_type=ManualWorkType.INTERNAL_ENGINEERING,
            title="内部工程复核",
            detail="确认装夹和检测能力",
            priority=80,
            owner_action_required=True,
            state=ManualWorkState.OPEN,
        )
        analysis = replace(
            base,
            missing_inputs=(),
            internal_reviews=(work.detail,),
            manual_work_items=(work,),
            quote_status=QuoteAnalysisStatus.PRELIMINARY_READY,
        )
        self.workspace.record_manufacturing_analysis(analysis)

        response = self.client.post(
            (
                f"/api/v1/trial/manufacturing-analyses/{analysis.id}"
                "/work-items/resolve"
            ),
            headers=self._headers("resolve-internal-review"),
            json={
                "expected_case_fingerprint": analysis.case_fingerprint,
                "work_item_keys": [work.key],
                "note": "已确认工厂能力可满足",
            },
        )

        self.assertEqual(response.status_code, 200, response.text)
        projected = response.json()["inquiry"]["owner_quote_workspace"]
        self.assertEqual(projected["internal_reviews"], [])
        self.assertEqual(projected["quote_status"], "formal_ready")

    def test_owner_message_is_redacted_and_queued_without_running_agent(self) -> None:
        response = self.client.post(
            "/api/v1/trial/messages",
            headers=self._headers(),
            json={
                "conversation_id": None,
                "body": "联系人张三，电话 13800138000，需要加工 100 个支架。",
            },
        )

        self.assertEqual(response.status_code, 202, response.text)
        snapshot = response.json()
        self.assertEqual(snapshot["worker_state"], "offline")
        self.assertEqual(snapshot["runs"], [])
        self.assertEqual(len(snapshot["inquiry"]["messages"]), 1)
        self.assertNotIn("13800138000", snapshot["inquiry"]["messages"][0]["body"])
        self.assertIn("[PHONE]", snapshot["inquiry"]["messages"][0]["body"])

        duplicate = self.client.post(
            "/api/v1/trial/messages",
            headers=self._headers(),
            json={
                "conversation_id": snapshot["inquiry"]["conversation_id"],
                "body": "联系人张三，电话 13800138000，需要加工 100 个支架。",
            },
        )
        self.assertEqual(duplicate.status_code, 202, duplicate.text)
        self.assertEqual(len(duplicate.json()["inquiry"]["messages"]), 1)

        conflict = self.client.post(
            "/api/v1/trial/messages",
            headers=self._headers(),
            json={"conversation_id": None, "body": "完全不同的重试内容"},
        )
        self.assertEqual(conflict.status_code, 409, conflict.text)
        self.assertEqual(conflict.json()["detail"]["code"], "idempotency_conflict")

    def test_owner_can_edit_and_send_a_persisted_recommended_reply(self) -> None:
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-recommended-reply",
                customer_ref="trial-customer",
                redacted_text="请报价100件。",
                received_at=NOW,
            )
        )
        case = build_inquiry_case_snapshot(
            conversation=self.workspace.view_conversation(receipt.conversation_id),
            drawing_package=None,
            model_version="deepseek-v4-pro",
            rule_version="rules-v1",
            knowledge_version="knowledge-v1",
            captured_at=NOW,
        )
        analysis = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)
        self.workspace.record_manufacturing_analysis(analysis)

        unconfirmed = self.client.post(
            f"/api/v1/trial/conversations/{receipt.conversation_id}/owner-replies",
            headers=self._headers("owner-reply-api-unconfirmed"),
            json={
                "manufacturing_analysis_id": analysis.id,
                "expected_case_fingerprint": analysis.case_fingerprint,
                "body": "已完成初步分析，请补充材料要求。",
                "owner_confirmed": False,
            },
        )
        self.assertEqual(unconfirmed.status_code, 422, unconfirmed.text)

        response = self.client.post(
            f"/api/v1/trial/conversations/{receipt.conversation_id}/owner-replies",
            headers=self._headers("owner-reply-api-001"),
            json={
                "manufacturing_analysis_id": analysis.id,
                "expected_case_fingerprint": analysis.case_fingerprint,
                "body": "已完成初步分析，请补充材料要求。",
                "owner_confirmed": True,
            },
        )

        self.assertEqual(response.status_code, 200, response.text)
        messages = response.json()["inquiry"]["messages"]
        self.assertEqual(messages[-1]["sender"], "owner")
        self.assertEqual(messages[-1]["body"], "已完成初步分析，请补充材料要求。")
        self.assertIsNone(messages[-1]["agent_run_id"])

    def test_trial_workspace_is_visible_only_to_the_fixed_owner(self) -> None:
        missing = self.client.get("/api/v1/trial/workspace")
        staff = self.client.get(
            "/api/v1/trial/workspace",
            headers={"Authorization": "Bearer staff"},
        )
        other_owner = self.client.get(
            "/api/v1/trial/workspace",
            headers={"Authorization": "Bearer other-owner"},
        )
        owner = self.client.get(
            "/api/v1/trial/workspace",
            headers={"Authorization": "Bearer owner"},
        )

        self.assertEqual(missing.status_code, 401)
        self.assertEqual(staff.status_code, 403)
        self.assertEqual(other_owner.status_code, 403)
        self.assertEqual(owner.status_code, 200, owner.text)
        self.assertEqual(
            owner.json(),
            {
                "inquiry": None,
                "inquiries": [],
                "selected_conversation_id": None,
                "owner_tasks": [],
                "runs": [],
                "metrics": {
                    "extraction_accuracy": None,
                    "duplicate_question_rate": None,
                    "missed_handoff_rate": None,
                    "p95_latency_ms": None,
                    "estimated_cost_cny": 0.0,
                },
                "worker_state": "offline",
            },
        )

    def test_owner_workspace_reads_customer_demo_conversations_from_shared_workspace(
        self,
    ) -> None:
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="web-demo:session-001:message-001",
                customer_ref="web-demo:session-001",
                redacted_text="客户测试渠道消息",
                received_at=NOW,
                channel=InboundChannel.CUSTOMER_DEMO,
            )
        )

        response = self.client.get(
            "/api/v1/trial/workspace",
            headers={"Authorization": "Bearer owner"},
        )

        self.assertEqual(response.status_code, 200, response.text)
        snapshot = response.json()["inquiry"]
        self.assertEqual(snapshot["conversation_id"], receipt.conversation_id)
        self.assertEqual(snapshot["source_channel"], "customer_demo")
        self.assertEqual(snapshot["messages"][0]["body"], "客户测试渠道消息")

    def test_workspace_lists_all_conversations_and_selects_by_id(self) -> None:
        older_id, _, _, _, run_id = self._seed_candidate_conversation()
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="web-demo:session-002:message-001",
                customer_ref="web-demo:session-002",
                redacted_text="我要买 1000 个这样的零件",
                received_at=NOW + timedelta(minutes=5),
                channel=InboundChannel.CUSTOMER_DEMO,
            )
        )

        default = self.client.get(
            "/api/v1/trial/workspace",
            headers={"Authorization": "Bearer owner"},
        )

        self.assertEqual(default.status_code, 200, default.text)
        snapshot = default.json()
        self.assertEqual(snapshot["selected_conversation_id"], receipt.conversation_id)
        self.assertEqual(
            [item["conversation_id"] for item in snapshot["inquiries"]],
            [receipt.conversation_id, older_id],
        )
        newest, oldest = snapshot["inquiries"]
        self.assertEqual(newest["last_message_preview"], "我要买 1000 个这样的零件")
        self.assertEqual(newest["source_channel"], "customer_demo")
        self.assertEqual(newest["run_count"], 0)
        self.assertEqual(newest["open_task_count"], 0)
        self.assertFalse(newest["has_drawing_review"])
        self.assertIsNotNone(newest["opened_at"])
        self.assertIsNotNone(newest["last_activity_at"])
        self.assertEqual(oldest["run_count"], 1)
        self.assertEqual(oldest["unconfirmed_candidate_count"], 1)
        self.assertEqual(oldest["open_task_count"], 0)
        self.assertEqual(snapshot["runs"], [])

        selected = self.client.get(
            f"/api/v1/trial/workspace?conversation_id={older_id}",
            headers={"Authorization": "Bearer owner"},
        )

        self.assertEqual(selected.status_code, 200, selected.text)
        selected_snapshot = selected.json()
        self.assertEqual(selected_snapshot["selected_conversation_id"], older_id)
        self.assertEqual(selected_snapshot["inquiry"]["conversation_id"], older_id)
        self.assertEqual(
            [run["id"] for run in selected_snapshot["runs"]],
            [run_id],
        )
        self.assertEqual(len(selected_snapshot["inquiries"]), 2)

        unknown = self.client.get(
            "/api/v1/trial/workspace?conversation_id=no-such-conversation",
            headers={"Authorization": "Bearer owner"},
        )
        self.assertEqual(unknown.status_code, 404, unknown.text)

    def test_workspace_summary_counts_open_owner_tasks_per_conversation(self) -> None:
        older_id, _, _, _, _ = self._seed_candidate_conversation()
        self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-handoff",
                customer_ref="trial-customer",
                redacted_text="图纸这种可以做吗",
                received_at=NOW + timedelta(minutes=1),
            )
        )
        self._complete_next_work(
            action=TrialAgentAction.HANDOFF_TO_OWNER,
            response_text="需要老板确认图纸。",
        )

        response = self.client.get(
            f"/api/v1/trial/workspace?conversation_id={older_id}",
            headers={"Authorization": "Bearer owner"},
        )

        self.assertEqual(response.status_code, 200, response.text)
        snapshot = response.json()
        summary = next(
            item for item in snapshot["inquiries"] if item["conversation_id"] == older_id
        )
        self.assertEqual(summary["open_task_count"], 1)
        self.assertEqual(
            [task["state"] for task in snapshot["owner_tasks"]],
            ["open"],
        )
        self.assertEqual(summary["run_count"], 2)
        self.assertEqual(len(snapshot["runs"]), 2)

    def test_owner_confirms_presented_candidate_by_history_id(self) -> None:
        conversation_id, inquiry_id, candidate_id, version, _ = (
            self._seed_candidate_conversation()
        )

        response = self.client.post(
            f"/api/v1/trial/candidates/{candidate_id}/confirm",
            headers=self._headers("confirm-quantity"),
            json={"inquiry_id": inquiry_id, "expected_version": version},
        )

        self.assertEqual(response.status_code, 200, response.text)
        snapshot = response.json()
        self.assertEqual(snapshot["inquiry"]["conversation_id"], conversation_id)
        self.assertEqual(snapshot["inquiry"]["version"], version + 1)
        quantity = next(
            item
            for item in snapshot["inquiry"]["candidates"]
            if item["field"] == "quantity"
        )
        self.assertEqual(quantity["id"], candidate_id)
        self.assertEqual(quantity["status"], "confirmed")
        self.assertEqual(quantity["evidence"][0]["quote"], "需要加工 100 个 6061 铝支架。")
        self.assertEqual(snapshot["runs"][0]["input_tokens"], 80)
        self.assertEqual(snapshot["runs"][0]["duration_ms"], 25)
        self.assertEqual(snapshot["metrics"]["p95_latency_ms"], 25)
        self.assertEqual(snapshot["runs"][0]["nodes"][0]["node_name"], "model_completed")
        message_id = self.workspace.view_conversation(conversation_id).messages[-1].id
        refreshes = tuple(
            work
            for work in self.workspace.work_items_for_message(message_id)
            if work.trigger is WorkTrigger.MANUFACTURING_INPUT_CHANGED
            and work.status is WorkStatus.PENDING
        )
        self.assertEqual(len(refreshes), 1)

    def test_presenter_marks_drawing_evidence_candidates_as_drawing_sourced(
        self,
    ) -> None:
        conversation_id, _, _, _, _ = self._seed_candidate_conversation()
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-drawing-candidate",
                customer_ref="trial-customer",
                redacted_text="请按图纸继续。",
                received_at=NOW + timedelta(minutes=1),
            )
        )
        self._complete_next_work(
            candidates=(
                CandidateRequirementInput(
                    field="material",
                    value="6061 Alloy",
                    source_message_id=receipt.message_id,
                    evidence_ref="drawing:sha256:page:1:line:6",
                ),
            ),
        )

        response = self.client.get(
            f"/api/v1/trial/workspace?conversation_id={conversation_id}",
            headers={"Authorization": "Bearer owner"},
        )

        self.assertEqual(response.status_code, 200, response.text)
        candidate = next(
            item
            for item in response.json()["inquiry"]["candidates"]
            if item["field"] == "material"
        )
        self.assertEqual(candidate["value"], "6061 Alloy")
        self.assertEqual(candidate["source_kind"], "drawing")
        self.assertEqual(
            candidate["evidence"][0]["drawing_evidence_ref"],
            "drawing:sha256:page:1:line:6",
        )

    def test_application_rejects_a_candidate_outside_the_linked_conversation(self) -> None:
        _, inquiry_id, _, version, _ = self._seed_candidate_conversation()

        with self.assertRaises(KeyError):
            self.commands.confirm_candidate(
                inquiry_id=inquiry_id,
                candidate_id="candidate-from-another-conversation",
                expected_version=version,
                command_id="reject-foreign-candidate",
            )

    def test_response_evaluation_and_replay_are_visible_and_replay_is_read_only(self) -> None:
        _, _, _, _, run_id = self._seed_candidate_conversation()
        evaluation_payload = {
            "run_id": run_id,
            "verdict": "correct",
            "expected_action": "request_information",
            "expected_fields": [
                "tolerance",
                "surface_treatment",
                "requested_delivery_date",
            ],
            "expected_candidates": [["quantity", "100"]],
            "issue_tags": [],
            "note": "符合预期",
        }
        evaluated = self.client.post(
            "/api/v1/trial/evaluations",
            headers=self._headers("evaluate-001"),
            json=evaluation_payload,
        )

        self.assertEqual(evaluated.status_code, 200, evaluated.text)
        baseline = evaluated.json()
        agent_message = next(
            item for item in baseline["inquiry"]["messages"] if item["sender"] == "agent"
        )
        self.assertEqual(agent_message["evaluation"], {"verdict": "correct"})
        self.assertEqual(baseline["metrics"]["extraction_accuracy"], 1.0)
        duplicate = self.client.post(
            "/api/v1/trial/evaluations",
            headers=self._headers("evaluate-001"),
            json=evaluation_payload,
        )
        self.assertEqual(duplicate.status_code, 200, duplicate.text)
        self.assertEqual(duplicate.json(), baseline)
        conflict = self.client.post(
            "/api/v1/trial/evaluations",
            headers=self._headers("evaluate-001"),
            json={**evaluation_payload, "note": "同一命令却修改内容"},
        )
        self.assertEqual(conflict.status_code, 409, conflict.text)
        self.assertEqual(conflict.json()["detail"]["code"], "idempotency_conflict")

        replayed = self.client.post(
            "/api/v1/trial/replays",
            headers=self._headers("replay-001"),
            json={"run_id": run_id, "mode": "dry-run", "target_version": "current"},
        )

        self.assertEqual(replayed.status_code, 200, replayed.text)
        result = replayed.json()
        self.assertEqual(result["snapshot"], baseline)
        self.assertEqual(result["comparison"]["dimensions"][0]["outcome"], "same")
        self.assertEqual(len(self.replay_runner.inputs), 1)
        self.assertTrue(self.replay_runner.inputs[0].dry_run)
        after = self.client.get(
            "/api/v1/trial/workspace",
            headers={"Authorization": "Bearer owner"},
        )
        self.assertEqual(after.json(), baseline)

    def test_application_replay_requires_an_evaluated_response(self) -> None:
        _, _, _, _, run_id = self._seed_candidate_conversation()

        with self.assertRaises(TrialReplayRequiresEvaluation):
            self.commands.replay_response(run_id=run_id, target_version="current")

        self.assertEqual(self.replay_runner.inputs, [])

    def test_generic_quote_api_cannot_bypass_trial_drawing_and_owner_gates(self) -> None:
        _, inquiry_id, _, version, _ = self._seed_candidate_conversation()

        response = self.client.post(
            f"/api/v1/inquiries/{inquiry_id}/quote-drafts",
            headers={
                **self._headers("generic-quote-bypass"),
                "If-Match": str(version),
            },
            json={
                "total_minor": 128_800,
                "currency": "CNY",
                "mode": "manual",
                "pricing_rule_version": "bypass-attempt-v1",
            },
        )

        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(
            response.json()["detail"]["code"],
            "trial_inquiry_requires_trial_workflow",
        )

    def test_generic_requirements_api_cannot_leave_trial_analysis_stale(self) -> None:
        _, inquiry_id, _, version, _ = self._seed_candidate_conversation()

        response = self.client.post(
            f"/api/v1/inquiries/{inquiry_id}/requirements",
            headers={
                **self._headers("generic-requirements-bypass"),
                "If-Match": str(version),
            },
            json={
                "requirements": {
                    "material": "7075-T6",
                    "quantity": 250,
                },
                "missing_fields": ["tolerance"],
            },
        )

        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(
            response.json()["detail"]["code"],
            "trial_inquiry_requires_trial_workflow",
        )
        self.assertEqual(self.inquiries.get(inquiry_id).version, version)

    def test_generic_quote_api_uses_inquiry_provenance_when_trial_link_is_absent(self) -> None:
        created = self.inquiries.execute(
            ReceiveInquiry(
                customer_ref="trial-customer",
                source_ref="trial:archived-conversation",
                message="已从测试渠道归档的询盘。",
            ),
            actor=Actor("trial-customer", ActorRole.CUSTOMER),
            command_id="seed-archived-trial-inquiry",
        )
        self.assertIsInstance(created, Applied)
        assert isinstance(created, Applied)

        response = self.client.post(
            f"/api/v1/inquiries/{created.inquiry.id}/quote-drafts",
            headers={
                **self._headers("generic-archived-trial-bypass"),
                "If-Match": str(created.inquiry.version),
            },
            json={
                "total_minor": 128_800,
                "currency": "CNY",
                "mode": "manual",
                "pricing_rule_version": "bypass-attempt-v1",
            },
        )

        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(
            response.json()["detail"]["code"],
            "trial_inquiry_requires_trial_workflow",
        )

    def test_latest_evaluation_replaces_the_metric_for_one_response(self) -> None:
        _, _, _, _, run_id = self._seed_candidate_conversation()
        base = {
            "run_id": run_id,
            "expected_action": "request_information",
            "expected_fields": [],
            "expected_candidates": [],
            "issue_tags": [],
            "note": "",
        }
        first = self.client.post(
            "/api/v1/trial/evaluations",
            headers=self._headers("evaluation-correct"),
            json={**base, "verdict": "correct"},
        )
        self.assertEqual(first.status_code, 200, first.text)
        second = self.client.post(
            "/api/v1/trial/evaluations",
            headers=self._headers("evaluation-corrected"),
            json={**base, "verdict": "incorrect", "issue_tags": ["wrong_extraction"]},
        )

        self.assertEqual(second.status_code, 200, second.text)
        snapshot = second.json()
        self.assertEqual(snapshot["metrics"]["extraction_accuracy"], 0.0)
        agent_message = next(
            item for item in snapshot["inquiry"]["messages"] if item["sender"] == "agent"
        )
        self.assertEqual(agent_message["evaluation"], {"verdict": "incorrect"})

    def test_owner_http_flow_keeps_quote_review_and_production_review_separate(self) -> None:
        conversation_id, inquiry_id, candidate_ids, version = (
            self._seed_complete_requirements()
        )
        snapshot: dict[str, object] | None = None
        for index, candidate_id in enumerate(candidate_ids.values()):
            confirmed = self.client.post(
                f"/api/v1/trial/candidates/{candidate_id}/confirm",
                headers=self._headers(f"confirm-complete-{index}"),
                json={"inquiry_id": inquiry_id, "expected_version": version},
            )
            self.assertEqual(confirmed.status_code, 200, confirmed.text)
            snapshot = confirmed.json()
            version = snapshot["inquiry"]["version"]
        assert snapshot is not None
        manual_task = next(
            task for task in snapshot["owner_tasks"] if task["kind"] == "manual_quote"
        )
        self.assertEqual(manual_task["state"], "open")

        quoted = self.client.post(
            "/api/v1/trial/quotes/manual",
            headers=self._headers("manual-quote-001"),
            json={
                "inquiry_id": inquiry_id,
                "expected_version": version,
                "amount": "1288.00",
                "currency": "CNY",
                "valid_days": 7,
                "note": "测试报价",
            },
        )
        self.assertEqual(quoted.status_code, 200, quoted.text)
        snapshot = quoted.json()
        version = snapshot["inquiry"]["version"]
        quote_task = next(
            task for task in snapshot["owner_tasks"] if task["kind"] == "quote_review"
        )

        inquiry_before_invalid_task = self.inquiries.get(inquiry_id)
        with self.assertRaises(KeyError):
            self.commands.approve_quote(
                inquiry_id=inquiry_id,
                task_id="authoritative:wrong-inquiry:quote_review:v1",
                expected_version=version,
                command_id="wrong-quote-review-task",
                note="must not apply",
            )
        self.assertEqual(self.inquiries.get(inquiry_id), inquiry_before_invalid_task)

        approved = self.client.post(
            f"/api/v1/trial/quote-reviews/{quote_task['id']}/approve",
            headers=self._headers("quote-review-001"),
            json={
                "inquiry_id": inquiry_id,
                "expected_version": version,
                "note": "报价一审通过",
            },
        )
        self.assertEqual(approved.status_code, 200, approved.text)
        snapshot = approved.json()
        version = snapshot["inquiry"]["version"]
        self.assertFalse(
            any(
                task["kind"] == "production_review" and task["state"] == "open"
                for task in snapshot["owner_tasks"]
            )
        )

        received = self.client.post(
            "/api/v1/trial/messages",
            headers=self._headers("customer-accepts-001"),
            json={
                "conversation_id": conversation_id,
                "body": "这个报价可以，就按这个做。",
            },
        )
        self.assertEqual(received.status_code, 202, received.text)
        self._complete_next_work(
            action=TrialAgentAction.HANDOFF_TO_OWNER,
            response_text="已记录您的接受意向，等待老板确认。",
            customer_intent=CustomerIntent.QUOTE_ACCEPTANCE,
        )
        workspace = self.client.get(
            "/api/v1/trial/workspace",
            headers={"Authorization": "Bearer owner"},
        ).json()
        acceptance_task = next(
            task
            for task in workspace["owner_tasks"]
            if task["kind"] == "customer_acceptance" and task["state"] == "open"
        )
        accepted = self.client.post(
            f"/api/v1/trial/customer-acceptances/{acceptance_task['id']}/confirm",
            headers=self._headers("customer-acceptance-confirm-001"),
            json={"inquiry_id": inquiry_id, "expected_version": version},
        )
        self.assertEqual(accepted.status_code, 200, accepted.text)
        snapshot = accepted.json()
        version = snapshot["inquiry"]["version"]
        production_task = next(
            task
            for task in snapshot["owner_tasks"]
            if task["kind"] == "production_review" and task["state"] == "open"
        )
        released = self.client.post(
            f"/api/v1/trial/production-reviews/{production_task['id']}/approve",
            headers=self._headers("production-review-001"),
            json={
                "inquiry_id": inquiry_id,
                "expected_version": version,
                "note": "已独立核对生产条件",
            },
        )
        self.assertEqual(released.status_code, 200, released.text)
        self.assertFalse(
            any(
                task["kind"] == "production_review" and task["state"] == "open"
                for task in released.json()["owner_tasks"]
            )
        )


if __name__ == "__main__":
    unittest.main()
