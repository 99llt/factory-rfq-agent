"""Low-level LangGraph shadow execution over proven inquiry modules.

The graph is deliberately unable to write inquiry state or send a customer
message.  Business objects live only in the invocation context; checkpoints
contain identifiers, versions, fingerprints and compact result summaries.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from hashlib import sha256
from threading import RLock
from typing import Any, Protocol, TypedDict, cast

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from factory_rfq.agent.contracts import (
    ConversationApplication,
    ConversationOutcome,
    ManufacturingAnalysisContext,
)
from factory_rfq.manufacturing import ManufacturingAnalysisSnapshot
from factory_rfq.trial.inquiry_case import InquiryCaseSnapshot

from .contracts import (
    InquiryShadowRequest,
    InquiryShadowResult,
    ShadowExecutionStatus,
)

__all__ = [
    "GraphFaultInjector",
    "InquiryShadowRequest",
    "LangGraphShadowExecution",
    "ShadowExecutionStatus",
]


class ManufacturingAnalysisApplication(Protocol):
    def analyze(self, case: InquiryCaseSnapshot) -> ManufacturingAnalysisSnapshot: ...


class GraphFaultInjector(Protocol):
    """Test seam for proving checkpoint recovery at a named graph node."""

    def before_node(self, node_name: str, request: InquiryShadowRequest) -> None: ...


class InquiryGraphState(TypedDict, total=False):
    graph_run_id: str
    work_item_id: str
    agent_run_id: str
    conversation_id: str
    message_id: str
    inquiry_id: str
    inquiry_version: int
    case_fingerprint: str
    analysis_revision_id: str
    drawing_status: str
    text_context_fingerprint: str
    text_field_count: int
    drawing_context_fingerprint: str
    drawing_fact_count: int
    drawing_decision_count: int
    joined_input_fingerprint: str
    manufacturing_analysis_id: str
    manufacturing_quote_status: str
    manufacturing_signature: str
    primary_action: str
    shadow_action: str
    primary_send_policy: str
    shadow_send_policy: str
    primary_candidate_fields: tuple[str, ...]
    shadow_candidate_fields: tuple[str, ...]
    primary_question_count: int
    shadow_question_count: int
    primary_model_calls: int
    shadow_model_calls: int
    primary_input_tokens: int
    shadow_input_tokens: int
    action_matches: bool
    send_policy_matches: bool
    candidate_fields_match: bool
    requested_question_count_matches: bool
    status: str


@dataclass(slots=True)
class _ExecutionContext:
    request: InquiryShadowRequest
    manufacturing: ManufacturingAnalysisSnapshot | None = None
    shadow_outcome: ConversationOutcome | None = None


class LangGraphShadowExecution:
    """Run a second, observable graph without exposing business command ports."""

    graph_version = "inquiry-shadow-g2-v1"
    completed_node_names = (
        "load_bounded_context",
        "text_context",
        "drawing_context",
        "manufacturing_analysis",
        "conversation_agent",
        "compare_primary",
        "finalize_shadow",
    )

    def __init__(
        self,
        *,
        checkpointer: BaseCheckpointSaver[Any],
        manufacturing: ManufacturingAnalysisApplication,
        agent: ConversationApplication,
        fault_injector: GraphFaultInjector | None = None,
    ) -> None:
        self._manufacturing = manufacturing
        self._agent = agent
        self._fault_injector = fault_injector
        self._contexts: dict[str, _ExecutionContext] = {}
        self._lock = RLock()
        builder: StateGraph[
            InquiryGraphState,
            None,
            InquiryGraphState,
            InquiryGraphState,
        ] = StateGraph(InquiryGraphState)
        builder.add_node("load_bounded_context", self._load_bounded_context)
        builder.add_node("text_context", self._load_text_context)
        builder.add_node("drawing_context", self._load_drawing_context)
        builder.add_node("manufacturing_analysis", self._run_manufacturing)
        builder.add_node("conversation_agent", self._run_conversation)
        builder.add_node("compare_primary", self._compare_primary)
        builder.add_node("finalize_shadow", self._finalize)
        builder.add_edge(START, "load_bounded_context")
        builder.add_edge("load_bounded_context", "text_context")
        builder.add_edge("load_bounded_context", "drawing_context")
        builder.add_edge(
            ["text_context", "drawing_context"],
            "manufacturing_analysis",
        )
        builder.add_edge("manufacturing_analysis", "conversation_agent")
        builder.add_edge("conversation_agent", "compare_primary")
        builder.add_edge("compare_primary", "finalize_shadow")
        builder.add_edge("finalize_shadow", END)
        self._graph: Any = builder.compile(checkpointer=checkpointer)

    def run(self, request: InquiryShadowRequest) -> InquiryShadowResult:
        with self._lock:
            if request.graph_run_id in self._contexts:
                raise RuntimeError("shadow graph run is already active")
            self._contexts[request.graph_run_id] = _ExecutionContext(request=request)
        initial: InquiryGraphState = {
            "graph_run_id": request.graph_run_id,
            "work_item_id": request.work_item_id,
            "agent_run_id": request.agent_run_id,
            "conversation_id": request.conversation_id,
            "message_id": request.message_id,
            "inquiry_id": request.inquiry_id,
            "inquiry_version": request.inquiry_version,
            "case_fingerprint": request.case_snapshot.input_fingerprint,
            "analysis_revision_id": request.analysis_revision_id or "none",
            "drawing_status": (
                "processing"
                if request.drawing_processing
                else "ready"
                if request.analysis_revision_id is not None
                else "absent"
            ),
            "status": "running",
        }
        config = self._config(request.graph_run_id)
        try:
            previous = self._graph.get_state(config)
            previous_state = cast(InquiryGraphState, dict(previous.values))
            if previous_state.get("status") == ShadowExecutionStatus.COMPLETED.value:
                if previous_state.get("case_fingerprint") != initial["case_fingerprint"]:
                    raise ValueError("completed shadow input fingerprint changed")
                return self._result(previous_state)
            graph_input: InquiryGraphState | None = (
                None if previous.next else initial
            )
            output = cast(
                InquiryGraphState,
                self._graph.invoke(graph_input, config=config),
            )
            return self._result(output)
        finally:
            with self._lock:
                self._contexts.pop(request.graph_run_id, None)

    def inspect(self, graph_run_id: str) -> InquiryGraphState:
        snapshot = self._graph.get_state(self._config(graph_run_id))
        return cast(InquiryGraphState, dict(snapshot.values))

    @staticmethod
    def _config(graph_run_id: str) -> dict[str, dict[str, str]]:
        return {"configurable": {"thread_id": graph_run_id}}

    def _context(self, state: InquiryGraphState) -> _ExecutionContext:
        graph_run_id = state["graph_run_id"]
        with self._lock:
            context = self._contexts.get(graph_run_id)
        if context is None:
            raise RuntimeError("shadow execution context is unavailable")
        return context

    def _load_bounded_context(self, state: InquiryGraphState) -> InquiryGraphState:
        request = self._context(state).request
        if state["case_fingerprint"] != request.case_snapshot.input_fingerprint:
            raise ValueError("shadow case fingerprint changed")
        if state["inquiry_version"] != request.inquiry_version:
            raise ValueError("shadow inquiry version changed")
        return {
            "primary_action": request.primary_outcome.action.value,
            "primary_send_policy": request.primary_outcome.send_policy.value,
            "primary_candidate_fields": _candidate_fields(request.primary_outcome),
            "primary_question_count": len(request.primary_outcome.questions),
            "primary_model_calls": request.primary_outcome.model_call_count,
            "primary_input_tokens": request.primary_outcome.token_usage.input_tokens,
        }

    def _run_manufacturing(self, state: InquiryGraphState) -> InquiryGraphState:
        context = self._context(state)
        joined_input_fingerprint = sha256(
            (
                state["case_fingerprint"]
                + state["text_context_fingerprint"]
                + state["drawing_context_fingerprint"]
                + str(state["inquiry_version"])
            ).encode()
        ).hexdigest()
        snapshot = self._manufacturing.analyze(context.request.case_snapshot)
        if snapshot.case_fingerprint != state["case_fingerprint"]:
            raise ValueError("manufacturing analysis used a different case")
        context.manufacturing = snapshot
        return {
            "manufacturing_analysis_id": snapshot.id,
            "manufacturing_quote_status": snapshot.quote_status.value,
            "manufacturing_signature": _manufacturing_signature(snapshot),
            "joined_input_fingerprint": joined_input_fingerprint,
        }

    def _load_text_context(self, state: InquiryGraphState) -> InquiryGraphState:
        context = self._context(state)
        self._inject("text_context", context.request)
        case = context.request.case_snapshot
        fingerprint = sha256(
            (
                state["case_fingerprint"]
                + case.latest_message_id
                + str(state["inquiry_version"])
            ).encode()
        ).hexdigest()
        return {
            "text_context_fingerprint": fingerprint,
            "text_field_count": sum(
                field.source.value in {"customer", "owner"}
                for field in case.fields
            ),
        }

    def _load_drawing_context(self, state: InquiryGraphState) -> InquiryGraphState:
        context = self._context(state)
        self._inject("drawing_context", context.request)
        request = context.request
        case = request.case_snapshot
        if (
            not request.drawing_processing
            and request.analysis_revision_id != case.analysis_revision_id
        ):
            raise ValueError("drawing analysis revision changed")
        revision = (
            "processing"
            if request.drawing_processing
            else request.analysis_revision_id or "absent"
        )
        content = "\x1f".join(
            (
                revision,
                *case.decision_ids,
                *(attachment.sha256 for attachment in case.attachments),
            )
        )
        return {
            "drawing_context_fingerprint": sha256(content.encode()).hexdigest(),
            "drawing_fact_count": sum(
                len(analysis.facts) for analysis in case.drawing_analyses
            ),
            "drawing_decision_count": len(case.decision_ids),
        }

    def _run_conversation(self, state: InquiryGraphState) -> InquiryGraphState:
        context = self._context(state)
        manufacturing = context.manufacturing
        if manufacturing is None:
            raise RuntimeError("manufacturing analysis is unavailable")
        turn = replace(
            context.request.turn,
            manufacturing_analysis=_manufacturing_context(manufacturing),
        )
        outcome = self._agent.handle(turn)
        context.shadow_outcome = outcome
        return {
            "shadow_action": outcome.action.value,
            "shadow_send_policy": outcome.send_policy.value,
            "shadow_candidate_fields": _candidate_fields(outcome),
            "shadow_question_count": len(outcome.questions),
            "shadow_model_calls": outcome.model_call_count,
            "shadow_input_tokens": outcome.token_usage.input_tokens,
        }

    def _inject(self, node_name: str, request: InquiryShadowRequest) -> None:
        if self._fault_injector is not None:
            self._fault_injector.before_node(node_name, request)

    def _compare_primary(self, state: InquiryGraphState) -> InquiryGraphState:
        return {
            "action_matches": state["primary_action"] == state["shadow_action"],
            "send_policy_matches": (
                state["primary_send_policy"] == state["shadow_send_policy"]
            ),
            "candidate_fields_match": (
                state["primary_candidate_fields"] == state["shadow_candidate_fields"]
            ),
            "requested_question_count_matches": (
                state["primary_question_count"] == state["shadow_question_count"]
            ),
        }

    @staticmethod
    def _finalize(state: InquiryGraphState) -> InquiryGraphState:
        if not state["graph_run_id"]:
            raise ValueError("shadow graph identity is missing")
        return {"status": ShadowExecutionStatus.COMPLETED.value}

    @staticmethod
    def _result(state: InquiryGraphState) -> InquiryShadowResult:
        mismatches = tuple(
            name
            for name, matches in (
                ("action_mismatch", state["action_matches"]),
                ("send_policy_mismatch", state["send_policy_matches"]),
                ("candidate_fields_mismatch", state["candidate_fields_match"]),
                (
                    "question_count_mismatch",
                    state["requested_question_count_matches"],
                ),
            )
            if not matches
        )
        return InquiryShadowResult(
            graph_run_id=state["graph_run_id"],
            status=ShadowExecutionStatus(state["status"]),
            action_matches=state["action_matches"],
            send_policy_matches=state["send_policy_matches"],
            candidate_fields_match=state["candidate_fields_match"],
            requested_question_count_matches=state[
                "requested_question_count_matches"
            ],
            manufacturing_quote_status=state["manufacturing_quote_status"],
            primary_model_calls=state["primary_model_calls"],
            shadow_model_calls=state["shadow_model_calls"],
            primary_input_tokens=state["primary_input_tokens"],
            shadow_input_tokens=state["shadow_input_tokens"],
            reason_codes=mismatches,
            completed_nodes=LangGraphShadowExecution.completed_node_names,
        )


def _candidate_fields(outcome: ConversationOutcome) -> tuple[str, ...]:
    return tuple(sorted(item.field.value for item in outcome.candidate_requirements))


def _manufacturing_signature(snapshot: ManufacturingAnalysisSnapshot) -> str:
    content = "\x1f".join(
        (
            snapshot.quote_status.value,
            *(step.key for step in snapshot.process_route),
            *(driver.key for driver in snapshot.cost_drivers),
            *(risk.key for risk in snapshot.risks),
            *snapshot.missing_inputs,
            *snapshot.internal_reviews,
        )
    )
    return sha256(content.encode()).hexdigest()


def _manufacturing_context(
    snapshot: ManufacturingAnalysisSnapshot,
) -> ManufacturingAnalysisContext:
    return ManufacturingAnalysisContext(
        analysis_id=snapshot.id,
        quote_status=snapshot.quote_status.value,
        core_conclusions=snapshot.core_conclusions,
        process_route=tuple(step.label for step in snapshot.process_route),
        cost_drivers=tuple(
            f"{driver.label}：{driver.reason}" for driver in snapshot.cost_drivers
        ),
        risks=tuple(f"{risk.title}：{risk.handling}" for risk in snapshot.risks),
        missing_inputs=snapshot.missing_inputs,
        customer_questions=snapshot.customer_questions,
        internal_reviews=snapshot.internal_reviews,
        recommended_reply=snapshot.recommended_reply,
    )
