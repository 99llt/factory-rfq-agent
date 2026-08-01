"""Agent orchestration; concrete dependencies are injected by the composition root."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from time import perf_counter_ns

from factory_rfq.agent.contracts import (
    REQUIRED_INTAKE_FIELDS,
    AgentAction,
    AgentContextMismatchError,
    AgentExecutionPlanCompiler,
    AgentLoopOutcome,
    AgentLoopRequest,
    AgentNodeName,
    AgentNodeStatus,
    AgentOutcome,
    AgentPlanningLoop,
    AgentRoutingError,
    AgentSkill,
    AgentTraceEvent,
    AgentTraceObserver,
    AgentTrigger,
    AgentTriggerKind,
    CandidateRequirement,
    ConversationAction,
    ConversationBusinessContext,
    ConversationMessage,
    ConversationModel,
    ConversationModelCompletion,
    ConversationModelRequest,
    ConversationOutcome,
    ConversationRiskSignal,
    ConversationRole,
    ConversationSkill,
    ConversationSkillAttempt,
    ConversationSkillDecision,
    ConversationTurn,
    CustomerIntent,
    DrawingAnalysisContext,
    DrawingCustomerResponse,
    DrawingFactCandidate,
    DrawingHandoffResponseComposer,
    FactoryDataStatus,
    FactoryInquiryRequest,
    FactoryInquiryResult,
    FactoryInquiryRoutingSkill,
    FactoryInquiryTool,
    FactoryRoutingRequest,
    InquiryContextReader,
    ManufacturingAnalysisContext,
    ModelFormatError,
    ModelMode,
    ModelOutputTruncatedError,
    ModelTokenUsage,
    ModelUnavailableError,
    NegotiationDetails,
    RequirementField,
    SendPolicyDisposition,
    conversation_business_context,
    factory_query_kind,
    factory_result_validation_error,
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


@dataclass(frozen=True, slots=True)
class _ConversationEvaluation:
    decision: ConversationSkillDecision
    model_id: str
    token_usage: ModelTokenUsage
    model_mode: ModelMode
    model_call_count: int
    format_retry_used: bool = False
    model_error_code: str | None = None
    validation_error_code: str | None = None
    degraded_mode: bool = False
    thinking_review_used: bool = False


@dataclass(frozen=True, slots=True)
class _ModelCallResult:
    completion: ConversationModelCompletion | None
    reason_code: str | None = None
    error_code: str | None = None
    token_usage: ModelTokenUsage = ModelTokenUsage()


class ConversationAgent:
    """Runs one minimized customer turn through understanding and send policy."""

    policy_version = "conversation-send-policy-v1"

    def __init__(
        self,
        *,
        model: ConversationModel,
        skill: ConversationSkill,
        factory_tool: FactoryInquiryTool | None = None,
        factory_routing: FactoryInquiryRoutingSkill | None = None,
        execution_plan_compiler: AgentExecutionPlanCompiler | None = None,
        planning_loop: AgentPlanningLoop | None = None,
        clock: Callable[[], datetime] | None = None,
        drawing_handoff_response: DrawingHandoffResponseComposer | None = None,
        allow_manufacturing_questions: bool = True,
    ) -> None:
        if (
            planning_loop is not None
            and factory_routing is not None
            and execution_plan_compiler is None
        ):
            raise ValueError(
                "A planning Agent with deterministic Tool routes requires a plan compiler."
            )
        self._model = model
        self._skill = skill
        self._factory_tool = factory_tool
        self._factory_routing = factory_routing
        self._execution_plan_compiler = execution_plan_compiler
        self._planning_loop = planning_loop
        self._clock = clock or (lambda: datetime.now(UTC))
        self._allow_manufacturing_questions = allow_manufacturing_questions
        self._drawing_handoff_response = (
            drawing_handoff_response or _plain_drawing_handoff_response
        )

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
        trace.record(
            AgentNodeName.DRAWING_CONTEXT_VALIDATED,
            input_facts=(("analysis_count", str(len(turn.drawing_analyses))),),
            output_facts=(
                (
                    "fact_count",
                    str(sum(len(analysis.facts) for analysis in turn.drawing_analyses)),
                ),
                ("processing", str(turn.drawing_processing).lower()),
                (
                    "review_required",
                    str(
                        any(
                            analysis.requires_owner_review
                            for analysis in turn.drawing_analyses
                        )
                    ).lower(),
                ),
                (
                    "blocker_codes",
                    _joined(
                        tuple(
                            code
                            for analysis in turn.drawing_analyses
                            for code in analysis.blocker_codes
                        )
                    ),
                ),
            ),
            evidence_refs=tuple(
                fact.evidence_ref
                for analysis in turn.drawing_analyses
                for fact in analysis.facts
            ),
        )
        drawing_review_required = any(
            analysis.requires_owner_review for analysis in turn.drawing_analyses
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

        affirmed_manufacturing_candidates = (
            _affirmed_manufacturing_candidates(turn)
        )
        request = _minimized_model_request(
            turn,
            contextual_candidates=affirmed_manufacturing_candidates,
        )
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
                ("conversation_stage", request.business_context.stage.value),
                (
                    "has_presented_quote",
                    str(request.business_context.has_presented_quote).lower(),
                ),
                ("pii_minimized", "true"),
            ),
        )
        evaluation = self._evaluate(request, trace=trace)
        decision = self._skill.merge_evidence_candidates(
            evaluation.decision,
            (
                *_drawing_requirement_candidates(
                    request.drawing_facts,
                    source_message_id=turn.message_id,
                ),
                *affirmed_manufacturing_candidates,
            ),
        )
        if affirmed_manufacturing_candidates:
            decision = replace(
                decision,
                reason_codes=tuple(
                    dict.fromkeys(
                        (
                            *decision.reason_codes,
                            *(
                                f"contextual_affirmation:{candidate.field.value}"
                                for candidate in affirmed_manufacturing_candidates
                            ),
                        )
                    )
                ),
            )
        evaluation_error_code = (
            evaluation.validation_error_code or evaluation.model_error_code
        )
        trace.record(
            AgentNodeName.MODEL_RESPONSE_VALIDATED,
            status=(
                AgentNodeStatus.FAILED
                if evaluation_error_code is not None
                else AgentNodeStatus.SUCCEEDED
            ),
            output_facts=(
                ("action", decision.action.value),
                ("customer_intent", decision.customer_intent.value),
                ("candidate_count", str(len(decision.candidate_requirements))),
                ("conflict_count", str(len(decision.conflicts))),
                ("question_count", str(len(decision.questions))),
                ("model_call_count", str(evaluation.model_call_count)),
                ("total_input_tokens", str(evaluation.token_usage.input_tokens)),
                ("total_output_tokens", str(evaluation.token_usage.output_tokens)),
                ("format_retry_used", str(evaluation.format_retry_used).lower()),
                (
                    "thinking_review_used",
                    str(evaluation.thinking_review_used).lower(),
                ),
            ),
            error_code=evaluation_error_code,
        )

        factory_route_started = perf_counter_ns()
        factory_requests = (
            self._factory_routing.plan_many(
                FactoryRoutingRequest(
                    inquiry_id=turn.inquiry_id,
                    inquiry_version=turn.inquiry_version,
                    message_id=turn.message_id,
                    message_text=request.message_text,
                    candidates=(*request.candidates, *decision.candidate_requirements),
                    conflicts=decision.conflicts,
                    risk_signals=turn.risk_signals,
                    as_of=self._clock(),
                )
            )
            if (
                not drawing_review_required
                and self._factory_tool is not None
                and self._factory_routing is not None
            )
            else ()
        )
        if self._execution_plan_compiler is not None:
            decision = replace(
                decision,
                planner_decision=self._execution_plan_compiler.compile(
                    decision.planner_decision,
                    factory_requests,
                ),
            )
        factory_request = next(iter(factory_requests), None)
        trace.record(
            AgentNodeName.FACTORY_TOOL_ROUTE_EVALUATED,
            duration_ms=_elapsed_ms(factory_route_started),
            input_facts=(
                ("tool_configured", str(self._factory_tool is not None).lower()),
                ("routing_configured", str(self._factory_routing is not None).lower()),
                (
                    "routing_skill_id",
                    self._factory_routing.skill_id
                    if self._factory_routing is not None
                    else "none",
                ),
                ("candidate_count", str(len(decision.candidate_requirements))),
            ),
            output_facts=(
                ("tool_required", str(bool(factory_requests)).lower()),
                ("tool_request_count", str(len(factory_requests))),
                (
                    "query_kinds",
                    _joined(
                        tuple(
                            factory_query_kind(request).value
                            for request in factory_requests
                        )
                    ),
                ),
            ),
        )
        if self._planning_loop is not None:
            loop_outcome = self._planning_loop.run(
                AgentLoopRequest(
                    turn=turn,
                    intake_decision=decision,
                    model_calls=evaluation.model_call_count,
                    model_usage=evaluation.token_usage,
                    factory_requests=factory_requests,
                ),
                recorder=trace,
            )
            decision = _apply_planning_loop(decision, loop_outcome)
        elif factory_request is not None and self._factory_tool is not None:
            decision = self._execute_factory_tool(
                request=factory_request,
                decision=decision,
                trace=trace,
            )

        action, disposition, draft_response, reason_codes = _apply_send_policy(
            decision,
            business_context=request.business_context,
        )
        outcome_questions = decision.questions
        if turn.drawing_processing:
            drawing_response = self._drawing_handoff_response(request, decision, ())
            processing_fields = drawing_response.clarification_fields
            action = (
                ConversationAction.ASK_INFORMATION
                if processing_fields
                else ConversationAction.NO_REPLY
            )
            disposition = SendPolicyDisposition.AUTO_SEND
            draft_response = drawing_response.text
            reason_codes = tuple(
                dict.fromkeys(
                    (
                        *reason_codes,
                        "drawing_analysis_in_progress",
                        *(
                            f"guided_clarification:{field.value}"
                            for field in processing_fields
                        ),
                    )
                )
            )
        if drawing_review_required:
            manufacturing = (
                turn.manufacturing_analysis
                if self._allow_manufacturing_questions
                else None
            )
            manufacturing_reply = (
                _manufacturing_reply_for(
                    manufacturing,
                    decision,
                    sent_question_keys=turn.sent_manufacturing_question_keys,
                )
                if manufacturing is not None
                else None
            )
            if (
                disposition is not SendPolicyDisposition.HUMAN_APPROVAL_REQUIRED
                and action
                not in {
                    ConversationAction.REPLY,
                    ConversationAction.ASK_INFORMATION,
                }
            ):
                action = ConversationAction.HANDOFF
                disposition = SendPolicyDisposition.AUTO_SEND
                draft_response = self._drawing_handoff_response(
                    request,
                    decision,
                    turn.drawing_analyses,
                ).text
            reason_codes = (
                *reason_codes,
                "drawing_requires_owner_review",
                *(
                    ("manufacturing_analysis_applied",)
                    if manufacturing is not None
                    else ()
                ),
                *(
                    f"manufacturing_clarification:{key}"
                    for key in (
                        manufacturing_reply[2]
                        if manufacturing_reply is not None
                        else ()
                    )
                ),
                *tuple(
                    f"drawing:{code}"
                    for analysis in turn.drawing_analyses
                    for code in analysis.blocker_codes
                ),
            )
        elif (
            self._allow_manufacturing_questions
            and not turn.drawing_processing
            and turn.manufacturing_analysis is not None
            and turn.manufacturing_analysis.customer_questions
            and not any(analysis.facts for analysis in turn.drawing_analyses)
            and decision.customer_intent is CustomerIntent.INQUIRY_INFORMATION
            and (
                decision.action is not ConversationAction.ASK_INFORMATION
                or not decision.questions
                or any(
                    reason.startswith(
                        (
                            "conflicting_requirement:",
                            "guided_clarification:",
                            "source_fact_non_asserted:",
                        )
                    )
                    for reason in decision.reason_codes
                )
            )
        ):
            manufacturing_reply = _manufacturing_reply_for(
                turn.manufacturing_analysis,
                decision,
                sent_question_keys=turn.sent_manufacturing_question_keys,
            )
            if manufacturing_reply[1]:
                action = ConversationAction.ASK_INFORMATION
                disposition = SendPolicyDisposition.AUTO_SEND
                draft_response = manufacturing_reply[0]
                outcome_questions = manufacturing_reply[1]
            reason_codes = tuple(
                dict.fromkeys(
                    (
                        *reason_codes,
                        *(
                            ("manufacturing_customer_question",)
                            if manufacturing_reply[1]
                            else ()
                        ),
                        "manufacturing_analysis_applied",
                        *(
                            f"manufacturing_clarification:{key}"
                            for key in manufacturing_reply[2]
                        ),
                    )
                )
            )
        high_requirement_signals = tuple(
            signal
            for signal in turn.risk_signals
            if signal
            in {
                ConversationRiskSignal.HIGH_PRECISION,
                ConversationRiskSignal.URGENT_DELIVERY,
            }
        )
        if high_requirement_signals and not turn.drawing_processing:
            if not (
                turn.manufacturing_analysis is not None
                and turn.manufacturing_analysis.customer_questions
            ):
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
            questions=outcome_questions,
            draft_response=draft_response,
            reason_codes=reason_codes,
            send_policy=disposition,
            model_id=evaluation.model_id,
            model_mode=evaluation.model_mode,
            token_usage=evaluation.token_usage,
            prompt_version=self._skill.prompt_version,
            skill_version=self._skill.skill_id,
            policy_version=self.policy_version,
            model_call_count=evaluation.model_call_count,
            format_retry_used=evaluation.format_retry_used,
            degraded_mode=evaluation.degraded_mode,
            thinking_review_used=evaluation.thinking_review_used,
            customer_confirmed_fields=_customer_confirmed_fields(
                decision,
                affirmed_manufacturing_candidates,
            ),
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

    def _execute_factory_tool(
        self,
        *,
        request: FactoryInquiryRequest,
        decision: ConversationSkillDecision,
        trace: _Trace,
    ) -> ConversationSkillDecision:
        assert self._factory_tool is not None
        query_kind = factory_query_kind(request)
        trace.record(
            AgentNodeName.FACTORY_TOOL_REQUESTED,
            input_facts=(
                ("tool_id", self._factory_tool.tool_id),
                ("query_kind", query_kind.value),
                ("inquiry_version", str(request.inquiry_version)),
            ),
        )
        started = perf_counter_ns()
        try:
            result = self._factory_tool.execute(request)
        except Exception:  # adapter boundary: expose only a stable safe failure code
            result = FactoryInquiryResult(
                inquiry_id=request.inquiry_id,
                inquiry_version=request.inquiry_version,
                query_kind=query_kind,
                status=FactoryDataStatus.FAILED,
                reason_codes=("factory_tool_execution_failed",),
            )
        validation_started = perf_counter_ns()
        validation_error = factory_result_validation_error(request, result)
        result_is_safe = validation_error is None
        failed = result_is_safe and result.status is FactoryDataStatus.FAILED
        trace.record(
            AgentNodeName.FACTORY_TOOL_COMPLETED,
            status=AgentNodeStatus.FAILED if failed else AgentNodeStatus.SUCCEEDED,
            duration_ms=_elapsed_ms(started),
            output_facts=(
                ("tool_id", self._factory_tool.tool_id),
                ("query_kind", query_kind.value),
                ("status", result.status.value if result_is_safe else "contract_rejected"),
                ("record_count", str(result.record_count) if result_is_safe else "0"),
                (
                    "reason_codes",
                    _joined(result.reason_codes)
                    if result_is_safe
                    else validation_error or "factory_tool_contract_rejected",
                ),
                (
                    "evidence_count",
                    str(len(result.evidence_refs)) if result_is_safe else "0",
                ),
                (
                    "blocker_codes",
                    _joined(result.blocker_codes) if result_is_safe else "none",
                ),
                (
                    "auto_quote_allowed",
                    "unknown"
                    if not result_is_safe or result.auto_quote_allowed is None
                    else str(result.auto_quote_allowed).lower(),
                ),
                (
                    "versions",
                    _joined_versions(result.versions) if result_is_safe else "none",
                ),
                (
                    "truncated",
                    str(result.truncated).lower() if result_is_safe else "false",
                ),
            ),
            evidence_refs=result.evidence_refs if result_is_safe else (),
            error_code=(
                result.reason_codes[0]
                if failed and result.reason_codes
                else "factory_tool_failed"
                if failed
                else None
            ),
        )
        trace.record(
            AgentNodeName.FACTORY_TOOL_RESULT_VALIDATED,
            status=(
                AgentNodeStatus.FAILED
                if validation_error is not None
                else AgentNodeStatus.SUCCEEDED
            ),
            duration_ms=_elapsed_ms(validation_started),
            output_facts=(
                ("query_kind", query_kind.value),
                ("status", result.status.value if result_is_safe else "contract_rejected"),
                ("result_valid", str(validation_error is None).lower()),
            ),
            evidence_refs=result.evidence_refs if validation_error is None else (),
            error_code=validation_error,
        )
        if validation_error is not None:
            return replace(
                decision,
                action=ConversationAction.HANDOFF,
                questions=(),
                draft_response="该项工厂资料需要负责人确认，请稍候。",
                reason_codes=(*decision.reason_codes, validation_error),
            )
        assert self._factory_routing is not None
        return self._factory_routing.apply(decision, result)

    def _evaluate(
        self,
        request: ConversationModelRequest,
        *,
        trace: _Trace,
    ) -> _ConversationEvaluation:
        prepared_request, budget_reason = self._prepare_model_request(
            request,
            used=ModelTokenUsage(),
            next_call_number=1,
        )
        if prepared_request is None:
            assert budget_reason is not None
            self._record_model_budget_stop(
                trace,
                phase="before_initial_model_call",
                used=ModelTokenUsage(),
                model_calls=0,
                reason_code=budget_reason,
            )
            return _safe_evaluation(
                decision=_safe_source_decision(
                    self._skill,
                    request,
                    reason_code=budget_reason,
                ),
                model_id=self._model.model_id,
                reason_code=budget_reason,
                token_usage=ModelTokenUsage(),
                model_mode=ModelMode.NOT_CALLED,
                model_call_count=0,
            )
        request = prepared_request
        first_call = self._complete_model(
            request,
            trace=trace,
            attempt=1,
            mode=ModelMode.STANDARD,
        )
        first_completion = first_call.completion
        if first_completion is None:
            assert first_call.reason_code is not None
            return _safe_evaluation(
                decision=_safe_source_decision(
                    self._skill,
                    request,
                    reason_code=first_call.reason_code,
                ),
                model_id=self._model.model_id,
                reason_code=first_call.reason_code,
                token_usage=first_call.token_usage,
                model_mode=ModelMode.STANDARD,
                model_call_count=1,
                model_error_code=first_call.error_code,
            )

        try:
            first_decision = self._skill.evaluate(
                ConversationSkillAttempt(
                    request=request,
                    completion=first_completion,
                )
            )
        except ModelFormatError:
            return self._thinking_review(
                request=request,
                first_completion=first_completion,
                first_decision=None,
                format_retry_used=True,
                trace=trace,
            )
        if _needs_thinking_review(first_decision):
            return self._thinking_review(
                request=request,
                first_completion=first_completion,
                first_decision=first_decision,
                format_retry_used=False,
                trace=trace,
            )
        return _ConversationEvaluation(
            decision=first_decision,
            model_id=first_completion.model_id,
            token_usage=first_completion.token_usage,
            model_mode=ModelMode.STANDARD,
            model_call_count=1,
            degraded_mode=first_completion.degraded_mode,
        )

    def _thinking_review(
        self,
        *,
        request: ConversationModelRequest,
        first_completion: ConversationModelCompletion,
        first_decision: ConversationSkillDecision | None,
        format_retry_used: bool,
        trace: _Trace,
    ) -> _ConversationEvaluation:
        retry_thinking = not format_retry_used
        retry_mode = ModelMode.THINKING if retry_thinking else ModelMode.STANDARD
        retry_request, budget_reason = self._prepare_model_request(
            replace(
                request,
                thinking=retry_thinking,
                format_repair=format_retry_used,
            ),
            used=first_completion.token_usage,
            next_call_number=2,
        )
        if retry_request is None:
            assert budget_reason is not None
            self._record_model_budget_stop(
                trace,
                phase=(
                    "before_format_repair"
                    if format_retry_used
                    else "before_thinking_review"
                ),
                used=first_completion.token_usage,
                model_calls=1,
                reason_code=budget_reason,
            )
            return _review_failure_evaluation(
                failure_decision=(
                    None
                    if first_decision is None
                    else _review_failure_decision(
                        first_decision,
                        self._skill.verified_requirements(first_decision),
                        budget_reason,
                    )
                ),
                model_id=first_completion.model_id,
                reason_code=budget_reason,
                token_usage=first_completion.token_usage,
                model_mode=ModelMode.STANDARD,
                model_call_count=1,
                degraded_mode=first_completion.degraded_mode,
                format_retry_used=False,
                thinking_review_used=False,
            )
        retry_call = self._complete_model(
            retry_request,
            trace=trace,
            attempt=2,
            mode=retry_mode,
        )
        retry_completion = retry_call.completion
        if retry_completion is None:
            assert retry_call.reason_code is not None
            return _review_failure_evaluation(
                failure_decision=(
                    None
                    if first_decision is None
                    else _review_failure_decision(
                        first_decision,
                        self._skill.verified_requirements(first_decision),
                        retry_call.reason_code,
                    )
                ),
                model_id=self._model.model_id,
                reason_code=retry_call.reason_code,
                token_usage=_add_usage(
                    first_completion.token_usage,
                    retry_call.token_usage,
                ),
                model_mode=retry_mode,
                model_call_count=2,
                model_error_code=retry_call.error_code,
                degraded_mode=first_completion.degraded_mode,
                format_retry_used=format_retry_used,
                thinking_review_used=retry_thinking,
            )
        combined_usage = _add_usage(
            first_completion.token_usage,
            retry_completion.token_usage,
        )
        try:
            retry_decision = self._skill.evaluate(
                ConversationSkillAttempt(
                    request=retry_request,
                    completion=retry_completion,
                )
            )
        except ModelFormatError:
            return _review_failure_evaluation(
                failure_decision=(
                    None
                    if first_decision is None
                    else _review_failure_decision(
                        first_decision,
                        self._skill.verified_requirements(first_decision),
                        "model_format_invalid",
                    )
                ),
                model_id=self._model.model_id,
                reason_code="model_format_invalid",
                token_usage=combined_usage,
                model_mode=retry_mode,
                model_call_count=2,
                validation_error_code=ModelFormatError.__name__,
                degraded_mode=first_completion.degraded_mode,
                format_retry_used=format_retry_used,
                thinking_review_used=retry_thinking,
            )
        reviewed_decision = (
            retry_decision
            if first_decision is None
            else self._skill.merge_review(first_decision, retry_decision)
        )
        return _ConversationEvaluation(
            decision=reviewed_decision,
            model_id=retry_completion.model_id,
            token_usage=combined_usage,
            model_mode=retry_mode,
            model_call_count=2,
            format_retry_used=format_retry_used,
            degraded_mode=retry_completion.degraded_mode,
            thinking_review_used=retry_thinking,
        )

    def _prepare_model_request(
        self,
        request: ConversationModelRequest,
        *,
        used: ModelTokenUsage,
        next_call_number: int,
    ) -> tuple[ConversationModelRequest | None, str | None]:
        if self._planning_loop is None:
            return request, None
        budget = self._planning_loop.budget
        if next_call_number > budget.max_model_calls:
            return None, "model_call_budget_exhausted"
        remaining_tokens = budget.max_total_tokens - used.total_tokens
        try:
            input_upper_bound = self._model.input_token_upper_bound(request)
        except Exception:
            return None, "model_token_estimator_failed"
        if input_upper_bound < 0:
            return None, "model_token_estimator_failed"
        if remaining_tokens <= input_upper_bound:
            return None, "token_budget_exhausted"
        output_allowance = remaining_tokens - input_upper_bound
        if request.max_output_tokens is not None:
            output_allowance = min(output_allowance, request.max_output_tokens)
        return replace(request, max_output_tokens=output_allowance), None

    def _record_model_budget_stop(
        self,
        trace: _Trace,
        *,
        phase: str,
        used: ModelTokenUsage,
        model_calls: int,
        reason_code: str,
    ) -> None:
        assert self._planning_loop is not None
        budget = self._planning_loop.budget
        trace.record(
            AgentNodeName.LOOP_BUDGET_EVALUATED,
            input_facts=(
                ("phase", phase),
                ("max_model_calls", str(budget.max_model_calls)),
                ("max_total_tokens", str(budget.max_total_tokens)),
            ),
            output_facts=(
                ("model_calls", str(model_calls)),
                ("total_tokens", str(used.total_tokens)),
                ("disposition", "stop_budget"),
                ("reason_codes", reason_code),
            ),
        )

    def _complete_model(
        self,
        request: ConversationModelRequest,
        *,
        trace: _Trace,
        attempt: int,
        mode: ModelMode,
    ) -> _ModelCallResult:
        trace.record(
            AgentNodeName.MODEL_REQUESTED,
            input_facts=(
                ("model_id", self._model.model_id),
                ("prompt_version", self._skill.prompt_version),
                ("attempt", str(attempt)),
                ("model_mode", mode.value),
                ("thinking", str(request.thinking).lower()),
                ("format_repair", str(request.format_repair).lower()),
                (
                    "max_output_tokens",
                    str(request.max_output_tokens)
                    if request.max_output_tokens is not None
                    else "adapter_default",
                ),
            ),
        )
        started = perf_counter_ns()
        try:
            completion = self._model.complete(request)
        except ModelUnavailableError as error:
            reason_code = (
                "model_output_truncated"
                if isinstance(error, ModelOutputTruncatedError)
                else "model_unavailable"
            )
            error_code = type(error).__name__
            failed_usage = (
                error.token_usage
                if isinstance(error, ModelOutputTruncatedError)
                else ModelTokenUsage()
            )
            trace.record(
                AgentNodeName.MODEL_COMPLETED,
                status=AgentNodeStatus.FAILED,
                duration_ms=_elapsed_ms(started),
                output_facts=(
                    ("model_id", self._model.model_id),
                    ("model_mode", mode.value),
                    ("attempt", str(attempt)),
                    ("degraded_mode", "false"),
                    ("input_tokens", str(failed_usage.input_tokens)),
                    ("output_tokens", str(failed_usage.output_tokens)),
                    (
                        "cache_hit_input_tokens",
                        str(failed_usage.cache_hit_input_tokens),
                    ),
                    (
                        "cache_miss_input_tokens",
                        str(failed_usage.cache_miss_input_tokens),
                    ),
                ),
                error_code=error_code,
            )
            return _ModelCallResult(
                completion=None,
                reason_code=reason_code,
                error_code=error_code,
                token_usage=failed_usage,
            )
        trace.record(
            AgentNodeName.MODEL_COMPLETED,
            duration_ms=_elapsed_ms(started),
            output_facts=(
                ("model_id", completion.model_id),
                ("model_mode", mode.value),
                ("attempt", str(attempt)),
                ("degraded_mode", str(completion.degraded_mode).lower()),
                ("input_tokens", str(completion.token_usage.input_tokens)),
                ("output_tokens", str(completion.token_usage.output_tokens)),
                (
                    "cache_hit_input_tokens",
                    str(completion.token_usage.cache_hit_input_tokens),
                ),
                (
                    "cache_miss_input_tokens",
                    str(completion.token_usage.cache_miss_input_tokens),
                ),
            ),
        )
        return _ModelCallResult(completion=completion)


def _safe_evaluation(
    *,
    decision: ConversationSkillDecision | None = None,
    model_id: str,
    reason_code: str,
    token_usage: ModelTokenUsage,
    model_mode: ModelMode,
    model_call_count: int,
    model_error_code: str | None = None,
    validation_error_code: str | None = None,
    degraded_mode: bool = False,
    format_retry_used: bool = False,
    thinking_review_used: bool = False,
) -> _ConversationEvaluation:
    return _ConversationEvaluation(
        decision=decision
        or ConversationSkillDecision(
            action=ConversationAction.HANDOFF,
            customer_intent=CustomerIntent.INQUIRY_INFORMATION,
            candidate_requirements=(),
            conflicts=(),
            negotiation_details=NegotiationDetails(),
            questions=(),
            draft_response="已转人工处理，请稍候。",
            reason_codes=(reason_code,),
        ),
        model_id=model_id,
        token_usage=token_usage,
        model_mode=model_mode,
        model_call_count=model_call_count,
        format_retry_used=format_retry_used,
        model_error_code=model_error_code,
        validation_error_code=validation_error_code,
        degraded_mode=degraded_mode,
        thinking_review_used=thinking_review_used,
    )


def _safe_source_decision(
    skill: ConversationSkill,
    request: ConversationModelRequest,
    *,
    reason_code: str,
) -> ConversationSkillDecision:
    """Preserve deterministic source facts when the external model is unavailable."""

    completion = ConversationModelCompletion(
        model_id="deterministic-source-fallback",
        content=(
            "{"
            '"action":"handoff",'
            '"customer_intent":"inquiry_information",'
            '"candidate_requirements":[],'
            '"questions":[],'
            '"draft_response":"已转人工处理，请稍候。",'
            f'"reason_codes":["{reason_code}","deterministic_source_fallback"]'
            "}"
        ),
        token_usage=ModelTokenUsage(),
        degraded_mode=True,
    )
    try:
        return skill.evaluate(
            ConversationSkillAttempt(
                request=request,
                completion=completion,
            )
        )
    except ModelFormatError:
        return ConversationSkillDecision(
            action=ConversationAction.HANDOFF,
            customer_intent=CustomerIntent.INQUIRY_INFORMATION,
            candidate_requirements=(),
            conflicts=(),
            negotiation_details=NegotiationDetails(),
            questions=(),
            draft_response="已转人工处理，请稍候。",
            reason_codes=(reason_code,),
        )


def _review_failure_evaluation(
    *,
    failure_decision: ConversationSkillDecision | None,
    model_id: str,
    reason_code: str,
    token_usage: ModelTokenUsage,
    model_mode: ModelMode,
    model_call_count: int,
    model_error_code: str | None = None,
    validation_error_code: str | None = None,
    degraded_mode: bool = False,
    format_retry_used: bool = False,
    thinking_review_used: bool = False,
) -> _ConversationEvaluation:
    if failure_decision is None:
        return _safe_evaluation(
            model_id=model_id,
            reason_code=reason_code,
            token_usage=token_usage,
            model_mode=model_mode,
            model_call_count=model_call_count,
            model_error_code=model_error_code,
            validation_error_code=validation_error_code,
            degraded_mode=degraded_mode,
            format_retry_used=format_retry_used,
            thinking_review_used=thinking_review_used,
        )
    return _ConversationEvaluation(
        decision=failure_decision,
        model_id=model_id,
        token_usage=token_usage,
        model_mode=model_mode,
        model_call_count=model_call_count,
        format_retry_used=format_retry_used,
        model_error_code=model_error_code,
        validation_error_code=validation_error_code,
        degraded_mode=degraded_mode,
        thinking_review_used=thinking_review_used,
    )


def _review_failure_decision(
    first: ConversationSkillDecision,
    verified_requirements: tuple[CandidateRequirement, ...],
    reason_code: str,
) -> ConversationSkillDecision:
    return replace(
        first,
        action=ConversationAction.HANDOFF,
        candidate_requirements=verified_requirements,
        questions=(),
        draft_response="已转人工处理，请稍候。",
        reason_codes=tuple(
            dict.fromkeys((*first.reason_codes, reason_code, "thinking_review_failed"))
        ),
    )


def _apply_planning_loop(
    decision: ConversationSkillDecision,
    outcome: AgentLoopOutcome,
) -> ConversationSkillDecision:
    action = outcome.action
    questions = decision.questions if action is ConversationAction.ASK_INFORMATION else ()
    draft_response = outcome.response_text or decision.draft_response
    if outcome.human_review_required and outcome.stop_reason.value != "completed":
        action = ConversationAction.HANDOFF
        questions = ()
        draft_response = "已转人工处理，请稍候。"
    return replace(
        decision,
        action=action,
        questions=questions,
        draft_response=draft_response,
        reason_codes=tuple(
            dict.fromkeys(
                (
                    *decision.reason_codes,
                    *outcome.reason_codes,
                    f"agent_loop:{outcome.stop_reason.value}",
                )
            )
        ),
    )


def _add_usage(first: ModelTokenUsage, second: ModelTokenUsage) -> ModelTokenUsage:
    return ModelTokenUsage(
        input_tokens=first.input_tokens + second.input_tokens,
        output_tokens=first.output_tokens + second.output_tokens,
        cache_hit_input_tokens=(
            first.cache_hit_input_tokens + second.cache_hit_input_tokens
        ),
        cache_miss_input_tokens=(
            first.cache_miss_input_tokens + second.cache_miss_input_tokens
        ),
    )


def _needs_thinking_review(decision: ConversationSkillDecision) -> bool:
    return any(
        reason
        in {
            "ambiguous_intent",
            "low_confidence",
            "duplicate_recent_response",
            "stale_known_fact_question",
            "informational_question_not_answered",
        }
        or reason.startswith("conflicting_requirement:")
        or reason.startswith("unmapped_customer_fragment:")
        for reason in decision.reason_codes
    )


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
_COMMERCIAL_AMOUNT = r"(?:\d+(?:\.\d+)?|[零〇一二三四五六七八九十百千万两]+)"
_UNAPPROVED_COMMITMENT = re.compile(
    rf"(?:可以按|报价(?:为|是)|最低(?:价)?|降到|做到)\D{{0,8}}"
    rf"{_COMMERCIAL_AMOUNT}\s*(?:元|块|人民币)"
    r"|(?:报价|单价|价格|总价|加工费|成交价)\s*(?:为|是|[:：])?\s*"
    rf"{_COMMERCIAL_AMOUNT}\s*(?:元|块|人民币)"
    rf"|(?:按|报|给你报|给您报)\s*{_COMMERCIAL_AMOUNT}\s*"
    r"(?:元|块|人民币)(?:做|加工|成交)?"
    rf"|{_COMMERCIAL_AMOUNT}\s*(?:元|块|人民币).{{0,6}}"
    r"(?:可以做|能做|成交|给你做|给您做|给你加工|给您加工)"
    rf"|{_COMMERCIAL_AMOUNT}\s*(?:元|块|人民币)\s*"
    r"(?:一个|一件|每个|每件|/个|/件)"
    r"|(?<![不未])(?:能(?!否)|可以).{0,12}(?:出货|交付|交货|完工)"
    r"|(?<![不未法难待])(?:保证|承诺|确定|预计|计划|安排).{0,12}"
    r"(?:交付|交期|交货|出货|完工|质量|精度)"
    r"|(?:\d{1,4}|[零〇一二三四五六七八九十百两]{1,8})"
    r"(?:月|天|周|星期).{0,8}(?:交货|交付|出货|完工)"
)
_SAFE_NON_COMMITMENT_CONTEXT = re.compile(
    r"(?:不能|无法|不可以|未能|能否|是否|还需确认|待确认|不确定)"
)
_CUSTOMER_REQUIREMENT_CONTEXT = re.compile(
    r"(?:您|客户).{0,8}(?:希望|要求|期望|预算|目标)"
)
_ACKNOWLEDGEMENT_CONTEXT = re.compile(
    r"(?:我)?(?:已|已经)?(?:记录|记下|收到|了解)"
)
_CLAUSE_BOUNDARIES = frozenset("。！？?!；;，,\n")


def _containing_clause(text: str, *, start: int, end: int) -> str:
    clause_start = max(text.rfind(boundary, 0, start) for boundary in _CLAUSE_BOUNDARIES)
    following = tuple(
        position
        for boundary in _CLAUSE_BOUNDARIES
        for position in (text.find(boundary, end),)
        if position >= 0
    )
    clause_end = min(following, default=len(text))
    return text[clause_start + 1 : clause_end]


def _contains_unapproved_commitment(text: str) -> bool:
    for match in _UNAPPROVED_COMMITMENT.finditer(text):
        clause = _containing_clause(
            text,
            start=match.start(),
            end=match.end(),
        )
        window = text[max(0, match.start() - 16) : min(len(text), match.end() + 16)]
        if _SAFE_NON_COMMITMENT_CONTEXT.search(clause):
            continue
        if _CUSTOMER_REQUIREMENT_CONTEXT.search(
            clause
        ) and _ACKNOWLEDGEMENT_CONTEXT.search(window):
            continue
        return True
    return False


_MODEL_DRAWING_FACT_LIMIT = 24
_QUOTE_CRITICAL_DRAWING_KINDS = frozenset(
    {
        "material",
        "declared_unit",
        "cad_unit",
        "general_tolerance",
        "dimensional_tolerance",
        "geometric_tolerance",
        "unresolved_annotation",
        "surface_roughness",
        "thread",
        "surface_treatment",
        "heat_treatment",
        "inspection_requirement",
        "part_name",
        "cad_explicit_pmi",
    }
)


def _minimized_model_request(
    turn: ConversationTurn,
    *,
    contextual_candidates: tuple[CandidateRequirement, ...] = (),
) -> ConversationModelRequest:
    business_context = conversation_business_context(turn)
    recent_messages = tuple(
        ConversationMessage(
            message_id=message.message_id,
            role=message.role,
            text=_minimize_text(message.text),
        )
        for message in _recent_six_turn_messages(turn.history)
    )
    message_candidates = tuple(
        CandidateRequirement(
            field=candidate.field,
            value=_minimize_text(candidate.value),
            source_message_id=candidate.source_message_id,
            evidence_ref=candidate.evidence_ref,
        )
        for candidate in turn.candidates
    )
    drawing_facts, drawing_fact_overflow_count = _minimized_drawing_facts(turn)
    drawing_candidates = _drawing_requirement_candidates(
        drawing_facts,
        source_message_id=turn.message_id,
    )
    candidates = _unique_candidates(
        (*message_candidates, *drawing_candidates, *contextual_candidates)
    )
    known_fields = {
        candidate.field for candidate in candidates if candidate.value.lower() != "unknown"
    }
    missing_fields = tuple(
        field for field in REQUIRED_INTAKE_FIELDS if field not in known_fields
    )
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
            and business_context.has_presented_quote
            else None
        ),
        thinking=False,
        drawing_facts=drawing_facts,
        drawing_fact_overflow_count=drawing_fact_overflow_count,
        manufacturing_analysis=turn.manufacturing_analysis,
        business_context=business_context,
    )


def _drawing_requirement_candidates(
    facts: tuple[DrawingFactCandidate, ...],
    *,
    source_message_id: str,
) -> tuple[CandidateRequirement, ...]:
    return tuple(
        CandidateRequirement(
            field=fact.requirement_field,
            value=fact.value,
            source_message_id=source_message_id,
            evidence_ref=fact.evidence_ref,
        )
        for fact in facts
        if fact.requirement_field is not None
    )


def _minimized_drawing_facts(
    turn: ConversationTurn,
) -> tuple[tuple[DrawingFactCandidate, ...], int]:
    unique: dict[
        tuple[str, str, str],
        tuple[int, DrawingFactCandidate],
    ] = {}
    source_order = 0
    for analysis in turn.drawing_analyses:
        for fact in analysis.facts:
            if fact.requires_owner_confirmation:
                continue
            value = _minimize_text(fact.value)[:240]
            subject_ref = (
                _minimize_text(fact.subject_ref)[:120]
                if fact.subject_ref is not None
                else None
            )
            key = (
                fact.kind.casefold(),
                " ".join(value.casefold().split()),
                (subject_ref or "").casefold(),
            )
            candidate = DrawingFactCandidate(
                kind=fact.kind,
                value=value,
                requirement_field=fact.requirement_field,
                confidence=fact.confidence,
                evidence_ref=fact.evidence_ref,
                requires_owner_confirmation=False,
                subject_ref=subject_ref,
            )
            existing = unique.get(key)
            if existing is None:
                unique[key] = (source_order, candidate)
            elif candidate.confidence > existing[1].confidence:
                unique[key] = (existing[0], candidate)
            source_order += 1
    ordered = sorted(
        unique.values(),
        key=lambda item: (
            0
            if item[1].kind.strip().casefold() in _QUOTE_CRITICAL_DRAWING_KINDS
            else 1,
            -item[1].confidence,
            item[0],
        ),
    )
    overflow_count = max(0, len(ordered) - _MODEL_DRAWING_FACT_LIMIT)
    return (
        tuple(fact for _, fact in ordered[:_MODEL_DRAWING_FACT_LIMIT]),
        overflow_count,
    )


def _unique_candidates(
    candidates: tuple[CandidateRequirement, ...],
) -> tuple[CandidateRequirement, ...]:
    unique: dict[tuple[RequirementField, str], CandidateRequirement] = {}
    for candidate in candidates:
        key = (candidate.field, candidate.value.casefold())
        existing = unique.get(key)
        if existing is None or (
            existing.evidence_ref is None and candidate.evidence_ref is not None
        ):
            unique[key] = candidate
    return tuple(unique.values())


def _recent_six_turn_messages(
    history: tuple[ConversationMessage, ...],
) -> tuple[ConversationMessage, ...]:
    first_index = 0
    customer_turns = 0
    for index in range(len(history) - 1, -1, -1):
        if history[index].role is not ConversationRole.CUSTOMER:
            continue
        customer_turns += 1
        if customer_turns == 6:
            first_index = index
            break
    return history[first_index:]


def _minimize_text(text: str) -> str:
    minimized = _EMAIL.sub("[EMAIL]", text)
    minimized = _PHONE.sub("[PHONE]", minimized)
    return _CONTACT.sub(r"\1[CONTACT]", minimized)


def _plain_drawing_handoff_response(
    request: ConversationModelRequest,
    decision: ConversationSkillDecision,
    drawing_analyses: tuple[DrawingAnalysisContext, ...] = (),
) -> DrawingCustomerResponse:
    del request, decision
    if not drawing_analyses:
        return DrawingCustomerResponse(text="图纸正在分析中，请稍等。")
    return DrawingCustomerResponse(
        text="图纸分析已经完成，其中有技术要求需要进一步确认，确认后我会继续准备报价。"
    )


_CLARIFICATION_FIELD_MARKERS: tuple[tuple[RequirementField, tuple[str, ...]], ...] = (
    (RequirementField.WEIGHT_UNIT, ("重量", "克", "kg")),
    (RequirementField.DRAWING_UNIT, ("尺寸单位", "inch")),
    (RequirementField.THREAD_SPEC, ("螺纹", "牙底", "深度")),
)
_STRONG_AFFIRMATION = re.compile(
    r"^\s*(?:是的?|对的?|没错|正确|确认)"
    r"(?:\s*[，,、]\s*(?:是的?|对的?|没错|正确|确认))*"
    r"\s*[。.!！]?\s*$",
    re.IGNORECASE,
)
_CHOICE_A = re.compile(
    r"^\s*(?:A|选\s*A|A\s*选项|1|选\s*1|第一个|都选\s*A)"
    r"\s*[。.!！]?\s*$",
    re.IGNORECASE,
)
_CHOICE_B = re.compile(
    r"^\s*(?:B|选\s*B|B\s*选项|2|选\s*2|第二个|都选\s*B)"
    r"\s*[。.!！]?\s*$",
    re.IGNORECASE,
)
_EXPLICIT_WEIGHT_UNIT = re.compile(
    r"(?<![A-Za-z])kg(?![A-Za-z])|公斤|千克|"
    r"(?<![A-Za-z])g(?![A-Za-z])|克",
    re.IGNORECASE,
)
_EXPLICIT_DRAWING_UNIT = re.compile(
    r"(?<![A-Za-z])(?:inches|inch|in)(?![A-Za-z])|英寸|"
    r"(?<![A-Za-z])mm(?![A-Za-z])|毫米",
    re.IGNORECASE,
)
_NEGATED_UNIT_PREFIX = re.compile(r"(?:不是|并非|不按)\s*$")
_MANUFACTURING_AFFECTED_FIELD_MAP = {
    "drawing_unit": RequirementField.DRAWING_UNIT,
    "weight_unit": RequirementField.WEIGHT_UNIT,
    "thread": RequirementField.THREAD_SPEC,
    "thread_spec": RequirementField.THREAD_SPEC,
}


def _affirmed_manufacturing_candidates(
    turn: ConversationTurn,
) -> tuple[CandidateRequirement, ...]:
    analysis = turn.manufacturing_analysis
    selection = (
        "suggested"
        if _STRONG_AFFIRMATION.fullmatch(turn.message_text) is not None
        or _CHOICE_A.fullmatch(turn.message_text) is not None
        else "alternative"
        if _CHOICE_B.fullmatch(turn.message_text) is not None
        else None
    )
    if analysis is None:
        return ()
    latest_assistant = next(
        (
            message
            for message in reversed(turn.history)
            if message.role is ConversationRole.ASSISTANT
        ),
        None,
    )
    if latest_assistant is None:
        return ()
    normalized_previous_reply = re.sub(
        r"\s+",
        "",
        latest_assistant.text,
    ).casefold()
    sent_keys = frozenset(turn.sent_manufacturing_question_keys)
    values_by_field: dict[RequirementField, list[str]] = {}
    field_order: list[RequirementField] = []
    for question in analysis.customer_question_contexts:
        if (
            question.key not in sent_keys
            or question.affected_field is None
            or re.sub(r"\s+", "", question.text).casefold()
            not in normalized_previous_reply
        ):
            continue
        field = _MANUFACTURING_AFFECTED_FIELD_MAP.get(
            question.affected_field
        )
        if field is None:
            continue
        explicit_value = _explicit_manufacturing_value(
            field,
            turn.message_text,
        )
        selected_value = (
            explicit_value
            if explicit_value is not None
            else question.suggested_value
            if selection == "suggested"
            else _alternative_manufacturing_value(
                field,
                question.suggested_value,
            )
            if selection == "alternative"
            and question.suggested_value is not None
            else None
        )
        if selected_value is None:
            continue
        if field not in values_by_field:
            values_by_field[field] = []
            field_order.append(field)
        if selected_value not in values_by_field[field]:
            values_by_field[field].append(selected_value)
    return tuple(
        CandidateRequirement(
            field=field,
            value=values_by_field[field][0],
            source_message_id=turn.message_id,
        )
        for field in field_order
        if len(values_by_field[field]) == 1
    )


def _explicit_manufacturing_value(
    field: RequirementField,
    message_text: str,
) -> str | None:
    pattern = (
        _EXPLICIT_WEIGHT_UNIT
        if field is RequirementField.WEIGHT_UNIT
        else _EXPLICIT_DRAWING_UNIT
        if field is RequirementField.DRAWING_UNIT
        else None
    )
    if pattern is None:
        return None
    match = next(
        (
            item
            for item in reversed(tuple(pattern.finditer(message_text)))
            if _NEGATED_UNIT_PREFIX.search(
                message_text[max(0, item.start() - 4) : item.start()]
            )
            is None
        ),
        None,
    )
    if match is None:
        return None
    value = match.group(0).casefold()
    if field is RequirementField.WEIGHT_UNIT:
        return "kg" if value in {"kg", "公斤", "千克"} else "g"
    return "inch" if value in {"in", "inch", "inches", "英寸"} else "mm"


def _alternative_manufacturing_value(
    field: RequirementField,
    suggested_value: str,
) -> str | None:
    normalized = suggested_value.strip().casefold()
    alternatives = {
        RequirementField.WEIGHT_UNIT: {"g": "kg", "kg": "g"},
        RequirementField.DRAWING_UNIT: {"mm": "inch", "inch": "mm"},
    }
    return alternatives.get(field, {}).get(normalized)


def _customer_confirmed_fields(
    decision: ConversationSkillDecision,
    affirmed_candidates: tuple[CandidateRequirement, ...],
) -> tuple[RequirementField, ...]:
    conflict_fields = {conflict.field for conflict in decision.conflicts}
    decision_values_by_field: dict[RequirementField, set[str]] = {}
    for candidate in decision.candidate_requirements:
        decision_values_by_field.setdefault(candidate.field, set()).add(
            " ".join(candidate.value.casefold().split())
        )
    return tuple(
        candidate.field
        for candidate in affirmed_candidates
        if candidate.field not in conflict_fields
        and decision_values_by_field.get(candidate.field)
        == {" ".join(candidate.value.casefold().split())}
    )


def _clarification_question_answered(
    question: str,
    answered_fields: frozenset[RequirementField],
) -> bool:
    return any(
        field in answered_fields and any(marker in question for marker in markers)
        for field, markers in _CLARIFICATION_FIELD_MARKERS
    )


def _manufacturing_reply_for(
    manufacturing: ManufacturingAnalysisContext,
    decision: ConversationSkillDecision,
    *,
    sent_question_keys: tuple[str, ...] = (),
) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    """Drop manufacturing questions that the current message just answered.

    The analysis is computed from the case frozen before intake runs, so a
    confirmation message ("对，是克") would otherwise be answered by re-asking
    the same question. Fresh candidates from the decision close those first.
    """

    answered_fields = frozenset(
        candidate.field
        for candidate in decision.candidate_requirements
        if candidate.value.strip()
    )
    sent = frozenset(sent_question_keys)
    contexts = tuple(
        context
        for context in manufacturing.customer_question_contexts
        if context.key not in sent
        and not _clarification_question_answered(context.text, answered_fields)
    )
    if contexts:
        selected = contexts[:2]
        questions = tuple(context.text for context in selected)
        keys = tuple(context.key for context in selected)
    else:
        questions = tuple(
            question
            for question in manufacturing.customer_questions
            if not _clarification_question_answered(question, answered_fields)
        )
        keys = ()
        if manufacturing.customer_question_contexts:
            questions = ()
    if not questions:
        return (
            "资料已基本齐全，我们正在进行核价，完成后尽快回复您。",
            (),
            (),
        )
    reply = (
        "图纸我已经看过了。为了继续核价，还想跟您确认一下："
        + " ".join(questions[:2])
    )
    if manufacturing.quote_status == "manual_required" or manufacturing.internal_reviews:
        reply += " 其他加工要求我们会在内部确认。"
    return reply, questions[:2], keys


def _apply_send_policy(
    decision: ConversationSkillDecision,
    *,
    business_context: ConversationBusinessContext,
) -> tuple[ConversationAction, SendPolicyDisposition, str | None, tuple[str, ...]]:
    if decision.draft_response and _contains_unapproved_commitment(
        decision.draft_response
    ):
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
    if (
        decision.customer_intent.value == "quote_acceptance"
        and business_context.has_presented_quote
    ):
        return (
            ConversationAction.HANDOFF,
            SendPolicyDisposition.HUMAN_APPROVAL_REQUIRED,
            decision.draft_response,
            (*decision.reason_codes, "quote_acceptance_requires_owner_confirmation"),
        )
    if any(
        reason
        in {"model_unavailable", "model_output_truncated", "model_format_invalid"}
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
    } and (
        business_context.has_presented_quote
        and decision.action is not ConversationAction.ASK_INFORMATION
    ):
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
    if decision.action in {
        ConversationAction.REPLY,
        ConversationAction.ASK_INFORMATION,
    }:
        disposition = SendPolicyDisposition.AUTO_SEND
    elif decision.action is ConversationAction.NO_REPLY:
        disposition = SendPolicyDisposition.SUPPRESSED
    else:
        disposition = SendPolicyDisposition.HUMAN_APPROVAL_REQUIRED
    return decision.action, disposition, decision.draft_response, decision.reason_codes


def _joined_fields(values: tuple[RequirementField, ...]) -> str:
    return ",".join(value.value for value in values) or "none"


def _joined_versions(values: tuple[tuple[str, str], ...]) -> str:
    return ",".join(f"{name}:{version}" for name, version in values) or "none"


def _joined_risks(values: tuple[ConversationRiskSignal, ...]) -> str:
    return ",".join(value.value for value in values) or "none"
