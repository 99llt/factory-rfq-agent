from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta

from factory_rfq.adapters.memory import InMemoryInquiryRepository
from factory_rfq.agent.contracts import (
    AgentNodeName,
    AgentNodeStatus,
    AgentTraceEvent,
    CandidateRequirement,
    ConversationAction,
    ConversationOutcome,
    ConversationRole,
    CustomerIntent,
    ModelMode,
    ModelTokenUsage,
    NegotiationDetails,
    RequirementField,
    SendPolicyDisposition,
)
from factory_rfq.application.inquiry_module import InquiryModule
from factory_rfq.domain.model import InquiryStatus
from factory_rfq.domain.risk import ManualOnlyRiskPolicy
from factory_rfq.trial.contracts import ConversationTurn as TrialConversationTurn
from factory_rfq.trial.contracts import (
    EvaluationVerdict,
    ReceiveCustomerMessage,
    ReplayInput,
    ResponseEvaluation,
    TrialAgentAction,
)
from factory_rfq.trial.flow import (
    ConversationReplayRunner,
    InboundMessagePolicy,
    TrialCommandRejected,
    TrialFlowError,
    TrialOwnerOperations,
    TrialWorker,
    TrialWorkerVersions,
    authoritative_owner_task_id,
)
from factory_rfq.trial.memory import InMemoryTrialEventStore
from factory_rfq.trial.workspace import TrialWorkspace

NOW = datetime(2026, 7, 14, 10, 0, tzinfo=UTC)


class SequenceIds:
    def __init__(self) -> None:
        self._next = 0

    def __call__(self) -> str:
        self._next += 1
        return f"id-{self._next:04d}"


class MutableClock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        self.now += timedelta(milliseconds=10)
        return self.now


class ScriptedConversationAgent:
    def __init__(self, outcomes: list[dict[str, object]]) -> None:
        self._outcomes = outcomes
        self.turns = []

    def handle(self, turn, *, observer=None):  # type: ignore[no-untyped-def]
        self.turns.append(turn)
        if observer is not None:
            observer.record(
                AgentTraceEvent(
                    trigger_id=turn.run_id,
                    inquiry_id=turn.inquiry_id,
                    sequence=1,
                    node=AgentNodeName.MODEL_COMPLETED,
                    status=AgentNodeStatus.SUCCEEDED,
                    duration_ms=18,
                    output_facts=(
                        ("model_id", "deepseek-v4-pro"),
                        ("input_tokens", "80"),
                        ("output_tokens", "30"),
                    ),
                    evidence_refs=(f"message:{turn.message_id}",),
                )
            )
        data = self._outcomes.pop(0)
        candidates = tuple(
            CandidateRequirement(
                field=RequirementField(field),
                value=value,
                source_message_id=turn.message_id,
            )
            for field, value in data.get("candidates", ())
        )
        if data.get("include_drawing_candidates", False):
            candidates = (
                *candidates,
                *tuple(
                    CandidateRequirement(
                        field=fact.requirement_field,
                        value=fact.value,
                        source_message_id=turn.message_id,
                        evidence_ref=fact.evidence_ref,
                    )
                    for analysis in turn.drawing_analyses
                    for fact in analysis.facts
                    if fact.requirement_field is not None
                ),
            )
        return ConversationOutcome(
            run_id=turn.run_id,
            inquiry_id=turn.inquiry_id,
            message_id=turn.message_id,
            action=data.get("action", ConversationAction.ASK_INFORMATION),
            customer_intent=data.get("intent", CustomerIntent.INQUIRY_INFORMATION),
            candidate_requirements=candidates,
            conflicts=(),
            negotiation_details=NegotiationDetails(),
            questions=tuple(data.get("questions", ("请补充缺失要求。",))),
            draft_response=data.get("draft", "请补充缺失要求。"),
            reason_codes=tuple(data.get("reasons", ("missing_required_information",))),
            send_policy=data.get("send_policy", SendPolicyDisposition.AUTO_SEND),
            model_id="deepseek-v4-pro",
            model_mode=ModelMode.STANDARD,
            token_usage=ModelTokenUsage(input_tokens=80, output_tokens=30),
            prompt_version="prompt-v1",
            skill_version="intake-v1",
            policy_version="policy-v1",
            model_call_count=1,
        )


class ExplodingAgent:
    def handle(self, turn, *, observer=None):  # type: ignore[no-untyped-def]
        if observer is not None:
            observer.record(
                AgentTraceEvent(
                    trigger_id=turn.run_id,
                    inquiry_id=turn.inquiry_id,
                    sequence=1,
                    node=AgentNodeName.MODEL_REQUESTED,
                    status=AgentNodeStatus.SUCCEEDED,
                    duration_ms=1,
                )
            )
        raise RuntimeError("secret upstream payload")


class TrialFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = MutableClock()
        self.ids = SequenceIds()
        self.workspace = TrialWorkspace(
            event_store=InMemoryTrialEventStore(),
            id_factory=self.ids,
        )
        self.inquiries = InquiryModule(
            repository=InMemoryInquiryRepository(),
            clock=self.clock,
            id_factory=self.ids,
            owner_actor_id="owner-001",
            quote_delivery_actor_id="trial-quote-delivery",
            risk_policy=ManualOnlyRiskPolicy(),
        )
        self.versions = TrialWorkerVersions(
            model="deepseek-v4-pro",
            prompt="prompt-v1",
            skills=("intake-v1",),
            rules="rules-v1",
            code="test-code",
        )

    def receive(self, source_id: str, text: str):  # type: ignore[no-untyped-def]
        policy = InboundMessagePolicy()
        prepared = policy.prepare(text)
        return self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id=source_id,
                customer_ref="trial-customer",
                redacted_text=prepared.redacted_text,
                received_at=self.clock(),
                safety=prepared.safety,
            )
        )

    def test_worker_creates_real_inquiry_calls_agent_and_persists_node_log(self) -> None:
        receipt = self.receive(
            "source-001",
            "联系人张三，电话13800138000，做100件6061铝合金定位块。",
        )
        agent = ScriptedConversationAgent(
            [
                {
                    "candidates": (
                        ("part_name_or_use", "定位块"),
                        ("material", "6061铝合金"),
                        ("quantity", "100件"),
                    ),
                    "questions": ("关键公差是多少？", "需要什么表面处理？", "期望何时交付？"),
                    "draft": "请补充公差、表面处理和交期。",
                }
            ]
        )
        worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=agent,
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-001",
        )

        result = worker.run_once()

        self.assertIsNotNone(result)
        conversation = self.workspace.view_conversation(receipt.conversation_id)
        self.assertIsNotNone(conversation.inquiry_id)
        assert conversation.inquiry_id is not None
        inquiry = self.inquiries.get(conversation.inquiry_id)
        self.assertEqual(inquiry.status, InquiryStatus.RECEIVED)
        self.assertEqual(conversation.responses[0].requested_fields, (
            "tolerance",
            "surface_treatment",
            "requested_delivery_date",
        ))
        self.assertEqual(len(conversation.requirements), 3)
        run = self.workspace.view_run(conversation.responses[0].run_id)
        self.assertEqual(
            [node.name for node in run.nodes],
            [
                "work_claimed",
                "authoritative_inquiry_linked",
                "conversation_context_assembled",
                "model_completed",
                "test_channel_response_committed",
            ],
        )
        self.assertEqual(run.total_input_tokens, 80)
        self.assertEqual(run.total_output_tokens, 30)
        self.assertNotIn("13800138000", repr(agent.turns[0]))
        self.assertIn("[PHONE]", agent.turns[0].message_text)

    def test_owner_confirmation_and_two_reviews_complete_without_a_real_release(self) -> None:
        first = self.receive("source-001", "资料齐全")
        fields = (
            ("part_name_or_use", "定位块"),
            ("material", "6061铝合金"),
            ("quantity", "100"),
            ("tolerance", "±0.02mm"),
            ("surface_treatment", "本色阳极氧化"),
            ("requested_delivery_date", "2026-08-01"),
        )
        agent = ScriptedConversationAgent(
            [
                {
                    "action": ConversationAction.NO_REPLY,
                    "candidates": fields,
                    "questions": (),
                    "draft": None,
                    "reasons": ("requirements_complete",),
                    "send_policy": SendPolicyDisposition.SUPPRESSED,
                },
                {
                    "action": ConversationAction.HANDOFF,
                    "intent": CustomerIntent.QUOTE_ACCEPTANCE,
                    "questions": (),
                    "draft": "已收到您的提前确认。",
                    "reasons": ("customer_says_quote_accepted_too_early",),
                    "send_policy": SendPolicyDisposition.HUMAN_APPROVAL_REQUIRED,
                },
                {
                    "action": ConversationAction.HANDOFF,
                    "intent": CustomerIntent.QUOTE_ACCEPTANCE,
                    "questions": (),
                    "draft": "已收到您的确认。",
                    "reasons": ("customer_says_quote_accepted",),
                    "send_policy": SendPolicyDisposition.HUMAN_APPROVAL_REQUIRED,
                },
            ]
        )
        worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=agent,
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-001",
        )
        worker.run_once()
        conversation = self.workspace.view_conversation(first.conversation_id)
        assert conversation.inquiry_id is not None
        operations = TrialOwnerOperations(
            workspace=self.workspace,
            inquiries=self.inquiries,
            clock=self.clock,
            owner_actor_id="owner-001",
            quote_delivery_actor_id="trial-quote-delivery",
        )

        self.receive("source-acceptance-too-early", "还没报价，不过我先说可以做。")
        worker.run_once()
        early_acceptance_task = next(
            task
            for task in self.workspace.list_owner_tasks()
            if task.kind.value == "quote_acceptance_confirmation"
        )

        inquiry = self.inquiries.get(conversation.inquiry_id)
        for index, (field, value) in enumerate(fields):
            inquiry = operations.confirm_candidate(
                conversation_id=conversation.id,
                field=field,
                value=value,
                expected_version=inquiry.version,
                command_id=f"confirm-{index}",
            )
        self.assertEqual(inquiry.status, InquiryStatus.READY_FOR_ASSESSMENT)

        quote_input_version = inquiry.version
        inquiry = operations.submit_manual_quote(
            conversation_id=conversation.id,
            total_minor=128_800,
            currency="CNY",
            valid_days=7,
            note="测试报价",
            expected_version=quote_input_version,
            command_id="manual-quote-001",
        )
        self.assertEqual(inquiry.status, InquiryStatus.QUOTE_REVIEW_PENDING)
        repeated_quote = operations.submit_manual_quote(
            conversation_id=conversation.id,
            total_minor=128_800,
            currency="CNY",
            valid_days=7,
            note="测试报价",
            expected_version=quote_input_version,
            command_id="manual-quote-001",
        )
        self.assertEqual(repeated_quote, inquiry)
        inquiry = operations.approve_quote(
            conversation_id=conversation.id,
            owner_task_id=authoritative_owner_task_id(inquiry, "quote_review"),
            expected_version=inquiry.version,
            command_id="quote-review-001",
            note="报价审核通过",
        )
        self.assertEqual(inquiry.status, InquiryStatus.SIMULATED_QUOTE_PRESENTED)
        self.assertIsNone(inquiry.sent_quote_version)

        with self.assertRaisesRegex(TrialFlowError, "after the quote was presented"):
            operations.confirm_customer_acceptance(
                conversation_id=conversation.id,
                owner_task_id=early_acceptance_task.id,
                expected_version=inquiry.version,
                command_id="early-acceptance-must-not-apply",
            )

        self.receive("source-002", "这个报价可以，就按这个做。")
        worker.run_once()
        acceptance_task = next(
            task
            for task in self.workspace.list_owner_tasks()
            if task.kind.value == "quote_acceptance_confirmation"
        )
        inquiry = operations.confirm_customer_acceptance(
            conversation_id=conversation.id,
            owner_task_id=acceptance_task.id,
            expected_version=inquiry.version,
            command_id="acceptance-001",
        )
        self.assertEqual(
            inquiry.status,
            InquiryStatus.SIMULATED_PRODUCTION_REVIEW_PENDING,
        )
        inquiry = operations.approve_production(
            conversation_id=conversation.id,
            owner_task_id=authoritative_owner_task_id(inquiry, "production_review"),
            expected_version=inquiry.version,
            command_id="production-review-001",
            note="生产条件已独立核对",
        )

        self.assertEqual(inquiry.status, InquiryStatus.SIMULATION_COMPLETED)
        self.assertIsNone(inquiry.production_release)
        self.assertEqual([review.kind.value for review in inquiry.reviews], ["quote", "production"])

    def test_worker_failure_is_observable_without_persisting_exception_text(self) -> None:
        receipt = self.receive("source-failure", "请报价")
        worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=ExplodingAgent(),
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-001",
        )

        result = worker.run_once()

        self.assertIsNotNone(result)
        runs = self.workspace.list_runs()
        self.assertEqual(runs[0].status.value, "failed")
        self.assertEqual(runs[0].error_code, "unexpected_agent_error")
        run_view = self.workspace.view_run(runs[0].id)
        self.assertEqual(run_view.nodes[0].name, "work_claimed")
        self.assertIn("model_requested", [node.name for node in run_view.nodes])
        self.assertEqual(run_view.nodes[-1].name, "worker_failed")
        self.assertNotIn("secret upstream payload", repr(run_view))
        self.assertIsNone(self.workspace.claim_next(worker_id="other", claimed_at=self.clock()))
        self.assertEqual(
            self.workspace.view_conversation(receipt.conversation_id).responses,
            (),
        )

    def test_inbound_policy_marks_high_precision_and_urgent_delivery_for_handoff(self) -> None:
        signals = InboundMessagePolicy().agent_risk_signals(
            "关键孔公差 ±0.005 mm，要求三天内加急交付。"
        )

        self.assertEqual(
            {signal.value for signal in signals},
            {"high_precision", "urgent_delivery"},
        )

    def test_failed_authoritative_confirmation_does_not_mark_trial_candidate_confirmed(
        self,
    ) -> None:
        receipt = self.receive("source-stale", "做100件6061铝合金定位块。")
        worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=ScriptedConversationAgent(
                [{"candidates": (("material", "6061铝合金"),)}]
            ),
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-001",
        )
        worker.run_once()
        conversation = self.workspace.view_conversation(receipt.conversation_id)
        assert conversation.inquiry_id is not None
        inquiry = self.inquiries.get(conversation.inquiry_id)
        operations = TrialOwnerOperations(
            workspace=self.workspace,
            inquiries=self.inquiries,
            clock=self.clock,
            owner_actor_id="owner-001",
            quote_delivery_actor_id="trial-quote-delivery",
        )

        with self.assertRaises(TrialCommandRejected):
            operations.confirm_candidate(
                conversation_id=conversation.id,
                field="material",
                value="6061铝合金",
                expected_version=inquiry.version + 100,
                command_id="stale-confirm",
            )

        requirement = self.workspace.view_conversation(conversation.id).requirements[0]
        self.assertFalse(requirement.current_value_confirmed)

    def test_human_approval_draft_is_not_exposed_as_customer_response(self) -> None:
        receipt = self.receive("source-unsafe", "给我报个最低价。")
        worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=ScriptedConversationAgent(
                [
                    {
                        "action": ConversationAction.HANDOFF,
                        "draft": "保证三天交货，最低价100元。",
                        "questions": (),
                        "send_policy": SendPolicyDisposition.HUMAN_APPROVAL_REQUIRED,
                    }
                ]
            ),
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-001",
        )

        worker.run_once()

        response = self.workspace.view_conversation(receipt.conversation_id).responses[0]
        self.assertNotIn("100元", response.redacted_text)
        self.assertNotIn("三天交货", response.redacted_text)
        self.assertIn("负责人", response.redacted_text)

    def test_replay_uses_the_same_four_turn_window_as_live_processing(self) -> None:
        agent = ScriptedConversationAgent(
            [
                {
                    "action": ConversationAction.NO_REPLY,
                    "questions": (),
                    "draft": None,
                    "send_policy": SendPolicyDisposition.SUPPRESSED,
                }
            ]
        )
        turns = tuple(
            TrialConversationTurn(
                customer_message_id=f"customer-{index}",
                customer_text=f"客户消息 {index}",
                customer_received_at=NOW + timedelta(minutes=index),
                agent_response_id=(f"agent-{index}" if index < 5 else None),
                agent_response_text=(f"客服回复 {index}" if index < 5 else None),
                agent_action=(TrialAgentAction.REPLY if index < 5 else None),
            )
            for index in range(6)
        )
        replay_input = ReplayInput(
            conversation_id="conversation-replay-window",
            target_response_id="response-target",
            turns=turns,
            requirements=(),
            reference_evaluation=ResponseEvaluation(
                id="evaluation-target",
                response_id="response-target",
                verdict=EvaluationVerdict.CORRECT,
                expected_action=None,
                expected_fields=(),
                expected_candidates=(),
                issue_tags=(),
                note="",
                evaluated_at=NOW,
            ),
        )

        ConversationReplayRunner(agent=agent, clock=self.clock).run(replay_input)

        customer_history = tuple(
            message.message_id
            for message in agent.turns[0].history
            if message.role is ConversationRole.CUSTOMER
        )
        self.assertEqual(customer_history, ("customer-2", "customer-3", "customer-4"))


if __name__ == "__main__":
    unittest.main()
