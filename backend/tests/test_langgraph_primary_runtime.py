from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from langgraph.checkpoint.memory import InMemorySaver

from factory_rfq.agent.contracts import (
    ConversationAction,
    ConversationOutcome,
    ConversationTurn,
    CustomerIntent,
    ModelMode,
    ModelTokenUsage,
    SendPolicyDisposition,
)
from factory_rfq.manufacturing import (
    ManufacturingAnalysisModule,
    ManufacturingAnalysisSnapshot,
)
from factory_rfq.orchestration import (
    InquiryPrimaryRecovery,
    InquiryPrimaryRequest,
    InquiryPrimaryResume,
    PrimaryExecutionStatus,
    PrimaryPreparedOutcome,
)
from factory_rfq.orchestration.context_management import (
    AgentContextTarget,
    ContextAssembler,
    ContextManifest,
    default_context_policies,
)
from factory_rfq.orchestration.langgraph_primary_runtime import (
    LangGraphPrimaryExecution,
)
from factory_rfq.trial.contracts import (
    AgentRunSpec,
    ReceiveCustomerMessage,
)
from factory_rfq.trial.inquiry_case import InquiryCaseSnapshot
from factory_rfq.trial.langgraph_primary_persistence import (
    WorkspacePrimaryPersistence,
)
from factory_rfq.trial.memory import InMemoryTrialEventStore
from factory_rfq.trial.workspace import TrialWorkspace

NOW = datetime(2026, 7, 23, 14, 0, tzinfo=UTC)


def _case() -> InquiryCaseSnapshot:
    return InquiryCaseSnapshot(
        conversation_id="conversation-1",
        inquiry_id="inquiry-1",
        latest_message_id="message-1",
        latest_message_text="6061-T6，100件，15天交付。",
        fields=(),
        drawing_message_id=None,
        analysis_revision_id=None,
        drawing_analyses=(),
        decision_ids=(),
        knowledge_version="knowledge-v1",
        rule_version="rules-v1",
        model_version="model-v1",
        input_fingerprint=sha256(b"primary-case-1").hexdigest(),
        captured_at=NOW,
        inquiry_version=3,
        inquiry_input_fingerprint=sha256(b"inquiry-v3").hexdigest(),
    )


def _turn() -> ConversationTurn:
    return ConversationTurn(
        run_id="run-1",
        inquiry_id="inquiry-1",
        inquiry_version=3,
        message_id="message-1",
        message_text="6061-T6，100件，15天交付。",
    )


def _outcome() -> ConversationOutcome:
    return ConversationOutcome(
        run_id="run-1",
        inquiry_id="inquiry-1",
        message_id="message-1",
        action=ConversationAction.ASK_INFORMATION,
        customer_intent=CustomerIntent.INQUIRY_INFORMATION,
        candidate_requirements=(),
        conflicts=(),
        negotiation_details=_turn().negotiation_details,
        questions=("请补充表面处理。",),
        draft_response="收到，请补充表面处理。",
        reason_codes=("missing_surface_treatment",),
        send_policy=SendPolicyDisposition.AUTO_SEND,
        model_id="model-v1",
        model_mode=ModelMode.STANDARD,
        token_usage=ModelTokenUsage(input_tokens=120, output_tokens=24),
        prompt_version="prompt-v1",
        skill_version="skill-v1",
        policy_version="policy-v1",
        model_call_count=1,
    )


class _Manufacturing:
    def __init__(self) -> None:
        self.calls = 0
        self.delegate = ManufacturingAnalysisModule(clock=lambda: NOW)

    def analyze(self, case: InquiryCaseSnapshot) -> ManufacturingAnalysisSnapshot:
        self.calls += 1
        return self.delegate.analyze(case)


class _ChangingTimestampManufacturing(_Manufacturing):
    def analyze(self, case: InquiryCaseSnapshot) -> ManufacturingAnalysisSnapshot:
        snapshot = super().analyze(case)
        return replace(snapshot, created_at=NOW + timedelta(seconds=self.calls))


class _Agent:
    def __init__(self, outcome: ConversationOutcome | None = None) -> None:
        self.calls = 0
        self.last_turn: ConversationTurn | None = None
        self.outcome = outcome or _outcome()

    def handle(
        self,
        turn: ConversationTurn,
        *,
        observer: object | None = None,
    ) -> ConversationOutcome:
        del observer
        self.calls += 1
        self.last_turn = turn
        return replace(
            self.outcome,
            run_id=turn.run_id,
            inquiry_id=turn.inquiry_id,
            message_id=turn.message_id,
        )


class _Persistence:
    def __init__(self) -> None:
        self.manufacturing: dict[str, ManufacturingAnalysisSnapshot] = {}
        self.manifests: list[ContextManifest] = []
        self.response_id: str | None = None
        self.prepared_outcome: PrimaryPreparedOutcome | None = None
        self.prepare_calls = 0
        self.complete_calls = 0

    def completed_response_id(self, request: InquiryPrimaryRequest) -> str | None:
        del request
        return self.response_id

    def record_manufacturing(
        self,
        request: InquiryPrimaryRequest,
        analysis: ManufacturingAnalysisSnapshot,
        manifest: ContextManifest,
    ) -> ManufacturingAnalysisSnapshot:
        del request
        persisted = self.manufacturing.setdefault(analysis.id, analysis)
        self.manifests.append(manifest)
        return persisted

    def load_manufacturing(
        self,
        manufacturing_analysis_id: str,
    ) -> ManufacturingAnalysisSnapshot:
        return self.manufacturing[manufacturing_analysis_id]

    def prepared(
        self,
        request: InquiryPrimaryRequest,
    ) -> PrimaryPreparedOutcome | None:
        del request
        return self.prepared_outcome

    def prepare(
        self,
        request: InquiryPrimaryRequest,
        analysis: ManufacturingAnalysisSnapshot,
        outcome: ConversationOutcome,
        manifest: ContextManifest,
    ) -> PrimaryPreparedOutcome:
        del request, analysis
        self.prepare_calls += 1
        self.manifests.append(manifest)
        self.prepared_outcome = PrimaryPreparedOutcome(
            preparation_id="preparation-1",
            response_id=self.response_id,
            outcome_action=outcome.action.value,
            outcome_send_policy=outcome.send_policy.value,
            model_call_count=outcome.model_call_count,
            input_tokens=outcome.token_usage.input_tokens,
            output_tokens=outcome.token_usage.output_tokens,
            context_manifest_id=manifest.manifest_id,
            context_input_fingerprint=manifest.input_fingerprint,
            context_policy_version=manifest.policy_version,
            context_estimated_tokens=manifest.estimated_input_tokens,
            context_omitted_history=manifest.omitted_recent_messages,
            context_omitted_drawing_facts=manifest.omitted_drawing_facts,
        )
        return self.prepared_outcome

    def commit_prepared(
        self,
        request: InquiryPrimaryRequest,
        preparation_id: str,
    ) -> str:
        del request
        if self.response_id is not None:
            return self.response_id
        if self.prepared_outcome is None or preparation_id != self.prepared_outcome.preparation_id:
            raise RuntimeError("prepared outcome is unavailable")
        self.complete_calls += 1
        self.response_id = "response-1"
        return self.response_id

    def recover_prepared(
        self,
        *,
        preparation_id: str,
        graph_run_id: str,
        case_fingerprint: str,
    ) -> PrimaryPreparedOutcome:
        del graph_run_id, case_fingerprint
        if (
            self.prepared_outcome is None
            or preparation_id != self.prepared_outcome.preparation_id
        ):
            raise RuntimeError("prepared outcome is unavailable")
        return self.prepared_outcome

    def commit_recovered(
        self,
        *,
        preparation_id: str,
        graph_run_id: str,
        case_fingerprint: str,
    ) -> str:
        del graph_run_id, case_fingerprint
        if self.response_id is not None:
            return self.response_id
        if (
            self.prepared_outcome is None
            or preparation_id != self.prepared_outcome.preparation_id
        ):
            raise RuntimeError("prepared outcome is unavailable")
        self.complete_calls += 1
        self.response_id = "response-1"
        return self.response_id


class _CrashAfterCommitPersistence(_Persistence):
    def __init__(self) -> None:
        super().__init__()
        self.crashed = False

    def commit_prepared(
        self,
        request: InquiryPrimaryRequest,
        preparation_id: str,
    ) -> str:
        response_id = super().commit_prepared(request, preparation_id)
        if not self.crashed:
            self.crashed = True
            raise RuntimeError("simulated crash after authoritative commit")
        return response_id


class _CrashAfterPreparePersistence(_Persistence):
    def __init__(self) -> None:
        super().__init__()
        self.crashed = False

    def prepare(
        self,
        request: InquiryPrimaryRequest,
        analysis: ManufacturingAnalysisSnapshot,
        outcome: ConversationOutcome,
        manifest: ContextManifest,
    ) -> PrimaryPreparedOutcome:
        prepared = super().prepare(request, analysis, outcome, manifest)
        if not self.crashed:
            self.crashed = True
            raise RuntimeError("simulated crash after prepared outcome")
        return prepared


class _CrashAfterManufacturingPersistence(_Persistence):
    def __init__(self) -> None:
        super().__init__()
        self.crashed = False

    def record_manufacturing(
        self,
        request: InquiryPrimaryRequest,
        analysis: ManufacturingAnalysisSnapshot,
        manifest: ContextManifest,
    ) -> ManufacturingAnalysisSnapshot:
        persisted = super().record_manufacturing(request, analysis, manifest)
        if not self.crashed:
            self.crashed = True
            raise RuntimeError("simulated crash after manufacturing persistence")
        return persisted


class _IncompatibleGraphRuntime(LangGraphPrimaryExecution):
    graph_version = "inquiry-primary-incompatible-test"


class LangGraphPrimaryRuntimeTests(unittest.TestCase):
    def test_workspace_persistence_reuses_a_manufacturing_snapshot_when_only_time_changes(
        self,
    ) -> None:
        workspace = TrialWorkspace(event_store=InMemoryTrialEventStore())
        receipt = workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-manufacturing-idempotency",
                customer_ref="customer-1",
                redacted_text="请报价。",
                received_at=NOW,
            )
        )
        work = workspace.claim_next(worker_id="worker-1", claimed_at=NOW)
        self.assertIsNotNone(work)
        assert work is not None
        run = workspace.begin_agent_run(
            AgentRunSpec(
                work_item_id=work.id,
                model_name="model-v1",
                prompt_version="prompt-v1",
                skill_versions=("skill-v1",),
                rule_version="rules-v1",
                code_version="test",
                started_at=NOW,
            )
        )
        case = replace(
            _case(),
            conversation_id=receipt.conversation_id,
            latest_message_id=receipt.message_id,
        )
        turn = replace(
            _turn(),
            run_id=run.id,
            message_id=receipt.message_id,
        )
        request = InquiryPrimaryRequest(
            graph_run_id=f"langgraph-primary:{run.id}",
            work_item_id=work.id,
            agent_run_id=run.id,
            conversation_id=receipt.conversation_id,
            message_id=receipt.message_id,
            inquiry_id="inquiry-1",
            inquiry_version=3,
            case_snapshot=case,
            turn=turn,
            persistence=None,  # type: ignore[arg-type]
            analysis_revision_id=None,
            drawing_processing=False,
        )
        persistence = WorkspacePrimaryPersistence(
            workspace=workspace,
            run_id=run.id,
            clock=lambda: NOW,
            prepare_outcome=lambda *_: (_ for _ in ()).throw(AssertionError()),
        )
        manifest = (
            ContextAssembler(clock=lambda: NOW)
            .assemble_manufacturing(
                graph_run_id=request.graph_run_id,
                case_snapshot=case,
            )
            .manifest
        )
        analysis = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)

        first = persistence.record_manufacturing(request, analysis, manifest)
        second = persistence.record_manufacturing(
            request,
            replace(analysis, created_at=NOW + timedelta(seconds=5)),
            manifest,
        )

        self.assertEqual(second, first)
        self.assertEqual(
            len(workspace.manufacturing_analysis_history(receipt.conversation_id)),
            1,
        )

    def test_primary_graph_commits_once_and_checkpoints_only_compact_identifiers(
        self,
    ) -> None:
        manufacturing = _Manufacturing()
        agent = _Agent()
        persistence = _Persistence()
        runtime = LangGraphPrimaryExecution(
            checkpointer=InMemorySaver(),
            manufacturing=manufacturing,
            agent=agent,
        )
        request = InquiryPrimaryRequest(
            graph_run_id="langgraph-primary:run-1",
            work_item_id="work-1",
            agent_run_id="run-1",
            conversation_id="conversation-1",
            message_id="message-1",
            inquiry_id="inquiry-1",
            inquiry_version=3,
            case_snapshot=_case(),
            turn=_turn(),
            persistence=persistence,
            analysis_revision_id=None,
            drawing_processing=False,
        )

        result = runtime.run(request)
        repeated = runtime.run(request)

        self.assertEqual(result.status, PrimaryExecutionStatus.COMPLETED)
        self.assertEqual(result.response_id, "response-1")
        self.assertEqual(repeated, result)
        self.assertEqual(manufacturing.calls, 1)
        self.assertEqual(agent.calls, 1)
        self.assertEqual(persistence.complete_calls, 1)
        self.assertEqual(len(persistence.manifests), 2)
        self.assertIsNotNone(agent.last_turn)
        assert agent.last_turn is not None
        self.assertIsNotNone(agent.last_turn.manufacturing_analysis)
        state = runtime.inspect("langgraph-primary:run-1")
        serialized = repr(state)
        self.assertNotIn("6061-T6，100件，15天交付。", serialized)
        self.assertNotIn("收到，请补充表面处理。", serialized)
        self.assertEqual(len(state["manufacturing_context_manifest_id"]), 64)
        self.assertEqual(len(state["conversation_context_manifest_id"]), 64)
        self.assertEqual(state["response_id"], "response-1")

    def test_retry_after_commit_does_not_repeat_the_model_or_business_command(
        self,
    ) -> None:
        manufacturing = _Manufacturing()
        agent = _Agent()
        persistence = _CrashAfterCommitPersistence()
        runtime = LangGraphPrimaryExecution(
            checkpointer=InMemorySaver(),
            manufacturing=manufacturing,
            agent=agent,
        )
        request = InquiryPrimaryRequest(
            graph_run_id="langgraph-primary:commit-recovery",
            work_item_id="work-recovery",
            agent_run_id="run-1",
            conversation_id="conversation-1",
            message_id="message-1",
            inquiry_id="inquiry-1",
            inquiry_version=3,
            case_snapshot=_case(),
            turn=_turn(),
            persistence=persistence,
            analysis_revision_id=None,
            drawing_processing=False,
        )

        with self.assertRaisesRegex(
            RuntimeError,
            "simulated crash after authoritative commit",
        ):
            runtime.run(request)
        recovered = runtime.run(request)

        self.assertEqual(recovered.status, PrimaryExecutionStatus.COMPLETED)
        self.assertEqual(recovered.response_id, "response-1")
        self.assertEqual(manufacturing.calls, 1)
        self.assertEqual(agent.calls, 1)
        self.assertEqual(persistence.complete_calls, 1)

    def test_retry_after_preparation_does_not_repeat_the_model(self) -> None:
        manufacturing = _Manufacturing()
        agent = _Agent()
        persistence = _CrashAfterPreparePersistence()
        runtime = LangGraphPrimaryExecution(
            checkpointer=InMemorySaver(),
            manufacturing=manufacturing,
            agent=agent,
        )
        request = InquiryPrimaryRequest(
            graph_run_id="langgraph-primary:prepare-recovery",
            work_item_id="work-prepare-recovery",
            agent_run_id="run-1",
            conversation_id="conversation-1",
            message_id="message-1",
            inquiry_id="inquiry-1",
            inquiry_version=3,
            case_snapshot=_case(),
            turn=_turn(),
            persistence=persistence,
            analysis_revision_id=None,
            drawing_processing=False,
        )

        with self.assertRaisesRegex(
            RuntimeError,
            "simulated crash after prepared outcome",
        ):
            runtime.run(request)
        recovered = runtime.run(request)

        self.assertEqual(recovered.status, PrimaryExecutionStatus.COMPLETED)
        self.assertEqual(agent.calls, 1)
        self.assertEqual(manufacturing.calls, 1)
        self.assertEqual(persistence.prepare_calls, 1)
        self.assertEqual(persistence.complete_calls, 1)

    def test_new_process_recovers_a_durable_preparation_without_raw_context(
        self,
    ) -> None:
        saver = InMemorySaver()
        manufacturing = _Manufacturing()
        agent = _Agent()
        persistence = _CrashAfterPreparePersistence()
        first_process = LangGraphPrimaryExecution(
            checkpointer=saver,
            manufacturing=manufacturing,
            agent=agent,
        )
        request = InquiryPrimaryRequest(
            graph_run_id="langgraph-primary:process-recovery",
            work_item_id="work-process-recovery",
            agent_run_id="run-1",
            conversation_id="conversation-1",
            message_id="message-1",
            inquiry_id="inquiry-1",
            inquiry_version=3,
            case_snapshot=_case(),
            turn=_turn(),
            persistence=persistence,
            analysis_revision_id=None,
            drawing_processing=False,
        )
        with self.assertRaisesRegex(
            RuntimeError,
            "simulated crash after prepared outcome",
        ):
            first_process.run(request)

        second_process = LangGraphPrimaryExecution(
            checkpointer=saver,
            manufacturing=manufacturing,
            agent=agent,
        )
        recovered = second_process.recover(
            InquiryPrimaryRecovery(
                graph_run_id=request.graph_run_id,
                preparation_id="preparation-1",
                agent_run_id=request.agent_run_id,
                case_fingerprint=request.case_snapshot.input_fingerprint,
                persistence=persistence,
            )
        )

        self.assertIsNotNone(recovered)
        assert recovered is not None
        self.assertEqual(recovered.status, PrimaryExecutionStatus.COMPLETED)
        self.assertEqual(recovered.response_id, "response-1")
        self.assertEqual(agent.calls, 1)
        self.assertEqual(manufacturing.calls, 1)
        self.assertEqual(persistence.complete_calls, 1)

    def test_retry_reuses_manufacturing_persisted_before_checkpoint(self) -> None:
        manufacturing = _ChangingTimestampManufacturing()
        agent = _Agent()
        persistence = _CrashAfterManufacturingPersistence()
        runtime = LangGraphPrimaryExecution(
            checkpointer=InMemorySaver(),
            manufacturing=manufacturing,
            agent=agent,
        )
        request = InquiryPrimaryRequest(
            graph_run_id="langgraph-primary:manufacturing-recovery",
            work_item_id="work-manufacturing-recovery",
            agent_run_id="run-1",
            conversation_id="conversation-1",
            message_id="message-1",
            inquiry_id="inquiry-1",
            inquiry_version=3,
            case_snapshot=_case(),
            turn=_turn(),
            persistence=persistence,
            analysis_revision_id=None,
            drawing_processing=False,
        )

        with self.assertRaisesRegex(
            RuntimeError,
            "simulated crash after manufacturing persistence",
        ):
            runtime.run(request)
        recovered = runtime.run(request)

        self.assertEqual(recovered.status, PrimaryExecutionStatus.COMPLETED)
        self.assertEqual(manufacturing.calls, 2)
        self.assertEqual(len(persistence.manufacturing), 1)
        self.assertEqual(agent.calls, 1)
        self.assertEqual(persistence.complete_calls, 1)

    def test_partial_checkpoint_rejects_a_different_frozen_input(self) -> None:
        persistence = _CrashAfterPreparePersistence()
        runtime = LangGraphPrimaryExecution(
            checkpointer=InMemorySaver(),
            manufacturing=_Manufacturing(),
            agent=_Agent(),
        )
        request = InquiryPrimaryRequest(
            graph_run_id="langgraph-primary:frozen-input",
            work_item_id="work-frozen-input",
            agent_run_id="run-1",
            conversation_id="conversation-1",
            message_id="message-1",
            inquiry_id="inquiry-1",
            inquiry_version=3,
            case_snapshot=_case(),
            turn=_turn(),
            persistence=persistence,
            analysis_revision_id=None,
            drawing_processing=False,
        )
        with self.assertRaisesRegex(
            RuntimeError,
            "simulated crash after prepared outcome",
        ):
            runtime.run(request)
        changed_case = replace(
            _case(),
            input_fingerprint=sha256(b"changed-case").hexdigest(),
        )
        changed_request = replace(request, case_snapshot=changed_case)

        with self.assertRaisesRegex(ValueError, "frozen input changed"):
            runtime.run(changed_request)

    def test_primary_graph_pauses_for_owner_and_resumes_without_repeating_model_work(
        self,
    ) -> None:
        risky = replace(
            _outcome(),
            action=ConversationAction.HANDOFF,
            send_policy=SendPolicyDisposition.HUMAN_APPROVAL_REQUIRED,
            reason_codes=("owner_approval_required",),
        )
        manufacturing = _Manufacturing()
        agent = _Agent(risky)
        persistence = _Persistence()
        runtime = LangGraphPrimaryExecution(
            checkpointer=InMemorySaver(),
            manufacturing=manufacturing,
            agent=agent,
        )
        request = InquiryPrimaryRequest(
            graph_run_id="langgraph-primary:owner-review",
            work_item_id="work-owner",
            agent_run_id="run-1",
            conversation_id="conversation-1",
            message_id="message-1",
            inquiry_id="inquiry-1",
            inquiry_version=3,
            case_snapshot=_case(),
            turn=_turn(),
            persistence=persistence,
            analysis_revision_id=None,
            drawing_processing=False,
        )

        paused = runtime.run(request)
        resumed = runtime.resume(
            InquiryPrimaryResume(
                graph_run_id=request.graph_run_id,
                approved_by="owner-001",
                decision_reference="owner-task:task-1",
                current_inquiry_version=3,
                current_case_snapshot=_case(),
            )
        )

        self.assertEqual(paused.status, PrimaryExecutionStatus.PAUSED)
        self.assertIsNotNone(resumed)
        assert resumed is not None
        self.assertEqual(resumed.status, PrimaryExecutionStatus.COMPLETED)
        self.assertEqual(agent.calls, 1)
        self.assertEqual(manufacturing.calls, 1)
        self.assertEqual(persistence.complete_calls, 1)
        self.assertEqual(
            runtime.inspect(request.graph_run_id)["owner_review_status"],
            "resumed",
        )

    def test_primary_resume_marks_a_changed_customer_message_stale(self) -> None:
        risky = replace(
            _outcome(),
            send_policy=SendPolicyDisposition.HUMAN_APPROVAL_REQUIRED,
        )
        agent = _Agent(risky)
        runtime = LangGraphPrimaryExecution(
            checkpointer=InMemorySaver(),
            manufacturing=_Manufacturing(),
            agent=agent,
        )
        persistence = _Persistence()
        request = InquiryPrimaryRequest(
            graph_run_id="langgraph-primary:owner-stale",
            work_item_id="work-owner-stale",
            agent_run_id="run-1",
            conversation_id="conversation-1",
            message_id="message-1",
            inquiry_id="inquiry-1",
            inquiry_version=3,
            case_snapshot=_case(),
            turn=_turn(),
            persistence=persistence,
            analysis_revision_id=None,
            drawing_processing=False,
        )
        self.assertEqual(
            runtime.run(request).status,
            PrimaryExecutionStatus.PAUSED,
        )
        changed = replace(
            _case(),
            latest_message_id="message-2",
            input_fingerprint=sha256(b"primary-case-2").hexdigest(),
        )

        resumed = runtime.resume(
            InquiryPrimaryResume(
                graph_run_id=request.graph_run_id,
                approved_by="owner-001",
                decision_reference="owner-task:task-1",
                current_inquiry_version=4,
                current_case_snapshot=changed,
            )
        )

        self.assertIsNotNone(resumed)
        assert resumed is not None
        self.assertEqual(resumed.status, PrimaryExecutionStatus.STALE)
        repeated = runtime.run(request)
        self.assertEqual(repeated.status, PrimaryExecutionStatus.STALE)
        self.assertEqual(agent.calls, 1)

    def test_primary_resume_marks_a_changed_context_policy_stale(self) -> None:
        risky = replace(
            _outcome(),
            send_policy=SendPolicyDisposition.HUMAN_APPROVAL_REQUIRED,
        )
        saver = InMemorySaver()
        manufacturing = _Manufacturing()
        agent = _Agent(risky)
        first_runtime = LangGraphPrimaryExecution(
            checkpointer=saver,
            manufacturing=manufacturing,
            agent=agent,
        )
        persistence = _Persistence()
        request = InquiryPrimaryRequest(
            graph_run_id="langgraph-primary:policy-stale",
            work_item_id="work-policy-stale",
            agent_run_id="run-1",
            conversation_id="conversation-1",
            message_id="message-1",
            inquiry_id="inquiry-1",
            inquiry_version=3,
            case_snapshot=_case(),
            turn=_turn(),
            persistence=persistence,
            analysis_revision_id=None,
            drawing_processing=False,
        )
        self.assertEqual(
            first_runtime.run(request).status,
            PrimaryExecutionStatus.PAUSED,
        )
        policies = default_context_policies()
        policies[AgentContextTarget.MANUFACTURING] = replace(
            policies[AgentContextTarget.MANUFACTURING],
            policy_version="manufacturing-context-v-next",
        )
        deployed_runtime = LangGraphPrimaryExecution(
            checkpointer=saver,
            manufacturing=manufacturing,
            agent=agent,
            context_assembler=ContextAssembler(policies=policies),
        )

        resumed = deployed_runtime.resume(
            InquiryPrimaryResume(
                graph_run_id=request.graph_run_id,
                approved_by="owner-001",
                decision_reference="owner-task:task-policy",
                current_inquiry_version=3,
                current_case_snapshot=_case(),
            )
        )

        self.assertIsNotNone(resumed)
        assert resumed is not None
        self.assertEqual(resumed.status, PrimaryExecutionStatus.STALE)
        self.assertIn(
            "manufacturing_context_policy_changed",
            deployed_runtime.inspect(request.graph_run_id)["resume_reason_codes"],
        )
        self.assertEqual(agent.calls, 1)

    def test_primary_resume_rejects_an_incompatible_graph_schema(self) -> None:
        risky = replace(
            _outcome(),
            send_policy=SendPolicyDisposition.HUMAN_APPROVAL_REQUIRED,
        )
        saver = InMemorySaver()
        manufacturing = _Manufacturing()
        agent = _Agent(risky)
        current_runtime = LangGraphPrimaryExecution(
            checkpointer=saver,
            manufacturing=manufacturing,
            agent=agent,
        )
        request = InquiryPrimaryRequest(
            graph_run_id="langgraph-primary:graph-version",
            work_item_id="work-graph-version",
            agent_run_id="run-1",
            conversation_id="conversation-1",
            message_id="message-1",
            inquiry_id="inquiry-1",
            inquiry_version=3,
            case_snapshot=_case(),
            turn=_turn(),
            persistence=_Persistence(),
            analysis_revision_id=None,
            drawing_processing=False,
        )
        self.assertEqual(
            current_runtime.run(request).status,
            PrimaryExecutionStatus.PAUSED,
        )
        deployed_runtime = _IncompatibleGraphRuntime(
            checkpointer=saver,
            manufacturing=manufacturing,
            agent=agent,
        )

        with self.assertRaisesRegex(RuntimeError, "graph version is incompatible"):
            deployed_runtime.resume(
                InquiryPrimaryResume(
                    graph_run_id=request.graph_run_id,
                    approved_by="owner-001",
                    decision_reference="owner-task:graph-version",
                    current_inquiry_version=3,
                    current_case_snapshot=_case(),
                )
            )

    def test_primary_resume_marks_new_drawing_decisions_stale(self) -> None:
        risky = replace(
            _outcome(),
            send_policy=SendPolicyDisposition.HUMAN_APPROVAL_REQUIRED,
        )
        runtime = LangGraphPrimaryExecution(
            checkpointer=InMemorySaver(),
            manufacturing=_Manufacturing(),
            agent=_Agent(risky),
        )
        persistence = _Persistence()
        request = InquiryPrimaryRequest(
            graph_run_id="langgraph-primary:owner-decision-stale",
            work_item_id="work-owner-decision-stale",
            agent_run_id="run-1",
            conversation_id="conversation-1",
            message_id="message-1",
            inquiry_id="inquiry-1",
            inquiry_version=3,
            case_snapshot=_case(),
            turn=_turn(),
            persistence=persistence,
            analysis_revision_id=None,
            drawing_processing=False,
        )
        self.assertEqual(
            runtime.run(request).status,
            PrimaryExecutionStatus.PAUSED,
        )
        changed = replace(
            _case(),
            decision_ids=("decision-new",),
            input_fingerprint=sha256(b"new-drawing-decision").hexdigest(),
        )

        resumed = runtime.resume(
            InquiryPrimaryResume(
                graph_run_id=request.graph_run_id,
                approved_by="owner-001",
                decision_reference="drawing-review-command:decision-new",
                current_inquiry_version=3,
                current_case_snapshot=changed,
            )
        )

        self.assertIsNotNone(resumed)
        assert resumed is not None
        self.assertEqual(resumed.status, PrimaryExecutionStatus.STALE)
        self.assertIn(
            "drawing_decisions_changed",
            runtime.inspect(request.graph_run_id)["resume_reason_codes"],
        )


if __name__ == "__main__":
    unittest.main()
