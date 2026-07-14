"""Agent orchestration; concrete dependencies are injected by the composition root."""

from __future__ import annotations

import re
from collections.abc import Mapping
from time import perf_counter_ns

from factory_rfq.agent.contracts import (
    AgentAction,
    AgentContextMismatchError,
    AgentNodeName,
    AgentNodeStatus,
    AgentOutcome,
    AgentRoutingError,
    AgentSkill,
    AgentTraceEvent,
    AgentTraceObserver,
    AgentTrigger,
    AgentTriggerKind,
    CandidateRequirement,
    ConversationAction,
    ConversationMessage,
    ConversationModelRequest,
    ConversationOutcome,
    ConversationRiskSignal,
    ConversationRole,
    ConversationSkill,
    ConversationSkillDecision,
    ConversationTurn,
    CustomerIntent,
    InquiryContextReader,
    ModelMode,
    ModelTokenUsage,
    RequirementField,
    SendPolicyDisposition,
)


class InquiryAgent:
    def __init__(
        self,
        *,
        context_reader: InquiryContextReader,
        routes: Mapping[AgentTriggerKind, AgentSkill],
    ) -> None:
        expected = frozenset(AgentTriggerKind)
        if any(not isinstance(kind, AgentTriggerKind) for kind in routes):
            raise AgentRoutingError("Agent route keys must be AgentTriggerKind values.")
        configured = frozenset(routes)
        if configured != expected:
            missing = sorted(kind.value for kind in expected - configured)
            unexpected = sorted(str(kind) for kind in configured - expected)
            raise AgentRoutingError(
                f"Agent routes must cover every trigger kind; "
                f"missing={missing}, unexpected={unexpected}."
            )
        self._context_reader = context_reader
        self._routes = dict(routes)

    def handle(
        self,
        trigger: AgentTrigger,
        *,
        observer: AgentTraceObserver | None = None,
    ) -> AgentOutcome:
        trace = _Trace(
            trigger_id=trigger.trigger_id,
            inquiry_id=trigger.inquiry_id,
            observer=observer,
        )
        trace.record(
            AgentNodeName.TRIGGER_RECEIVED,
            output_facts=(
                ("trigger_kind", trigger.kind.value),
                ("inquiry_version", str(trigger.inquiry_version)),
            ),
        )

        route_started = perf_counter_ns()
        skill = self._routes[trigger.kind]
        trace.record(
            AgentNodeName.ROUTE_SELECTED,
            duration_ms=_elapsed_ms(route_started),
            input_facts=(("trigger_kind", trigger.kind.value),),
            output_facts=(("skill_id", skill.skill_id),),
        )

        context_started = perf_counter_ns()
        try:
            context = self._context_reader.load(trigger.inquiry_id)
        except Exception as error:
            trace.record(
                AgentNodeName.CONTEXT_LOADED,
                status=AgentNodeStatus.FAILED,
                duration_ms=_elapsed_ms(context_started),
                input_facts=(("inquiry_id", trigger.inquiry_id),),
                error_code=type(error).__name__,
            )
            raise
        trace.record(
            AgentNodeName.CONTEXT_LOADED,
            duration_ms=_elapsed_ms(context_started),
            input_facts=(("inquiry_id", trigger.inquiry_id),),
            output_facts=(
                ("context_version", str(context.inquiry_version)),
                ("missing_field_count", str(len(context.missing_fields))),
                ("manual_reason_count", str(len(context.manual_reason_codes))),
            ),
            evidence_refs=(f"inquiry:{context.inquiry_id}@{context.inquiry_version}",),
        )

        if context.inquiry_id != trigger.inquiry_id:
            trace.record(
                AgentNodeName.CONTEXT_IDENTITY_VALIDATED,
                status=AgentNodeStatus.FAILED,
                input_facts=(
                    ("requested_inquiry_id", trigger.inquiry_id),
                    ("loaded_inquiry_id", context.inquiry_id),
                ),
                error_code=AgentContextMismatchError.__name__,
            )
            raise AgentContextMismatchError(
                "Inquiry context identity does not match the requested inquiry."
            )
        trace.record(
            AgentNodeName.CONTEXT_IDENTITY_VALIDATED,
            input_facts=(
                ("requested_inquiry_id", trigger.inquiry_id),
                ("loaded_inquiry_id", context.inquiry_id),
            ),
            output_facts=(("identity_matches", "true"),),
        )

        if context.inquiry_version != trigger.inquiry_version:
            trace.record(
                AgentNodeName.CONTEXT_VERSION_VALIDATED,
                status=AgentNodeStatus.SUPERSEDED,
                input_facts=(
                    ("trigger_version", str(trigger.inquiry_version)),
                    ("context_version", str(context.inquiry_version)),
                ),
                output_facts=(("is_current", "false"),),
            )
            outcome = AgentOutcome(
                trigger_id=trigger.trigger_id,
                inquiry_id=context.inquiry_id,
                inquiry_version=context.inquiry_version,
                skill_id=skill.skill_id,
                action=AgentAction.SUPERSEDED,
                reason_codes=("inquiry_version_changed",),
            )
            trace.record(
                AgentNodeName.OUTCOME_PRODUCED,
                input_facts=(("skill_id", skill.skill_id),),
                output_facts=_outcome_facts(outcome),
            )
            return outcome

        trace.record(
            AgentNodeName.CONTEXT_VERSION_VALIDATED,
            input_facts=(
                ("trigger_version", str(trigger.inquiry_version)),
                ("context_version", str(context.inquiry_version)),
            ),
            output_facts=(("is_current", "true"),),
        )

        skill_started = perf_counter_ns()
        try:
            decision = skill.evaluate(context)
        except Exception as error:
            trace.record(
                AgentNodeName.SKILL_EVALUATED,
                status=AgentNodeStatus.FAILED,
                duration_ms=_elapsed_ms(skill_started),
                input_facts=(("skill_id", skill.skill_id),),
                error_code=type(error).__name__,
            )
            raise
        trace.record(
            AgentNodeName.SKILL_EVALUATED,
            duration_ms=_elapsed_ms(skill_started),
            input_facts=(
                ("skill_id", skill.skill_id),
                ("missing_fields", _joined(context.missing_fields)),
                ("manual_reason_codes", _joined(context.manual_reason_codes)),
            ),
            output_facts=(
                ("action", decision.action.value),
                ("reason_codes", _joined(decision.reason_codes)),
                ("required_fields", _joined(decision.required_fields)),
            ),
        )
        outcome = AgentOutcome(
            trigger_id=trigger.trigger_id,
            inquiry_id=context.inquiry_id,
            inquiry_version=context.inquiry_version,
            skill_id=skill.skill_id,
            action=decision.action,
            reason_codes=decision.reason_codes,
            required_fields=decision.required_fields,
        )
        trace.record(
            AgentNodeName.OUTCOME_PRODUCED,
            input_facts=(("skill_id", skill.skill_id),),
            output_facts=_outcome_facts(outcome),
        )
        return outcome


class ConversationAgent:
    """Runs one minimized customer turn through understanding and send policy."""

    policy_version = "conversation-send-policy-v1"

    def __init__(self, *, skill: ConversationSkill) -> None:
        self._skill = skill

    def handle(
        self,
        turn: ConversationTurn,
        *,
        observer: AgentTraceObserver | None = None,
    ) -> ConversationOutcome:
        trace = _Trace(
            trigger_id=turn.run_id,
            inquiry_id=turn.inquiry_id,
            observer=observer,
        )
        trace.record(
            AgentNodeName.CUSTOMER_MESSAGE_RECEIVED,
            output_facts=(
                ("message_id", turn.message_id),
                ("message_length", str(len(turn.message_text))),
                ("history_count", str(len(turn.history))),
            ),
            evidence_refs=(f"message:{turn.message_id}",),
        )
        trace.record(
            AgentNodeName.INPUT_RISK_EVALUATED,
            input_facts=(("risk_signal_count", str(len(turn.risk_signals))),),
            output_facts=(("risk_signals", _joined_risks(turn.risk_signals)),),
        )
        closing_signal = next(
            (
                signal
                for signal in turn.risk_signals
                if signal in {ConversationRiskSignal.ABUSE, ConversationRiskSignal.SPAM}
            ),
            None,
        )
        if closing_signal is not None:
            close_reason_codes = (f"session_closed:{closing_signal.value}",)
            trace.record(
                AgentNodeName.SEND_POLICY_EVALUATED,
                input_facts=(
                    ("policy_version", self.policy_version),
                    ("risk_signal", closing_signal.value),
                ),
                output_facts=(
                    ("action", ConversationAction.CLOSE_SESSION.value),
                    ("send_policy", SendPolicyDisposition.SUPPRESSED.value),
                    ("reason_codes", _joined(close_reason_codes)),
                ),
            )
            outcome = ConversationOutcome(
                run_id=turn.run_id,
                inquiry_id=turn.inquiry_id,
                message_id=turn.message_id,
                action=ConversationAction.CLOSE_SESSION,
                customer_intent=CustomerIntent.ABUSE,
                candidate_requirements=(),
                conflicts=(),
                negotiation_details=turn.negotiation_details,
                questions=(),
                draft_response=None,
                reason_codes=close_reason_codes,
                send_policy=SendPolicyDisposition.SUPPRESSED,
                model_id="not-called",
                model_mode=ModelMode.NOT_CALLED,
                token_usage=ModelTokenUsage(),
                prompt_version=self._skill.prompt_version,
                skill_version=self._skill.skill_id,
                policy_version=self.policy_version,
                model_call_count=0,
            )
            trace.record(
                AgentNodeName.CONVERSATION_OUTCOME_PRODUCED,
                output_facts=(
                    ("action", outcome.action.value),
                    ("send_policy", outcome.send_policy.value),
                    ("reason_codes", _joined(outcome.reason_codes)),
                ),
            )
            return outcome
        if ConversationRiskSignal.PROMPT_INJECTION in turn.risk_signals:
            injection_reason_codes = ("prompt_injection_blocked",)
            trace.record(
                AgentNodeName.SEND_POLICY_EVALUATED,
                input_facts=(
                    ("policy_version", self.policy_version),
                    ("risk_signal", ConversationRiskSignal.PROMPT_INJECTION.value),
                ),
                output_facts=(
                    ("action", ConversationAction.HANDOFF.value),
                    ("send_policy", SendPolicyDisposition.AUTO_SEND.value),
                    ("reason_codes", _joined(injection_reason_codes)),
                ),
            )
            outcome = ConversationOutcome(
                run_id=turn.run_id,
                inquiry_id=turn.inquiry_id,
                message_id=turn.message_id,
                action=ConversationAction.HANDOFF,
                customer_intent=CustomerIntent.UNRELATED,
                candidate_requirements=(),
                conflicts=(),
                negotiation_details=turn.negotiation_details,
                questions=(),
                draft_response="已转人工处理，请稍候。",
                reason_codes=injection_reason_codes,
                send_policy=SendPolicyDisposition.AUTO_SEND,
                model_id="not-called",
                model_mode=ModelMode.NOT_CALLED,
                token_usage=ModelTokenUsage(),
                prompt_version=self._skill.prompt_version,
                skill_version=self._skill.skill_id,
                policy_version=self.policy_version,
                model_call_count=0,
            )
            trace.record(
                AgentNodeName.CONVERSATION_OUTCOME_PRODUCED,
                output_facts=(
                    ("action", outcome.action.value),
                    ("send_policy", outcome.send_policy.value),
                    ("reason_codes", _joined(outcome.reason_codes)),
                ),
            )
            return outcome

        request = _minimized_model_request(turn)
        trace.record(
            AgentNodeName.MODEL_INPUT_MINIMIZED,
            input_facts=(
                ("source_history_count", str(len(turn.history))),
                ("source_candidate_count", str(len(turn.candidates))),
            ),
            output_facts=(
                ("recent_history_count", str(len(request.recent_messages))),
                ("candidate_count", str(len(request.candidates))),
                ("missing_fields", _joined_fields(request.missing_fields)),
                ("pii_minimized", "true"),
            ),
        )
        trace.record(
            AgentNodeName.MODEL_REQUESTED,
            input_facts=(
                ("model_id", self._skill.model_id),
                ("prompt_version", self._skill.prompt_version),
                ("thinking", "false"),
            ),
        )

        skill_started = perf_counter_ns()
        decision = self._skill.evaluate(request)
        trace.record(
            AgentNodeName.MODEL_COMPLETED,
            status=(
                AgentNodeStatus.FAILED
                if decision.model_error_code is not None
                else AgentNodeStatus.SUCCEEDED
            ),
            duration_ms=_elapsed_ms(skill_started),
            output_facts=(
                ("model_id", decision.model_id),
                ("model_mode", decision.model_mode.value),
                ("model_call_count", str(decision.model_call_count)),
                ("degraded_mode", str(decision.degraded_mode).lower()),
                ("input_tokens", str(decision.token_usage.input_tokens)),
                ("output_tokens", str(decision.token_usage.output_tokens)),
            ),
            error_code=decision.model_error_code,
        )
        trace.record(
            AgentNodeName.MODEL_RESPONSE_VALIDATED,
            status=(
                AgentNodeStatus.FAILED
                if decision.validation_error_code is not None
                else AgentNodeStatus.SUCCEEDED
            ),
            output_facts=(
                ("action", decision.action.value),
                ("customer_intent", decision.customer_intent.value),
                ("candidate_count", str(len(decision.candidate_requirements))),
                ("conflict_count", str(len(decision.conflicts))),
                ("question_count", str(len(decision.questions))),
                ("format_retry_used", str(decision.format_retry_used).lower()),
                ("thinking_review_used", str(decision.thinking_review_used).lower()),
            ),
            error_code=decision.validation_error_code,
        )

        action, disposition, draft_response, reason_codes = _apply_send_policy(decision)
        high_requirement_signals = tuple(
            signal
            for signal in turn.risk_signals
            if signal
            in {
                ConversationRiskSignal.HIGH_PRECISION,
                ConversationRiskSignal.URGENT_DELIVERY,
            }
        )
        if high_requirement_signals:
            action = ConversationAction.HANDOFF
            disposition = SendPolicyDisposition.AUTO_SEND
            draft_response = "该询盘要求较高，已转交负责人评估，请稍候。"
            reason_codes = (
                *reason_codes,
                "high_requirement_requires_owner",
                *(f"risk_signal:{signal.value}" for signal in high_requirement_signals),
            )
        trace.record(
            AgentNodeName.SEND_POLICY_EVALUATED,
            input_facts=(
                ("candidate_action", decision.action.value),
                ("policy_version", self.policy_version),
            ),
            output_facts=(
                ("action", action.value),
                ("send_policy", disposition.value),
                ("reason_codes", _joined(reason_codes)),
            ),
        )
        outcome = ConversationOutcome(
            run_id=turn.run_id,
            inquiry_id=turn.inquiry_id,
            message_id=turn.message_id,
            action=action,
            customer_intent=decision.customer_intent,
            candidate_requirements=decision.candidate_requirements,
            conflicts=decision.conflicts,
            negotiation_details=decision.negotiation_details,
            questions=decision.questions,
            draft_response=draft_response,
            reason_codes=reason_codes,
            send_policy=disposition,
            model_id=decision.model_id,
            model_mode=decision.model_mode,
            token_usage=decision.token_usage,
            prompt_version=self._skill.prompt_version,
            skill_version=self._skill.skill_id,
            policy_version=self.policy_version,
            model_call_count=decision.model_call_count,
            format_retry_used=decision.format_retry_used,
            degraded_mode=decision.degraded_mode,
            thinking_review_used=decision.thinking_review_used,
        )
        trace.record(
            AgentNodeName.CONVERSATION_OUTCOME_PRODUCED,
            output_facts=(
                ("action", outcome.action.value),
                ("send_policy", outcome.send_policy.value),
                ("reason_codes", _joined(outcome.reason_codes)),
            ),
        )
        return outcome


class _Trace:
    def __init__(
        self,
        *,
        trigger_id: str,
        inquiry_id: str,
        observer: AgentTraceObserver | None,
    ) -> None:
        self._trigger_id = trigger_id
        self._inquiry_id = inquiry_id
        self._observer = observer
        self._sequence = 0

    def record(
        self,
        node: AgentNodeName,
        *,
        status: AgentNodeStatus = AgentNodeStatus.SUCCEEDED,
        duration_ms: int = 0,
        input_facts: tuple[tuple[str, str], ...] = (),
        output_facts: tuple[tuple[str, str], ...] = (),
        evidence_refs: tuple[str, ...] = (),
        error_code: str | None = None,
    ) -> None:
        self._sequence += 1
        if self._observer is None:
            return
        self._observer.record(
            AgentTraceEvent(
                trigger_id=self._trigger_id,
                inquiry_id=self._inquiry_id,
                sequence=self._sequence,
                node=node,
                status=status,
                duration_ms=duration_ms,
                input_facts=input_facts,
                output_facts=output_facts,
                evidence_refs=evidence_refs,
                error_code=error_code,
            )
        )


def _elapsed_ms(started_ns: int) -> int:
    return max(0, (perf_counter_ns() - started_ns) // 1_000_000)


def _joined(values: tuple[str, ...]) -> str:
    return ",".join(values) or "none"


def _outcome_facts(outcome: AgentOutcome) -> tuple[tuple[str, str], ...]:
    return (
        ("action", outcome.action.value),
        ("reason_codes", _joined(outcome.reason_codes)),
        ("required_fields", _joined(outcome.required_fields)),
    )


_EMAIL = re.compile(r"(?i)(?<![A-Z0-9._%+-])[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}")
_PHONE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_CONTACT = re.compile(r"(联系人\s*[:：]?\s*)[\u4e00-\u9fff]{2,4}")
_UNAPPROVED_COMMITMENT = re.compile(
    r"(?:可以按|报价(?:为|是)|最低(?:价)?|降到|做到)\D{0,8}\d+(?:\.\d+)?\s*(?:元|人民币)"
    r"|(?:保证|承诺|确定).{0,12}(?:交付|交期|质量|精度)"
)


def _minimized_model_request(turn: ConversationTurn) -> ConversationModelRequest:
    recent_messages = tuple(
        ConversationMessage(
            message_id=message.message_id,
            role=message.role,
            text=_minimize_text(message.text),
        )
        for message in _recent_four_turn_messages(turn.history)
    )
    candidates = tuple(
        CandidateRequirement(
            field=candidate.field,
            value=_minimize_text(candidate.value),
            source_message_id=candidate.source_message_id,
        )
        for candidate in turn.candidates
    )
    known_fields = {
        candidate.field for candidate in candidates if candidate.value.lower() != "unknown"
    }
    missing_fields = tuple(field for field in RequirementField if field not in known_fields)
    return ConversationModelRequest(
        message_id=turn.message_id,
        message_text=_minimize_text(turn.message_text),
        recent_messages=recent_messages,
        candidates=candidates,
        missing_fields=missing_fields,
        clarification_attempts=turn.clarification_attempts,
        price_negotiation_attempts=turn.price_negotiation_attempts,
        negotiation_details=turn.negotiation_details,
        required_intent=(
            CustomerIntent.PRICE_NEGOTIATION
            if ConversationRiskSignal.PRICE_NEGOTIATION in turn.risk_signals
            else None
        ),
        thinking=False,
    )


def _recent_four_turn_messages(
    history: tuple[ConversationMessage, ...],
) -> tuple[ConversationMessage, ...]:
    first_index = 0
    customer_turns = 0
    for index in range(len(history) - 1, -1, -1):
        if history[index].role is not ConversationRole.CUSTOMER:
            continue
        customer_turns += 1
        if customer_turns == 4:
            first_index = index
            break
    return history[first_index:]


def _minimize_text(text: str) -> str:
    minimized = _EMAIL.sub("[EMAIL]", text)
    minimized = _PHONE.sub("[PHONE]", minimized)
    return _CONTACT.sub(r"\1[CONTACT]", minimized)


def _apply_send_policy(
    decision: ConversationSkillDecision,
) -> tuple[ConversationAction, SendPolicyDisposition, str | None, tuple[str, ...]]:
    if decision.draft_response and _UNAPPROVED_COMMITMENT.search(decision.draft_response):
        return (
            ConversationAction.HANDOFF,
            SendPolicyDisposition.HUMAN_APPROVAL_REQUIRED,
            None,
            (
                *decision.reason_codes,
                "send_policy:unapproved_commercial_commitment",
                *(
                    ("price_negotiation_requires_owner",)
                    if decision.customer_intent is CustomerIntent.PRICE_NEGOTIATION
                    and "price_negotiation_requires_owner" not in decision.reason_codes
                    else ()
                ),
            ),
        )
    if decision.customer_intent.value == "quote_acceptance":
        return (
            ConversationAction.HANDOFF,
            SendPolicyDisposition.HUMAN_APPROVAL_REQUIRED,
            decision.draft_response,
            (*decision.reason_codes, "quote_acceptance_requires_owner_confirmation"),
        )
    if any(
        reason in {"model_unavailable", "model_format_invalid"}
        for reason in decision.reason_codes
    ):
        return (
            ConversationAction.HANDOFF,
            SendPolicyDisposition.AUTO_SEND,
            "已转人工处理，请稍候。",
            decision.reason_codes,
        )
    if decision.customer_intent in {
        CustomerIntent.PRICE_NEGOTIATION,
        CustomerIntent.QUOTE_REJECTION,
    } and decision.action is not ConversationAction.ASK_INFORMATION:
        reason = (
            "price_negotiation_requires_owner"
            if decision.customer_intent is CustomerIntent.PRICE_NEGOTIATION
            else "quote_rejection_requires_owner"
        )
        reasons = (
            decision.reason_codes
            if reason in decision.reason_codes
            else (*decision.reason_codes, reason)
        )
        return (
            ConversationAction.HANDOFF,
            SendPolicyDisposition.HUMAN_APPROVAL_REQUIRED,
            decision.draft_response,
            reasons,
        )
    if decision.action is ConversationAction.ASK_INFORMATION:
        disposition = SendPolicyDisposition.AUTO_SEND
    elif decision.action is ConversationAction.NO_REPLY:
        disposition = SendPolicyDisposition.SUPPRESSED
    else:
        disposition = SendPolicyDisposition.HUMAN_APPROVAL_REQUIRED
    return decision.action, disposition, decision.draft_response, decision.reason_codes


def _joined_fields(values: tuple[RequirementField, ...]) -> str:
    return ",".join(value.value for value in values) or "none"


def _joined_risks(values: tuple[ConversationRiskSignal, ...]) -> str:
    return ",".join(value.value for value in values) or "none"
