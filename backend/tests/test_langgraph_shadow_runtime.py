from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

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
from factory_rfq.orchestration.checkpoints import open_checkpointer
from factory_rfq.orchestration.langgraph_runtime import (
    GraphFaultInjector,
    InquiryShadowRequest,
    LangGraphShadowExecution,
    ShadowExecutionStatus,
)
from factory_rfq.trial.inquiry_case import InquiryCaseSnapshot

NOW = datetime(2026, 7, 22, 9, 0, tzinfo=UTC)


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
        input_fingerprint=sha256(b"case-1").hexdigest(),
        captured_at=NOW,
    )


def _turn() -> ConversationTurn:
    return ConversationTurn(
        run_id="run-1",
        inquiry_id="inquiry-1",
        inquiry_version=3,
        message_id="message-1",
        message_text="6061-T6，100件，15天交付。",
    )


def _outcome(
    *,
    action: ConversationAction = ConversationAction.ASK_INFORMATION,
) -> ConversationOutcome:
    return ConversationOutcome(
        run_id="run-1",
        inquiry_id="inquiry-1",
        message_id="message-1",
        action=action,
        customer_intent=CustomerIntent.INQUIRY_INFORMATION,
        candidate_requirements=(),
        conflicts=(),
        negotiation_details=_turn().negotiation_details,
        questions=("请补充材料要求。",),
        draft_response="收到，请补充材料要求。",
        reason_codes=("missing_material",),
        send_policy=SendPolicyDisposition.AUTO_SEND,
        model_id="model-v1",
        model_mode=ModelMode.STANDARD,
        token_usage=ModelTokenUsage(input_tokens=100, output_tokens=20),
        prompt_version="prompt-v1",
        skill_version="skill-v1",
        policy_version="policy-v1",
        model_call_count=1,
    )


class _CountingManufacturing:
    def __init__(self) -> None:
        self.calls = 0
        self.delegate = ManufacturingAnalysisModule(clock=lambda: NOW)

    def analyze(self, case: InquiryCaseSnapshot) -> ManufacturingAnalysisSnapshot:
        self.calls += 1
        return self.delegate.analyze(case)


class _EchoAgent:
    def __init__(self, outcome: ConversationOutcome) -> None:
        self.outcome = outcome
        self.calls = 0
        self.last_turn: ConversationTurn | None = None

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


class _FailDrawingOnce(GraphFaultInjector):
    def __init__(self) -> None:
        self.calls: dict[str, int] = {}

    def before_node(self, node_name: str, request: InquiryShadowRequest) -> None:
        del request
        self.calls[node_name] = self.calls.get(node_name, 0) + 1
        if node_name == "drawing_context" and self.calls[node_name] == 1:
            raise RuntimeError("injected drawing context failure")


class LangGraphShadowRuntimeTests(unittest.TestCase):
    def test_shadow_graph_runs_manufacturing_and_agent_without_raw_text_in_state(self) -> None:
        manufacturing = _CountingManufacturing()
        agent = _EchoAgent(_outcome())
        runtime = LangGraphShadowExecution(
            checkpointer=InMemorySaver(),
            manufacturing=manufacturing,
            agent=agent,
        )

        result = runtime.run(
            InquiryShadowRequest(
                graph_run_id="shadow:run-1",
                work_item_id="work-1",
                agent_run_id="run-1",
                conversation_id="conversation-1",
                message_id="message-1",
                inquiry_id="inquiry-1",
                inquiry_version=3,
                case_snapshot=_case(),
                turn=_turn(),
                primary_outcome=_outcome(),
                analysis_revision_id=None,
                drawing_processing=False,
            )
        )

        self.assertEqual(result.status, ShadowExecutionStatus.COMPLETED)
        self.assertTrue(result.action_matches)
        self.assertTrue(result.send_policy_matches)
        self.assertEqual(manufacturing.calls, 1)
        self.assertEqual(agent.calls, 1)

        self.assertIsNotNone(agent.last_turn)
        self.assertIsNotNone(agent.last_turn.manufacturing_analysis)
        checkpoint = runtime.inspect("shadow:run-1")
        serialized = repr(checkpoint)
        self.assertNotIn("6061-T6，100件，15天交付。", serialized)
        self.assertNotIn("收到，请补充材料要求。", serialized)
        self.assertEqual(
            result.completed_nodes,
            LangGraphShadowExecution.completed_node_names,
        )

    def test_parallel_pending_write_recovery_does_not_repeat_the_successful_sibling(self) -> None:
        fault = _FailDrawingOnce()
        manufacturing = _CountingManufacturing()
        agent = _EchoAgent(_outcome())
        runtime = LangGraphShadowExecution(
            checkpointer=InMemorySaver(),
            manufacturing=manufacturing,
            agent=agent,
            fault_injector=fault,
        )
        request = InquiryShadowRequest(
            graph_run_id="shadow:recovery",
            work_item_id="work-recovery",
            agent_run_id="run-1",
            conversation_id="conversation-1",
            message_id="message-1",
            inquiry_id="inquiry-1",
            inquiry_version=3,
            case_snapshot=_case(),
            turn=_turn(),
            primary_outcome=_outcome(),
            analysis_revision_id=None,
            drawing_processing=False,
        )

        with self.assertRaisesRegex(RuntimeError, "injected drawing context failure"):
            runtime.run(request)
        result = runtime.run(request)

        self.assertEqual(result.status, ShadowExecutionStatus.COMPLETED)
        self.assertEqual(fault.calls["text_context"], 1)
        self.assertEqual(fault.calls["drawing_context"], 2)
        self.assertEqual(manufacturing.calls, 1)
        self.assertEqual(agent.calls, 1)

        repeated = runtime.run(request)
        self.assertEqual(repeated, result)
        self.assertEqual(manufacturing.calls, 1)
        self.assertEqual(agent.calls, 1)

    def test_parallel_pending_writes_survive_a_checkpointer_restart(self) -> None:
        fault = _FailDrawingOnce()
        manufacturing = _CountingManufacturing()
        agent = _EchoAgent(_outcome())
        request = InquiryShadowRequest(
            graph_run_id="shadow:durable-recovery",
            work_item_id="work-durable",
            agent_run_id="run-1",
            conversation_id="conversation-1",
            message_id="message-1",
            inquiry_id="inquiry-1",
            inquiry_version=3,
            case_snapshot=_case(),
            turn=_turn(),
            primary_outcome=_outcome(),
            analysis_revision_id=None,
            drawing_processing=False,
        )
        with TemporaryDirectory() as directory:
            checkpoint_url = (
                f"sqlite:///{(Path(directory) / 'checkpoints.db').as_posix()}"
            )
            first_handle = open_checkpointer(checkpoint_url)
            first_runtime = LangGraphShadowExecution(
                checkpointer=first_handle.saver,
                manufacturing=manufacturing,
                agent=agent,
                fault_injector=fault,
            )
            with self.assertRaisesRegex(
                RuntimeError,
                "injected drawing context failure",
            ):
                first_runtime.run(request)
            first_handle.close()

            second_handle = open_checkpointer(checkpoint_url)
            try:
                second_runtime = LangGraphShadowExecution(
                    checkpointer=second_handle.saver,
                    manufacturing=manufacturing,
                    agent=agent,
                    fault_injector=fault,
                )
                result = second_runtime.run(request)
            finally:
                second_handle.close()

        self.assertEqual(result.status, ShadowExecutionStatus.COMPLETED)
        self.assertEqual(fault.calls["text_context"], 1)
        self.assertEqual(fault.calls["drawing_context"], 2)

    def test_completed_drawing_context_is_joined_by_its_exact_revision(self) -> None:
        case = replace(
            _case(),
            drawing_message_id="message-1",
            analysis_revision_id="drawing-revision-2",
        )
        runtime = LangGraphShadowExecution(
            checkpointer=InMemorySaver(),
            manufacturing=_CountingManufacturing(),
            agent=_EchoAgent(_outcome()),
        )
        runtime.run(
            InquiryShadowRequest(
                graph_run_id="shadow:drawing-ready",
                work_item_id="work-ready",
                agent_run_id="run-1",
                conversation_id="conversation-1",
                message_id="message-1",
                inquiry_id="inquiry-1",
                inquiry_version=3,
                case_snapshot=case,
                turn=_turn(),
                primary_outcome=_outcome(),
                analysis_revision_id="drawing-revision-2",
                drawing_processing=False,
            )
        )

        state = runtime.inspect("shadow:drawing-ready")
        self.assertEqual(state["analysis_revision_id"], "drawing-revision-2")
        self.assertEqual(state["drawing_status"], "ready")
        self.assertEqual(len(state["joined_input_fingerprint"]), 64)

    def test_completed_drawing_must_match_the_frozen_analysis_revision(self) -> None:
        case = replace(
            _case(),
            drawing_message_id="message-1",
            analysis_revision_id="drawing-revision-2",
        )
        runtime = LangGraphShadowExecution(
            checkpointer=InMemorySaver(),
            manufacturing=_CountingManufacturing(),
            agent=_EchoAgent(_outcome()),
        )
        request = InquiryShadowRequest(
            graph_run_id="shadow:stale-drawing",
            work_item_id="work-stale",
            agent_run_id="run-1",
            conversation_id="conversation-1",
            message_id="message-1",
            inquiry_id="inquiry-1",
            inquiry_version=3,
            case_snapshot=case,
            turn=_turn(),
            primary_outcome=_outcome(),
            analysis_revision_id="drawing-revision-1",
            drawing_processing=False,
        )

        with self.assertRaisesRegex(ValueError, "drawing analysis revision changed"):
            runtime.run(request)

    def test_shadow_result_reports_a_difference_without_writing_primary_outcome(self) -> None:
        primary = _outcome()
        shadow = _outcome(action=ConversationAction.HANDOFF)
        runtime = LangGraphShadowExecution(
            checkpointer=InMemorySaver(),
            manufacturing=_CountingManufacturing(),
            agent=_EchoAgent(shadow),
        )

        result = runtime.run(
            InquiryShadowRequest(
                graph_run_id="shadow:run-diff",
                work_item_id="work-diff",
                agent_run_id="run-diff",
                conversation_id="conversation-1",
                message_id="message-1",
                inquiry_id="inquiry-1",
                inquiry_version=3,
                case_snapshot=_case(),
                turn=replace(_turn(), run_id="run-diff"),
                primary_outcome=replace(primary, run_id="run-diff"),
                analysis_revision_id=None,
                drawing_processing=False,
            )
        )

        self.assertFalse(result.action_matches)
        self.assertEqual(primary.action, ConversationAction.ASK_INFORMATION)


if __name__ == "__main__":
    unittest.main()
