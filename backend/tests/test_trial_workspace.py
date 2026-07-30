from __future__ import annotations

import json
import unittest
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from factory_rfq.domain.model import ArchivedAttachmentRef
from factory_rfq.manufacturing import (
    ManualWorkState,
    ManualWorkType,
    ManufacturingAnalysisModule,
    QuoteAnalysisStatus,
)
from factory_rfq.trial.contracts import (
    AgentRunSpec,
    CandidateRequirementInput,
    CompleteAgentRun,
    ConfirmCandidate,
    CustomerIntent,
    DrawingAnalysisRevisionDraft,
    DrawingAnalysisRevisionVersions,
    DrawingAnalysisSnapshot,
    DrawingEvidenceSnapshot,
    DrawingQuoteBasis,
    DrawingReviewCandidateSnapshot,
    DrawingReviewDecisionAction,
    DrawingReviewDecisionInput,
    DrawingReviewItemSnapshot,
    DrawingReviewType,
    EvaluationVerdict,
    FrozenDrawingInput,
    MessageSafety,
    NodeObservation,
    NodeStatus,
    ReceiveCustomerMessage,
    ReplayOutput,
    ResolveManufacturingWork,
    ResponseEvaluationInput,
    SettleDrawingReanalysis,
    SettleInitialDrawingAnalysis,
    StoredTrialEvent,
    TrialAgentAction,
    WorkStatus,
    WorkTrigger,
)
from factory_rfq.trial.inquiry_case import build_inquiry_case_snapshot
from factory_rfq.trial.jsonl import JsonlTrialEventStore, TrialEventLogCorrupted
from factory_rfq.trial.memory import InMemoryTrialEventStore
from factory_rfq.trial.workspace import (
    TrialIdempotencyConflict,
    TrialQuoteBasisStale,
    TrialWorkspace,
)

NOW = datetime(2026, 7, 14, 9, 0, tzinfo=UTC)


class SequenceIds:
    def __init__(self) -> None:
        self._next = 0

    def __call__(self) -> str:
        self._next += 1
        return f"id-{self._next:03d}"


class CapturingReplayRunner:
    def __init__(self, output: ReplayOutput) -> None:
        self.output = output
        self.inputs = []

    def run(self, replay_input):  # type: ignore[no-untyped-def]
        self.inputs.append(replay_input)
        return self.output


class DrawingBasisValidationRaceStore(InMemoryTrialEventStore):
    """Inject one concurrent workspace write at the validation CAS boundary."""

    def __init__(self) -> None:
        super().__init__()
        self.before_validation_commit: Callable[[], None] | None = None
        self._injected = False

    def append_if_revision(
        self,
        events: tuple[StoredTrialEvent, ...],
        *,
        expected_revision: int,
    ) -> bool:
        if (
            not self._injected
            and self.before_validation_commit is not None
            and any(item.kind == "drawing_quote_basis_validated" for item in events)
        ):
            self._injected = True
            self.before_validation_commit()
        return super().append_if_revision(events, expected_revision=expected_revision)


class TrialWorkspaceTests(unittest.TestCase):
    def make_workspace(
        self,
        event_store: InMemoryTrialEventStore | None = None,
    ) -> TrialWorkspace:
        return TrialWorkspace(
            event_store=event_store or InMemoryTrialEventStore(),
            id_factory=SequenceIds(),
        )

    def receive(
        self,
        workspace: TrialWorkspace,
        *,
        source_message_id: str,
        text: str,
        at: datetime = NOW,
        safety: MessageSafety = MessageSafety.NORMAL,
    ):
        return workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id=source_message_id,
                customer_ref="customer-A",
                redacted_text=text,
                received_at=at,
                safety=safety,
            )
        )

    def test_manufacturing_analysis_is_append_only_and_reloads(self) -> None:
        store = InMemoryTrialEventStore()
        workspace = self.make_workspace(store)
        receipt = self.receive(
            workspace,
            source_message_id="source-manufacturing-analysis",
            text="请报价100件。",
        )
        case = build_inquiry_case_snapshot(
            conversation=workspace.view_conversation(receipt.conversation_id),
            drawing_package=None,
            model_version="deepseek-v4-pro",
            rule_version="rules-v1",
            knowledge_version="knowledge-v1",
            captured_at=NOW,
        )
        analysis = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)

        recorded = workspace.record_manufacturing_analysis(analysis)
        duplicate = workspace.record_manufacturing_analysis(analysis)
        reloaded = self.make_workspace(store)

        self.assertEqual(recorded, analysis)
        self.assertEqual(duplicate.id, analysis.id)
        self.assertEqual(
            reloaded.latest_manufacturing_analysis(receipt.conversation_id),
            analysis,
        )

    def test_manufacturing_work_resolution_is_append_only_idempotent_and_reloads(
        self,
    ) -> None:
        store = InMemoryTrialEventStore()
        workspace = self.make_workspace(store)
        receipt = self.receive(
            workspace,
            source_message_id="source-manufacturing-resolution",
            text="请报价100件。",
        )
        case = build_inquiry_case_snapshot(
            conversation=workspace.view_conversation(receipt.conversation_id),
            drawing_package=None,
            model_version="deepseek-v4-pro",
            rule_version="rules-v1",
            knowledge_version="knowledge-v1",
            captured_at=NOW,
        )
        base = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)
        work = replace(
            base.manual_work_items[0],
            key="internal-engineering:fixture",
            work_type=ManualWorkType.INTERNAL_ENGINEERING,
            title="内部工程复核",
            detail="确认装夹方案",
            owner_action_required=True,
            state=ManualWorkState.OPEN,
        )
        analysis = replace(
            base,
            internal_reviews=(work.detail,),
            manual_work_items=(work,),
            quote_status=QuoteAnalysisStatus.PRELIMINARY_READY,
        )
        workspace.record_manufacturing_analysis(analysis)
        command = ResolveManufacturingWork(
            command_id="resolve-manufacturing-001",
            conversation_id=receipt.conversation_id,
            manufacturing_analysis_id=analysis.id,
            expected_case_fingerprint=analysis.case_fingerprint,
            work_item_keys=(work.key,),
            note="夹具与检测方案可行",
            resolved_by="owner",
            resolved_at=NOW + timedelta(minutes=1),
        )

        first = workspace.resolve_manufacturing_work(command)
        duplicate = workspace.resolve_manufacturing_work(
            replace(command, resolved_at=command.resolved_at + timedelta(seconds=5))
        )
        reloaded = self.make_workspace(store)

        self.assertEqual(first, duplicate)
        self.assertEqual(
            reloaded.resolved_manufacturing_work_keys(analysis.id),
            (work.key,),
        )
        carried_work = replace(
            work,
            key="internal-engineering:fixture-v2",
        )
        refreshed_analysis = replace(
            analysis,
            id="manufacturing-analysis:refreshed",
            case_fingerprint="b" * 64,
            manual_work_items=(carried_work,),
        )
        workspace.record_manufacturing_analysis(refreshed_analysis)
        self.assertEqual(
            workspace.resolved_manufacturing_work_keys(refreshed_analysis.id),
            (carried_work.key,),
        )
        with self.assertRaises(TrialIdempotencyConflict):
            workspace.resolve_manufacturing_work(
                replace(command, note="复用命令但修改说明")
            )

    def test_public_channel_to_worker_interface_preserves_only_recent_four_turns(self) -> None:
        workspace = self.make_workspace()

        for index in range(5):
            receipt = self.receive(
                workspace,
                source_message_id=f"source-{index}",
                text=f"客户消息 {index}",
                at=NOW + timedelta(minutes=index),
            )
            work = workspace.claim_next(worker_id="worker-one", claimed_at=NOW)
            self.assertIsNotNone(work)
            assert work is not None
            run = workspace.begin_agent_run(
                AgentRunSpec(
                    work_item_id=work.id,
                    model_name="deepseek-v4-pro",
                    prompt_version="prompt-v1",
                    skill_versions=("clarify-material-v1",),
                    rule_version="rules-v1",
                    code_version="abc123",
                    started_at=NOW,
                )
            )
            workspace.record_node(
                NodeObservation(
                    run_id=run.id,
                    name="generate_reply",
                    status=NodeStatus.SUCCEEDED,
                    duration_ms=12,
                    input_summary=(("message_kind", "customer_text"),),
                    output_summary=(("action", "reply"),),
                    evidence_refs=(f"message:{receipt.message_id}",),
                    observed_at=NOW,
                )
            )
            workspace.complete_agent_run(
                CompleteAgentRun(
                    run_id=run.id,
                    action=TrialAgentAction.REPLY,
                    redacted_response_text=f"客服回复 {index}",
                    candidates=(),
                    requested_fields=(),
                    guided_fields=(),
                    completed_at=NOW,
                )
            )

        context = workspace.context_for_agent(receipt.conversation_id)

        self.assertEqual(len(context.recent_turns), 4)
        self.assertEqual(context.recent_turns[0].customer_text, "客户消息 1")
        self.assertEqual(context.recent_turns[-1].agent_response_text, "客服回复 4")
        self.assertNotIn("客户消息 0", repr(context))

    def test_candidate_requirement_keeps_history_and_marks_conflicting_values(self) -> None:
        workspace = self.make_workspace()
        first = self.receive(
            workspace,
            source_message_id="source-1",
            text="先做 100 件",
        )
        response_one = self._complete_next(
            workspace,
            source_message_id="source-1",
            candidates=(
                CandidateRequirementInput(
                    field="quantity",
                    value="100",
                    source_message_id=first.message_id,
                ),
            ),
        )
        second = self.receive(
            workspace,
            source_message_id="source-2",
            text="改成 200 件",
            at=NOW + timedelta(minutes=1),
        )
        self._complete_next(
            workspace,
            source_message_id="source-2",
            candidates=(
                CandidateRequirementInput(
                    field="quantity",
                    value="200",
                    source_message_id=second.message_id,
                ),
            ),
        )

        view = workspace.view_conversation(first.conversation_id)
        quantity = next(item for item in view.requirements if item.field == "quantity")

        self.assertTrue(quantity.has_conflict)
        self.assertEqual([entry.value for entry in quantity.history], ["100", "200"])
        self.assertEqual(quantity.current_value, None)
        self.assertEqual(view.responses[0].id, response_one.id)

    def test_surface_treatment_detail_refines_the_existing_value_without_conflict(
        self,
    ) -> None:
        workspace = self.make_workspace()
        first = self.receive(
            workspace,
            source_message_id="source-surface-drawing",
            text="图纸上传完成。",
        )
        self._complete_next(
            workspace,
            source_message_id="source-surface-drawing",
            candidates=(
                CandidateRequirementInput(
                    field="surface_treatment",
                    value="黑色硬质阳极氧化",
                    source_message_id=first.message_id,
                ),
            ),
        )
        second = self.receive(
            workspace,
            source_message_id="source-surface-detail",
            text="膜厚按50±10μm。",
            at=NOW + timedelta(minutes=1),
        )
        self._complete_next(
            workspace,
            source_message_id="source-surface-detail",
            candidates=(
                CandidateRequirementInput(
                    field="surface_treatment",
                    value="黑色硬质阳极氧化，膜厚50±10μm",
                    source_message_id=second.message_id,
                ),
            ),
        )

        view = workspace.view_conversation(first.conversation_id)
        surface = next(
            item
            for item in view.requirements
            if item.field == "surface_treatment"
        )

        self.assertFalse(surface.has_conflict)
        self.assertEqual(
            surface.current_value,
            "黑色硬质阳极氧化，膜厚50±10μm",
        )
        self.assertEqual(
            [item.value for item in surface.history],
            ["黑色硬质阳极氧化", "黑色硬质阳极氧化，膜厚50±10μm"],
        )

    def test_hard_anodize_is_not_treated_as_a_detail_of_regular_anodize(
        self,
    ) -> None:
        workspace = self.make_workspace()
        first = self.receive(
            workspace,
            source_message_id="source-regular-anodize",
            text="黑色阳极氧化。",
        )
        self._complete_next(
            workspace,
            source_message_id="source-regular-anodize",
            candidates=(
                CandidateRequirementInput(
                    field="surface_treatment",
                    value="黑色阳极氧化",
                    source_message_id=first.message_id,
                ),
            ),
        )
        second = self.receive(
            workspace,
            source_message_id="source-hard-anodize",
            text="改成黑色硬质阳极氧化。",
            at=NOW + timedelta(minutes=1),
        )
        self._complete_next(
            workspace,
            source_message_id="source-hard-anodize",
            candidates=(
                CandidateRequirementInput(
                    field="surface_treatment",
                    value="黑色硬质阳极氧化",
                    source_message_id=second.message_id,
                ),
            ),
        )

        surface = next(
            item
            for item in workspace.view_conversation(first.conversation_id).requirements
            if item.field == "surface_treatment"
        )

        self.assertTrue(surface.has_conflict)
        self.assertIsNone(surface.current_value)

    def test_response_limits_questions_and_disallows_repeated_guidance_for_one_field(self) -> None:
        workspace = self.make_workspace()
        self.receive(workspace, source_message_id="source-1", text="材料我不知道")

        with self.assertRaisesRegex(ValueError, "at most three"):
            self._complete_next(
                workspace,
                source_message_id="source-1",
                requested_fields=("material", "quantity", "tolerance", "delivery"),
            )

        # The rejected completion leaves the claimed work available to the same worker/run.
        run_id = workspace.list_runs()[0].id
        workspace.complete_agent_run(
            CompleteAgentRun(
                run_id=run_id,
                action=TrialAgentAction.REQUEST_INFORMATION,
                redacted_response_text="零件用在哪里？",
                candidates=(),
                requested_fields=("material",),
                guided_fields=("material",),
                completed_at=NOW,
            )
        )
        self.receive(
            workspace,
            source_message_id="source-2",
            text="我还是不知道",
            at=NOW + timedelta(minutes=1),
        )

        with self.assertRaisesRegex(ValueError, "already been guided"):
            self._complete_next(
                workspace,
                source_message_id="source-2",
                requested_fields=("material",),
                guided_fields=("material",),
            )

    def test_owner_confirms_one_existing_candidate_without_losing_conflict_history(self) -> None:
        workspace = self.make_workspace()
        first = self.receive(workspace, source_message_id="source-1", text="先做 100 件")
        self._complete_next(
            workspace,
            source_message_id="source-1",
            candidates=(CandidateRequirementInput("quantity", "100", first.message_id),),
        )
        second = self.receive(
            workspace,
            source_message_id="source-2",
            text="改成 200 件",
            at=NOW + timedelta(minutes=1),
        )
        self._complete_next(
            workspace,
            source_message_id="source-2",
            candidates=(CandidateRequirementInput("quantity", "200", second.message_id),),
        )

        requirement = workspace.confirm_candidate(
            ConfirmCandidate(
                conversation_id=first.conversation_id,
                field="quantity",
                value="200",
                source_message_id=second.message_id,
                confirmed_at=NOW + timedelta(minutes=2),
            )
        )

        self.assertEqual(requirement.current_value, "200")
        self.assertTrue(requirement.current_value_confirmed)
        self.assertFalse(requirement.has_conflict)
        self.assertEqual([entry.value for entry in requirement.history], ["100", "200"])
        with self.assertRaisesRegex(ValueError, "already exist"):
            workspace.confirm_candidate(
                ConfirmCandidate(
                    conversation_id=first.conversation_id,
                    field="quantity",
                    value="300",
                    confirmed_at=NOW,
                )
            )

    def test_conversation_can_link_once_to_authoritative_inquiry_without_calling_it(self) -> None:
        workspace = self.make_workspace()
        receipt = self.receive(workspace, source_message_id="source-1", text="做一个支架")

        linked = workspace.link_inquiry(receipt.conversation_id, "inquiry-001")

        self.assertEqual(linked.inquiry_id, "inquiry-001")
        self.assertEqual(
            workspace.context_for_agent(receipt.conversation_id).inquiry_id,
            "inquiry-001",
        )
        workspace.link_inquiry(receipt.conversation_id, "inquiry-001")
        with self.assertRaisesRegex(ValueError, "cannot be rebound"):
            workspace.link_inquiry(receipt.conversation_id, "inquiry-other")

    def test_price_negotiation_is_observed_and_creates_non_authoritative_owner_task(self) -> None:
        workspace = self.make_workspace()
        receipt = self.receive(
            workspace,
            source_message_id="source-1",
            text="价格太高，能不能降价",
        )

        response = self._complete_next(
            workspace,
            source_message_id="source-1",
            customer_intent=CustomerIntent.PRICE_NEGOTIATION,
        )

        view = workspace.view_conversation(receipt.conversation_id)
        self.assertEqual(response.customer_intent, CustomerIntent.PRICE_NEGOTIATION)
        self.assertEqual(len(view.owner_tasks), 1)
        self.assertEqual(view.owner_tasks[0].kind.value, "price_negotiation")
        self.assertEqual(workspace.list_owner_tasks(), view.owner_tasks)

    def test_failed_run_keeps_nodes_and_can_be_explicitly_retried(self) -> None:
        workspace = self.make_workspace()
        self.receive(workspace, source_message_id="source-1", text="做一个支架")
        work = workspace.claim_next(worker_id="worker-one", claimed_at=NOW)
        assert work is not None
        run = workspace.begin_agent_run(
            AgentRunSpec(
                work_item_id=work.id,
                model_name="deepseek-v4-pro",
                prompt_version="prompt-v1",
                skill_versions=("intake-v1",),
                rule_version="rules-v1",
                code_version="abc123",
                started_at=NOW,
            )
        )
        workspace.record_node(
            NodeObservation(
                run_id=run.id,
                name="model_call",
                status=NodeStatus.FAILED,
                duration_ms=500,
                input_summary=(("mode", "normal"),),
                output_summary=(),
                evidence_refs=(),
                observed_at=NOW,
                error_code="ModelTimeout",
            )
        )

        failed = workspace.fail_agent_run(
            run.id,
            error_code="ModelTimeout",
            failed_at=NOW + timedelta(seconds=1),
        )

        self.assertEqual(failed.status.value, "failed")
        self.assertEqual(workspace.view_run(run.id).nodes[0].error_code, "ModelTimeout")
        with self.assertRaisesRegex(ValueError, "compact type/code"):
            workspace.fail_agent_run(
                run.id,
                error_code="Model timeout included a raw exception message",
                failed_at=NOW,
            )
        retried = workspace.retry_work(work.id, requested_at=NOW + timedelta(seconds=2))
        self.assertEqual(retried.status.value, "pending")
        self.assertEqual(
            workspace.claim_next(worker_id="worker-two", claimed_at=NOW).id,
            work.id,
        )

    def test_agent_nodes_are_ordered_and_reject_secrets_or_hidden_reasoning(self) -> None:
        workspace = self.make_workspace()
        self.receive(workspace, source_message_id="source-1", text="需要加工一个支架")
        work = workspace.claim_next(worker_id="worker-one", claimed_at=NOW)
        assert work is not None
        run = workspace.begin_agent_run(
            AgentRunSpec(
                work_item_id=work.id,
                model_name="deepseek-v4-pro",
                prompt_version="prompt-v1",
                skill_versions=("intake-v1",),
                rule_version="rules-v1",
                code_version="abc123",
                started_at=NOW,
            )
        )
        workspace.record_node(
            NodeObservation(
                run_id=run.id,
                name="extract_candidates",
                status=NodeStatus.SUCCEEDED,
                duration_ms=8,
                input_summary=(("message_count", "1"),),
                output_summary=(("candidate_count", "0"),),
                evidence_refs=("message:id-002",),
                observed_at=NOW,
                input_tokens=16,
                output_tokens=7,
                estimated_cost_micros=3,
            )
        )

        for forbidden in ("api_key", "chain_of_thought", "hidden_reasoning"):
            with self.subTest(forbidden=forbidden), self.assertRaises(ValueError):
                workspace.record_node(
                    NodeObservation(
                        run_id=run.id,
                        name="unsafe",
                        status=NodeStatus.SUCCEEDED,
                        duration_ms=1,
                        input_summary=((forbidden, "must-not-be-saved"),),
                        output_summary=(),
                        evidence_refs=(),
                        observed_at=NOW,
                    )
                )

        view = workspace.view_run(run.id)
        self.assertEqual(view.nodes[0].sequence, 1)
        self.assertEqual(view.total_input_tokens, 16)
        self.assertEqual(view.total_output_tokens, 7)
        self.assertEqual(view.estimated_cost_micros, 3)
        self.assertNotIn("must-not-be-saved", repr(view))

    def test_each_agent_response_can_be_evaluated_independently(self) -> None:
        workspace = self.make_workspace()
        receipt = self.receive(workspace, source_message_id="source-1", text="做 10 件")
        response = self._complete_next(workspace, source_message_id="source-1")

        evaluation = workspace.evaluate_response(
            ResponseEvaluationInput(
                command_id="evaluation-1",
                response_id=response.id,
                verdict=EvaluationVerdict.PARTIAL,
                expected_action=TrialAgentAction.REQUEST_INFORMATION,
                expected_fields=("material",),
                issue_tags=("missing_question",),
                note="还应该询问材料",
                evaluated_at=NOW,
            )
        )

        view = workspace.view_conversation(receipt.conversation_id)
        self.assertEqual(evaluation.response_id, response.id)
        self.assertEqual(view.evaluations, (evaluation,))

        repeated = workspace.evaluate_response(
            ResponseEvaluationInput(
                command_id="evaluation-1",
                response_id=response.id,
                verdict=EvaluationVerdict.PARTIAL,
                expected_action=TrialAgentAction.REQUEST_INFORMATION,
                expected_fields=("material",),
                issue_tags=("missing_question",),
                note="还应该询问材料",
                evaluated_at=NOW,
            )
        )
        self.assertEqual(repeated, evaluation)
        self.assertEqual(
            len(workspace.view_conversation(receipt.conversation_id).evaluations),
            1,
        )

    def test_replay_uses_annotations_but_has_no_messages_queue_or_storage_side_effects(
        self,
    ) -> None:
        store = InMemoryTrialEventStore()
        workspace = TrialWorkspace(event_store=store, id_factory=SequenceIds())
        receipt = self.receive(workspace, source_message_id="source-1", text="做 10 件")
        response = self._complete_next(workspace, source_message_id="source-1")
        workspace.evaluate_response(
            ResponseEvaluationInput(
                command_id="evaluation-replay-1",
                response_id=response.id,
                verdict=EvaluationVerdict.INCORRECT,
                expected_action=TrialAgentAction.REQUEST_INFORMATION,
                expected_fields=("material", "tolerance"),
                issue_tags=("wrong_action",),
                note="应继续补问",
                evaluated_at=NOW,
            )
        )
        before = store.read_all()
        runner = CapturingReplayRunner(
            ReplayOutput(
                action=TrialAgentAction.REQUEST_INFORMATION,
                extracted_fields=("quantity",),
                requested_fields=("material", "tolerance"),
                redacted_response_text="请补充材料和公差",
            )
        )

        report = workspace.replay(receipt.conversation_id, runner=runner)

        self.assertTrue(runner.inputs[0].dry_run)
        self.assertEqual(len(runner.inputs[0].turns), 1)
        self.assertEqual(report.evaluated_responses, 1)
        self.assertEqual(report.action_matches, 1)
        self.assertEqual(report.requested_fields_matches, 1)
        self.assertEqual(store.read_all(), before)
        self.assertIsNone(workspace.claim_next(worker_id="worker-two", claimed_at=NOW))

    def test_targeted_replay_receives_historical_guidance_negotiation_and_conflicts(
        self,
    ) -> None:
        workspace = self.make_workspace()
        first = self.receive(workspace, source_message_id="source-r1", text="先做100件")
        first_response = self._complete_next(
            workspace,
            source_message_id="source-r1",
            candidates=(CandidateRequirementInput("quantity", "100", first.message_id),),
            requested_fields=("material",),
            guided_fields=("material",),
            customer_intent=CustomerIntent.PRICE_NEGOTIATION,
        )
        second = self.receive(
            workspace,
            source_message_id="source-r2",
            text="数量改成200件",
            at=NOW + timedelta(minutes=1),
        )
        self._complete_next(
            workspace,
            source_message_id="source-r2",
            candidates=(CandidateRequirementInput("quantity", "200", second.message_id),),
        )
        self.receive(
            workspace,
            source_message_id="source-r3",
            text="继续",
            at=NOW + timedelta(minutes=2),
        )
        target = self._complete_next(workspace, source_message_id="source-r3")
        for command_id, response in (
            ("evaluation-first", first_response),
            ("evaluation-target", target),
        ):
            workspace.evaluate_response(
                ResponseEvaluationInput(
                    command_id=command_id,
                    response_id=response.id,
                    verdict=EvaluationVerdict.PARTIAL,
                    expected_action=None,
                    expected_fields=(),
                    issue_tags=(),
                    note="",
                    evaluated_at=NOW,
                )
            )
        runner = CapturingReplayRunner(
            ReplayOutput(
                action=TrialAgentAction.REPLY,
                extracted_fields=(),
                requested_fields=(),
                redacted_response_text="已收到",
            )
        )

        report = workspace.replay(
            first.conversation_id,
            runner=runner,
            target_response_id=target.id,
        )

        self.assertEqual(report.evaluated_responses, 1)
        self.assertEqual(len(runner.inputs), 1)
        replay_input = runner.inputs[0]
        self.assertEqual(replay_input.guided_fields, ("material",))
        self.assertEqual(replay_input.price_negotiation_attempts, 1)
        quantity = next(item for item in replay_input.requirements if item.field == "quantity")
        self.assertEqual([entry.value for entry in quantity.history], ["100", "200"])

    def test_abuse_or_spam_closes_session_and_normal_business_message_opens_a_new_one(self) -> None:
        workspace = self.make_workspace()
        first = self.receive(workspace, source_message_id="source-1", text="先问个价格")
        abusive = self.receive(
            workspace,
            source_message_id="source-2",
            text="[已脱敏辱骂]",
            at=NOW + timedelta(seconds=1),
            safety=MessageSafety.ABUSIVE,
        )

        self.assertFalse(abusive.accepted_for_processing)
        self.assertEqual(abusive.conversation_id, first.conversation_id)
        self.assertEqual(workspace.view_conversation(first.conversation_id).status.value, "closed")
        self.assertIsNone(workspace.claim_next(worker_id="worker-one", claimed_at=NOW))

        reopened = self.receive(
            workspace,
            source_message_id="source-3",
            text="恢复正常，想加工 20 件",
            at=NOW + timedelta(minutes=2),
        )
        self.assertNotEqual(reopened.conversation_id, first.conversation_id)
        self.assertEqual(reopened.reopened_from_conversation_id, first.conversation_id)
        self.assertTrue(reopened.accepted_for_processing)

        # Three equal messages in the configured window are deterministic high-confidence spam.
        self.receive(
            workspace, source_message_id="source-4", text="催一下", at=NOW + timedelta(minutes=3)
        )
        self.receive(
            workspace,
            source_message_id="source-5",
            text="催一下",
            at=NOW + timedelta(minutes=3, seconds=1),
        )
        spam = self.receive(
            workspace,
            source_message_id="source-6",
            text="催一下",
            at=NOW + timedelta(minutes=3, seconds=2),
        )
        self.assertFalse(spam.accepted_for_processing)
        self.assertEqual(spam.closed_reason, "spam")

    def test_jsonl_store_reopens_complete_append_only_workspace_state(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "trial-events.jsonl"
            first_workspace = TrialWorkspace(
                event_store=JsonlTrialEventStore(path),
                id_factory=SequenceIds(),
            )
            receipt = self.receive(
                first_workspace,
                source_message_id="source-jsonl",
                text="材料是 6061，数量 50",
            )

            second_workspace = TrialWorkspace(
                event_store=JsonlTrialEventStore(path),
                id_factory=SequenceIds(),
            )
            view = second_workspace.view_conversation(receipt.conversation_id)

            self.assertEqual(view.messages[0].redacted_text, "材料是 6061，数量 50")
            self.assertEqual(len(path.read_text(encoding="utf-8").splitlines()), 3)
            self.assertNotIn("api_key", path.read_text(encoding="utf-8"))

    def test_event_store_executes_operation_only_for_matching_revision(self) -> None:
        event = StoredTrialEvent(
            kind="presentation_permit",
            occurred_at=NOW,
            payload_json='{"quote_version":1}',
        )
        with TemporaryDirectory() as directory:
            stores = (
                InMemoryTrialEventStore(),
                JsonlTrialEventStore(Path(directory) / "permit-events.jsonl"),
            )
            for store in stores:
                with self.subTest(store=type(store).__name__):
                    operations: list[str] = []
                    appended = store.append_and_execute_if_revision(
                        (event,),
                        expected_revision=0,
                        operation=lambda operations=operations: operations.append(
                            "presented"
                        ),
                    )
                    rejected = store.append_and_execute_if_revision(
                        (),
                        expected_revision=0,
                        operation=lambda operations=operations: operations.append("stale"),
                    )

                    self.assertTrue(appended)
                    self.assertFalse(rejected)
                    self.assertEqual(operations, ["presented"])
                    self.assertEqual(store.read_all(), (event,))

    def test_event_store_validates_before_appending_at_matching_revision(self) -> None:
        event = StoredTrialEvent(
            kind="owner_reply_sent",
            occurred_at=NOW,
            payload_json='{"conversation_id":"conversation-001"}',
        )
        with TemporaryDirectory() as directory:
            stores = (
                InMemoryTrialEventStore(),
                JsonlTrialEventStore(Path(directory) / "validated-events.jsonl"),
            )
            for store in stores:
                with self.subTest(store=type(store).__name__):
                    validations: list[str] = []

                    def reject(validations: list[str] = validations) -> None:
                        validations.append("checked")
                        raise ValueError("authoritative inquiry changed")

                    with self.assertRaisesRegex(ValueError, "inquiry changed"):
                        store.validate_and_append_if_revision(
                            (event,),
                            expected_revision=0,
                            validation=reject,
                        )

                    self.assertEqual(validations, ["checked"])
                    self.assertEqual(store.read_all(), ())

    def test_customer_message_work_preempts_queued_manufacturing_refresh(self) -> None:
        workspace = self.make_workspace()
        receipt = self.receive(workspace, source_message_id="source-priority", text="做一个支架")
        first = workspace.claim_next(worker_id="worker-one", claimed_at=NOW)
        self.assertIsNotNone(first)
        self.assertEqual(first.trigger, WorkTrigger.CUSTOMER_MESSAGE)
        workspace.queue_manufacturing_analysis_refresh(
            conversation_id=receipt.conversation_id,
            command_id="refresh-priority",
            requested_at=NOW,
        )
        self.receive(workspace, source_message_id="source-priority-2", text="数量 100 件")

        claimed = workspace.claim_next(worker_id="worker-one", claimed_at=NOW)

        self.assertIsNotNone(claimed)
        self.assertEqual(claimed.trigger, WorkTrigger.CUSTOMER_MESSAGE)

    def test_two_jsonl_store_instances_cannot_claim_the_same_work_twice(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "trial-events.jsonl"
            first = TrialWorkspace(
                event_store=JsonlTrialEventStore(path),
                id_factory=SequenceIds(),
            )
            second = TrialWorkspace(
                event_store=JsonlTrialEventStore(path),
                id_factory=SequenceIds(),
            )
            self.receive(first, source_message_id="source-1", text="做一个支架")

            claimed = first.claim_next(worker_id="worker-one", claimed_at=NOW)
            duplicate = second.claim_next(worker_id="worker-two", claimed_at=NOW)

            self.assertIsNotNone(claimed)
            self.assertIsNone(duplicate)

    def test_source_message_id_rejects_different_content_instead_of_silent_dedupe(
        self,
    ) -> None:
        workspace = self.make_workspace()
        self.receive(workspace, source_message_id="same-source", text="数量 100 件")

        with self.assertRaises(TrialIdempotencyConflict):
            self.receive(workspace, source_message_id="same-source", text="数量改成 200 件")

    def test_partial_jsonl_record_fails_closed(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "trial-events.jsonl"
            path.write_text('{"kind":"partial"', encoding="utf-8")

            with self.assertRaises(TrialEventLogCorrupted):
                JsonlTrialEventStore(path).read_all()

    def _complete_next(
        self,
        workspace: TrialWorkspace,
        *,
        source_message_id: str,
        candidates: tuple[CandidateRequirementInput, ...] = (),
        requested_fields: tuple[str, ...] = (),
        guided_fields: tuple[str, ...] = (),
        sent_manufacturing_question_keys: tuple[str, ...] = (),
        customer_intent: CustomerIntent | None = None,
    ):
        work = workspace.claim_next(worker_id="worker-one", claimed_at=NOW)
        self.assertIsNotNone(work, source_message_id)
        assert work is not None
        run = workspace.begin_agent_run(
            AgentRunSpec(
                work_item_id=work.id,
                model_name="deepseek-v4-pro",
                prompt_version="prompt-v1",
                skill_versions=("intake-v1",),
                rule_version="rules-v1",
                code_version="abc123",
                started_at=NOW,
            )
        )
        workspace.record_node(
            NodeObservation(
                run_id=run.id,
                name="outcome",
                status=NodeStatus.SUCCEEDED,
                duration_ms=10,
                input_summary=(("source_message_id", source_message_id),),
                output_summary=(("candidate_count", str(len(candidates))),),
                evidence_refs=(f"message:{work.message_id}",),
                observed_at=NOW,
            )
        )
        return workspace.complete_agent_run(
            CompleteAgentRun(
                run_id=run.id,
                action=(
                    TrialAgentAction.REQUEST_INFORMATION
                    if requested_fields
                    else TrialAgentAction.REPLY
                ),
                redacted_response_text="已收到",
                candidates=candidates,
                requested_fields=requested_fields,
                guided_fields=guided_fields,
                completed_at=NOW,
                sent_manufacturing_question_keys=sent_manufacturing_question_keys,
                customer_intent=customer_intent,
            )
        )

    def test_manufacturing_question_tracking_does_not_pollute_guided_fields(
        self,
    ) -> None:
        workspace = self.make_workspace()
        receipt = self.receive(
            workspace,
            source_message_id="source-manufacturing-question",
            text="请按图报价。",
        )

        response = self._complete_next(
            workspace,
            source_message_id="source-manufacturing-question",
            requested_fields=(
                "manufacturing-question:customer-question:drawing-weight-unit:abc",
            ),
            sent_manufacturing_question_keys=(
                "customer-question:drawing-weight-unit:abc",
            ),
        )

        self.assertEqual(response.guided_fields, ())
        self.assertEqual(
            response.sent_manufacturing_question_keys,
            ("customer-question:drawing-weight-unit:abc",),
        )
        context = workspace.context_for_agent(receipt.conversation_id)
        self.assertEqual(context.guided_fields, ())
        self.assertEqual(
            context.sent_manufacturing_question_keys,
            ("customer-question:drawing-weight-unit:abc",),
        )

    def test_legacy_manufacturing_keys_in_guided_fields_replay_into_sent_ledger(
        self,
    ) -> None:
        store = InMemoryTrialEventStore()
        workspace = self.make_workspace(store)
        receipt = self.receive(
            workspace,
            source_message_id="source-legacy-manufacturing-question",
            text="请按图报价。",
        )
        self._complete_next(
            workspace,
            source_message_id="source-legacy-manufacturing-question",
            requested_fields=(
                "manufacturing-question:customer-question:drawing-unit:legacy",
            ),
            sent_manufacturing_question_keys=(
                "customer-question:drawing-unit:legacy",
            ),
        )
        legacy_store = InMemoryTrialEventStore()
        for event in store.read_all():
            if event.kind != "run_completed":
                legacy_store.append((event,))
                continue
            payload = json.loads(event.payload_json)
            sent_keys = payload.pop("sent_manufacturing_question_keys")
            payload["guided_fields"] = [
                f"manufacturing-question:{key}" for key in sent_keys
            ]
            legacy_store.append(
                (
                    StoredTrialEvent(
                        kind=event.kind,
                        occurred_at=event.occurred_at,
                        payload_json=json.dumps(
                            payload,
                            ensure_ascii=False,
                            separators=(",", ":"),
                            sort_keys=True,
                        ),
                    ),
                )
            )

        replayed = TrialWorkspace(event_store=legacy_store)
        conversation = replayed.view_conversation(receipt.conversation_id)

        self.assertEqual(conversation.guided_fields, ())
        self.assertEqual(
            conversation.sent_manufacturing_question_keys,
            ("customer-question:drawing-unit:legacy",),
        )

    def test_retired_customer_confirmation_backfill_event_remains_replayable(
        self,
    ) -> None:
        store = InMemoryTrialEventStore()
        store.append(
            (
                StoredTrialEvent(
                    kind="customer_confirmation_backfilled",
                    occurred_at=NOW,
                    payload_json=json.dumps(
                        {
                            "candidate_id": "legacy-candidate",
                            "command_id": "legacy-repair",
                            "conversation_id": "legacy-conversation",
                            "field": "weight_unit",
                            "source_message_id": "legacy-message",
                            "value": "g",
                        },
                        ensure_ascii=False,
                        separators=(",", ":"),
                        sort_keys=True,
                    ),
                ),
            )
        )

        replayed = TrialWorkspace(event_store=store)

        self.assertEqual(replayed.list_conversations(), ())

    def test_replay_rejects_a_malformed_manufacturing_question_ledger(
        self,
    ) -> None:
        store = InMemoryTrialEventStore()
        workspace = self.make_workspace(store)
        self.receive(
            workspace,
            source_message_id="source-malformed-manufacturing-ledger",
            text="请按图报价。",
        )
        self._complete_next(
            workspace,
            source_message_id="source-malformed-manufacturing-ledger",
            requested_fields=("manufacturing-question:customer-question:valid",),
            sent_manufacturing_question_keys=("customer-question:valid",),
        )

        for invalid_keys in (
            ("",),
            ("customer-question:valid", "customer-question:valid"),
            ("customer-question:not-requested",),
        ):
            with self.subTest(invalid_keys=invalid_keys):
                malformed_store = InMemoryTrialEventStore()
                for event in store.read_all():
                    if event.kind != "run_completed":
                        malformed_store.append((event,))
                        continue
                    payload = json.loads(event.payload_json)
                    payload["sent_manufacturing_question_keys"] = list(
                        invalid_keys
                    )
                    malformed_store.append(
                        (
                            StoredTrialEvent(
                                kind=event.kind,
                                occurred_at=event.occurred_at,
                                payload_json=json.dumps(
                                    payload,
                                    ensure_ascii=False,
                                    separators=(",", ":"),
                                    sort_keys=True,
                                ),
                            ),
                        )
                    )

                with self.assertRaises(ValueError):
                    TrialWorkspace(
                        event_store=malformed_store
                    ).list_conversations()


class TrialWorkspacePendingDrawingTests(unittest.TestCase):
    def make_workspace(self, store: InMemoryTrialEventStore | None = None) -> TrialWorkspace:
        return TrialWorkspace(
            event_store=store or InMemoryTrialEventStore(),
            id_factory=SequenceIds(),
        )

    def receive_pending(
        self,
        workspace: TrialWorkspace,
        attachment: ArchivedAttachmentRef,
        *,
        source_message_id: str,
        task_id: str = "drawing-task-pending",
    ):
        return workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id=source_message_id,
                customer_ref="customer-A",
                redacted_text="请按图评估。",
                received_at=NOW,
                attachments=(attachment,),
                pending_drawing_analysis_task_id=task_id,
            )
        )

    def settle_initial(
        self,
        workspace: TrialWorkspace,
        *,
        message_id: str,
        analyses: tuple[DrawingAnalysisSnapshot, ...],
        task_id: str = "drawing-task-pending",
        command_id: str | None = None,
    ):
        return workspace.settle_drawing_analyses(
            SettleInitialDrawingAnalysis(
                command_id=command_id or f"settle-initial:{message_id}:{task_id}",
                message_id=message_id,
                revision=DrawingAnalysisRevisionDraft(
                    analyses=analyses,
                    versions=DrawingAnalysisRevisionVersions(
                        analyzer="fixture-analyzer-v1",
                        model="fixture-vision-v1",
                        prompt="fixture-prompt-v1",
                        verifier="fixture-verifier-v1",
                        policy="fixture-policy-v1",
                    ),
                    recorded_at=NOW,
                    source_task_id=task_id,
                    source_report_id=f"report:{task_id}",
                ),
            )
        )

    def prepare_quote_basis(
        self,
        workspace: TrialWorkspace,
        *,
        inquiry_id: str = "inquiry-quote-basis",
    ) -> tuple[str, DrawingQuoteBasis]:
        receipt = workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-quote-basis",
                customer_ref="customer-A",
                redacted_text="quote this part",
                received_at=NOW,
            )
        )
        workspace.link_inquiry(receipt.conversation_id, inquiry_id)
        gate = workspace.drawing_quote_gate(receipt.conversation_id)
        basis = workspace.record_drawing_quote_basis(
            inquiry_id=inquiry_id,
            quote_version=1,
            gate=gate,
            command_id="record-quote-basis",
            recorded_at=NOW,
        )
        return receipt.conversation_id, basis

    def test_active_drawing_package_snapshot_selects_latest_message_atomically(
        self,
    ) -> None:
        workspace = self.make_workspace()
        first_attachment = _pending_attachment(
            "attachment-first",
            "1" * 64,
        )
        first = self.receive_pending(
            workspace,
            first_attachment,
            source_message_id="source-first-drawing",
            task_id="drawing-task-first",
        )
        self.settle_initial(
            workspace,
            message_id=first.message_id,
            task_id="drawing-task-first",
            analyses=(
                DrawingAnalysisSnapshot(
                    attachment_id=first_attachment.id,
                    attachment_sha256=first_attachment.sha256,
                    disposition="completed",
                    facts=(),
                    blocker_codes=(),
                    parser_version="fixture-v3",
                ),
            ),
        )
        stale_view = workspace.view_conversation(first.conversation_id)

        second_attachment = _pending_attachment(
            "attachment-second",
            "2" * 64,
        )
        second = self.receive_pending(
            workspace,
            second_attachment,
            source_message_id="source-second-drawing",
            task_id="drawing-task-second",
        )

        package = workspace.active_drawing_package_snapshot(
            stale_view.id,
            include_history=True,
        )

        assert package is not None
        self.assertEqual(package.message_id, second.message_id)
        self.assertTrue(package.pending)
        self.assertIsNone(package.analysis_revision_id)
        self.assertEqual(package.analyses, ())
        self.assertEqual(package.revision_history, ())

    def test_initial_settle_persists_explicit_v1_provenance_and_bound_work(
        self,
    ) -> None:
        store = InMemoryTrialEventStore()
        workspace = self.make_workspace(store)
        attachment = _pending_attachment("attachment-provenance", "3" * 64)
        receipt = self.receive_pending(
            workspace,
            attachment,
            source_message_id="source-initial-provenance",
            task_id="drawing-task-provenance",
        )
        analysis = DrawingAnalysisSnapshot(
            attachment_id=attachment.id,
            attachment_sha256=attachment.sha256,
            disposition="analyzed",
            facts=(),
            blocker_codes=(),
            parser_version="fixture-v3",
        )

        work = workspace.settle_drawing_analyses(
            SettleInitialDrawingAnalysis(
                command_id="settle-initial-provenance",
                message_id=receipt.message_id,
                revision=DrawingAnalysisRevisionDraft(
                    analyses=(analysis,),
                    versions=DrawingAnalysisRevisionVersions(
                        analyzer="analyzer-real-v1",
                        model="vision-real-v1",
                        prompt="prompt-real-v1",
                        verifier="verifier-real-v1",
                        policy="policy-real-v1",
                    ),
                    recorded_at=NOW + timedelta(seconds=1),
                    source_task_id="drawing-task-provenance",
                    source_report_id="drawing-report-provenance",
                ),
            )
        )

        revision = workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[0]
        self.assertEqual(revision.version, 1)
        self.assertIsNone(revision.supersedes_revision_id)
        self.assertEqual(revision.source_task_id, "drawing-task-provenance")
        self.assertEqual(revision.source_report_id, "drawing-report-provenance")
        self.assertEqual(revision.versions.model, "vision-real-v1")
        self.assertEqual(revision.recorded_at, NOW + timedelta(seconds=1))
        self.assertEqual(work.analysis_revision_id, revision.id)

        reloaded = self.make_workspace(store)
        self.assertEqual(
            reloaded.drawing_analysis_revisions_for_message(receipt.message_id),
            (revision,),
        )
        self.assertEqual(
            reloaded.work_items_for_message(receipt.message_id)[-1].analysis_revision_id,
            revision.id,
        )
        self.assertEqual(
            sum(
                event.kind == "drawing_analysis_revision_recorded"
                for event in store.read_all()
            ),
            1,
        )

    def test_quote_basis_and_validation_are_append_only_and_idempotent(self) -> None:
        store = InMemoryTrialEventStore()
        workspace = self.make_workspace(store)
        conversation_id, basis = self.prepare_quote_basis(workspace)
        repeated_basis = workspace.record_drawing_quote_basis(
            inquiry_id=basis.inquiry_id,
            quote_version=basis.quote_version,
            gate=workspace.drawing_quote_gate(conversation_id),
            command_id=basis.command_id,
            recorded_at=NOW + timedelta(seconds=1),
        )

        validation = workspace.validate_drawing_quote_basis(
            conversation_id=conversation_id,
            inquiry_id=basis.inquiry_id,
            quote_version=basis.quote_version,
            command_id="validate-quote-basis",
            validated_by="owner-001",
            validated_at=NOW + timedelta(seconds=2),
        )
        repeated_validation = workspace.validate_drawing_quote_basis(
            conversation_id=conversation_id,
            inquiry_id=basis.inquiry_id,
            quote_version=basis.quote_version,
            command_id="validate-quote-basis",
            validated_by="owner-001",
            validated_at=NOW + timedelta(seconds=3),
        )

        self.assertEqual(repeated_basis, basis)
        self.assertEqual(repeated_validation, validation)
        kinds = tuple(event.kind for event in store.read_all())
        self.assertEqual(kinds.count("drawing_quote_basis_recorded"), 1)
        self.assertEqual(kinds.count("drawing_quote_basis_validated"), 1)

    def test_quote_basis_and_validation_survive_jsonl_replay(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "drawing-quote-basis-events.jsonl"
            workspace = TrialWorkspace(
                event_store=JsonlTrialEventStore(path),
                id_factory=SequenceIds(),
            )
            conversation_id, basis = self.prepare_quote_basis(workspace)
            validation = workspace.validate_drawing_quote_basis(
                conversation_id=conversation_id,
                inquiry_id=basis.inquiry_id,
                quote_version=basis.quote_version,
                command_id="validate-quote-basis",
                validated_by="owner-001",
                validated_at=NOW + timedelta(seconds=1),
            )

            reloaded = TrialWorkspace(
                event_store=JsonlTrialEventStore(path),
                id_factory=SequenceIds(),
            )

            self.assertEqual(
                reloaded.drawing_quote_basis_for(
                    basis.inquiry_id,
                    basis.quote_version,
                ),
                basis,
            )
            self.assertEqual(
                reloaded.drawing_quote_basis_validation_for(
                    basis.inquiry_id,
                    basis.quote_version,
                ),
                validation,
            )

    def test_unrelated_workspace_revision_does_not_require_requote(self) -> None:
        workspace = self.make_workspace()
        conversation_id, basis = self.prepare_quote_basis(workspace)

        workspace.record_worker_heartbeat(
            worker_id="worker-unrelated",
            observed_at=NOW + timedelta(seconds=1),
        )
        validation = workspace.validate_drawing_quote_basis(
            conversation_id=conversation_id,
            inquiry_id=basis.inquiry_id,
            quote_version=basis.quote_version,
            command_id="validate-after-heartbeat",
            validated_by="owner-001",
            validated_at=NOW + timedelta(seconds=2),
        )

        self.assertGreater(validation.workspace_revision, basis.workspace_revision)
        self.assertEqual(validation.basis_id, basis.id)

    def test_new_pending_drawing_at_validation_cas_requires_requote(self) -> None:
        store = DrawingBasisValidationRaceStore()
        workspace = self.make_workspace(store)
        conversation_id, basis = self.prepare_quote_basis(workspace)

        def add_pending_drawing() -> None:
            self.receive_pending(
                workspace,
                _pending_attachment(
                    attachment_id="attachment-validation-race",
                    sha256_value="f" * 64,
                ),
                source_message_id="source-validation-race",
            )

        store.before_validation_commit = add_pending_drawing

        with self.assertRaises(TrialQuoteBasisStale):
            workspace.validate_drawing_quote_basis(
                conversation_id=conversation_id,
                inquiry_id=basis.inquiry_id,
                quote_version=basis.quote_version,
                command_id="validate-racing-quote-basis",
                validated_by="owner-001",
                validated_at=NOW + timedelta(seconds=1),
            )

        self.assertIsNone(
            workspace.drawing_quote_basis_validation_for(
                basis.inquiry_id,
                basis.quote_version,
            )
        )

    def test_frozen_drawing_contract_keeps_large_structured_decision_sets(self) -> None:
        decision_ids = tuple(f"decision-{index:03d}-{'x' * 36}" for index in range(150))

        frozen = FrozenDrawingInput(
            run_id="run-large-drawing-input",
            source_message_id="message-large-drawing-input",
            decision_ids=decision_ids,
            frozen_at=NOW,
        )

        self.assertEqual(frozen.decision_ids, decision_ids)
        self.assertGreater(len(",".join(frozen.decision_ids)), 4_000)

    def test_freeze_drawing_input_validates_scope_and_is_idempotent(self) -> None:
        store = InMemoryTrialEventStore()
        workspace = self.make_workspace(store)
        first_attachment = _pending_attachment()
        first_review = DrawingReviewItemSnapshot(
            id="review-freeze-first",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_low_confidence",
            severity="warning",
            affected_field="material",
        )
        first_snapshot = DrawingAnalysisSnapshot(
            attachment_id=first_attachment.id,
            attachment_sha256=first_attachment.sha256,
            disposition="review_required",
            facts=(),
            blocker_codes=(),
            parser_version="fixture-v3",
            review_items=(first_review,),
        )
        first = workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-freeze-first",
                customer_ref="customer-A",
                redacted_text="first drawing",
                received_at=NOW,
                attachments=(first_attachment,),
                drawing_analyses=(first_snapshot,),
            )
        )
        second_attachment = ArchivedAttachmentRef(
            id="attachment-freeze-second",
            filename="second.pdf",
            media_type="application/pdf",
            size_bytes=1024,
            sha256="e" * 64,
            storage_key="accepted/attachment-freeze-second",
        )
        second_review = DrawingReviewItemSnapshot(
            id="review-freeze-second",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_low_confidence",
            severity="warning",
            affected_field="material",
        )
        second_snapshot = DrawingAnalysisSnapshot(
            attachment_id=second_attachment.id,
            attachment_sha256=second_attachment.sha256,
            disposition="review_required",
            facts=(),
            blocker_codes=(),
            parser_version="fixture-v3",
            review_items=(second_review,),
        )
        second = workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-freeze-second",
                customer_ref="customer-A",
                redacted_text="second drawing",
                received_at=NOW,
                attachments=(second_attachment,),
                drawing_analyses=(second_snapshot,),
            )
        )
        second_decision = workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="ignore-freeze-second",
                message_id=second.message_id,
                review_item_id=second_review.id,
                action=DrawingReviewDecisionAction.IGNORE,
                decided_by="owner-001",
                decided_at=NOW,
            )
        )
        other_conversation = workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-freeze-other-conversation",
                customer_ref="customer-B",
                redacted_text="other customer",
                received_at=NOW,
            )
        )
        work = workspace.claim_next(worker_id="worker-freeze", claimed_at=NOW)
        assert work is not None
        run = workspace.begin_agent_run(
            AgentRunSpec(
                work_item_id=work.id,
                model_name="deepseek-v4-pro",
                prompt_version="prompt-v1",
                skill_versions=("intake-v1",),
                rule_version="rules-v1",
                code_version="abc123",
                started_at=NOW,
            )
        )

        with self.assertRaisesRegex(ValueError, "does not match its source message"):
            workspace.freeze_drawing_input(
                run_id=run.id,
                source_message_id=first.message_id,
                decision_ids=(second_decision.id,),
                frozen_at=NOW,
            )
        with self.assertRaisesRegex(ValueError, "unknown decision"):
            workspace.freeze_drawing_input(
                run_id=run.id,
                source_message_id=first.message_id,
                decision_ids=("missing-decision",),
                frozen_at=NOW,
            )
        with self.assertRaisesRegex(ValueError, "does not belong"):
            workspace.freeze_drawing_input(
                run_id=run.id,
                source_message_id=other_conversation.message_id,
                decision_ids=(),
                frozen_at=NOW,
            )

        frozen = workspace.freeze_drawing_input(
            run_id=run.id,
            source_message_id=first.message_id,
            decision_ids=(),
            frozen_at=NOW,
        )
        duplicate = workspace.freeze_drawing_input(
            run_id=run.id,
            source_message_id=first.message_id,
            decision_ids=(),
            frozen_at=NOW + timedelta(seconds=1),
        )
        self.assertEqual(duplicate, frozen)
        self.assertEqual(
            self.make_workspace(store).frozen_drawing_input_for_run(run.id),
            frozen,
        )
        with self.assertRaises(TrialIdempotencyConflict):
            workspace.freeze_drawing_input(
                run_id=run.id,
                source_message_id=None,
                decision_ids=(),
                frozen_at=NOW,
            )

    def test_drawing_review_items_survive_event_replay(self) -> None:
        store = InMemoryTrialEventStore()
        workspace = self.make_workspace(store)
        attachment = _pending_attachment()
        receipt = self.receive_pending(
            workspace,
            attachment,
            source_message_id="source-review-replay",
        )
        evidence_ref = f"drawing:{attachment.sha256}:page:1:line:4"
        evidence = DrawingEvidenceSnapshot(
            attachment_id=attachment.id,
            attachment_sha256=attachment.sha256,
            ref=evidence_ref,
            page=1,
            line=4,
            kind="vision_region",
            excerpt="7075-T6",
            normalized_bbox=(0.8, 0.86, 0.05, 0.02),
        )
        candidate = DrawingReviewCandidateSnapshot(
            id="drawing-review-candidate:material-7075",
            value="7075-T6",
            confidence=0.91,
            evidence=(evidence,),
        )
        review = DrawingReviewItemSnapshot(
            id="drawing-review-item:material-conflict",
            review_type=DrawingReviewType.CONFLICT,
            code="drawing_fact_conflict",
            severity="blocker",
            affected_field="material",
            candidates=(candidate,),
            evidence_refs=(evidence_ref,),
            reason_codes=("document_single_value_differs",),
        )
        snapshot = DrawingAnalysisSnapshot(
            attachment_id=attachment.id,
            attachment_sha256=attachment.sha256,
            disposition="review_required",
            facts=(),
            blocker_codes=("drawing_fact_conflict",),
            parser_version="fixture-v2",
            review_items=(review,),
        )

        self.settle_initial(
            workspace,
            message_id=receipt.message_id,
            analyses=(snapshot,),
        )

        reloaded = self.make_workspace(store)
        self.assertEqual(
            reloaded.drawing_analyses_for_message(receipt.message_id),
            (snapshot,),
        )

    def test_legacy_drawing_event_without_review_items_still_replays(self) -> None:
        current_store = InMemoryTrialEventStore()
        workspace = self.make_workspace(current_store)
        attachment = _pending_attachment()
        receipt = self.receive_pending(
            workspace,
            attachment,
            source_message_id="source-legacy-review-replay",
        )
        snapshot = DrawingAnalysisSnapshot(
            attachment_id=attachment.id,
            attachment_sha256=attachment.sha256,
            disposition="analyzed",
            facts=(),
            blocker_codes=(),
            parser_version="fixture-v1",
        )
        self.settle_initial(
            workspace,
            message_id=receipt.message_id,
            analyses=(snapshot,),
        )
        legacy_store = InMemoryTrialEventStore()
        legacy_events: list[StoredTrialEvent] = []
        for event in current_store.read_all():
            payload = json.loads(event.payload_json)
            if event.kind == "drawing_analysis_revision_recorded":
                analysis_payload = payload["analyses"][0]
                analysis_payload.pop("review_items")
                analysis_payload.pop("schema_version")
                legacy_events.append(
                    StoredTrialEvent(
                        kind="drawing_analysis_recorded",
                        occurred_at=event.occurred_at,
                        payload_json=json.dumps(analysis_payload),
                    )
                )
                continue
            if event.kind == "work_queued":
                payload.pop("analysis_revision_id", None)
                legacy_events.append(
                    StoredTrialEvent(
                        kind=event.kind,
                        occurred_at=event.occurred_at,
                        payload_json=json.dumps(payload),
                    )
                )
                continue
            legacy_events.append(event)
        legacy_store.append(tuple(legacy_events))

        restored = self.make_workspace(legacy_store).drawing_analyses_for_message(
            receipt.message_id
        )[0]

        self.assertEqual(restored.review_items, ())
        self.assertEqual(restored.schema_version, 1)

    def test_legacy_grouped_dimension_decision_replays_against_raw_candidates(
        self,
    ) -> None:
        store = InMemoryTrialEventStore()
        workspace = self.make_workspace(store)
        attachment = _pending_attachment()
        receipt = self.receive_pending(
            workspace,
            attachment,
            source_message_id="source-legacy-grouped-review",
        )
        candidates = tuple(
            DrawingReviewCandidateSnapshot(
                id=f"fact-coordination-candidate:{suffix}",
                value=value,
                confidence=0.9,
                subject_ref=f"drawing-review-subject:{suffix}",
                subject_status="confirmed",
            )
            for suffix, value in (
                ("dimension-a", "dimension text cluster | nominal 5.1"),
                ("dimension-b", "dimension text cluster | nominal 23.9"),
                ("dimension-c", "dimension text cluster | nominal 42"),
            )
        )
        snapshot = DrawingAnalysisSnapshot(
            attachment_id=attachment.id,
            attachment_sha256=attachment.sha256,
            disposition="review_required",
            facts=(),
            blocker_codes=("drawing_fact_scope_uncertain",),
            parser_version="fixture-v2",
            review_items=(
                DrawingReviewItemSnapshot(
                    id="drawing-review-item:raw-unresolved-dimensions",
                    review_type=DrawingReviewType.UNCERTAIN,
                    code="drawing_fact_scope_uncertain",
                    severity="warning",
                    affected_field="unresolved_annotation",
                    candidates=candidates,
                    relation="scope_uncertain",
                    resolution_mode="choose_one",
                ),
            ),
        )
        self.settle_initial(
            workspace,
            message_id=receipt.message_id,
            analyses=(snapshot,),
        )
        revision = workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[-1]
        accepted = candidates[:2]
        store.append(
            (
                StoredTrialEvent(
                    kind="drawing_review_decided",
                    occurred_at=NOW,
                    payload_json=json.dumps(
                        {
                            "id": "legacy-grouped-decision",
                            "command_id": "legacy-grouped-command",
                            "message_id": receipt.message_id,
                            "review_item_id": (
                                "drawing-review-item-grouped:legacy-test"
                            ),
                            "action": "accept_candidates",
                            "decided_by": "owner-001",
                            "candidate_id": None,
                            "resolved_value": None,
                            "subject_ref": None,
                            "accepted_candidates": [
                                {
                                    "candidate_id": candidate.id,
                                    "subject_ref": candidate.subject_ref,
                                    "subject_label": None,
                                    "candidate_value": candidate.value,
                                }
                                for candidate in accepted
                            ],
                            "note": "legacy grouped decision",
                            "supersedes_decision_id": None,
                            "analysis_revision_id": revision.id,
                            "inherited_from_decision_id": None,
                        },
                        ensure_ascii=False,
                        separators=(",", ":"),
                        sort_keys=True,
                    ),
                ),
            )
        )

        replayed = self.make_workspace(store)
        decisions = replayed.drawing_review_decisions(
            "drawing-review-item-grouped:legacy-test",
            message_id=receipt.message_id,
        )

        self.assertEqual(len(decisions), 1)
        self.assertEqual(
            decisions[0].review_item_id,
            "drawing-review-item-grouped:legacy-test",
        )
        self.assertEqual(
            tuple(item.candidate_id for item in decisions[0].accepted_candidates),
            tuple(item.id for item in accepted),
        )

    def complete_work(
        self,
        workspace: TrialWorkspace,
        work,  # type: ignore[no-untyped-def]
        *,
        text: str,
        requested_fields: tuple[str, ...] = (),
        guided_fields: tuple[str, ...] = (),
    ):
        run = workspace.begin_agent_run(
            AgentRunSpec(
                work_item_id=work.id,
                model_name="deepseek-v4-pro",
                prompt_version="prompt-v1",
                skill_versions=("intake-v1",),
                rule_version="rules-v1",
                code_version="abc123",
                started_at=NOW,
            )
        )
        return workspace.complete_agent_run(
            CompleteAgentRun(
                run_id=run.id,
                action=(
                    TrialAgentAction.REQUEST_INFORMATION
                    if requested_fields
                    else TrialAgentAction.REPLY
                ),
                redacted_response_text=text,
                candidates=(),
                requested_fields=requested_fields,
                guided_fields=guided_fields,
                completed_at=NOW,
            )
        )

    def test_initial_and_drawing_followup_responses_replay_independently(self) -> None:
        workspace = self.make_workspace()
        attachment = _pending_attachment()
        receipt = self.receive_pending(
            workspace,
            attachment,
            source_message_id="source-two-responses",
        )
        text_work = workspace.claim_next(worker_id="worker-text", claimed_at=NOW)
        self.assertIsNotNone(text_work)
        assert text_work is not None
        initial = self.complete_work(
            workspace,
            text_work,
            text="图纸正在分析中，请稍等。另外，请问本次预计需要多少件？",
            requested_fields=("quantity",),
            guided_fields=("quantity",),
        )
        snapshot = DrawingAnalysisSnapshot(
            attachment_id=attachment.id,
            attachment_sha256=attachment.sha256,
            disposition="analyzed",
            facts=(),
            blocker_codes=(),
            parser_version="fixture-v1",
            review_items=(
                DrawingReviewItemSnapshot(
                    id="review-replay-001",
                    review_type=DrawingReviewType.UNCERTAIN,
                    code="drawing_fact_requires_review",
                    severity="warning",
                    affected_field="technical_note",
                ),
            ),
        )
        self.settle_initial(
            workspace,
            message_id=receipt.message_id,
            analyses=(snapshot,),
        )
        decision = workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="drawing-review-between-responses",
                message_id=receipt.message_id,
                review_item_id="review-replay-001",
                action=DrawingReviewDecisionAction.IGNORE,
                decided_by="owner-001",
                decided_at=NOW,
            )
        )
        drawing_work = workspace.claim_next(worker_id="worker-drawing", claimed_at=NOW)
        self.assertIsNotNone(drawing_work)
        assert drawing_work is not None
        followup = self.complete_work(
            workspace,
            drawing_work,
            text="图纸分析完成。",
        )

        context = workspace.context_for_agent(receipt.conversation_id)
        self.assertEqual(
            tuple(turn.agent_response_id for turn in context.recent_turns),
            (initial.id, followup.id),
        )
        for index, response in enumerate((initial, followup), start=1):
            workspace.evaluate_response(
                ResponseEvaluationInput(
                    command_id=f"evaluate-two-response-{index}",
                    response_id=response.id,
                    verdict=EvaluationVerdict.CORRECT,
                    expected_action=None,
                    expected_fields=(),
                    issue_tags=(),
                    note="",
                    evaluated_at=NOW,
                )
            )
        runner = CapturingReplayRunner(
            ReplayOutput(
                action=TrialAgentAction.REPLY,
                extracted_fields=(),
                requested_fields=(),
                redacted_response_text="dry run",
            )
        )

        workspace.replay(
            receipt.conversation_id,
            runner=runner,
            target_response_id=initial.id,
        )
        initial_input = runner.inputs[-1]
        self.assertTrue(initial_input.drawing_processing)
        self.assertEqual(initial_input.drawing_analyses, ())
        self.assertEqual(initial_input.drawing_review_decisions, ())
        self.assertEqual(len(initial_input.turns), 1)
        self.assertIsNone(initial_input.turns[-1].agent_response_id)

        workspace.replay(
            receipt.conversation_id,
            runner=runner,
            target_response_id=followup.id,
        )
        followup_input = runner.inputs[-1]
        self.assertFalse(followup_input.drawing_processing)
        self.assertEqual(followup_input.drawing_analyses, (snapshot,))
        self.assertEqual(followup_input.drawing_review_decisions, (decision,))
        self.assertEqual(len(followup_input.turns), 2)
        self.assertEqual(followup_input.turns[0].agent_response_id, initial.id)
        self.assertIsNone(followup_input.turns[-1].agent_response_id)
        self.assertEqual(followup_input.guided_fields, ("quantity",))

    def test_replay_uses_exact_decisions_frozen_before_model_execution(self) -> None:
        workspace = self.make_workspace()
        attachment = _pending_attachment()
        review = DrawingReviewItemSnapshot(
            id="review-concurrent-decision",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_low_confidence",
            severity="warning",
            affected_field="material",
            candidates=(
                DrawingReviewCandidateSnapshot(
                    id="candidate-concurrent-decision",
                    value="6061-T6",
                    confidence=0.82,
                ),
            ),
        )
        snapshot = DrawingAnalysisSnapshot(
            attachment_id=attachment.id,
            attachment_sha256=attachment.sha256,
            disposition="review_required",
            facts=(),
            blocker_codes=(),
            parser_version="fixture-v3",
            review_items=(review,),
        )
        receipt = workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-concurrent-decision",
                customer_ref="customer-A",
                redacted_text="请按图报价",
                received_at=NOW,
                attachments=(attachment,),
                drawing_analyses=(snapshot,),
            )
        )
        first_revision = workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[0]
        work = workspace.claim_next(worker_id="worker-001", claimed_at=NOW)
        assert work is not None
        run = workspace.begin_agent_run(
            AgentRunSpec(
                work_item_id=work.id,
                model_name="deepseek-v4-pro",
                prompt_version="prompt-v1",
                skill_versions=("intake-v1",),
                rule_version="rules-v1",
                code_version="abc123",
                started_at=NOW,
            )
        )
        workspace.freeze_drawing_input(
            run_id=run.id,
            source_message_id=receipt.message_id,
            decision_ids=(),
            frozen_at=NOW,
        )
        response = workspace.complete_agent_run(
            CompleteAgentRun(
                run_id=run.id,
                action=TrialAgentAction.REPLY,
                redacted_response_text="图纸仍需确认。",
                candidates=(),
                requested_fields=(),
                guided_fields=(),
                completed_at=NOW,
            )
        )
        workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="decision-after-model",
                message_id=receipt.message_id,
                review_item_id=review.id,
                action=DrawingReviewDecisionAction.CHOOSE,
                candidate_id="candidate-concurrent-decision",
                decided_by="owner-001",
                decided_at=NOW,
            )
        )
        workspace.evaluate_response(
            ResponseEvaluationInput(
                command_id="evaluate-concurrent-decision",
                response_id=response.id,
                verdict=EvaluationVerdict.CORRECT,
                expected_action=None,
                expected_fields=(),
                issue_tags=(),
                note="",
                evaluated_at=NOW,
            )
        )
        reanalyzed = replace(
            snapshot,
            parser_version="fixture-v4",
            warnings=("new-model-output",),
        )
        workspace.settle_drawing_reanalysis(
            SettleDrawingReanalysis(
                command_id="reanalysis-after-model-run",
                message_id=receipt.message_id,
                source_task_id="drawing-task-replay-v2",
                source_report_id="drawing-report-replay-v2",
                analyses=(reanalyzed,),
                versions=DrawingAnalysisRevisionVersions(
                    analyzer="analyzer-v2",
                    model="vision-v2",
                    prompt="prompt-v2",
                    verifier="verifier-v2",
                    policy="policy-v2",
                ),
                recorded_at=NOW + timedelta(seconds=1),
                expected_active_revision_id=first_revision.id,
            )
        )
        runner = CapturingReplayRunner(
            ReplayOutput(
                action=TrialAgentAction.REPLY,
                extracted_fields=(),
                requested_fields=(),
                redacted_response_text="dry run",
            )
        )

        workspace.replay(
            receipt.conversation_id,
            runner=runner,
            target_response_id=response.id,
        )

        replay_input = runner.inputs[-1]
        self.assertEqual(replay_input.drawing_analyses, (snapshot,))
        self.assertEqual(replay_input.drawing_review_decisions, ())

    def test_replay_uses_frozen_prior_drawing_package_for_later_text_response(
        self,
    ) -> None:
        workspace = self.make_workspace()
        attachment = _pending_attachment()
        review = DrawingReviewItemSnapshot(
            id="review-prior-package",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_low_confidence",
            severity="warning",
            affected_field="material",
            candidates=(
                DrawingReviewCandidateSnapshot(
                    id="candidate-prior-package",
                    value="6061-T6",
                    confidence=0.82,
                ),
            ),
        )
        snapshot = DrawingAnalysisSnapshot(
            attachment_id=attachment.id,
            attachment_sha256=attachment.sha256,
            disposition="review_required",
            facts=(),
            blocker_codes=(),
            parser_version="fixture-v3",
            review_items=(review,),
        )
        first = workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-prior-drawing-package",
                customer_ref="customer-A",
                redacted_text="请先看图纸。",
                received_at=NOW,
                attachments=(attachment,),
                drawing_analyses=(snapshot,),
            )
        )
        first_revision = workspace.drawing_analysis_revisions_for_message(
            first.message_id
        )[0]
        first_work = workspace.claim_next(worker_id="worker-first", claimed_at=NOW)
        assert first_work is not None
        self.complete_work(workspace, first_work, text="图纸已收到。")
        decision = workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="choose-prior-package",
                message_id=first.message_id,
                review_item_id=review.id,
                action=DrawingReviewDecisionAction.CHOOSE,
                candidate_id="candidate-prior-package",
                decided_by="owner-001",
                decided_at=NOW,
            )
        )
        second = workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-after-prior-package",
                customer_ref="customer-A",
                redacted_text="交期可以再商量。",
                received_at=NOW,
            )
        )
        second_work = workspace.claim_next(worker_id="worker-second", claimed_at=NOW)
        assert second_work is not None
        run = workspace.begin_agent_run(
            AgentRunSpec(
                work_item_id=second_work.id,
                model_name="deepseek-v4-pro",
                prompt_version="prompt-v1",
                skill_versions=("intake-v1",),
                rule_version="rules-v1",
                code_version="abc123",
                started_at=NOW,
            )
        )
        workspace.record_node(
            NodeObservation(
                run_id=run.id,
                name="drawing_context_frozen",
                status=NodeStatus.SUCCEEDED,
                duration_ms=0,
                input_summary=(),
                output_summary=(
                    ("source_message_id", first.message_id),
                    ("decision_ids", decision.id),
                ),
                evidence_refs=(f"drawing-review-decision:{decision.id}",),
                observed_at=NOW,
            )
        )
        response = workspace.complete_agent_run(
            CompleteAgentRun(
                run_id=run.id,
                action=TrialAgentAction.REPLY,
                redacted_response_text="好的，我们会一并评估交期。",
                candidates=(),
                requested_fields=(),
                guided_fields=(),
                completed_at=NOW,
            )
        )
        workspace.evaluate_response(
            ResponseEvaluationInput(
                command_id="evaluate-prior-package-replay",
                response_id=response.id,
                verdict=EvaluationVerdict.CORRECT,
                expected_action=None,
                expected_fields=(),
                issue_tags=(),
                note="",
                evaluated_at=NOW,
            )
        )
        workspace.settle_drawing_reanalysis(
            SettleDrawingReanalysis(
                command_id="reanalysis-after-legacy-frozen-node",
                message_id=first.message_id,
                source_task_id="drawing-task-legacy-node-v2",
                source_report_id="drawing-report-legacy-node-v2",
                expected_active_revision_id=first_revision.id,
                analyses=(
                    replace(
                        snapshot,
                        parser_version="fixture-v4",
                        warnings=("new-model-output",),
                    ),
                ),
                versions=DrawingAnalysisRevisionVersions(
                    analyzer="analyzer-v2",
                    model="vision-v2",
                    prompt="prompt-v2",
                    verifier="verifier-v2",
                    policy="policy-v2",
                ),
                recorded_at=NOW,
            )
        )
        runner = CapturingReplayRunner(
            ReplayOutput(
                action=TrialAgentAction.REPLY,
                extracted_fields=(),
                requested_fields=(),
                redacted_response_text="dry run",
            )
        )

        workspace.replay(
            second.conversation_id,
            runner=runner,
            target_response_id=response.id,
        )

        replay_input = runner.inputs[-1]
        self.assertEqual(replay_input.drawing_message_id, first.message_id)
        self.assertEqual(replay_input.drawing_analyses, (snapshot,))
        self.assertEqual(replay_input.drawing_review_decisions, (decision,))

    def test_pending_drawing_message_runs_text_first_then_queues_drawing_followup(self) -> None:
        store = InMemoryTrialEventStore()
        workspace = self.make_workspace(store)
        attachment = _pending_attachment()
        receipt = self.receive_pending(workspace, attachment, source_message_id="source-pending")

        text_work = workspace.claim_next(worker_id="worker-one", claimed_at=NOW)
        self.assertIsNotNone(text_work)
        assert text_work is not None
        self.assertEqual(text_work.trigger, WorkTrigger.CUSTOMER_MESSAGE)
        pending = workspace.pending_drawing_messages()
        self.assertEqual(
            tuple((message.id, task_id) for message, task_id in pending),
            ((receipt.message_id, "drawing-task-pending"),),
        )
        reloaded = self.make_workspace(store)
        self.assertEqual(
            reloaded.view_conversation(receipt.conversation_id)
            .messages[0]
            .pending_drawing_analysis_task_id,
            "drawing-task-pending",
        )

        snapshot = DrawingAnalysisSnapshot(
            attachment_id=attachment.id,
            attachment_sha256=attachment.sha256,
            disposition="analyzed",
            facts=(),
            blocker_codes=(),
            parser_version="fixture-v1",
        )
        followup = self.settle_initial(
            workspace,
            message_id=receipt.message_id,
            analyses=(snapshot,),
        )

        self.assertEqual(workspace.pending_drawing_messages(), ())
        self.assertEqual(followup.message_id, receipt.message_id)
        self.assertEqual(followup.trigger, WorkTrigger.DRAWING_ANALYSIS_COMPLETED)
        work = workspace.claim_next(worker_id="worker-two", claimed_at=NOW)
        self.assertIsNotNone(work)
        assert work is not None
        self.assertEqual(work.id, followup.id)

        duplicate = self.settle_initial(
            workspace,
            message_id=receipt.message_id,
            analyses=(snapshot,),
        )
        self.assertEqual(duplicate.id, followup.id)

    def test_new_text_message_rebinds_a_pending_drawing_followup(self) -> None:
        workspace = self.make_workspace()
        attachment = _pending_attachment()
        receipt = self.receive_pending(
            workspace,
            attachment,
            source_message_id="source-pending-rebind",
        )
        text_work = workspace.claim_next(worker_id="worker-one", claimed_at=NOW)
        assert text_work is not None
        followup = self.settle_initial(
            workspace,
            message_id=receipt.message_id,
            analyses=(
                DrawingAnalysisSnapshot(
                    attachment_id=attachment.id,
                    attachment_sha256=attachment.sha256,
                    disposition="analyzed",
                    facts=(),
                    blocker_codes=(),
                    parser_version="fixture-v1",
                ),
            ),
        )

        latest = workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-text-rebind",
                customer_ref="customer-A",
                redacted_text="数量1000件，交期15天。",
                received_at=NOW + timedelta(minutes=1),
            )
        )

        old_followup = next(
            item
            for item in workspace.work_items_for_message(receipt.message_id)
            if item.id == followup.id
        )
        self.assertEqual(old_followup.status, WorkStatus.CANCELLED)
        rebound = workspace.work_items_for_message(latest.message_id)[0]
        self.assertEqual(rebound.trigger, WorkTrigger.DRAWING_ANALYSIS_COMPLETED)
        self.assertEqual(rebound.analysis_revision_id, followup.analysis_revision_id)

    def test_pending_drawing_text_work_preserves_fifo_with_later_messages(self) -> None:
        workspace = self.make_workspace()
        pending_receipt = self.receive_pending(
            workspace, _pending_attachment(), source_message_id="source-pending"
        )
        ready_receipt = workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-text-only",
                customer_ref="customer-A",
                redacted_text="纯文字询盘。",
                received_at=NOW + timedelta(minutes=1),
            )
        )

        work = workspace.claim_next(worker_id="worker-one", claimed_at=NOW)

        self.assertIsNotNone(work)
        assert work is not None
        self.assertEqual(work.message_id, pending_receipt.message_id)
        next_work = workspace.claim_next(worker_id="worker-two", claimed_at=NOW)
        self.assertIsNotNone(next_work)
        assert next_work is not None
        self.assertEqual(next_work.message_id, ready_receipt.message_id)

    def test_failed_analysis_snapshot_releases_the_pending_gate(self) -> None:
        workspace = self.make_workspace()
        attachment = _pending_attachment()
        receipt = self.receive_pending(workspace, attachment, source_message_id="source-failed")

        self.settle_initial(
            workspace,
            message_id=receipt.message_id,
            analyses=(
                DrawingAnalysisSnapshot(
                    attachment_id=attachment.id,
                    attachment_sha256=attachment.sha256,
                    disposition="failed",
                    facts=(),
                    blocker_codes=("drawing_analysis_failed",),
                    parser_version="none",
                ),
            ),
        )

        self.assertEqual(workspace.pending_drawing_messages(), ())
        self.assertIsNotNone(workspace.claim_next(worker_id="worker-one", claimed_at=NOW))


def _pending_attachment(
    attachment_id: str = "attachment-pending",
    sha256_value: str = "c" * 64,
) -> ArchivedAttachmentRef:
    return ArchivedAttachmentRef(
        id=attachment_id,
        filename="pending.pdf",
        media_type="application/pdf",
        size_bytes=2_048,
        sha256=sha256_value,
        storage_key=f"accepted/{attachment_id}",
    )


if __name__ == "__main__":
    unittest.main()
