"""Formal LangGraph execution over authoritative trial business commands.

The graph owns node ordering and checkpoint recovery.  Full customer text,
drawing content, manufacturing briefs and model outputs remain in ephemeral
invocation context or the authoritative workspace; checkpoint state contains
only identities, versions, fingerprints, counters and committed artifact IDs.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from hashlib import sha256
from threading import RLock
from typing import Any, Protocol, TypedDict, cast

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from factory_rfq.agent.contracts import (
    ConversationApplication,
    ConversationOutcome,
    ManufacturingAnalysisContext,
    ManufacturingCustomerQuestion,
)
from factory_rfq.manufacturing import ManufacturingAnalysisSnapshot
from factory_rfq.trial.inquiry_case import InquiryCaseSnapshot

from .context_management import AgentContextTarget, ContextAssembler
from .contracts import (
    InquiryPrimaryPersistence,
    InquiryPrimaryRecovery,
    InquiryPrimaryRequest,
    InquiryPrimaryResult,
    InquiryPrimaryResume,
    PrimaryExecutionStatus,
    PrimaryPreparedOutcome,
)

__all__ = ["LangGraphPrimaryExecution"]


class ManufacturingAnalysisApplication(Protocol):
    def analyze(self, case: InquiryCaseSnapshot) -> ManufacturingAnalysisSnapshot: ...


class InquiryPrimaryGraphState(TypedDict, total=False):
    graph_version: str
    graph_run_id: str
    work_item_id: str
    agent_run_id: str
    conversation_id: str
    message_id: str
    inquiry_id: str
    inquiry_version: int
    case_fingerprint: str
    inquiry_input_fingerprint: str
    knowledge_version: str
    rule_version: str
    model_version: str
    analysis_revision_id: str
    drawing_status: str
    text_context_fingerprint: str
    text_field_count: int
    drawing_context_fingerprint: str
    drawing_fact_count: int
    drawing_decision_count: int
    drawing_decision_ids: tuple[str, ...]
    open_quote_review_ids: tuple[str, ...]
    manufacturing_analysis_id: str
    manufacturing_quote_status: str
    manufacturing_signature: str
    manufacturing_context_manifest_id: str
    manufacturing_context_input_fingerprint: str
    manufacturing_context_policy_version: str
    manufacturing_context_estimated_tokens: int
    conversation_context_manifest_id: str
    conversation_context_input_fingerprint: str
    conversation_context_policy_version: str
    conversation_context_estimated_tokens: int
    conversation_context_actual_tokens: int
    conversation_context_omitted_history: int
    conversation_context_omitted_drawing_facts: int
    prepared_outcome_id: str
    outcome_action: str
    outcome_send_policy: str
    model_call_count: int
    model_input_tokens: int
    model_output_tokens: int
    response_id: str
    owner_review_required: bool
    owner_review_reason_codes: tuple[str, ...]
    owner_review_status: str
    resumed_by: str
    resume_decision_reference: str
    resume_case_fingerprint: str
    resume_inquiry_version: int
    resume_reason_codes: tuple[str, ...]
    status: str


@dataclass(slots=True)
class _ExecutionContext:
    request: InquiryPrimaryRequest | None
    persistence: InquiryPrimaryPersistence
    recovery: InquiryPrimaryRecovery | None = None
    manufacturing: ManufacturingAnalysisSnapshot | None = None
    outcome: ConversationOutcome | None = None


class LangGraphPrimaryExecution:
    """Execute and commit one customer turn through checkpointed graph nodes."""

    graph_version = "inquiry-primary-g3.5-v1"
    completed_node_names = (
        "load_bounded_context",
        "text_context",
        "drawing_context",
        "manufacturing_analysis",
        "conversation_agent_prepare",
        "commit_prepared_response",
        "owner_review_plan",
        "owner_review_interrupt",
        "finalize_primary",
    )

    def __init__(
        self,
        *,
        checkpointer: BaseCheckpointSaver[Any],
        manufacturing: ManufacturingAnalysisApplication,
        agent: ConversationApplication,
        context_assembler: ContextAssembler | None = None,
    ) -> None:
        self._manufacturing = manufacturing
        self._agent = agent
        self._context_assembler = context_assembler or ContextAssembler()
        self._contexts: dict[str, _ExecutionContext] = {}
        self._lock = RLock()

        builder: StateGraph[
            InquiryPrimaryGraphState,
            None,
            InquiryPrimaryGraphState,
            InquiryPrimaryGraphState,
        ] = StateGraph(InquiryPrimaryGraphState)
        builder.add_node("load_bounded_context", self._load_bounded_context)
        builder.add_node("text_context", self._load_text_context)
        builder.add_node("drawing_context", self._load_drawing_context)
        builder.add_node("manufacturing_analysis", self._run_manufacturing)
        builder.add_node(
            "conversation_agent_prepare",
            self._run_conversation_prepare,
        )
        builder.add_node("commit_prepared_response", self._commit_prepared_response)
        builder.add_node("owner_review_plan", self._plan_owner_review)
        builder.add_node("owner_review_interrupt", self._interrupt_for_owner)
        builder.add_node("finalize_primary", self._finalize)
        builder.add_edge(START, "load_bounded_context")
        builder.add_edge("load_bounded_context", "text_context")
        builder.add_edge("load_bounded_context", "drawing_context")
        builder.add_edge(
            ["text_context", "drawing_context"],
            "manufacturing_analysis",
        )
        builder.add_edge(
            "manufacturing_analysis",
            "conversation_agent_prepare",
        )
        builder.add_edge("conversation_agent_prepare", "commit_prepared_response")
        builder.add_edge("commit_prepared_response", "owner_review_plan")
        builder.add_conditional_edges(
            "owner_review_plan",
            self._owner_review_route,
            {
                "interrupt": "owner_review_interrupt",
                "finalize": "finalize_primary",
            },
        )
        builder.add_edge("owner_review_interrupt", "finalize_primary")
        builder.add_edge("finalize_primary", END)
        self._graph: Any = builder.compile(checkpointer=checkpointer)

    def run(self, request: InquiryPrimaryRequest) -> InquiryPrimaryResult:
        with self._lock:
            if request.graph_run_id in self._contexts:
                raise RuntimeError("primary graph run is already active")
            self._contexts[request.graph_run_id] = _ExecutionContext(
                request=request,
                persistence=request.persistence,
            )
        initial: InquiryPrimaryGraphState = {
            "graph_version": self.graph_version,
            "graph_run_id": request.graph_run_id,
            "work_item_id": request.work_item_id,
            "agent_run_id": request.agent_run_id,
            "conversation_id": request.conversation_id,
            "message_id": request.message_id,
            "inquiry_id": request.inquiry_id,
            "inquiry_version": request.inquiry_version,
            "case_fingerprint": request.case_snapshot.input_fingerprint,
            "inquiry_input_fingerprint": (
                request.case_snapshot.inquiry_input_fingerprint or "none"
            ),
            "knowledge_version": request.case_snapshot.knowledge_version,
            "rule_version": request.case_snapshot.rule_version,
            "model_version": request.case_snapshot.model_version,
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
            state = cast(InquiryPrimaryGraphState, dict(previous.values))
            if state:
                self._require_same_frozen_input(state, initial)
            if state.get("status") in {
                PrimaryExecutionStatus.COMPLETED.value,
                PrimaryExecutionStatus.STALE.value,
            }:
                return self._result(state)
            if self._is_paused(previous):
                return self._result(
                    {
                        **state,
                        "status": PrimaryExecutionStatus.PAUSED.value,
                    }
                )
            graph_input: InquiryPrimaryGraphState | None = None if previous.next else initial
            self._graph.invoke(graph_input, config=config)
            latest = self._graph.get_state(config)
            latest_state = cast(
                InquiryPrimaryGraphState,
                dict(latest.values),
            )
            if self._is_paused(latest):
                latest_state = {
                    **latest_state,
                    "status": PrimaryExecutionStatus.PAUSED.value,
                }
            return self._result(latest_state)
        finally:
            with self._lock:
                self._contexts.pop(request.graph_run_id, None)

    def recover(
        self,
        command: InquiryPrimaryRecovery,
    ) -> InquiryPrimaryResult | None:
        """Finish a durably prepared execution without reconstructing raw context."""

        config = self._config(command.graph_run_id)
        previous = self._graph.get_state(config)
        state = cast(InquiryPrimaryGraphState, dict(previous.values))
        if not state:
            return None
        if (
            state.get("graph_version") != self.graph_version
            or state.get("graph_run_id") != command.graph_run_id
            or state.get("agent_run_id") != command.agent_run_id
            or state.get("case_fingerprint") != command.case_fingerprint
        ):
            raise ValueError("primary recovery identity does not match its checkpoint")
        if state.get("status") in {
            PrimaryExecutionStatus.COMPLETED.value,
            PrimaryExecutionStatus.STALE.value,
        }:
            return self._result(state)
        if self._is_paused(previous):
            return self._result(
                {
                    **state,
                    "status": PrimaryExecutionStatus.PAUSED.value,
                }
            )
        command.persistence.recover_prepared(
            preparation_id=command.preparation_id,
            graph_run_id=command.graph_run_id,
            case_fingerprint=command.case_fingerprint,
        )
        with self._lock:
            if command.graph_run_id in self._contexts:
                raise RuntimeError("primary graph run is already active")
            self._contexts[command.graph_run_id] = _ExecutionContext(
                request=None,
                persistence=command.persistence,
                recovery=command,
            )
        try:
            self._graph.invoke(None, config=config)
            latest = self._graph.get_state(config)
            latest_state = cast(InquiryPrimaryGraphState, dict(latest.values))
            if self._is_paused(latest):
                latest_state = {
                    **latest_state,
                    "status": PrimaryExecutionStatus.PAUSED.value,
                }
            return self._result(latest_state)
        finally:
            with self._lock:
                self._contexts.pop(command.graph_run_id, None)

    def resume(
        self,
        command: InquiryPrimaryResume,
    ) -> InquiryPrimaryResult | None:
        config = self._config(command.graph_run_id)
        snapshot = self._graph.get_state(config)
        if not self._is_paused(snapshot):
            return None
        state = cast(InquiryPrimaryGraphState, dict(snapshot.values))
        if state.get("graph_version") != self.graph_version:
            raise RuntimeError("primary checkpoint graph version is incompatible")
        current = command.current_case_snapshot
        stale_reasons: list[str] = []
        if current.conversation_id != state["conversation_id"]:
            stale_reasons.append("conversation_changed")
        if current.latest_message_id != state["message_id"]:
            stale_reasons.append("latest_message_changed")
        if (current.analysis_revision_id or "none") != state["analysis_revision_id"]:
            stale_reasons.append("drawing_analysis_revision_changed")
        if command.current_inquiry_version != state["inquiry_version"]:
            stale_reasons.append("inquiry_version_changed")
        if (current.inquiry_input_fingerprint or "none") != state["inquiry_input_fingerprint"]:
            stale_reasons.append("inquiry_requirements_changed")
        if current.decision_ids != tuple(state["drawing_decision_ids"]):
            stale_reasons.append("drawing_decisions_changed")
        if current.input_fingerprint != state["case_fingerprint"]:
            stale_reasons.append("case_fingerprint_changed")
        if current.knowledge_version != state["knowledge_version"]:
            stale_reasons.append("knowledge_version_changed")
        if current.rule_version != state["rule_version"]:
            stale_reasons.append("rule_version_changed")
        if current.model_version != state["model_version"]:
            stale_reasons.append("model_version_changed")
        if (
            self._context_assembler.policy_version(
                AgentContextTarget.MANUFACTURING
            )
            != state["manufacturing_context_policy_version"]
        ):
            stale_reasons.append("manufacturing_context_policy_changed")
        if (
            self._context_assembler.policy_version(
                AgentContextTarget.CONVERSATION
            )
            != state["conversation_context_policy_version"]
        ):
            stale_reasons.append("conversation_context_policy_changed")
        disposition = "stale" if stale_reasons else "approved"
        self._graph.invoke(
            Command(
                resume={
                    "disposition": disposition,
                    "approved_by": command.approved_by,
                    "decision_reference": command.decision_reference,
                    "current_case_fingerprint": current.input_fingerprint,
                    "current_inquiry_version": command.current_inquiry_version,
                    "reason_codes": stale_reasons,
                }
            ),
            config=config,
        )
        latest = self._graph.get_state(config)
        return self._result(cast(InquiryPrimaryGraphState, dict(latest.values)))

    def inspect(self, graph_run_id: str) -> InquiryPrimaryGraphState:
        snapshot = self._graph.get_state(self._config(graph_run_id))
        return cast(InquiryPrimaryGraphState, dict(snapshot.values))

    @staticmethod
    def _is_paused(snapshot: Any) -> bool:
        return any(getattr(task, "interrupts", ()) for task in snapshot.tasks)

    @staticmethod
    def _config(graph_run_id: str) -> dict[str, dict[str, str]]:
        return {"configurable": {"thread_id": graph_run_id}}

    @staticmethod
    def _require_same_frozen_input(
        state: InquiryPrimaryGraphState,
        initial: InquiryPrimaryGraphState,
    ) -> None:
        frozen_keys = (
            "graph_version",
            "graph_run_id",
            "work_item_id",
            "agent_run_id",
            "conversation_id",
            "message_id",
            "inquiry_id",
            "inquiry_version",
            "case_fingerprint",
            "inquiry_input_fingerprint",
            "knowledge_version",
            "rule_version",
            "model_version",
            "analysis_revision_id",
            "drawing_status",
        )
        changed = tuple(key for key in frozen_keys if state.get(key) != initial.get(key))
        if changed:
            raise ValueError("primary graph frozen input changed: " + ", ".join(changed))

    def _context(self, state: InquiryPrimaryGraphState) -> _ExecutionContext:
        with self._lock:
            context = self._contexts.get(state["graph_run_id"])
        if context is None:
            raise RuntimeError("primary execution context is unavailable")
        return context

    def _require_request(
        self,
        state: InquiryPrimaryGraphState,
    ) -> InquiryPrimaryRequest:
        request = self._context(state).request
        if request is None:
            raise RuntimeError("raw primary input is unavailable during recovery")
        return request

    def _load_bounded_context(
        self,
        state: InquiryPrimaryGraphState,
    ) -> InquiryPrimaryGraphState:
        request = self._require_request(state)
        if state["case_fingerprint"] != request.case_snapshot.input_fingerprint:
            raise ValueError("primary case fingerprint changed")
        if state["inquiry_version"] != request.inquiry_version:
            raise ValueError("primary inquiry version changed")
        if (
            not request.drawing_processing
            and request.analysis_revision_id != request.case_snapshot.analysis_revision_id
        ):
            raise ValueError("primary drawing analysis revision changed")
        return {}

    def _load_text_context(
        self,
        state: InquiryPrimaryGraphState,
    ) -> InquiryPrimaryGraphState:
        case = self._require_request(state).case_snapshot
        fingerprint = sha256(
            (
                state["case_fingerprint"] + case.latest_message_id + str(state["inquiry_version"])
            ).encode()
        ).hexdigest()
        return {
            "text_context_fingerprint": fingerprint,
            "text_field_count": sum(
                field.source.value in {"customer", "owner"} for field in case.fields
            ),
        }

    def _load_drawing_context(
        self,
        state: InquiryPrimaryGraphState,
    ) -> InquiryPrimaryGraphState:
        request = self._require_request(state)
        case = request.case_snapshot
        revision = (
            "processing" if request.drawing_processing else request.analysis_revision_id or "absent"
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
            "drawing_fact_count": sum(len(analysis.facts) for analysis in case.drawing_analyses),
            "drawing_decision_count": len(case.decision_ids),
            "drawing_decision_ids": case.decision_ids,
            "open_quote_review_ids": case.open_quote_review_ids,
        }

    def _run_manufacturing(
        self,
        state: InquiryPrimaryGraphState,
    ) -> InquiryPrimaryGraphState:
        context = self._context(state)
        request = self._require_request(state)
        assembled = self._context_assembler.assemble_manufacturing(
            graph_run_id=state["graph_run_id"],
            case_snapshot=request.case_snapshot,
        )
        snapshot = self._manufacturing.analyze(assembled.case_snapshot)
        if snapshot.case_fingerprint != state["case_fingerprint"]:
            raise ValueError("manufacturing analysis used a different case")
        snapshot = request.persistence.record_manufacturing(
            request,
            snapshot,
            assembled.manifest,
        )
        context.manufacturing = snapshot
        return {
            "manufacturing_analysis_id": snapshot.id,
            "manufacturing_quote_status": snapshot.quote_status.value,
            "manufacturing_signature": _manufacturing_signature(snapshot),
            "manufacturing_context_manifest_id": assembled.manifest.manifest_id,
            "manufacturing_context_input_fingerprint": (assembled.manifest.input_fingerprint),
            "manufacturing_context_policy_version": (assembled.manifest.policy_version),
            "manufacturing_context_estimated_tokens": (assembled.manifest.estimated_input_tokens),
        }

    def _run_conversation_prepare(
        self,
        state: InquiryPrimaryGraphState,
    ) -> InquiryPrimaryGraphState:
        context = self._context(state)
        request = context.request
        prepared: PrimaryPreparedOutcome | None
        if request is None:
            recovery = context.recovery
            if recovery is None:
                raise RuntimeError("primary recovery identity is unavailable")
            prepared = context.persistence.recover_prepared(
                preparation_id=recovery.preparation_id,
                graph_run_id=recovery.graph_run_id,
                case_fingerprint=recovery.case_fingerprint,
            )
        else:
            prepared = context.persistence.prepared(request)
        if prepared is not None:
            return {
                "prepared_outcome_id": prepared.preparation_id,
                "conversation_context_manifest_id": (prepared.context_manifest_id),
                "conversation_context_input_fingerprint": (prepared.context_input_fingerprint),
                "conversation_context_policy_version": (prepared.context_policy_version),
                "conversation_context_estimated_tokens": (prepared.context_estimated_tokens),
                "conversation_context_actual_tokens": prepared.input_tokens,
                "conversation_context_omitted_history": (prepared.context_omitted_history),
                "conversation_context_omitted_drawing_facts": (
                    prepared.context_omitted_drawing_facts
                ),
                "outcome_action": prepared.outcome_action,
                "outcome_send_policy": prepared.outcome_send_policy,
                "model_call_count": prepared.model_call_count,
                "model_input_tokens": prepared.input_tokens,
                "model_output_tokens": prepared.output_tokens,
            }
        if request is None:
            raise RuntimeError("durable primary preparation is unavailable")
        manufacturing = context.manufacturing
        if manufacturing is None:
            manufacturing = request.persistence.load_manufacturing(
                state["manufacturing_analysis_id"]
            )
            context.manufacturing = manufacturing
        turn = replace(
            request.turn,
            manufacturing_analysis=_manufacturing_context(manufacturing),
        )
        assembled = self._context_assembler.assemble_conversation(
            graph_run_id=state["graph_run_id"],
            case_snapshot=request.case_snapshot,
            turn=turn,
        )
        outcome = self._agent.handle(
            assembled.turn,
            observer=request.observer,
        )
        context.outcome = outcome
        manifest = assembled.manifest.with_actual_input_tokens(outcome.token_usage.input_tokens)
        prepared = context.persistence.prepare(
            request,
            manufacturing,
            outcome,
            manifest,
        )
        return {
            "prepared_outcome_id": prepared.preparation_id,
            "conversation_context_manifest_id": prepared.context_manifest_id,
            "conversation_context_input_fingerprint": (prepared.context_input_fingerprint),
            "conversation_context_policy_version": (prepared.context_policy_version),
            "conversation_context_estimated_tokens": (prepared.context_estimated_tokens),
            "conversation_context_actual_tokens": prepared.input_tokens,
            "conversation_context_omitted_history": (manifest.omitted_recent_messages),
            "conversation_context_omitted_drawing_facts": (manifest.omitted_drawing_facts),
            "outcome_action": prepared.outcome_action,
            "outcome_send_policy": prepared.outcome_send_policy,
            "model_call_count": prepared.model_call_count,
            "model_input_tokens": prepared.input_tokens,
            "model_output_tokens": prepared.output_tokens,
        }

    def _commit_prepared_response(
        self,
        state: InquiryPrimaryGraphState,
    ) -> InquiryPrimaryGraphState:
        context = self._context(state)
        request = context.request
        if request is None:
            recovery = context.recovery
            if recovery is None:
                raise RuntimeError("primary recovery identity is unavailable")
            response_id = context.persistence.commit_recovered(
                preparation_id=state["prepared_outcome_id"],
                graph_run_id=recovery.graph_run_id,
                case_fingerprint=recovery.case_fingerprint,
            )
        else:
            response_id = context.persistence.commit_prepared(
                request,
                state["prepared_outcome_id"],
            )
        return {"response_id": response_id}

    @staticmethod
    def _plan_owner_review(
        state: InquiryPrimaryGraphState,
    ) -> InquiryPrimaryGraphState:
        reasons: list[str] = []
        if state["manufacturing_quote_status"] == "manual_required":
            reasons.append("manufacturing_manual_review_required")
        if state["outcome_send_policy"] == "human_approval_required":
            reasons.append("send_policy_requires_owner")
        if state["open_quote_review_ids"]:
            reasons.append("drawing_quote_review_required")
        return {
            "owner_review_required": bool(reasons),
            "owner_review_reason_codes": tuple(reasons),
            "owner_review_status": "required" if reasons else "not_required",
        }

    @staticmethod
    def _owner_review_route(state: InquiryPrimaryGraphState) -> str:
        return "interrupt" if state["owner_review_required"] else "finalize"

    @staticmethod
    def _interrupt_for_owner(
        state: InquiryPrimaryGraphState,
    ) -> InquiryPrimaryGraphState:
        resume_value = interrupt(
            {
                "schema_version": 1,
                "kind": "owner_review",
                "graph_run_id": state["graph_run_id"],
                "conversation_id": state["conversation_id"],
                "message_id": state["message_id"],
                "inquiry_version": state["inquiry_version"],
                "case_fingerprint": state["case_fingerprint"],
                "analysis_revision_id": state["analysis_revision_id"],
                "reason_codes": state["owner_review_reason_codes"],
                "open_quote_review_ids": state["open_quote_review_ids"],
                "response_id": state["response_id"],
            }
        )
        if not isinstance(resume_value, dict):
            raise ValueError("owner review resume payload must be an object")
        required = {
            "disposition",
            "approved_by",
            "decision_reference",
            "current_case_fingerprint",
            "current_inquiry_version",
            "reason_codes",
        }
        if not required.issubset(resume_value):
            raise ValueError("owner review resume payload is incomplete")
        disposition = str(resume_value["disposition"])
        if disposition not in {"approved", "stale"}:
            raise ValueError("owner review resume disposition is invalid")
        reason_codes = resume_value["reason_codes"]
        if not isinstance(reason_codes, list) or any(
            not isinstance(item, str) for item in reason_codes
        ):
            raise ValueError("owner review resume reasons are invalid")
        return {
            "owner_review_status": ("resumed" if disposition == "approved" else "stale"),
            "resumed_by": str(resume_value["approved_by"]),
            "resume_decision_reference": str(resume_value["decision_reference"]),
            "resume_case_fingerprint": str(resume_value["current_case_fingerprint"]),
            "resume_inquiry_version": int(resume_value["current_inquiry_version"]),
            "resume_reason_codes": tuple(reason_codes),
        }

    @staticmethod
    def _finalize(
        state: InquiryPrimaryGraphState,
    ) -> InquiryPrimaryGraphState:
        if not state.get("response_id"):
            raise RuntimeError("primary graph cannot finish without a response")
        return {
            "status": (
                PrimaryExecutionStatus.STALE.value
                if state.get("owner_review_status") == "stale"
                else PrimaryExecutionStatus.COMPLETED.value
            )
        }

    def _result(
        self,
        state: InquiryPrimaryGraphState,
    ) -> InquiryPrimaryResult:
        try:
            status = PrimaryExecutionStatus(state.get("status", ""))
        except ValueError as error:
            raise RuntimeError("primary graph did not reach a terminal or paused state") from error
        if status not in {
            PrimaryExecutionStatus.COMPLETED,
            PrimaryExecutionStatus.PAUSED,
            PrimaryExecutionStatus.STALE,
        }:
            raise RuntimeError("primary graph did not reach a completed state")
        return InquiryPrimaryResult(
            graph_run_id=state["graph_run_id"],
            status=status,
            response_id=state["response_id"],
            manufacturing_analysis_id=state["manufacturing_analysis_id"],
            completed_nodes=self.completed_node_names,
        )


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
        cost_drivers=tuple(f"{driver.label}：{driver.reason}" for driver in snapshot.cost_drivers),
        risks=tuple(f"{risk.title}：{risk.handling}" for risk in snapshot.risks),
        missing_inputs=snapshot.missing_inputs,
        customer_questions=snapshot.customer_questions,
        internal_reviews=snapshot.internal_reviews,
        recommended_reply=snapshot.recommended_reply,
        customer_question_contexts=tuple(
            ManufacturingCustomerQuestion(
                key=item.key,
                text=item.detail,
                affected_field=item.affected_field,
                suggested_value=item.suggested_value,
                source_review_ids=item.source_review_ids,
            )
            for item in snapshot.manual_work_items
            if item.work_type.value == "customer_question"
        ),
    )
