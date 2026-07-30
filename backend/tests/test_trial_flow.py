from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Event, Thread
from unittest.mock import patch

from langgraph.checkpoint.memory import InMemorySaver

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
from factory_rfq.api.trial_presenter import TrialPresenter
from factory_rfq.application.inquiry_module import InquiryModule
from factory_rfq.domain.commands import DecideQuoteReview, PresentSimulatedQuote
from factory_rfq.domain.model import (
    ArchivedAttachmentRef,
    InquiryStatus,
    InquiryView,
    ReviewDecision,
)
from factory_rfq.domain.risk import ManualOnlyRiskPolicy
from factory_rfq.drawing import (
    DrawingDisposition,
    DrawingEvidence,
    DrawingEvidenceKind,
    DrawingFactKind,
)
from factory_rfq.drawing.analysis_module import (
    DrawingAnalysisIssue,
    DrawingAnalysisReceipt,
    DrawingAnalysisReport,
    DrawingAnalysisVersions,
    DrawingAttachmentAnalysis,
    DrawingAttachmentRole,
    DrawingIssueSeverity,
    DrawingPackage,
    DrawingTaskStatus,
    DrawingTechnicalStatus,
    PackageDrawingFact,
)
from factory_rfq.manufacturing import ManufacturingAnalysisModule
from factory_rfq.orchestration.langgraph_primary_runtime import (
    LangGraphPrimaryExecution,
)
from factory_rfq.orchestration.langgraph_runtime import LangGraphShadowExecution
from factory_rfq.trial.contracts import (
    AcceptedDrawingReviewCandidate,
    AgentRunStatus,
    DrawingAnalysisRevisionVersions,
    DrawingAnalysisSnapshot,
    DrawingFactSnapshot,
    DrawingReviewCandidateSnapshot,
    DrawingReviewDecision,
    DrawingReviewDecisionAction,
    DrawingReviewDecisionInput,
    DrawingReviewItemSnapshot,
    DrawingReviewType,
    EvaluationVerdict,
    ReceiveCustomerMessage,
    ReplayInput,
    RequestDrawingReanalysis,
    ResponseEvaluation,
    SettleDrawingReanalysis,
    TrialAgentAction,
    WorkStatus,
    WorkTrigger,
)
from factory_rfq.trial.contracts import ConversationTurn as TrialConversationTurn
from factory_rfq.trial.contracts import ConversationView as TrialConversationView
from factory_rfq.trial.flow import (
    ConversationReplayRunner,
    InboundMessagePolicy,
    TrialCommandRejected,
    TrialFlowError,
    TrialOwnerOperations,
    TrialWorker,
    TrialWorkerVersions,
    _drawing_context_from_snapshot,
    authoritative_owner_task_id,
)
from factory_rfq.trial.memory import InMemoryTrialEventStore
from factory_rfq.trial.workspace import TrialIdempotencyConflict, TrialWorkspace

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


class FailSecondManufacturingAnalysis(ManufacturingAnalysisModule):
    def __init__(self, *, clock) -> None:  # type: ignore[no-untyped-def]
        super().__init__(clock=clock)
        self.calls = 0

    def analyze(self, case):  # type: ignore[no-untyped-def]
        self.calls += 1
        if self.calls == 2:
            raise RuntimeError("synthetic post-response refresh failure")
        return super().analyze(case)


class RecordingFinalManufacturingAnalysis(ManufacturingAnalysisModule):
    def __init__(self, *, clock) -> None:  # type: ignore[no-untyped-def]
        super().__init__(clock=clock)
        self.calls = []

    def analyze(self, case):  # type: ignore[no-untyped-def]
        self.calls.append(case)
        result = super().analyze(case)
        return replace(
            result,
            id=f"final-manufacturing:{case.input_fingerprint}",
            module_version="final-kimi-manufacturing-v1",
        )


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
            customer_confirmed_fields=tuple(
                RequirementField(field)
                for field in data.get("customer_confirmed_fields", ())
            ),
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


class BlockingConversationAgent(ScriptedConversationAgent):
    def __init__(self, outcomes: list[dict[str, object]]) -> None:
        super().__init__(outcomes)
        self.entered = Event()
        self.release = Event()
        self.blocked_turn = None

    def handle(self, turn, *, observer=None):  # type: ignore[no-untyped-def]
        self.blocked_turn = turn
        self.entered.set()
        if not self.release.wait(timeout=2):
            raise TimeoutError("blocking Agent was not released")
        return super().handle(turn, observer=observer)


class CrashAfterPrimaryCommitExecution:
    def __init__(self, runtime: LangGraphPrimaryExecution) -> None:
        self.runtime = runtime
        self._persistence_by_run = {}
        self.recovered_result = None

    def run(self, request):  # type: ignore[no-untyped-def]
        persistence = self._persistence_by_run.get(request.graph_run_id)
        if persistence is None:
            persistence = CrashAfterCommitPersistence(request.persistence)
            self._persistence_by_run[request.graph_run_id] = persistence
        result = self.runtime.run(replace(request, persistence=persistence))
        self.recovered_result = result
        return result

    def resume(self, command):  # type: ignore[no-untyped-def]
        return self.runtime.resume(command)

    def recover(self, command):  # type: ignore[no-untyped-def]
        return self.runtime.recover(command)


class CrashAfterPrimaryPrepareExecution:
    def __init__(self, runtime: LangGraphPrimaryExecution) -> None:
        self.runtime = runtime
        self._persistence_by_run = {}

    def run(self, request):  # type: ignore[no-untyped-def]
        persistence = self._persistence_by_run.get(request.graph_run_id)
        if persistence is None:
            persistence = CrashAfterPreparePersistence(request.persistence)
            self._persistence_by_run[request.graph_run_id] = persistence
        return self.runtime.run(replace(request, persistence=persistence))

    def resume(self, command):  # type: ignore[no-untyped-def]
        return self.runtime.resume(command)

    def recover(self, command):  # type: ignore[no-untyped-def]
        return self.runtime.recover(command)


class CrashAfterCommitPersistence:
    def __init__(self, delegate) -> None:  # type: ignore[no-untyped-def]
        self.delegate = delegate
        self.crashed = False

    def completed_response_id(self, request):  # type: ignore[no-untyped-def]
        return self.delegate.completed_response_id(request)

    def record_manufacturing(  # type: ignore[no-untyped-def]
        self,
        request,
        analysis,
        manifest,
    ):
        return self.delegate.record_manufacturing(request, analysis, manifest)

    def load_manufacturing(self, analysis_id):  # type: ignore[no-untyped-def]
        return self.delegate.load_manufacturing(analysis_id)

    def prepared(self, request):  # type: ignore[no-untyped-def]
        return self.delegate.prepared(request)

    def prepare(self, request, analysis, outcome, manifest):  # type: ignore[no-untyped-def]
        return self.delegate.prepare(request, analysis, outcome, manifest)

    def commit_prepared(self, request, preparation_id):  # type: ignore[no-untyped-def]
        response_id = self.delegate.commit_prepared(request, preparation_id)
        if not self.crashed:
            self.crashed = True
            raise RuntimeError("synthetic crash after primary business commit")
        return response_id

    def recover_prepared(self, **kwargs):  # type: ignore[no-untyped-def]
        return self.delegate.recover_prepared(**kwargs)

    def commit_recovered(self, **kwargs):  # type: ignore[no-untyped-def]
        return self.delegate.commit_recovered(**kwargs)


class CrashAfterPreparePersistence:
    def __init__(self, delegate) -> None:  # type: ignore[no-untyped-def]
        self.delegate = delegate
        self.crashed = False

    def completed_response_id(self, request):  # type: ignore[no-untyped-def]
        return self.delegate.completed_response_id(request)

    def record_manufacturing(  # type: ignore[no-untyped-def]
        self,
        request,
        analysis,
        manifest,
    ):
        return self.delegate.record_manufacturing(request, analysis, manifest)

    def load_manufacturing(self, analysis_id):  # type: ignore[no-untyped-def]
        return self.delegate.load_manufacturing(analysis_id)

    def prepared(self, request):  # type: ignore[no-untyped-def]
        return self.delegate.prepared(request)

    def prepare(self, request, analysis, outcome, manifest):  # type: ignore[no-untyped-def]
        prepared = self.delegate.prepare(request, analysis, outcome, manifest)
        if not self.crashed:
            self.crashed = True
            raise RuntimeError("synthetic crash after primary preparation")
        return prepared

    def commit_prepared(self, request, preparation_id):  # type: ignore[no-untyped-def]
        return self.delegate.commit_prepared(request, preparation_id)

    def recover_prepared(self, **kwargs):  # type: ignore[no-untyped-def]
        return self.delegate.recover_prepared(**kwargs)

    def commit_recovered(self, **kwargs):  # type: ignore[no-untyped-def]
        return self.delegate.commit_recovered(**kwargs)


class TrialFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = MutableClock()
        self.ids = SequenceIds()
        self.event_store = InMemoryTrialEventStore()
        self.workspace = TrialWorkspace(
            event_store=self.event_store,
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
                "drawing_context_frozen",
                "inquiry_case_snapshot_frozen",
                "conversation_context_assembled",
                "model_completed",
                "test_channel_response_committed",
            ],
        )
        self.assertEqual(run.total_input_tokens, 80)
        self.assertEqual(run.total_output_tokens, 30)
        self.assertNotIn("13800138000", repr(agent.turns[0]))
        self.assertIn("[PHONE]", agent.turns[0].message_text)

    def test_customer_questions_do_not_trigger_final_manufacturing_analysis(
        self,
    ) -> None:
        receipt = self.receive("source-final-analysis-blocked", "请按图报价。")
        final_analysis = RecordingFinalManufacturingAnalysis(clock=self.clock)
        worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=ScriptedConversationAgent(
                [
                    {
                        "action": ConversationAction.ASK_INFORMATION,
                        "questions": ("请确认硬质阳极膜厚要求。",),
                        "draft": "请确认硬质阳极膜厚要求。",
                    }
                ]
            ),
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-final-analysis-blocked",
            manufacturing_analysis=ManufacturingAnalysisModule(clock=self.clock),
            completed_manufacturing_analysis=final_analysis,
        )

        completed = worker.run_once()

        assert completed is not None
        self.assertEqual(final_analysis.calls, [])
        pending_refreshes = tuple(
            work
            for work in self.workspace.work_items_for_message(receipt.message_id)
            if work.status is WorkStatus.PENDING
            and work.trigger is WorkTrigger.MANUFACTURING_INPUT_CHANGED
        )
        self.assertEqual(len(pending_refreshes), 1)

        refreshed = worker.run_once()

        assert refreshed is not None
        self.assertIsNone(refreshed.response_id)
        self.assertEqual(final_analysis.calls, [])
        latest = self.workspace.latest_manufacturing_analysis(
            receipt.conversation_id
        )
        assert latest is not None
        self.assertNotEqual(
            latest.module_version,
            "final-kimi-manufacturing-v1",
        )

    def test_model_ready_decision_triggers_one_final_manufacturing_analysis(
        self,
    ) -> None:
        receipt = self.receive(
            "source-final-analysis-ready",
            "定位块，6061-T6，100件，公差按图，黑色阳极，15天。",
        )
        final_analysis = RecordingFinalManufacturingAnalysis(clock=self.clock)
        agent = ScriptedConversationAgent(
            [
                {
                    "action": ConversationAction.NO_REPLY,
                    "candidates": (
                        ("part_name_or_use", "定位块"),
                        ("material", "6061-T6"),
                        ("quantity", "100"),
                        ("tolerance", "按图"),
                        ("surface_treatment", "黑色阳极"),
                        ("requested_delivery_date", "15天"),
                    ),
                    "questions": (),
                    "draft": "资料已齐，我们开始做工艺分析。",
                }
            ]
        )
        preliminary_analysis = ManufacturingAnalysisModule(clock=self.clock)
        worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=agent,
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-final-analysis-ready",
            manufacturing_analysis=preliminary_analysis,
            completed_manufacturing_analysis=final_analysis,
            primary_execution=LangGraphPrimaryExecution(
                checkpointer=InMemorySaver(),
                manufacturing=preliminary_analysis,
                agent=agent,
            ),
        )

        completed = worker.run_once()

        assert completed is not None
        self.assertEqual(final_analysis.calls, [])
        refreshes = tuple(
            work
            for work in self.workspace.work_items_for_message(receipt.message_id)
            if work.status is WorkStatus.PENDING
            and work.trigger is WorkTrigger.MANUFACTURING_INPUT_CHANGED
        )
        self.assertEqual(len(refreshes), 1)

        refreshed = worker.run_once()

        assert refreshed is not None
        self.assertIsNone(refreshed.response_id)
        self.assertEqual(len(final_analysis.calls), 1)
        latest = self.workspace.latest_manufacturing_analysis(
            receipt.conversation_id
        )
        assert latest is not None
        self.assertEqual(latest.module_version, "final-kimi-manufacturing-v1")
        self.assertEqual(
            len(self.workspace.view_conversation(receipt.conversation_id).responses),
            1,
        )
        owner_payload = TrialPresenter(
            workspace=self.workspace,
            inquiries=self.inquiries,
            clock=self.clock,
        ).snapshot(conversation_id=receipt.conversation_id)
        owner_inquiry = owner_payload["inquiry"]
        assert isinstance(owner_inquiry, dict)
        presented_analysis = owner_inquiry["manufacturing_analysis"]
        assert isinstance(presented_analysis, dict)
        self.assertEqual(
            presented_analysis["module_version"],
            "final-kimi-manufacturing-v1",
        )

    def test_final_analysis_repeats_only_when_customer_changes_requirements(
        self,
    ) -> None:
        first = self.receive(
            "source-final-analysis-ready-once",
            "fixture block, 6061-T6, 100 pieces, tolerance per drawing, "
            "black anodized, delivery in 15 days",
        )
        final_analysis = RecordingFinalManufacturingAnalysis(clock=self.clock)
        agent = ScriptedConversationAgent(
            [
                {
                    "action": ConversationAction.NO_REPLY,
                    "candidates": (
                        ("part_name_or_use", "fixture block"),
                        ("material", "6061-T6"),
                        ("quantity", "100"),
                        ("tolerance", "per drawing"),
                        ("surface_treatment", "black anodized"),
                        ("requested_delivery_date", "15 days"),
                    ),
                    "questions": (),
                    "draft": "The information is complete.",
                },
                {
                    "action": ConversationAction.NO_REPLY,
                    "intent": CustomerIntent.UNRELATED,
                    "questions": (),
                    "draft": "Thank you.",
                },
                {
                    "action": ConversationAction.NO_REPLY,
                    "intent": CustomerIntent.INQUIRY_INFORMATION,
                    "candidates": (("quantity", "200"),),
                    "customer_confirmed_fields": ("quantity",),
                    "questions": (),
                    "draft": "The quantity has been updated.",
                },
            ]
        )
        preliminary_analysis = ManufacturingAnalysisModule(clock=self.clock)
        operations = TrialOwnerOperations(
            workspace=self.workspace,
            inquiries=self.inquiries,
            clock=self.clock,
            owner_actor_id="owner-001",
            quote_delivery_actor_id="trial-quote-delivery",
        )
        worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=agent,
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-final-analysis-ready-once",
            manufacturing_analysis=preliminary_analysis,
            completed_manufacturing_analysis=final_analysis,
            routine_auto_confirmer=operations.auto_confirm_ready_candidates,
            primary_execution=LangGraphPrimaryExecution(
                checkpointer=InMemorySaver(),
                manufacturing=preliminary_analysis,
                agent=agent,
            ),
        )

        worker.run_once()
        worker.run_once()
        self.assertEqual(len(final_analysis.calls), 1)

        second = self.receive(
            "source-final-analysis-unrelated",
            "老板你好帅",
        )
        worker.run_once()
        second_response = next(
            response
            for response in self.workspace.view_conversation(
                second.conversation_id
            ).responses
            if response.message_id == second.message_id
        )
        self.assertIsNot(
            second_response.action,
            TrialAgentAction.READY_FOR_MANUAL_QUOTE,
        )
        worker.run_once()

        self.assertEqual(first.conversation_id, second.conversation_id)
        self.assertEqual(len(final_analysis.calls), 1)

        changed = self.receive(
            "source-final-analysis-requirement-change",
            "数量改成200件",
        )
        worker.run_once()
        changed_response = next(
            response
            for response in self.workspace.view_conversation(
                changed.conversation_id
            ).responses
            if response.message_id == changed.message_id
        )
        self.assertIs(
            changed_response.action,
            TrialAgentAction.READY_FOR_MANUAL_QUOTE,
        )
        worker.run_once()

        self.assertEqual(len(final_analysis.calls), 2)
        self.assertEqual(
            next(
                field.value
                for field in final_analysis.calls[-1].fields
                if field.field == "quantity"
            ),
            "200",
        )
        conversation = self.workspace.view_conversation(changed.conversation_id)
        assert conversation.inquiry_id is not None
        inquiry = self.inquiries.get(conversation.inquiry_id)
        assert inquiry.requirements is not None
        self.assertEqual(inquiry.requirements.quantity, 200)

    def test_manufacturing_refresh_work_updates_state_without_customer_reply(self) -> None:
        receipt = self.receive("source-refresh", "Need 100 pieces in 6061-T6.")
        agent = ScriptedConversationAgent(
            [
                {
                    "candidates": (
                        ("part_name_or_use", "fixture block"),
                        ("material", "6061-T6"),
                        ("quantity", "100"),
                    ),
                    "questions": ("Please confirm tolerance.",),
                    "draft": "Please confirm tolerance.",
                }
            ]
        )
        manufacturing = ManufacturingAnalysisModule(clock=self.clock)
        worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=agent,
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-refresh",
            manufacturing_analysis=manufacturing,
        )
        first = worker.run_once()
        assert first is not None
        conversation = self.workspace.view_conversation(receipt.conversation_id)
        assert conversation.inquiry_id is not None
        inquiry = self.inquiries.get(conversation.inquiry_id)
        material = next(
            item
            for requirement in conversation.requirements
            if requirement.field == "material"
            for item in requirement.history
            if item.value == "6061-T6"
        )
        operations = TrialOwnerOperations(
            workspace=self.workspace,
            inquiries=self.inquiries,
            clock=self.clock,
            owner_actor_id="owner-001",
            quote_delivery_actor_id="trial-quote-delivery",
        )
        operations.confirm_candidate(
            conversation_id=conversation.id,
            field="material",
            value=material.value,
            source_message_id=material.source_message_id,
            expected_version=inquiry.version,
            command_id="confirm-material-for-refresh",
        )
        refresh = self.workspace.queue_manufacturing_analysis_refresh(
            conversation_id=conversation.id,
            command_id="confirm-material-for-refresh:manufacturing-refresh",
            requested_at=self.clock(),
        )
        response_count = len(
            self.workspace.view_conversation(conversation.id).responses
        )

        result = worker.run_once()

        assert result is not None
        self.assertEqual(result.work_item_id, refresh.id)
        self.assertIsNone(result.response_id)
        self.assertEqual(
            len(self.workspace.view_conversation(conversation.id).responses),
            response_count,
        )
        latest = self.workspace.latest_manufacturing_analysis(conversation.id)
        assert latest is not None
        self.assertEqual(
            latest.source_inquiry_version,
            self.inquiries.get(conversation.inquiry_id).version,
        )
        run = self.workspace.view_run(result.run_id)
        self.assertEqual(run.run.status.value, "completed")
        self.assertEqual(
            [node.name for node in run.nodes],
            [
                "work_claimed",
                "authoritative_inquiry_linked",
                "inquiry_case_snapshot_frozen",
                "manufacturing_analysis_completed",
            ],
        )

    def test_manufacturing_refresh_command_id_cannot_cross_conversations(self) -> None:
        first = self.receive("source-refresh-first", "First inquiry.")
        second = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-refresh-second",
                customer_ref="different-trial-customer",
                redacted_text="Second inquiry.",
                received_at=self.clock(),
            )
        )
        self.workspace.queue_manufacturing_analysis_refresh(
            conversation_id=first.conversation_id,
            command_id="shared-refresh-command",
            requested_at=self.clock(),
        )

        with self.assertRaises(TrialIdempotencyConflict):
            self.workspace.queue_manufacturing_analysis_refresh(
                conversation_id=second.conversation_id,
                command_id="shared-refresh-command",
                requested_at=self.clock(),
            )

    def test_post_response_refresh_is_durable_when_auto_confirmer_fails(self) -> None:
        receipt = self.receive("source-refresh-recovery", "Need 25 pieces.")
        manufacturing = ManufacturingAnalysisModule(clock=self.clock)

        def exploding_auto_confirmer(**_: object) -> int:
            raise RuntimeError("synthetic auto-confirm failure")

        worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=ScriptedConversationAgent(
                [
                    {
                        "action": ConversationAction.NO_REPLY,
                        "candidates": (
                            ("part_name_or_use", "fixture block"),
                            ("material", "6061-T6"),
                            ("quantity", "25"),
                            ("tolerance", "±0.05 mm"),
                            ("surface_treatment", "none"),
                            ("requested_delivery_date", "2026-08-15"),
                        ),
                        "questions": (),
                        "draft": None,
                        "send_policy": SendPolicyDisposition.SUPPRESSED,
                    }
                ]
            ),
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-refresh-recovery",
            manufacturing_analysis=manufacturing,
            routine_auto_confirmer=exploding_auto_confirmer,
        )

        completed = worker.run_once()

        assert completed is not None
        self.assertEqual(completed.status, "completed")
        self.assertIsNotNone(completed.response_id)
        self.assertEqual(
            self.workspace.view_run(completed.run_id).run.status.value,
            "completed",
        )
        self.assertEqual(
            len(self.workspace.view_conversation(receipt.conversation_id).responses),
            1,
        )
        pending = tuple(
            work
            for work in self.workspace.work_items_for_message(receipt.message_id)
            if work.status is WorkStatus.PENDING
            and work.trigger is WorkTrigger.MANUFACTURING_INPUT_CHANGED
        )
        self.assertEqual(len(pending), 1)

        recovered = worker.run_once()

        assert recovered is not None
        self.assertIsNone(recovered.response_id)
        self.assertIsNotNone(
            self.workspace.latest_manufacturing_analysis(receipt.conversation_id)
        )
        self.assertEqual(
            len(self.workspace.view_conversation(receipt.conversation_id).responses),
            1,
        )

    def test_new_customer_message_cannot_race_manual_quote_submission(self) -> None:
        receipt = self.receive("source-quote-race", "资料齐全，请报价。")
        fields = (
            ("part_name_or_use", "fixture block"),
            ("material", "6061-T6"),
            ("quantity", "100"),
            ("tolerance", "±0.05 mm"),
            ("surface_treatment", "none"),
            ("requested_delivery_date", "2026-08-15"),
        )
        operations = TrialOwnerOperations(
            workspace=self.workspace,
            inquiries=self.inquiries,
            clock=self.clock,
            owner_actor_id="owner-001",
            quote_delivery_actor_id="trial-quote-delivery",
        )
        worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=ScriptedConversationAgent(
                [
                    {
                        "action": ConversationAction.NO_REPLY,
                        "candidates": fields,
                        "questions": (),
                        "draft": None,
                        "send_policy": SendPolicyDisposition.SUPPRESSED,
                    }
                ]
            ),
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-quote-race",
            manufacturing_analysis=ManufacturingAnalysisModule(clock=self.clock),
            routine_auto_confirmer=operations.auto_confirm_ready_candidates,
        )
        completed = worker.run_once()
        assert completed is not None
        refreshed = worker.run_once()
        assert refreshed is not None
        self.assertIsNone(refreshed.response_id)
        conversation = self.workspace.view_conversation(receipt.conversation_id)
        assert conversation.inquiry_id is not None
        inquiry = self.inquiries.get(conversation.inquiry_id)
        original_record_basis = self.workspace.record_drawing_quote_basis

        def record_basis_then_receive_message(**kwargs):  # type: ignore[no-untyped-def]
            basis = original_record_basis(**kwargs)
            self.workspace.receive_customer_message(
                ReceiveCustomerMessage(
                    source_message_id="source-quote-race-late",
                    customer_ref="trial-customer",
                    redacted_text="数量改成 250 件。",
                    received_at=self.clock(),
                )
            )
            return basis

        with (
            patch.object(
                self.workspace,
                "record_drawing_quote_basis",
                side_effect=record_basis_then_receive_message,
            ),
            self.assertRaisesRegex(TrialFlowError, "stale|recomputing|refresh"),
        ):
            operations.submit_manual_quote(
                conversation_id=conversation.id,
                total_minor=128_800,
                currency="CNY",
                valid_days=7,
                note="",
                expected_version=inquiry.version,
                command_id="manual-quote-race",
            )

        self.assertNotEqual(
            self.inquiries.get(conversation.inquiry_id).status,
            InquiryStatus.QUOTE_REVIEW_PENDING,
        )

    def test_shadow_graph_cannot_duplicate_the_primary_response_or_owner_tasks(self) -> None:
        receipt = self.receive("source-shadow", "6061-T6，100件，15天交付。")
        scripted = {
            "candidates": (
                ("material", "6061-T6"),
                ("quantity", "100件"),
                ("requested_delivery_date", "15天"),
            ),
            "questions": ("请补充关键公差。",),
            "draft": "收到，请补充关键公差。",
        }
        agent = ScriptedConversationAgent([scripted, scripted])
        manufacturing = ManufacturingAnalysisModule(clock=self.clock)
        shadow = LangGraphShadowExecution(
            checkpointer=InMemorySaver(),
            manufacturing=manufacturing,
            agent=agent,
        )
        worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=agent,
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-shadow",
            manufacturing_analysis=manufacturing,
            shadow_execution=shadow,
        )

        result = worker.run_once()

        self.assertIsNotNone(result)
        conversation = self.workspace.view_conversation(receipt.conversation_id)
        self.assertEqual(len(conversation.responses), 1)
        self.assertEqual(len(conversation.owner_tasks), 0)
        run = self.workspace.view_run(conversation.responses[0].run_id)
        shadow_node = next(
            node for node in run.nodes if node.name == "langgraph_shadow_completed"
        )
        self.assertIn(("business_side_effects", "none"), shadow_node.output_summary)

    def test_langgraph_primary_graph_owns_the_decision_and_commits_one_response(
        self,
    ) -> None:
        receipt = self.receive(
            "source-langgraph-primary",
            "6061-T6，100件，15天交付。",
        )
        agent = ScriptedConversationAgent(
            [
                {
                    "candidates": (
                        ("material", "6061-T6"),
                        ("quantity", "100件"),
                        ("requested_delivery_date", "15天"),
                    ),
                    "questions": ("请补充关键公差。",),
                    "draft": "收到，请补充关键公差。",
                }
            ]
        )
        manufacturing = ManufacturingAnalysisModule(clock=self.clock)
        primary = LangGraphPrimaryExecution(
            checkpointer=InMemorySaver(),
            manufacturing=manufacturing,
            agent=agent,
        )
        worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=agent,
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-langgraph-primary",
            manufacturing_analysis=manufacturing,
            primary_execution=primary,
        )

        result = worker.run_once()

        self.assertIsNotNone(result)
        assert result is not None
        conversation = self.workspace.view_conversation(receipt.conversation_id)
        self.assertEqual(len(conversation.responses), 1)
        self.assertEqual(len(agent.turns), 1)
        self.assertEqual(result.response_id, conversation.responses[0].id)
        run = self.workspace.view_run(result.run_id)
        manifest_nodes = tuple(
            node for node in run.nodes if node.name.startswith("context_manifest_")
        )
        self.assertEqual(len(manifest_nodes), 2)
        self.assertTrue(
            any(
                ("context_target", "conversation") in node.output_summary
                for node in manifest_nodes
            )
        )
        self.assertTrue(
            any(
                node.name == "langgraph_primary_commit_authorized"
                for node in run.nodes
            )
        )
        self.assertEqual(
            self.workspace.pending_primary_graph_recoveries(),
            (),
        )

    def test_owner_decision_resumes_the_formal_langgraph_pause(self) -> None:
        receipt = self.receive(
            "source-langgraph-primary-owner",
            "请老板确认后回复我。",
        )
        agent = ScriptedConversationAgent(
            [
                {
                    "action": ConversationAction.HANDOFF,
                    "questions": (),
                    "draft": "已转交负责人确认。",
                    "reasons": ("owner_approval_required",),
                    "send_policy": SendPolicyDisposition.HUMAN_APPROVAL_REQUIRED,
                }
            ]
        )
        manufacturing = ManufacturingAnalysisModule(clock=self.clock)
        primary = LangGraphPrimaryExecution(
            checkpointer=InMemorySaver(),
            manufacturing=manufacturing,
            agent=agent,
        )
        worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=agent,
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-langgraph-primary-owner",
            manufacturing_analysis=manufacturing,
            primary_execution=primary,
        )

        processed = worker.run_once()

        self.assertIsNotNone(processed)
        conversation = self.workspace.view_conversation(receipt.conversation_id)
        self.assertEqual(len(conversation.owner_tasks), 1)
        resumed = worker.resume_shadow_owner_review(
            conversation_id=receipt.conversation_id,
            decision_reference=f"owner-task:{conversation.owner_tasks[0].id}",
            approved_by="owner-001",
        )

        self.assertIsNotNone(resumed)
        assert resumed is not None
        self.assertEqual(resumed.status.value, "completed")
        self.assertEqual(len(agent.turns), 1)

    def test_worker_advances_the_graph_after_a_crash_following_business_commit(
        self,
    ) -> None:
        receipt = self.receive(
            "source-langgraph-primary-commit-crash",
            "请老板确认后回复我。",
        )
        agent = ScriptedConversationAgent(
            [
                {
                    "action": ConversationAction.HANDOFF,
                    "questions": (),
                    "draft": "已转交负责人确认。",
                    "reasons": ("owner_approval_required",),
                    "send_policy": SendPolicyDisposition.HUMAN_APPROVAL_REQUIRED,
                }
            ]
        )
        manufacturing = ManufacturingAnalysisModule(clock=self.clock)
        primary_runtime = LangGraphPrimaryExecution(
            checkpointer=InMemorySaver(),
            manufacturing=manufacturing,
            agent=agent,
        )
        primary = CrashAfterPrimaryCommitExecution(primary_runtime)
        worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=agent,
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-langgraph-primary-commit-crash",
            manufacturing_analysis=manufacturing,
            primary_execution=primary,
        )

        processed = worker.run_once()

        self.assertIsNotNone(processed)
        assert processed is not None
        self.assertEqual(processed.status, "completed")
        conversation = self.workspace.view_conversation(receipt.conversation_id)
        self.assertEqual(len(conversation.responses), 1)
        self.assertEqual(len(conversation.owner_tasks), 1)
        self.assertEqual(len(agent.turns), 1)
        self.assertIsNotNone(primary.recovered_result)
        assert primary.recovered_result is not None
        self.assertEqual(primary.recovered_result.status.value, "paused")
        self.assertEqual(
            self.workspace.pending_primary_graph_recoveries(),
            (),
        )

        resumed = worker.resume_shadow_owner_review(
            conversation_id=receipt.conversation_id,
            decision_reference=f"owner-task:{conversation.owner_tasks[0].id}",
            approved_by="owner-001",
        )

        self.assertIsNotNone(resumed)
        assert resumed is not None
        self.assertEqual(resumed.status.value, "completed")
        self.assertEqual(len(agent.turns), 1)

    def test_worker_recovers_a_durable_preparation_before_marking_the_run_failed(
        self,
    ) -> None:
        receipt = self.receive(
            "source-langgraph-primary-prepare-crash",
            "6061-T6, 100 pieces, delivery in 15 days",
        )
        agent = ScriptedConversationAgent(
            [
                {
                    "questions": ("Please provide the surface treatment.",),
                    "draft": "Received. Please provide the surface treatment.",
                }
            ]
        )
        manufacturing = ManufacturingAnalysisModule(clock=self.clock)
        primary_runtime = LangGraphPrimaryExecution(
            checkpointer=InMemorySaver(),
            manufacturing=manufacturing,
            agent=agent,
        )
        primary = CrashAfterPrimaryPrepareExecution(primary_runtime)
        worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=agent,
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-langgraph-primary-prepare-crash",
            manufacturing_analysis=manufacturing,
            primary_execution=primary,
        )

        processed = worker.run_once()

        self.assertIsNotNone(processed)
        assert processed is not None
        self.assertEqual(processed.status, "completed")
        conversation = self.workspace.view_conversation(receipt.conversation_id)
        self.assertEqual(len(conversation.responses), 1)
        self.assertEqual(len(agent.turns), 1)
        self.assertEqual(
            self.workspace.view_run(processed.run_id).run.status,
            AgentRunStatus.COMPLETED,
        )
        self.assertEqual(
            self.workspace.pending_primary_graph_recoveries(),
            (),
        )

    def test_owner_decision_resumes_a_shadow_pause_without_repeating_the_agent(self) -> None:
        receipt = self.receive("source-shadow-owner", "请老板确认后回复我。")
        scripted = {
            "action": ConversationAction.HANDOFF,
            "questions": (),
            "draft": "已转交负责人确认。",
            "reasons": ("owner_approval_required",),
            "send_policy": SendPolicyDisposition.HUMAN_APPROVAL_REQUIRED,
        }
        agent = ScriptedConversationAgent([scripted, scripted])
        manufacturing = ManufacturingAnalysisModule(clock=self.clock)
        shadow = LangGraphShadowExecution(
            checkpointer=InMemorySaver(),
            manufacturing=manufacturing,
            agent=agent,
        )
        worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=agent,
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-shadow-owner",
            manufacturing_analysis=manufacturing,
            shadow_execution=shadow,
        )

        worker.run_once()

        conversation = self.workspace.view_conversation(receipt.conversation_id)
        self.assertEqual(len(conversation.responses), 1)
        self.assertEqual(len(conversation.owner_tasks), 1)
        run = self.workspace.view_run(conversation.responses[0].run_id)
        self.assertTrue(any(node.name == "langgraph_shadow_paused" for node in run.nodes))

        resumed = worker.resume_shadow_owner_review(
            conversation_id=receipt.conversation_id,
            decision_reference=f"owner-task:{conversation.owner_tasks[0].id}",
            approved_by="owner-001",
        )

        self.assertIsNotNone(resumed)
        assert resumed is not None
        self.assertEqual(resumed.status.value, "completed")
        self.assertEqual(len(agent.turns), 2)

    def test_customer_affirmed_manufacturing_values_are_confirmed_before_intake_is_complete(
        self,
    ) -> None:
        first = self.receive("source-customer-affirmed-units", "是的")
        agent = ScriptedConversationAgent(
            [
                {
                    "action": ConversationAction.ASK_INFORMATION,
                    "candidates": (
                        ("weight_unit", "g"),
                        ("drawing_unit", "mm"),
                    ),
                    "customer_confirmed_fields": (
                        "weight_unit",
                        "drawing_unit",
                    ),
                    "questions": ("请补充期望交期。",),
                    "draft": "已确认重量单位为 g、图纸尺寸单位为 mm。请补充期望交期。",
                    "send_policy": SendPolicyDisposition.AUTO_SEND,
                },
            ]
        )
        worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=agent,
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-customer-affirmed-units",
        )

        completed = worker.run_once()

        self.assertIsNotNone(completed)
        conversation = self.workspace.view_conversation(first.conversation_id)
        by_field = {
            requirement.field: requirement
            for requirement in conversation.requirements
        }
        self.assertEqual(
            conversation.responses[-1].action,
            TrialAgentAction.REQUEST_INFORMATION,
        )
        self.assertEqual(by_field["weight_unit"].current_value, "g")
        self.assertTrue(by_field["weight_unit"].current_value_confirmed)
        self.assertEqual(by_field["drawing_unit"].current_value, "mm")
        self.assertTrue(by_field["drawing_unit"].current_value_confirmed)

    def test_routine_run_auto_confirms_conflict_free_candidates(self) -> None:
        first = self.receive("source-001", "资料齐全")
        fields = (
            ("part_name_or_use", "定位块"),
            ("material", "6061铝合金"),
            ("quantity", "100"),
            ("tolerance", "±0.05mm"),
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
            ]
        )
        operations = TrialOwnerOperations(
            workspace=self.workspace,
            inquiries=self.inquiries,
            clock=self.clock,
            owner_actor_id="owner-001",
            quote_delivery_actor_id="trial-quote-delivery",
        )
        worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=agent,
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-001",
            routine_auto_confirmer=operations.auto_confirm_ready_candidates,
        )
        worker.run_once()
        conversation = self.workspace.view_conversation(first.conversation_id)
        self.assertTrue(
            all(
                requirement.current_value_confirmed
                for requirement in conversation.requirements
                if requirement.current_value is not None
            )
        )
        assert conversation.inquiry_id is not None
        inquiry = self.inquiries.get(conversation.inquiry_id)
        self.assertEqual(inquiry.status, InquiryStatus.READY_FOR_ASSESSMENT)

    def test_information_request_auto_confirms_other_conflict_free_values(
        self,
    ) -> None:
        first = self.receive("source-handoff-auto-confirm", "100个，15天左右交付")
        fields = (
            ("part_name_or_use", "Ocular Lens Casing"),
            ("material", "6061 Alloy"),
            ("quantity", "100"),
            ("tolerance", "H12; h12; IT12/2"),
            ("requested_delivery_date", "15天左右"),
        )
        operations = TrialOwnerOperations(
            workspace=self.workspace,
            inquiries=self.inquiries,
            clock=self.clock,
            owner_actor_id="owner-001",
            quote_delivery_actor_id="trial-quote-delivery",
        )
        worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=ScriptedConversationAgent(
                [
                    {
                        "action": ConversationAction.ASK_INFORMATION,
                        "candidates": fields,
                        "questions": ("请补充 STEP 模型。",),
                        "draft": "现有资料已记录，请补充 STEP 模型。",
                        "send_policy": SendPolicyDisposition.AUTO_SEND,
                    }
                ]
            ),
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-handoff-auto-confirm",
            routine_auto_confirmer=operations.auto_confirm_ready_candidates,
        )

        worker.run_once()

        conversation = self.workspace.view_conversation(first.conversation_id)
        self.assertEqual(
            conversation.responses[-1].action,
            TrialAgentAction.REQUEST_INFORMATION,
        )
        self.assertTrue(
            all(
                requirement.current_value_confirmed
                for requirement in conversation.requirements
                if requirement.current_value is not None
            )
        )
        self.assertTrue(
            any(
                work.trigger is WorkTrigger.MANUFACTURING_INPUT_CHANGED
                and work.status is WorkStatus.PENDING
                for work in self.workspace.work_items_for_message(first.message_id)
            )
        )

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
        assert inquiry.quote_draft is not None
        self.assertEqual(inquiry.quote_draft.note, "测试报价")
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
        with self.assertRaises(TrialIdempotencyConflict):
            operations.submit_manual_quote(
                conversation_id=conversation.id,
                total_minor=128_800,
                currency="CNY",
                valid_days=7,
                note="同一命令却换了报价说明",
                expected_version=quote_input_version,
                command_id="manual-quote-001",
            )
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

    def test_resolved_drawing_material_is_applied_before_quote_assessment(self) -> None:
        attachment = ArchivedAttachmentRef(
            id="attachment-material-review",
            filename="drawing.pdf",
            media_type="application/pdf",
            size_bytes=100,
            sha256="b" * 64,
            storage_key="accepted/attachment-material-review",
        )
        candidate = DrawingReviewCandidateSnapshot(
            id="candidate-material-6061",
            value="6061-T6",
            confidence=0.81,
        )
        review = DrawingReviewItemSnapshot(
            id="review-material-quote",
            review_type=DrawingReviewType.CONFLICT,
            code="drawing_fact_conflict",
            severity="blocker",
            affected_field="material",
            candidates=(candidate,),
        )
        analysis = DrawingAnalysisSnapshot(
            attachment_id=attachment.id,
            attachment_sha256=attachment.sha256,
            disposition="review_required",
            facts=(),
            blocker_codes=("drawing_fact_conflict:material",),
            parser_version="fixture-v3",
            review_items=(review,),
        )
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-drawing-material",
                customer_ref="trial-customer",
                redacted_text="其余要求如下，请按图报价。",
                received_at=self.clock(),
                attachments=(attachment,),
                drawing_analyses=(analysis,),
            )
        )
        text_fields = (
            ("part_name_or_use", "定位块"),
            ("quantity", "100"),
            ("tolerance", "±0.02mm"),
            ("surface_treatment", "本色阳极氧化"),
            ("requested_delivery_date", "2026-08-01"),
        )
        agent = ScriptedConversationAgent(
            [
                {
                    "action": ConversationAction.NO_REPLY,
                    "candidates": text_fields,
                    "questions": (),
                    "draft": None,
                    "send_policy": SendPolicyDisposition.SUPPRESSED,
                }
            ]
        )
        TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=agent,
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-001",
        ).run_once()
        conversation = self.workspace.view_conversation(receipt.conversation_id)
        assert conversation.inquiry_id is not None
        operations = TrialOwnerOperations(
            workspace=self.workspace,
            inquiries=self.inquiries,
            clock=self.clock,
            owner_actor_id="owner-001",
            quote_delivery_actor_id="trial-quote-delivery",
        )
        inquiry = self.inquiries.get(conversation.inquiry_id)
        for index, (field, value) in enumerate(text_fields):
            inquiry = operations.confirm_candidate(
                conversation_id=conversation.id,
                field=field,
                value=value,
                expected_version=inquiry.version,
                command_id=f"confirm-drawing-quote-{index}",
            )

        with self.assertRaisesRegex(TrialFlowError, "drawing review"):
            operations.submit_manual_quote(
                conversation_id=conversation.id,
                total_minor=128_800,
                currency="CNY",
                valid_days=7,
                note="",
                expected_version=inquiry.version,
                command_id="quote-before-drawing-review",
            )

        self.workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="choose-drawing-material",
                message_id=receipt.message_id,
                review_item_id=review.id,
                action=DrawingReviewDecisionAction.CHOOSE,
                candidate_id=candidate.id,
                decided_by="owner-001",
                decided_at=self.clock(),
            )
        )
        quoted = operations.submit_manual_quote(
            conversation_id=conversation.id,
            total_minor=128_800,
            currency="CNY",
            valid_days=7,
            note="",
            expected_version=inquiry.version,
            command_id="quote-after-drawing-review",
        )
        repeated = operations.submit_manual_quote(
            conversation_id=conversation.id,
            total_minor=128_800,
            currency="CNY",
            valid_days=7,
            note="",
            expected_version=inquiry.version,
            command_id="quote-after-drawing-review",
        )

        self.assertEqual(quoted.status, InquiryStatus.QUOTE_REVIEW_PENDING)
        self.assertEqual(quoted.requirements.material, "6061-T6")
        self.assertEqual(repeated, quoted)

    def test_worker_does_not_publish_after_its_frozen_drawing_revision_is_replaced(
        self,
    ) -> None:
        attachment = ArchivedAttachmentRef(
            id="attachment-stale-run",
            filename="drawing.pdf",
            media_type="application/pdf",
            size_bytes=100,
            sha256="a" * 64,
            storage_key="accepted/attachment-stale-run",
        )
        first = DrawingAnalysisSnapshot(
            attachment_id=attachment.id,
            attachment_sha256=attachment.sha256,
            disposition="analyzed",
            facts=(
                DrawingFactSnapshot(
                    kind="material",
                    value="6061-T6",
                    confidence=0.99,
                    evidence_ref=f"drawing:{attachment.sha256}:page:1:line:3",
                    requires_owner_confirmation=False,
                ),
            ),
            blocker_codes=(),
            parser_version="fixture-v1",
        )
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-stale-run-v1",
                customer_ref="trial-customer",
                redacted_text="Please quote this drawing.",
                received_at=self.clock(),
                attachments=(attachment,),
                drawing_analyses=(first,),
            )
        )
        first_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[0]
        agent = BlockingConversationAgent(
            [{"questions": (), "draft": "The material is 6061-T6."}]
        )
        worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=agent,
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-stale-revision",
        )
        results = []
        thread = Thread(target=lambda: results.append(worker.run_once()), daemon=True)
        thread.start()
        self.assertTrue(agent.entered.wait(timeout=1))
        assert agent.blocked_turn is not None
        self.assertEqual(
            agent.blocked_turn.drawing_analyses[0].facts[0].value,
            "6061-T6",
        )
        second = replace(
            first,
            facts=(replace(first.facts[0], value="7075-T6"),),
            parser_version="fixture-v2",
        )
        second_work = self.workspace.settle_drawing_reanalysis(
            SettleDrawingReanalysis(
                command_id="settle-stale-run-v2",
                message_id=receipt.message_id,
                source_task_id="drawing-task-stale-run-v2",
                source_report_id="drawing-report-stale-run-v2",
                expected_active_revision_id=first_revision.id,
                analyses=(second,),
                versions=DrawingAnalysisRevisionVersions(
                    analyzer="analyzer-v2",
                    model="vision-v2",
                    prompt="prompt-v2",
                    verifier="verifier-v2",
                    policy="policy-v2",
                ),
                recorded_at=self.clock(),
            )
        )
        agent.release.set()
        thread.join(timeout=2)

        self.assertFalse(thread.is_alive())
        self.assertEqual(results[0].status, "failed")
        self.assertEqual(
            self.workspace.view_conversation(receipt.conversation_id).responses,
            (),
        )
        self.assertEqual(
            self.workspace.work_items_for_message(receipt.message_id)[-1].id,
            second_work.id,
        )
        self.assertEqual(
            self.workspace.work_items_for_message(receipt.message_id)[-1].status,
            WorkStatus.PENDING,
        )

    def test_claimed_drawing_followup_does_not_reply_after_a_new_customer_message(
        self,
    ) -> None:
        attachment = ArchivedAttachmentRef(
            id="attachment-superseded-followup",
            filename="drawing.pdf",
            media_type="application/pdf",
            size_bytes=100,
            sha256="f" * 64,
            storage_key="accepted/attachment-superseded-followup",
        )
        review = DrawingReviewItemSnapshot(
            id="review-superseded-followup",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_low_confidence",
            severity="warning",
            affected_field="material",
            candidates=(
                DrawingReviewCandidateSnapshot(
                    id="candidate-superseded-followup",
                    value="6061-T6",
                    confidence=0.82,
                ),
            ),
        )
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-superseded-followup",
                customer_ref="trial-customer",
                redacted_text="Please quote this drawing.",
                received_at=self.clock(),
                attachments=(attachment,),
                drawing_analyses=(
                    DrawingAnalysisSnapshot(
                        attachment_id=attachment.id,
                        attachment_sha256=attachment.sha256,
                        disposition="review_required",
                        facts=(),
                        blocker_codes=(),
                        parser_version="fixture-v1",
                        review_items=(review,),
                    ),
                ),
            )
        )
        TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=ScriptedConversationAgent(
                [{"action": ConversationAction.NO_REPLY, "questions": (), "draft": None}]
            ),
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-initial-drawing",
        ).run_once()
        baseline_responses = self.workspace.view_conversation(
            receipt.conversation_id
        ).responses
        self.workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="choose-superseded-followup",
                message_id=receipt.message_id,
                review_item_id=review.id,
                action=DrawingReviewDecisionAction.CHOOSE,
                candidate_id=review.candidates[0].id,
                decided_by="owner-001",
                decided_at=self.clock(),
            )
        )
        agent = BlockingConversationAgent(
            [{"action": ConversationAction.NO_REPLY, "questions": (), "draft": None}]
        )
        worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=agent,
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-claimed-followup",
        )
        results = []
        thread = Thread(target=lambda: results.append(worker.run_once()), daemon=True)
        thread.start()
        self.assertTrue(agent.entered.wait(timeout=1))

        latest = self.receive(
            "source-after-claimed-followup",
            "The delivery date is flexible.",
        )
        agent.release.set()
        thread.join(timeout=2)

        self.assertFalse(thread.is_alive())
        self.assertEqual(results[0].status, "failed")
        conversation = self.workspace.view_conversation(receipt.conversation_id)
        self.assertEqual(conversation.responses, baseline_responses)
        latest_work = self.workspace.work_items_for_message(latest.message_id)[0]
        self.assertEqual(latest_work.status, WorkStatus.PENDING)
        followup = self.workspace.work_items_for_message(receipt.message_id)[-1]
        self.assertEqual(followup.status, WorkStatus.CANCELLED)

    def test_worker_does_not_publish_after_owner_supersedes_a_frozen_decision(
        self,
    ) -> None:
        attachment = ArchivedAttachmentRef(
            id="attachment-stale-decision",
            filename="drawing.pdf",
            media_type="application/pdf",
            size_bytes=100,
            sha256="b" * 64,
            storage_key="accepted/attachment-stale-decision",
        )
        review = DrawingReviewItemSnapshot(
            id="review-stale-material",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_requires_review",
            severity="warning",
            affected_field="material",
            candidates=(
                DrawingReviewCandidateSnapshot(
                    id="candidate-stale-material",
                    value="6061-T6",
                    confidence=0.82,
                ),
            ),
        )
        analysis = DrawingAnalysisSnapshot(
            attachment_id=attachment.id,
            attachment_sha256=attachment.sha256,
            disposition="review_required",
            facts=(),
            blocker_codes=(),
            parser_version="fixture-v1",
            review_items=(review,),
        )
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-stale-decision",
                customer_ref="trial-customer",
                redacted_text="Please quote this drawing.",
                received_at=self.clock(),
                attachments=(attachment,),
                drawing_analyses=(analysis,),
            )
        )
        revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[0]
        first_decision = self.workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="choose-stale-material",
                message_id=receipt.message_id,
                review_item_id=review.id,
                action=DrawingReviewDecisionAction.CHOOSE,
                candidate_id=review.candidates[0].id,
                decided_by="owner-001",
                decided_at=self.clock(),
                expected_analysis_revision_id=revision.id,
            )
        )
        agent = BlockingConversationAgent(
            [{"questions": (), "draft": "The material is 6061-T6."}]
        )
        worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=agent,
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-stale-decision",
        )
        results = []
        thread = Thread(target=lambda: results.append(worker.run_once()), daemon=True)
        thread.start()
        self.assertTrue(agent.entered.wait(timeout=1))
        assert agent.blocked_turn is not None
        self.assertEqual(
            agent.blocked_turn.drawing_analyses[0].applied_decision_ids,
            (first_decision.id,),
        )
        self.workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="replace-stale-material",
                message_id=receipt.message_id,
                review_item_id=review.id,
                action=DrawingReviewDecisionAction.MANUAL_VALUE,
                manual_value="7075-T6",
                decided_by="owner-001",
                decided_at=self.clock(),
                expected_analysis_revision_id=revision.id,
            )
        )
        agent.release.set()
        thread.join(timeout=2)

        self.assertFalse(thread.is_alive())
        self.assertEqual(results[0].status, "failed")
        self.assertEqual(
            self.workspace.view_conversation(receipt.conversation_id).responses,
            (),
        )
        pending = tuple(
            item
            for item in self.workspace.work_items_for_message(receipt.message_id)
            if item.status is WorkStatus.PENDING
        )
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].analysis_revision_id, revision.id)

    def test_unable_drawing_review_can_fall_back_to_owner_manual_quote(self) -> None:
        attachment = ArchivedAttachmentRef(
            id="attachment-unable-thread",
            filename="drawing.pdf",
            media_type="application/pdf",
            size_bytes=100,
            sha256="c" * 64,
            storage_key="accepted/attachment-unable-thread",
        )
        review = DrawingReviewItemSnapshot(
            id="review-unable-thread",
            review_type=DrawingReviewType.UNCERTAIN,
            code="critical_visual_recheck_inconclusive",
            severity="blocker",
            affected_field="thread",
        )
        analysis = DrawingAnalysisSnapshot(
            attachment_id=attachment.id,
            attachment_sha256=attachment.sha256,
            disposition="review_required",
            facts=(),
            blocker_codes=("critical_visual_recheck_inconclusive",),
            parser_version="fixture-v3",
            review_items=(review,),
        )
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-unable-thread",
                customer_ref="trial-customer",
                redacted_text="图纸螺纹看不清，其余要求完整。",
                received_at=self.clock(),
                attachments=(attachment,),
                drawing_analyses=(analysis,),
            )
        )
        fields = (
            ("part_name_or_use", "定位块"),
            ("material", "6061-T6"),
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
                    "send_policy": SendPolicyDisposition.SUPPRESSED,
                }
            ]
        )
        TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=agent,
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-unable-thread",
        ).run_once()
        conversation = self.workspace.view_conversation(receipt.conversation_id)
        assert conversation.inquiry_id is not None
        operations = TrialOwnerOperations(
            workspace=self.workspace,
            inquiries=self.inquiries,
            clock=self.clock,
            owner_actor_id="owner-001",
            quote_delivery_actor_id="trial-quote-delivery",
        )
        inquiry = self.inquiries.get(conversation.inquiry_id)
        for index, (field, value) in enumerate(fields):
            inquiry = operations.confirm_candidate(
                conversation_id=conversation.id,
                field=field,
                value=value,
                expected_version=inquiry.version,
                command_id=f"confirm-unable-quote-{index}",
            )
        first_decision = self.workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="unable-thread",
                message_id=receipt.message_id,
                review_item_id=review.id,
                action=DrawingReviewDecisionAction.UNABLE_TO_DETERMINE,
                decided_by="owner-001",
                decided_at=self.clock(),
            )
        )
        decision = self.workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="unable-thread-again",
                message_id=receipt.message_id,
                review_item_id=review.id,
                action=DrawingReviewDecisionAction.UNABLE_TO_DETERMINE,
                decided_by="owner-001",
                decided_at=self.clock(),
            )
        )
        manual_quote_task, superseded_manual_quote_task = (
            self.workspace.list_owner_tasks()
        )
        self.assertEqual(manual_quote_task.status.value, "open")
        self.assertEqual(superseded_manual_quote_task.status.value, "resolved")
        runs_before = self.workspace.list_runs()
        responses_before = self.workspace.view_conversation(conversation.id).responses

        quoted = operations.submit_manual_quote(
            conversation_id=conversation.id,
            total_minor=138_800,
            currency="CNY",
            valid_days=7,
            note="老板依据线下工艺经验报价",
            expected_version=inquiry.version,
            command_id="manual-quote-unable-thread",
        )

        self.assertEqual(quoted.status, InquiryStatus.QUOTE_REVIEW_PENDING)
        self.assertEqual(quoted.requirements.material, "6061-T6")
        assert quoted.quote_draft is not None
        basis = self.workspace.drawing_quote_basis_for(
            quoted.id,
            quoted.quote_draft.version,
        )
        assert basis is not None
        self.assertEqual(basis.decision_ids, (decision.id,))
        self.assertEqual(
            self.workspace.drawing_review_decisions_for_message(receipt.message_id),
            (first_decision, decision),
        )
        self.assertEqual(self.workspace.list_runs(), runs_before)
        self.assertEqual(
            self.workspace.view_conversation(conversation.id).responses,
            responses_before,
        )
        resolved_manual_quote_task, historical_manual_quote_task = (
            self.workspace.list_owner_tasks()
        )
        self.assertEqual(resolved_manual_quote_task.id, manual_quote_task.id)
        self.assertEqual(resolved_manual_quote_task.status.value, "resolved")
        self.assertEqual(historical_manual_quote_task.status.value, "resolved")
        repeated = operations.submit_manual_quote(
            conversation_id=conversation.id,
            total_minor=138_800,
            currency="CNY",
            valid_days=7,
            note="老板依据线下工艺经验报价",
            expected_version=inquiry.version,
            command_id="manual-quote-unable-thread",
        )
        self.assertEqual(repeated, quoted)
        resolved_events = tuple(
            event
            for event in self.event_store.read_all()
            if event.kind == "owner_task_resolved"
        )
        self.assertEqual(len(resolved_events), 2)

    def test_quote_approval_rejects_a_new_pending_drawing_revision(self) -> None:
        conversation, inquiry, operations, _, _ = self._prepare_thread_quote()
        assert inquiry.quote_draft is not None
        basis = self.workspace.drawing_quote_basis_for(
            inquiry.id,
            inquiry.quote_draft.version,
        )
        self.assertIsNotNone(basis)

        replacement = ArchivedAttachmentRef(
            id="attachment-revision-b",
            filename="revision-b.pdf",
            media_type="application/pdf",
            size_bytes=120,
            sha256="d" * 64,
            storage_key="accepted/attachment-revision-b",
        )
        self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-revision-b",
                customer_ref="trial-customer",
                redacted_text="请改用 B 版图纸。",
                received_at=self.clock(),
                attachments=(replacement,),
                pending_drawing_analysis_task_id="drawing-task-revision-b",
            )
        )

        with self.assertRaisesRegex(TrialFlowError, "requote|required before approval"):
            operations.approve_quote(
                conversation_id=conversation.id,
                owner_task_id=authoritative_owner_task_id(inquiry, "quote_review"),
                expected_version=inquiry.version,
                command_id="approve-stale-revision",
                note="不应批准旧图报价",
            )

        self.assertEqual(
            self.inquiries.get(inquiry.id).status,
            InquiryStatus.QUOTE_REVIEW_PENDING,
        )

    def test_quote_approval_rejects_a_superseding_quote_fact_decision(self) -> None:
        conversation, inquiry, operations, message_id, review_id = (
            self._prepare_thread_quote()
        )
        self.workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="replace-thread-after-quote",
                message_id=message_id,
                review_item_id=review_id,
                action=DrawingReviewDecisionAction.MANUAL_VALUE,
                manual_value="M8×1.25-6H",
                decided_by="owner-001",
                decided_at=self.clock(),
            )
        )

        with self.assertRaisesRegex(TrialFlowError, "requote|required before approval"):
            operations.approve_quote(
                conversation_id=conversation.id,
                owner_task_id=authoritative_owner_task_id(inquiry, "quote_review"),
                expected_version=inquiry.version,
                command_id="approve-superseded-thread",
                note="不应批准旧螺纹报价",
            )

        self.assertEqual(
            self.inquiries.get(inquiry.id).status,
            InquiryStatus.QUOTE_REVIEW_PENDING,
        )

    def test_stale_material_basis_can_be_requoted_and_approved_as_version_two(
        self,
    ) -> None:
        conversation, first_quote, operations, message_id, review_id = (
            self._prepare_thread_quote(
                review_field="material",
                review_candidate_id="candidate-material-6061",
                review_candidate_value="6061-T6",
                review_item_id="review-material-quote",
            )
        )
        assert first_quote.quote_draft is not None
        first_basis = self.workspace.drawing_quote_basis_for(
            first_quote.id,
            first_quote.quote_draft.version,
        )
        assert first_basis is not None
        revised_decision = self.workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="replace-material-after-quote",
                message_id=message_id,
                review_item_id=review_id,
                action=DrawingReviewDecisionAction.MANUAL_VALUE,
                manual_value="7075-T6",
                decided_by="owner-001",
                decided_at=self.clock(),
            )
        )
        revision_message = self.receive(
            "source-material-revision",
            "The material is revised to 7075-T6.",
        )
        TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=ScriptedConversationAgent(
                [
                    {
                        "action": ConversationAction.NO_REPLY,
                        "candidates": (("material", "7075-T6"),),
                        "questions": (),
                        "draft": None,
                        "send_policy": SendPolicyDisposition.SUPPRESSED,
                    }
                ]
            ),
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-material-revision",
        ).run_once()

        revised_requirements = operations.confirm_candidate(
            conversation_id=conversation.id,
            field="material",
            value="7075-T6",
            source_message_id=revision_message.message_id,
            expected_version=first_quote.version,
            command_id="confirm-revised-material",
        )

        self.assertEqual(revised_requirements.status, InquiryStatus.READY_FOR_ASSESSMENT)
        assert revised_requirements.requirements is not None
        self.assertEqual(revised_requirements.requirements.material, "7075-T6")
        self.assertEqual(
            tuple(item.version for item in revised_requirements.quote_history),
            (1,),
        )
        self.assertEqual(
            revised_requirements.reviews[-1].decision,
            ReviewDecision.REJECTED,
        )

        second_quote = operations.submit_manual_quote(
            conversation_id=conversation.id,
            total_minor=148_800,
            currency="CNY",
            valid_days=7,
            note="requoted for revised material",
            expected_version=revised_requirements.version,
            command_id="quote-revised-material",
        )
        assert second_quote.quote_draft is not None
        self.assertEqual(second_quote.quote_draft.version, 2)
        self.assertEqual(
            tuple(item.version for item in second_quote.quote_history),
            (1, 2),
        )
        second_basis = self.workspace.drawing_quote_basis_for(
            second_quote.id,
            second_quote.quote_draft.version,
        )
        assert second_basis is not None
        self.assertNotEqual(second_basis.id, first_basis.id)
        self.assertEqual(second_basis.decision_ids, (revised_decision.id,))

        approved = operations.approve_quote(
            conversation_id=conversation.id,
            owner_task_id=authoritative_owner_task_id(second_quote, "quote_review"),
            expected_version=second_quote.version,
            command_id="approve-revised-material",
            note="approved revised material quote",
        )

        self.assertEqual(approved.status, InquiryStatus.SIMULATED_QUOTE_PRESENTED)
        self.assertEqual(approved.formal_quote_version, 2)

    def test_basis_validation_is_not_quote_approval_after_stale_domain_version(
        self,
    ) -> None:
        conversation, inquiry, operations, _, _ = self._prepare_thread_quote()
        assert inquiry.quote_draft is not None
        owner_task_id = authoritative_owner_task_id(inquiry, "quote_review")

        with self.assertRaises(TrialCommandRejected):
            operations.approve_quote(
                conversation_id=conversation.id,
                owner_task_id=owner_task_id,
                expected_version=inquiry.version + 100,
                command_id="approve-with-stale-domain-version",
                note="must not approve",
            )

        first_validation = self.workspace.drawing_quote_basis_validation_for(
            inquiry.id,
            inquiry.quote_draft.version,
        )
        assert first_validation is not None
        still_pending = self.inquiries.get(inquiry.id)
        self.assertEqual(still_pending.status, InquiryStatus.QUOTE_REVIEW_PENDING)
        self.assertIsNone(still_pending.formal_quote)

        approved = operations.approve_quote(
            conversation_id=conversation.id,
            owner_task_id=owner_task_id,
            expected_version=still_pending.version,
            command_id="approve-after-fresh-domain-read",
            note="approve after reread",
        )

        second_validation = self.workspace.drawing_quote_basis_validation_for(
            inquiry.id,
            inquiry.quote_draft.version,
        )
        assert second_validation is not None
        self.assertNotEqual(second_validation.id, first_validation.id)
        self.assertEqual(approved.status, InquiryStatus.SIMULATED_QUOTE_PRESENTED)

    def test_new_drawing_between_review_and_presentation_revokes_unsent_quote(
        self,
    ) -> None:
        conversation, inquiry, operations, _, _ = self._prepare_thread_quote()
        replacement = ArchivedAttachmentRef(
            id="attachment-presentation-race",
            filename="revision-during-approval.pdf",
            media_type="application/pdf",
            size_bytes=130,
            sha256="e" * 64,
            storage_key="accepted/attachment-presentation-race",
        )
        original_execute = self.inquiries.execute
        injected = False

        def execute_with_drawing_revision(command, **kwargs):  # type: ignore[no-untyped-def]
            nonlocal injected
            result = original_execute(command, **kwargs)
            if (
                not injected
                and isinstance(command, DecideQuoteReview)
                and command.decision is ReviewDecision.APPROVED
            ):
                injected = True
                self.workspace.receive_customer_message(
                    ReceiveCustomerMessage(
                        source_message_id="source-presentation-race",
                        customer_ref="trial-customer",
                        redacted_text="审批期间补充了新版图纸。",
                        received_at=self.clock(),
                        attachments=(replacement,),
                        pending_drawing_analysis_task_id="drawing-task-presentation-race",
                    )
                )
            return result

        self.inquiries.execute = execute_with_drawing_revision  # type: ignore[method-assign]
        try:
            with self.assertRaisesRegex(
                TrialFlowError,
                "drawing changed before presentation|requote required",
            ):
                operations.approve_quote(
                    conversation_id=conversation.id,
                    owner_task_id=authoritative_owner_task_id(
                        inquiry,
                        "quote_review",
                    ),
                    expected_version=inquiry.version,
                    command_id="approve-presentation-race",
                    note="不能发送旧依据报价",
                )
        finally:
            self.inquiries.execute = original_execute  # type: ignore[method-assign]

        current = self.inquiries.get(inquiry.id)
        self.assertEqual(current.status, InquiryStatus.READY_FOR_ASSESSMENT)
        self.assertIsNone(current.formal_quote)
        self.assertIsNone(current.formal_quote_version)
        self.assertIsNone(current.simulated_quote_version)
        self.assertEqual(
            tuple(review.decision for review in current.reviews[-2:]),
            (ReviewDecision.APPROVED, ReviewDecision.REJECTED),
        )

    def test_presentation_serializes_final_basis_cas_against_new_drawing(
        self,
    ) -> None:
        conversation, inquiry, operations, _, _ = self._prepare_thread_quote()
        replacement = ArchivedAttachmentRef(
            id="attachment-after-presentation-permit",
            filename="revision-after-presentation-permit.pdf",
            media_type="application/pdf",
            size_bytes=140,
            sha256="f" * 64,
            storage_key="accepted/attachment-after-presentation-permit",
        )
        original_execute = self.inquiries.execute
        writer_attempted = Event()
        writer_finished = Event()
        writer_finished_during_presentation = False
        writer: Thread | None = None

        def append_revision() -> None:
            writer_attempted.set()
            self.workspace.receive_customer_message(
                ReceiveCustomerMessage(
                    source_message_id="source-after-presentation-permit",
                    customer_ref="trial-customer",
                    redacted_text="报价呈现临界区之后上传新版图纸。",
                    received_at=self.clock(),
                    attachments=(replacement,),
                    pending_drawing_analysis_task_id=(
                        "drawing-task-after-presentation-permit"
                    ),
                )
            )
            writer_finished.set()

        def execute_with_concurrent_revision(command, **kwargs):  # type: ignore[no-untyped-def]
            nonlocal writer, writer_finished_during_presentation
            if isinstance(command, PresentSimulatedQuote):
                writer = Thread(target=append_revision, daemon=True)
                writer.start()
                self.assertTrue(writer_attempted.wait(timeout=1))
                writer_finished_during_presentation = writer_finished.wait(
                    timeout=0.2
                )
            return original_execute(command, **kwargs)

        self.inquiries.execute = execute_with_concurrent_revision  # type: ignore[method-assign]
        try:
            approved = operations.approve_quote(
                conversation_id=conversation.id,
                owner_task_id=authoritative_owner_task_id(
                    inquiry,
                    "quote_review",
                ),
                expected_version=inquiry.version,
                command_id="approve-with-serialized-presentation",
                note="最终依据与呈现必须串行",
            )
        finally:
            self.inquiries.execute = original_execute  # type: ignore[method-assign]

        assert writer is not None
        writer.join(timeout=1)
        self.assertFalse(writer.is_alive())
        self.assertFalse(writer_finished_during_presentation)
        self.assertTrue(writer_finished.is_set())
        self.assertEqual(approved.status, InquiryStatus.SIMULATED_QUOTE_PRESENTED)

    def test_approved_unsent_quote_can_retry_presentation(self) -> None:
        conversation, inquiry, operations, _, _ = self._prepare_thread_quote()
        original_execute = self.inquiries.execute
        presentation_failed = False

        def fail_first_presentation(command, **kwargs):  # type: ignore[no-untyped-def]
            nonlocal presentation_failed
            if isinstance(command, PresentSimulatedQuote) and not presentation_failed:
                presentation_failed = True
                raise RuntimeError("simulated delivery interruption")
            return original_execute(command, **kwargs)

        self.inquiries.execute = fail_first_presentation  # type: ignore[method-assign]
        try:
            with self.assertRaisesRegex(RuntimeError, "delivery interruption"):
                operations.approve_quote(
                    conversation_id=conversation.id,
                    owner_task_id=authoritative_owner_task_id(
                        inquiry,
                        "quote_review",
                    ),
                    expected_version=inquiry.version,
                    command_id="approve-before-delivery-interruption",
                    note="approved once",
                )
        finally:
            self.inquiries.execute = original_execute  # type: ignore[method-assign]

        approved_unsent = self.inquiries.get(inquiry.id)
        self.assertEqual(approved_unsent.status, InquiryStatus.QUOTE_APPROVED)
        self.assertIsNone(approved_unsent.simulated_quote_version)
        owner_snapshot = TrialPresenter(
            workspace=self.workspace,
            inquiries=self.inquiries,
            clock=self.clock,
        ).snapshot(conversation_id=conversation.id)
        recovery_task = next(
            task
            for task in owner_snapshot["owner_tasks"]
            if task["kind"] == "quote_review" and task["state"] == "open"
        )
        self.assertEqual(recovery_task["title"], "重试发送已批准报价")

        recovered = operations.approve_quote(
            conversation_id=conversation.id,
            owner_task_id=recovery_task["id"],
            expected_version=approved_unsent.version,
            command_id="retry-approved-unsent-quote",
            note="resume presentation only",
        )

        self.assertEqual(recovered.status, InquiryStatus.SIMULATED_QUOTE_PRESENTED)
        self.assertEqual(recovered.simulated_quote_version, 1)
        self.assertEqual(
            tuple(review.decision for review in recovered.reviews),
            (ReviewDecision.APPROVED,),
        )

    def test_stale_approved_unsent_quote_is_revoked_for_requote(self) -> None:
        conversation, inquiry, operations, _, _ = self._prepare_thread_quote()
        original_execute = self.inquiries.execute
        presentation_failed = False

        def fail_first_presentation(command, **kwargs):  # type: ignore[no-untyped-def]
            nonlocal presentation_failed
            if isinstance(command, PresentSimulatedQuote) and not presentation_failed:
                presentation_failed = True
                raise RuntimeError("simulated delivery interruption")
            return original_execute(command, **kwargs)

        self.inquiries.execute = fail_first_presentation  # type: ignore[method-assign]
        try:
            with self.assertRaises(RuntimeError):
                operations.approve_quote(
                    conversation_id=conversation.id,
                    owner_task_id=authoritative_owner_task_id(
                        inquiry,
                        "quote_review",
                    ),
                    expected_version=inquiry.version,
                    command_id="approve-before-stale-recovery",
                    note="approved before delivery failed",
                )
        finally:
            self.inquiries.execute = original_execute  # type: ignore[method-assign]

        replacement = ArchivedAttachmentRef(
            id="attachment-before-recovery",
            filename="revision-before-recovery.pdf",
            media_type="application/pdf",
            size_bytes=150,
            sha256="1" * 64,
            storage_key="accepted/attachment-before-recovery",
        )
        self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-before-recovery",
                customer_ref="trial-customer",
                redacted_text="发送失败后补充了新版图纸。",
                received_at=self.clock(),
                attachments=(replacement,),
                pending_drawing_analysis_task_id="drawing-task-before-recovery",
            )
        )
        approved_unsent = self.inquiries.get(inquiry.id)

        with self.assertRaisesRegex(TrialFlowError, "requote required"):
            operations.approve_quote(
                conversation_id=conversation.id,
                owner_task_id=authoritative_owner_task_id(
                    approved_unsent,
                    "quote_review",
                ),
                expected_version=approved_unsent.version,
                command_id="recover-after-drawing-changed",
                note="must revoke stale approval",
            )

        revoked = self.inquiries.get(inquiry.id)
        self.assertEqual(revoked.status, InquiryStatus.READY_FOR_ASSESSMENT)
        self.assertIsNone(revoked.formal_quote)
        self.assertIsNone(revoked.formal_quote_version)
        self.assertEqual(revoked.reviews[-1].decision, ReviewDecision.REJECTED)

    def _prepare_thread_quote(
        self,
        *,
        review_field: str = "thread",
        review_candidate_id: str = "candidate-thread-m6",
        review_candidate_value: str = "M6×1-6H",
        review_item_id: str = "review-thread-quote",
    ) -> tuple[TrialConversationView, InquiryView, TrialOwnerOperations, str, str]:
        attachment = ArchivedAttachmentRef(
            id="attachment-thread-quote",
            filename="thread-drawing.pdf",
            media_type="application/pdf",
            size_bytes=100,
            sha256="a" * 64,
            storage_key="accepted/attachment-thread-quote",
        )
        candidate = DrawingReviewCandidateSnapshot(
            id=review_candidate_id,
            value=review_candidate_value,
            confidence=0.82,
        )
        review = DrawingReviewItemSnapshot(
            id=review_item_id,
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_scope_uncertain",
            severity="blocker",
            affected_field=review_field,
            candidates=(candidate,),
        )
        analysis = DrawingAnalysisSnapshot(
            attachment_id=attachment.id,
            attachment_sha256=attachment.sha256,
            disposition="review_required",
            facts=(),
            blocker_codes=("drawing_fact_scope_uncertain",),
            parser_version="fixture-v3",
            review_items=(review,),
        )
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-thread-quote",
                customer_ref="trial-customer",
                redacted_text="请按图报价。",
                received_at=self.clock(),
                attachments=(attachment,),
                drawing_analyses=(analysis,),
            )
        )
        fields = (
            ("part_name_or_use", "定位块"),
            ("material", "6061-T6"),
            ("quantity", "100"),
            ("tolerance", "±0.02mm"),
            ("surface_treatment", "本色阳极氧化"),
            ("requested_delivery_date", "2026-08-01"),
        )
        TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=ScriptedConversationAgent(
                [
                    {
                        "action": ConversationAction.NO_REPLY,
                        "candidates": fields,
                        "questions": (),
                        "draft": None,
                        "send_policy": SendPolicyDisposition.SUPPRESSED,
                    }
                ]
            ),
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-thread-quote",
        ).run_once()
        conversation = self.workspace.view_conversation(receipt.conversation_id)
        assert conversation.inquiry_id is not None
        operations = TrialOwnerOperations(
            workspace=self.workspace,
            inquiries=self.inquiries,
            clock=self.clock,
            owner_actor_id="owner-001",
            quote_delivery_actor_id="trial-quote-delivery",
        )
        inquiry = self.inquiries.get(conversation.inquiry_id)
        for index, (field, value) in enumerate(fields):
            inquiry = operations.confirm_candidate(
                conversation_id=conversation.id,
                field=field,
                value=value,
                expected_version=inquiry.version,
                command_id=f"confirm-thread-quote-{index}",
            )
        self.workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="choose-thread-before-quote",
                message_id=receipt.message_id,
                review_item_id=review.id,
                action=DrawingReviewDecisionAction.CHOOSE,
                candidate_id=candidate.id,
                decided_by="owner-001",
                decided_at=self.clock(),
            )
        )
        quoted = operations.submit_manual_quote(
            conversation_id=conversation.id,
            total_minor=128_800,
            currency="CNY",
            valid_days=7,
            note="",
            expected_version=inquiry.version,
            command_id="quote-thread-basis",
        )
        self.assertEqual(quoted.status, InquiryStatus.QUOTE_REVIEW_PENDING)
        return conversation, quoted, operations, receipt.message_id, review.id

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

    def test_replay_input_keeps_the_legacy_optional_positional_order(self) -> None:
        evaluation = ResponseEvaluation(
            id="evaluation-positional",
            response_id="response-positional",
            verdict=EvaluationVerdict.CORRECT,
            expected_action=None,
            expected_fields=(),
            expected_candidates=(),
            issue_tags=(),
            note="",
            evaluated_at=NOW,
        )

        replay_input = ReplayInput(
            "conversation-positional",
            "response-positional",
            (),
            (),
            evaluation,
            (),
            (),
            True,
            ("material",),
            2,
            False,
        )

        self.assertTrue(replay_input.drawing_processing)
        self.assertEqual(replay_input.guided_fields, ("material",))
        self.assertEqual(replay_input.price_negotiation_attempts, 2)
        self.assertFalse(replay_input.dry_run)
        self.assertIsNone(replay_input.drawing_message_id)

    def test_owner_decision_turns_a_frozen_review_into_effective_agent_fact(self) -> None:
        review = DrawingReviewItemSnapshot(
            id="review-material-001",
            review_type=DrawingReviewType.CONFLICT,
            code="drawing_fact_conflict",
            severity="blocker",
            affected_field="material",
            candidates=(
                DrawingReviewCandidateSnapshot(
                    id="candidate-6061",
                    value="6061-T6",
                    confidence=0.82,
                ),
            ),
        )
        snapshot = DrawingAnalysisSnapshot(
            attachment_id="attachment-001",
            attachment_sha256="a" * 64,
            disposition="review_required",
            facts=(),
            blocker_codes=("drawing_fact_conflict:material",),
            parser_version="fixture-v3",
            review_items=(review,),
        )
        decision = DrawingReviewDecision(
            id="decision-001",
            command_id="decision-command-001",
            message_id="message-001",
            review_item_id=review.id,
            action=DrawingReviewDecisionAction.CHOOSE,
            decided_by="owner-001",
            decided_at=NOW,
            candidate_id="candidate-6061",
            resolved_value="6061-T6",
        )

        context = _drawing_context_from_snapshot(
            snapshot,
            message_id="message-001",
            decisions=(decision,),
        )

        self.assertFalse(context.requires_owner_review)
        self.assertEqual(context.disposition, "analyzed")
        self.assertEqual(context.blocker_codes, ())
        self.assertEqual(context.facts[0].value, "6061-T6")
        self.assertEqual(context.facts[0].requirement_field, RequirementField.MATERIAL)
        self.assertFalse(context.facts[0].requires_owner_confirmation)

    def test_scoped_thread_decision_keeps_other_threads_and_scope(self) -> None:
        sha = "f" * 64
        review = DrawingReviewItemSnapshot(
            id="review-thread-m6",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_scope_uncertain",
            severity="blocker",
            affected_field="thread",
            candidates=(
                DrawingReviewCandidateSnapshot(
                    id="candidate-thread-m6",
                    value="M6×1-6H",
                    confidence=0.78,
                ),
            ),
        )
        snapshot = DrawingAnalysisSnapshot(
            attachment_id="attachment-thread",
            attachment_sha256=sha,
            disposition="review_required",
            facts=(
                DrawingFactSnapshot(
                    kind="thread",
                    value="M6×1-6H",
                    confidence=0.78,
                    evidence_ref=f"drawing:{sha}:page:1:line:10",
                    requires_owner_confirmation=True,
                ),
                DrawingFactSnapshot(
                    kind="thread",
                    value="M8×1.25-6H",
                    confidence=0.99,
                    evidence_ref=f"drawing:{sha}:page:1:line:11",
                    requires_owner_confirmation=False,
                    subject_label="left hole",
                ),
            ),
            blocker_codes=("drawing_fact_scope_uncertain",),
            parser_version="fixture-v3",
            review_items=(review,),
        )
        decision = DrawingReviewDecision(
            id="decision-thread-m6",
            command_id="command-thread-m6",
            message_id="message-thread",
            review_item_id=review.id,
            action=DrawingReviewDecisionAction.ASSIGN_SCOPE,
            decided_by="owner-001",
            decided_at=NOW,
            candidate_id="candidate-thread-m6",
            resolved_value="M6×1-6H",
            subject_ref="feature:right-top-hole",
        )

        context = _drawing_context_from_snapshot(
            snapshot,
            message_id="message-thread",
            decisions=(decision,),
        )

        self.assertEqual(
            {(fact.value, fact.subject_ref) for fact in context.facts},
            {
                ("M6×1-6H", "feature:right-top-hole"),
                ("M8×1.25-6H", None),
            },
        )
        self.assertEqual(
            {fact.subject_label for fact in context.facts if fact.subject_label},
            {"left hole"},
        )

    def test_accept_candidates_expands_every_subject_into_an_effective_fact(self) -> None:
        review = DrawingReviewItemSnapshot(
            id="review-thread-multiple",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_scope_uncertain",
            severity="blocker",
            affected_field="thread",
            candidates=(
                DrawingReviewCandidateSnapshot(
                    id="candidate-thread-m6",
                    value="M6×1-6H",
                    confidence=0.78,
                ),
                DrawingReviewCandidateSnapshot(
                    id="candidate-thread-m8",
                    value="M8×1.25-6H",
                    confidence=0.81,
                ),
            ),
            relation="scope_uncertain",
            resolution_mode="accept_candidates",
        )
        snapshot = DrawingAnalysisSnapshot(
            attachment_id="attachment-thread-multiple",
            attachment_sha256="e" * 64,
            disposition="review_required",
            facts=(),
            blocker_codes=("drawing_fact_scope_uncertain:thread",),
            parser_version="fixture-v3",
            review_items=(review,),
        )
        decision = DrawingReviewDecision(
            id="decision-thread-multiple",
            command_id="command-thread-multiple",
            message_id="message-thread-multiple",
            review_item_id=review.id,
            action=DrawingReviewDecisionAction.ACCEPT_CANDIDATES,
            decided_by="owner-001",
            decided_at=NOW,
            accepted_candidates=(
                AcceptedDrawingReviewCandidate(
                    candidate_id="candidate-thread-m6",
                    subject_ref="feature:left-hole",
                ),
                AcceptedDrawingReviewCandidate(
                    candidate_id="candidate-thread-m8",
                    subject_ref="feature:right-hole",
                ),
            ),
        )

        context = _drawing_context_from_snapshot(
            snapshot,
            message_id="message-thread-multiple",
            decisions=(decision,),
        )

        self.assertFalse(context.requires_owner_review)
        self.assertEqual(context.blocker_codes, ())
        self.assertEqual(
            {(fact.value, fact.subject_ref) for fact in context.facts},
            {
                ("M6×1-6H", "feature:left-hole"),
                ("M8×1.25-6H", "feature:right-hole"),
            },
        )

    def test_later_text_run_reuses_owner_resolved_drawing_context(self) -> None:
        sha = "9" * 64
        attachment = ArchivedAttachmentRef(
            id="attachment-reused",
            filename="drawing.pdf",
            media_type="application/pdf",
            size_bytes=100,
            sha256=sha,
            storage_key="accepted/attachment-reused",
        )
        review = DrawingReviewItemSnapshot(
            id="review-reused-material",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_low_confidence",
            severity="warning",
            affected_field="material",
            candidates=(
                DrawingReviewCandidateSnapshot(
                    id="candidate-reused-material",
                    value="6061-T6",
                    confidence=0.82,
                ),
            ),
        )
        analysis = DrawingAnalysisSnapshot(
            attachment_id=attachment.id,
            attachment_sha256=attachment.sha256,
            disposition="review_required",
            facts=(),
            blocker_codes=(),
            parser_version="fixture-v3",
            review_items=(review,),
        )
        first = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-drawing-context",
                customer_ref="trial-customer",
                redacted_text="请先看图纸。",
                received_at=self.clock(),
                attachments=(attachment,),
                drawing_analyses=(analysis,),
            )
        )
        agent = ScriptedConversationAgent(
            [
                {"action": ConversationAction.NO_REPLY, "questions": (), "draft": None},
                {"action": ConversationAction.NO_REPLY, "questions": (), "draft": None},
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
        self.workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="choose-reused-material",
                message_id=first.message_id,
                review_item_id=review.id,
                action=DrawingReviewDecisionAction.CHOOSE,
                candidate_id="candidate-reused-material",
                decided_by="owner-001",
                decided_at=self.clock(),
            )
        )

        second = self.receive("source-after-drawing-decision", "交期可以再商量。")
        worker.run_once()

        self.assertEqual(agent.turns[-1].message_id, second.message_id)
        reused = tuple(
            fact
            for drawing in agent.turns[-1].drawing_analyses
            for fact in drawing.facts
        )
        self.assertEqual(
            tuple((fact.kind, fact.value) for fact in reused),
            (("material", "6061-T6"),),
        )
        self.assertFalse(reused[0].requires_owner_confirmation)
        latest_run = self.workspace.list_run_views()[0]
        frozen = next(
            node for node in latest_run.nodes if node.name == "drawing_context_frozen"
        )
        self.assertEqual(
            dict(frozen.output_summary),
            {
                "source_message_id": first.message_id,
                "decision_count": "1",
                "analysis_revision_id": (
                    self.workspace.drawing_analysis_revisions_for_message(
                        first.message_id
                    )[-1].id
                ),
            },
        )
        frozen_input = self.workspace.frozen_drawing_input_for_run(latest_run.run.id)
        self.assertIsNotNone(frozen_input)
        assert frozen_input is not None
        self.assertEqual(frozen_input.source_message_id, first.message_id)
        self.assertEqual(
            frozen_input.decision_ids,
            (
                self.workspace.drawing_review_decisions_for_message(
                    first.message_id
                )[0].id,
            ),
        )


class StaticDrawingAnalysisModule:
    def __init__(
        self,
        receipt: DrawingAnalysisReceipt,
        report: DrawingAnalysisReport | None = None,
    ) -> None:
        self.receipt = receipt
        self.report = report
        self.receipt_requests: list[str] = []
        self.report_requests: list[str] = []

    def get_receipt(self, task_id: str) -> DrawingAnalysisReceipt:
        self.receipt_requests.append(task_id)
        return self.receipt

    def get_report(self, task_id: str) -> DrawingAnalysisReport:
        self.report_requests.append(task_id)
        assert self.report is not None
        return self.report


class RetrySubmissionDrawingAnalysisModule(StaticDrawingAnalysisModule):
    def __init__(self) -> None:
        super().__init__(_drawing_receipt(DrawingTaskStatus.FAILED))
        self.submitted: list[DrawingPackage] = []

    def submit(self, package: DrawingPackage) -> DrawingAnalysisReceipt:
        self.submitted.append(package)
        return DrawingAnalysisReceipt(
            task_id=f"drawing-task-auto-retry-v{package.package_version}",
            package_id=package.package_id,
            package_version=package.package_version,
            status=DrawingTaskStatus.QUEUED,
        )


class TrialWorkerPendingDrawingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = MutableClock()
        self.ids = SequenceIds()
        self.event_store = InMemoryTrialEventStore()
        self.workspace = TrialWorkspace(
            event_store=self.event_store,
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
        self.attachment = ArchivedAttachmentRef(
            id="attachment-async",
            filename="async.pdf",
            media_type="application/pdf",
            size_bytes=2_048,
            sha256="d" * 64,
            storage_key="accepted/attachment-async",
        )
        self.receipt_message = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-async-drawing",
                customer_ref="trial-customer",
                redacted_text="请按图评估。",
                received_at=self.clock(),
                attachments=(self.attachment,),
                pending_drawing_analysis_task_id="drawing-task-async",
            )
        )

    def make_worker(
        self,
        analysis: StaticDrawingAnalysisModule,
        agent: ScriptedConversationAgent,
    ) -> TrialWorker:
        return TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=agent,
            drawing_analysis=analysis,  # type: ignore[arg-type]
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-async-drawing",
            manufacturing_analysis=ManufacturingAnalysisModule(clock=self.clock),
        )

    def test_queued_analysis_replies_to_text_then_runs_a_drawing_followup(self) -> None:
        analysis = StaticDrawingAnalysisModule(_drawing_receipt(DrawingTaskStatus.QUEUED))
        agent = ScriptedConversationAgent(
            [
                {"draft": "图纸正在分析中，请稍等。"},
                {"draft": "图纸分析完成。", "include_drawing_candidates": True},
            ]
        )
        worker = self.make_worker(analysis, agent)

        initial = worker.run_once()
        self.assertIsNotNone(initial)
        assert initial is not None
        self.assertEqual(initial.status, "completed")
        self.assertEqual(len(agent.turns), 1)
        self.assertTrue(agent.turns[0].drawing_processing)
        self.assertEqual(agent.turns[0].drawing_analyses, ())
        self.assertEqual(
            self.workspace.drawing_analyses_for_message(self.receipt_message.message_id),
            (),
        )

        succeeded = StaticDrawingAnalysisModule(
            _drawing_receipt(DrawingTaskStatus.SUCCEEDED),
            report=_drawing_report(self.attachment),
        )
        settled_worker = self.make_worker(succeeded, agent)
        processed = settled_worker.run_once()

        self.assertIsNotNone(processed)
        assert processed is not None
        self.assertEqual(processed.status, "completed")
        self.assertEqual(succeeded.report_requests, ["drawing-task-async"])
        snapshots = self.workspace.drawing_analyses_for_message(
            self.receipt_message.message_id
        )
        self.assertEqual(len(snapshots), 1)
        self.assertEqual(snapshots[0].disposition, "analyzed")
        self.assertEqual(snapshots[0].facts[0].value, "6061-T6")
        self.assertEqual(len(agent.turns), 2)
        self.assertFalse(agent.turns[1].drawing_processing)
        turn_analysis = agent.turns[1].drawing_analyses[0]
        self.assertEqual(turn_analysis.disposition, "analyzed")
        self.assertEqual(turn_analysis.facts[0].value, "6061-T6")
        self.assertEqual(
            turn_analysis.facts[0].evidence_ref,
            f"drawing:{self.attachment.sha256}:page:1:line:3",
        )
        revisions = self.workspace.drawing_analysis_revisions_for_message(
            self.receipt_message.message_id
        )
        self.assertEqual(len(revisions), 1)
        revision = revisions[0]
        self.assertEqual(revision.version, 1)
        self.assertEqual(revision.source_task_id, "drawing-task-async")
        self.assertEqual(revision.source_report_id, "report-async")
        self.assertEqual(revision.versions.analyzer, "analyzer-test")
        self.assertEqual(revision.versions.model, "model-test")
        self.assertEqual(revision.versions.prompt, "prompt-test")
        self.assertEqual(revision.versions.verifier, "verifier-test")
        self.assertEqual(revision.versions.policy, "policy-test")
        processed_work = next(
            item
            for item in self.workspace.work_items_for_message(
                self.receipt_message.message_id
            )
            if item.id == processed.work_item_id
        )
        self.assertEqual(processed_work.analysis_revision_id, revision.id)
        frozen = self.workspace.frozen_drawing_input_for_run(processed.run_id)
        assert frozen is not None
        self.assertEqual(frozen.analysis_revision_id, revision.id)

    def test_late_drawing_result_fuses_with_the_latest_customer_message(self) -> None:
        agent = ScriptedConversationAgent(
            [
                {"draft": "图纸正在分析中，请稍等。"},
                {
                    "draft": "图纸仍在分析中。",
                    "candidates": (
                        ("material", "6061-T6"),
                        ("quantity", "1000"),
                        ("requested_delivery_date", "15天左右"),
                    ),
                },
                {
                    "draft": "图纸分析完成，已结合您补充的信息继续评估。",
                    "include_drawing_candidates": True,
                },
            ]
        )
        queued = StaticDrawingAnalysisModule(_drawing_receipt(DrawingTaskStatus.QUEUED))
        worker = self.make_worker(queued, agent)

        self.assertEqual(worker.run_once().status, "completed")  # type: ignore[union-attr]
        latest = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-async-followup",
                customer_ref="trial-customer",
                redacted_text="材料6061-T6，数量1000件，交期15天左右。",
                received_at=self.clock(),
            )
        )
        self.assertEqual(worker.run_once().status, "completed")  # type: ignore[union-attr]
        text_refresh = worker.run_once()
        self.assertIsNotNone(text_refresh)
        assert text_refresh is not None
        self.assertIsNone(text_refresh.response_id)
        text_analysis = self.workspace.latest_manufacturing_analysis(
            latest.conversation_id
        )
        assert text_analysis is not None
        self.assertNotIn("材料要求", text_analysis.missing_inputs)

        succeeded = StaticDrawingAnalysisModule(
            _drawing_receipt(DrawingTaskStatus.SUCCEEDED),
            report=_drawing_report(self.attachment),
        )
        fused = self.make_worker(succeeded, agent).run_once()

        self.assertIsNotNone(fused)
        assert fused is not None
        self.assertEqual(fused.status, "completed")
        self.assertEqual(len(agent.turns), 3)
        self.assertEqual(agent.turns[-1].message_id, latest.message_id)
        self.assertFalse(agent.turns[-1].drawing_processing)
        self.assertEqual(agent.turns[-1].drawing_analyses[0].facts[0].value, "6061-T6")
        self.assertEqual(
            {candidate.field.value: candidate.value for candidate in agent.turns[-1].candidates},
            {
                "material": "6061-T6",
                "quantity": "1000",
                "requested_delivery_date": "15天左右",
            },
        )
        frozen = self.workspace.frozen_drawing_input_for_run(fused.run_id)
        assert frozen is not None
        self.assertEqual(frozen.source_message_id, self.receipt_message.message_id)
        self.assertIsNotNone(frozen.analysis_revision_id)
        fused_work = next(
            item
            for item in self.workspace.work_items_for_message(latest.message_id)
            if item.id == fused.work_item_id
        )
        self.assertEqual(fused_work.trigger, WorkTrigger.DRAWING_ANALYSIS_COMPLETED)
        final_refresh = self.make_worker(succeeded, agent).run_once()
        self.assertIsNotNone(final_refresh)
        assert final_refresh is not None
        self.assertIsNone(final_refresh.response_id)
        fused_run = next(
            view for view in self.workspace.list_run_views() if view.run.id == fused.run_id
        )
        case_node = next(
            node for node in fused_run.nodes if node.name == "inquiry_case_snapshot_frozen"
        )
        case_summary = dict(case_node.output_summary)
        self.assertEqual(case_summary["latest_message_id"], latest.message_id)
        self.assertEqual(len(case_summary["input_fingerprint"]), 64)
        self.assertNotEqual(case_summary["analysis_revision_id"], "none")
        manufacturing = self.workspace.latest_manufacturing_analysis(
            latest.conversation_id
        )
        assert manufacturing is not None
        manufacturing_context = agent.turns[-1].manufacturing_analysis
        assert manufacturing_context is not None
        self.assertTrue(
            manufacturing_context.analysis_id.startswith("manufacturing-analysis:")
        )
        self.assertEqual(manufacturing.source_message_id, latest.message_id)
        self.assertNotIn("材料要求", manufacturing.missing_inputs)

    def test_worker_settles_a_registered_reanalysis_task_as_version_two(self) -> None:
        agent = ScriptedConversationAgent(
            [
                {"draft": "图纸正在分析中，请稍等。"},
                {"draft": "图纸初次分析完成。"},
                {"draft": "图纸重新分析完成。"},
            ]
        )
        queued_worker = self.make_worker(
            StaticDrawingAnalysisModule(_drawing_receipt(DrawingTaskStatus.QUEUED)),
            agent,
        )
        self.assertEqual(queued_worker.run_once().status, "completed")  # type: ignore[union-attr]
        initial_worker = self.make_worker(
            StaticDrawingAnalysisModule(
                _drawing_receipt(DrawingTaskStatus.SUCCEEDED),
                report=_drawing_report(self.attachment),
            ),
            agent,
        )
        self.assertEqual(initial_worker.run_once().status, "completed")  # type: ignore[union-attr]
        first_revision = self.workspace.drawing_analysis_revisions_for_message(
            self.receipt_message.message_id
        )[0]
        request = self.workspace.request_drawing_reanalysis(
            RequestDrawingReanalysis(
                command_id="request-worker-reanalysis-v2",
                message_id=self.receipt_message.message_id,
                expected_active_revision_id=first_revision.id,
                source_task_id="drawing-task-reanalysis-v2",
                requested_at=self.clock(),
            )
        )
        report = replace(
            _drawing_report(self.attachment),
            task_id=request.source_task_id,
            report_id="drawing-report-reanalysis-v2",
            package_version=2,
            versions=DrawingAnalysisVersions(
                analyzer="analyzer-reanalysis-v2",
                model="model-reanalysis-v2",
                prompt="prompt-reanalysis-v2",
                verifier="verifier-reanalysis-v2",
                policy="policy-reanalysis-v2",
            ),
        )
        reanalysis_worker = self.make_worker(
            StaticDrawingAnalysisModule(
                replace(
                    _drawing_receipt(DrawingTaskStatus.SUCCEEDED),
                    task_id=request.source_task_id,
                    package_version=2,
                    report_id=report.report_id,
                ),
                report=report,
            ),
            agent,
        )

        processed = reanalysis_worker.run_once()

        self.assertIsNotNone(processed)
        assert processed is not None
        self.assertEqual(processed.status, "completed")
        revisions = self.workspace.drawing_analysis_revisions_for_message(
            self.receipt_message.message_id
        )
        self.assertEqual(tuple(item.version for item in revisions), (1, 2))
        self.assertEqual(revisions[-1].source_task_id, request.source_task_id)
        self.assertEqual(revisions[-1].source_report_id, report.report_id)
        self.assertEqual(revisions[-1].versions.model, "model-reanalysis-v2")
        self.assertFalse(
            self.workspace.drawing_package_snapshot(
                self.receipt_message.message_id
            ).pending
        )

    def test_drawing_followup_logs_review_items_without_sending_unverified_fact_to_agent(
        self,
    ) -> None:
        queued = StaticDrawingAnalysisModule(
            _drawing_receipt(DrawingTaskStatus.QUEUED)
        )
        agent = ScriptedConversationAgent(
            [
                {"draft": "图纸正在分析中，请稍等。"},
                {"draft": "图纸分析完成，关键材料信息待负责人复核。"},
            ]
        )
        initial = self.make_worker(queued, agent).run_once()
        self.assertIsNotNone(initial)

        settled = StaticDrawingAnalysisModule(
            _drawing_receipt(DrawingTaskStatus.SUCCEEDED),
            report=_drawing_report_with_uncertain_material(self.attachment),
        )
        processed = self.make_worker(settled, agent).run_once()

        self.assertIsNotNone(processed)
        assert processed is not None
        self.assertEqual(processed.status, "completed")
        snapshot = self.workspace.drawing_analyses_for_message(
            self.receipt_message.message_id
        )[0]
        self.assertEqual(snapshot.facts, ())
        self.assertEqual(len(snapshot.review_items), 1)
        self.assertEqual(snapshot.review_items[0].code, "unverified_visual_candidate")
        self.assertEqual(snapshot.review_items[0].candidates[0].value, "6061-T6")
        self.assertEqual(agent.turns[1].drawing_analyses[0].facts, ())

        run = self.workspace.view_run(processed.run_id)
        drawing_node = next(
            node for node in run.nodes if node.name == "drawing_analysis_completed"
        )
        output = dict(drawing_node.output_summary)
        self.assertEqual(output["review_item_count"], "1")
        self.assertEqual(output["review_item_codes"], "unverified_visual_candidate")
        self.assertIn(
            f"drawing:{self.attachment.sha256}:page:1:line:3",
            drawing_node.evidence_refs,
        )

    def test_succeeded_analysis_is_settled_once_across_worker_passes(self) -> None:
        analysis = StaticDrawingAnalysisModule(
            _drawing_receipt(DrawingTaskStatus.SUCCEEDED),
            report=_drawing_report(self.attachment),
        )
        agent = ScriptedConversationAgent(
            [
                {"draft": "图纸正在分析中，请稍等。"},
                {"draft": "图纸分析完成。"},
            ]
        )
        worker = self.make_worker(analysis, agent)

        first = worker.run_once()
        self.assertIsNotNone(first)
        assert first is not None
        self.assertEqual(first.status, "completed")
        self.assertEqual(analysis.report_requests, ["drawing-task-async"])
        second = worker.run_once()
        self.assertIsNotNone(second)
        assert second is not None
        self.assertEqual(second.status, "completed")
        refresh = worker.run_once()
        self.assertIsNotNone(refresh)
        assert refresh is not None
        self.assertIsNone(refresh.response_id)
        self.assertIsNone(worker.run_once())
        self.assertEqual(analysis.report_requests, ["drawing-task-async"])
        self.assertEqual(len(agent.turns), 2)

    def test_worker_does_not_poll_a_superseded_initial_drawing_task(self) -> None:
        replacement = ArchivedAttachmentRef(
            id="attachment-replacement",
            filename="replacement.pdf",
            media_type="application/pdf",
            size_bytes=2_048,
            sha256="e" * 64,
            storage_key="accepted/attachment-replacement",
        )
        replacement_receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-replacement-drawing",
                customer_ref="trial-customer",
                redacted_text="Use this revised drawing.",
                received_at=self.clock(),
                attachments=(replacement,),
                pending_drawing_analysis_task_id="drawing-task-replacement",
            )
        )
        legacy_store = InMemoryTrialEventStore()
        legacy_store.append(
            tuple(
                event
                for event in self.event_store.read_all()
                if event.kind != "drawing_analysis_cancelled"
            )
        )
        self.event_store = legacy_store
        self.workspace = TrialWorkspace(
            event_store=self.event_store,
            id_factory=self.ids,
        )
        analysis = StaticDrawingAnalysisModule(
            replace(
                _drawing_receipt(DrawingTaskStatus.QUEUED),
                task_id="drawing-task-replacement",
            )
        )
        agent = ScriptedConversationAgent(
            [
                {"draft": "The original drawing was superseded."},
                {"draft": "The revised drawing is still being analyzed."},
            ]
        )
        worker = self.make_worker(analysis, agent)

        self.assertIsNotNone(worker.run_once())
        self.assertIsNotNone(worker.run_once())
        refresh = worker.run_once()
        self.assertIsNotNone(refresh)
        assert refresh is not None
        self.assertIsNone(refresh.response_id)
        self.assertIsNone(worker.run_once())

        self.assertEqual(
            analysis.receipt_requests,
            [
                "drawing-task-replacement",
                "drawing-task-replacement",
                "drawing-task-replacement",
                "drawing-task-replacement",
            ],
        )
        self.assertNotIn("drawing-task-async", analysis.receipt_requests)
        pending_by_message = {
            message.id: task_id
            for message, task_id in self.workspace.pending_drawing_messages()
        }
        self.assertNotIn(self.receipt_message.message_id, pending_by_message)
        self.assertEqual(
            pending_by_message[replacement_receipt.message_id],
            "drawing-task-replacement",
        )
        cancellation_events = tuple(
            event
            for event in self.event_store.read_all()
            if event.kind == "drawing_analysis_cancelled"
        )
        self.assertEqual(len(cancellation_events), 1)

    def test_worker_does_not_poll_a_superseded_reanalysis_task(self) -> None:
        self.workspace.record_drawing_analysis(
            message_id=self.receipt_message.message_id,
            analysis=DrawingAnalysisSnapshot(
                attachment_id=self.attachment.id,
                attachment_sha256=self.attachment.sha256,
                disposition="analyzed",
                facts=(),
                blocker_codes=(),
                parser_version="fixture-v1",
                warnings=(),
                pages_processed=1,
            ),
            versions=DrawingAnalysisRevisionVersions(
                analyzer="fixture-v1",
                model="fixture-v1",
                prompt="fixture-v1",
                verifier="fixture-v1",
                policy="fixture-v1",
            ),
            recorded_at=self.clock(),
            source_task_id="drawing-task-async",
            source_report_id="drawing-report-initial",
        )
        initial_revision = self.workspace.drawing_analysis_revisions_for_message(
            self.receipt_message.message_id
        )[0]
        request = self.workspace.request_drawing_reanalysis(
            RequestDrawingReanalysis(
                command_id="request-worker-stale-reanalysis",
                message_id=self.receipt_message.message_id,
                expected_active_revision_id=initial_revision.id,
                source_task_id="drawing-task-stale-reanalysis",
                requested_at=self.clock(),
            )
        )
        replacement = ArchivedAttachmentRef(
            id="attachment-replacement-v2",
            filename="replacement-v2.pdf",
            media_type="application/pdf",
            size_bytes=2_048,
            sha256="f" * 64,
            storage_key="accepted/attachment-replacement-v2",
        )
        self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-replacement-v2",
                customer_ref="trial-customer",
                redacted_text="Use this newer revision.",
                received_at=self.clock(),
                attachments=(replacement,),
                pending_drawing_analysis_task_id="drawing-task-replacement-v2",
            )
        )
        legacy_store = InMemoryTrialEventStore()
        legacy_store.append(
            tuple(
                event
                for event in self.event_store.read_all()
                if event.kind != "drawing_reanalysis_cancelled"
            )
        )
        self.event_store = legacy_store
        self.workspace = TrialWorkspace(
            event_store=self.event_store,
            id_factory=self.ids,
        )
        analysis = StaticDrawingAnalysisModule(
            replace(
                _drawing_receipt(DrawingTaskStatus.QUEUED),
                task_id="drawing-task-replacement-v2",
            )
        )
        agent = ScriptedConversationAgent(
            [
                {"draft": "The original drawing was superseded."},
                {"draft": "The revised drawing is still being analyzed."},
            ]
        )
        worker = self.make_worker(analysis, agent)

        self.assertIsNotNone(worker.run_once())
        self.assertIsNotNone(worker.run_once())
        refresh = worker.run_once()
        self.assertIsNotNone(refresh)
        assert refresh is not None
        self.assertIsNone(refresh.response_id)
        self.assertIsNone(worker.run_once())

        self.assertNotIn(request.source_task_id, analysis.receipt_requests)
        self.assertEqual(self.workspace.pending_drawing_reanalyses(), ())
        cancellation_events = tuple(
            event
            for event in self.event_store.read_all()
            if event.kind == "drawing_reanalysis_cancelled"
        )
        self.assertEqual(len(cancellation_events), 1)

    def test_failed_analysis_releases_the_gate_with_failed_snapshots(self) -> None:
        analysis = StaticDrawingAnalysisModule(_drawing_receipt(DrawingTaskStatus.FAILED))
        agent = ScriptedConversationAgent(
            [
                {"draft": "图纸正在分析中，请稍等。"},
                {"draft": "图纸分析未能完成，请重新上传图纸或稍后再试。"},
            ]
        )
        worker = self.make_worker(analysis, agent)

        processed = worker.run_once()

        self.assertIsNotNone(processed)
        assert processed is not None
        self.assertEqual(processed.status, "completed")
        followup = worker.run_once()
        self.assertIsNotNone(followup)
        snapshots = self.workspace.drawing_analyses_for_message(
            self.receipt_message.message_id
        )
        self.assertEqual(len(snapshots), 1)
        self.assertEqual(snapshots[0].disposition, "failed")
        self.assertEqual(snapshots[0].blocker_codes, ("drawing_analysis_failed",))
        self.assertEqual(snapshots[0].attachment_sha256, self.attachment.sha256)
        turn_analysis = agent.turns[1].drawing_analyses[0]
        self.assertEqual(turn_analysis.disposition, "failed")
        self.assertEqual(turn_analysis.blocker_codes, ("drawing_analysis_failed",))
        conversation = self.workspace.view_conversation(self.receipt_message.conversation_id)
        self.assertEqual(
            conversation.responses[-1].redacted_text,
            "图纸分析未能完成，请重新上传图纸或稍后再试。",
        )

    def test_failed_analysis_submits_a_bounded_system_retry_task(self) -> None:
        analysis = RetrySubmissionDrawingAnalysisModule()
        agent = ScriptedConversationAgent(
            [{"draft": "图纸识别正在自动重试，请稍候。"}]
        )
        worker = self.make_worker(analysis, agent)

        processed = worker.run_once()

        self.assertIsNotNone(processed)
        self.assertEqual(len(analysis.submitted), 1)
        self.assertEqual(analysis.submitted[0].package_version, 2)
        pending = self.workspace.pending_drawing_reanalyses()
        self.assertEqual(len(pending), 1)
        self.assertEqual(
            pending[0][1].source_task_id,
            "drawing-task-auto-retry-v2",
        )

    def test_repeated_settle_failures_release_the_gate_with_failed_snapshots(self) -> None:
        analysis = StaticDrawingAnalysisModule(
            _drawing_receipt(DrawingTaskStatus.SUCCEEDED)
        )
        agent = ScriptedConversationAgent(
            [
                {"draft": "图纸正在分析中，请稍等。"},
                {"draft": "图纸分析未能完成，请重新上传图纸或稍后再试。"},
            ]
        )
        worker = self.make_worker(analysis, agent)

        initial = worker.run_once()
        self.assertIsNotNone(initial)
        self.assertEqual(len(agent.turns), 1)
        initial_refresh = worker.run_once()
        self.assertIsNotNone(initial_refresh)
        assert initial_refresh is not None
        self.assertIsNone(initial_refresh.response_id)
        processed = worker.run_once()

        self.assertIsNotNone(processed)
        assert processed is not None
        self.assertEqual(processed.status, "completed")
        snapshots = self.workspace.drawing_analyses_for_message(
            self.receipt_message.message_id
        )
        self.assertEqual(len(snapshots), 1)
        self.assertEqual(snapshots[0].disposition, "failed")
        self.assertEqual(snapshots[0].blocker_codes, ("drawing_analysis_failed",))


def _drawing_receipt(status: DrawingTaskStatus) -> DrawingAnalysisReceipt:
    return DrawingAnalysisReceipt(
        task_id="drawing-task-async",
        package_id="package-async",
        package_version=1,
        status=status,
        report_id="report-async" if status is DrawingTaskStatus.SUCCEEDED else None,
    )


def _drawing_report(attachment: ArchivedAttachmentRef) -> DrawingAnalysisReport:
    evidence = DrawingEvidence(
        attachment_id=attachment.id,
        attachment_sha256=attachment.sha256,
        page=1,
        text="材料：6061-T6",
        kind=DrawingEvidenceKind.PDF_TEXT,
        line=3,
        normalized_bbox=(0.1, 0.2, 0.3, 0.04),
    )
    return DrawingAnalysisReport(
        report_id="report-async",
        task_id="drawing-task-async",
        package_id="package-async",
        package_version=1,
        fingerprint="fingerprint-async",
        technical_status=DrawingTechnicalStatus.VERIFIED,
        facts=(
            PackageDrawingFact(
                kind=DrawingFactKind.MATERIAL,
                value="6061-T6",
                confidence=0.99,
                technical_status=DrawingTechnicalStatus.VERIFIED,
                evidence=(evidence,),
            ),
        ),
        issues=(),
        attachments=(
            DrawingAttachmentAnalysis(
                attachment_id=attachment.id,
                role=DrawingAttachmentRole.PRIMARY_DRAWING,
                disposition=DrawingDisposition.ANALYZED,
                technical_status=DrawingTechnicalStatus.VERIFIED,
                parser_version="fixture-pdf-v1",
                pages_processed=1,
            ),
        ),
        versions=DrawingAnalysisVersions(
            analyzer="analyzer-test",
            model="model-test",
            prompt="prompt-test",
            verifier="verifier-test",
            policy="policy-test",
        ),
        completed_at=NOW,
    )


def _drawing_report_with_uncertain_material(
    attachment: ArchivedAttachmentRef,
) -> DrawingAnalysisReport:
    report = _drawing_report(attachment)
    uncertain_fact = replace(
        report.facts[0],
        confidence=0.72,
        technical_status=DrawingTechnicalStatus.UNCERTAIN,
    )
    return replace(
        report,
        technical_status=DrawingTechnicalStatus.UNCERTAIN,
        facts=(uncertain_fact,),
        issues=(
            DrawingAnalysisIssue(
                code="unverified_visual_candidate",
                technical_status=DrawingTechnicalStatus.UNCERTAIN,
                severity=DrawingIssueSeverity.WARNING,
                affected_field=DrawingFactKind.MATERIAL,
                attachment_id=attachment.id,
                candidate_values=("6061-T6",),
                evidence_refs=(uncertain_fact.evidence[0].ref,),
                page=1,
                occurrence_count=1,
            ),
        ),
        attachments=(
            replace(
                report.attachments[0],
                disposition=DrawingDisposition.REVIEW_REQUIRED,
                technical_status=DrawingTechnicalStatus.UNCERTAIN,
            ),
        ),
    )


if __name__ == "__main__":
    unittest.main()
