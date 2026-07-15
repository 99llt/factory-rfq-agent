"""Bounded, observable Skill loop with policy and verification around every action."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from time import perf_counter_ns

from factory_rfq.agent.contracts import (
    AgentLoopBudget,
    AgentLoopOutcome,
    AgentLoopRequest,
    AgentLoopStopReason,
    AgentLoopUsage,
    AgentNodeName,
    AgentNodeRecorder,
    AgentPolicyGate,
    AgentSkillContext,
    AgentStepResult,
    AgentStepVerifier,
    ConversationAction,
    FactoryDataStatus,
    FactoryInquiryRequest,
    FactoryInquiryResult,
    FactoryInquiryTool,
    FactoryQueryKind,
    PlannedAgentSkill,
    PlannedSkillName,
    PlanPolicyCheck,
    PolicyDisposition,
    SkillPolicyCheck,
    StepVerificationCheck,
    ToolPolicyCheck,
    ToolVerificationCheck,
    VerificationDisposition,
    factory_query_kind,
)


class BoundedAgentLoop:
    """Executes one AI-proposed typed plan within deterministic hard limits."""

    loop_version = "bounded-agent-loop-v2"

    @property
    def budget(self) -> AgentLoopBudget:
        return self._budget

    def __init__(
        self,
        *,
        skills: Mapping[PlannedSkillName, PlannedAgentSkill],
        policy_gate: AgentPolicyGate,
        verifier: AgentStepVerifier,
        factory_tool: FactoryInquiryTool | None,
        budget: AgentLoopBudget,
        monotonic_ns: Callable[[], int] = perf_counter_ns,
    ) -> None:
        expected = frozenset(PlannedSkillName)
        configured = frozenset(skills)
        if configured != expected:
            raise ValueError("Agent Loop Skill registry must cover the closed Skill set.")
        if any(skill.skill_name is not name for name, skill in skills.items()):
            raise ValueError("Agent Loop Skill registry keys must match Skill identities.")
        self._skills = dict(skills)
        self._policy_gate = policy_gate
        self._verifier = verifier
        self._factory_tool = factory_tool
        self._budget = budget
        self._monotonic_ns = monotonic_ns

    def run(
        self,
        request: AgentLoopRequest,
        *,
        recorder: AgentNodeRecorder | None = None,
    ) -> AgentLoopOutcome:
        started = self._monotonic_ns()
        usage = AgentLoopUsage(
            model_calls=request.model_calls,
            input_tokens=request.model_usage.input_tokens,
            output_tokens=request.model_usage.output_tokens,
        )
        plan_policy = self._policy_gate.authorize(
            PlanPolicyCheck(request=request, budget=self._budget, usage=usage)
        )
        _record(
            recorder,
            AgentNodeName.PLANNER_DECISION_VALIDATED,
            input_facts=(
                ("planner_version", request.intake_decision.planner_decision.planner_version),
                ("planned_step_count", str(len(request.intake_decision.planner_decision.steps))),
            ),
            output_facts=(
                ("disposition", plan_policy.disposition.value),
                (
                    "planned_skills",
                    _joined(
                        tuple(
                            step.skill.value
                            for step in request.intake_decision.planner_decision.steps
                        )
                    ),
                ),
                ("reason_codes", _joined(plan_policy.reason_codes)),
            ),
        )
        _record_budget(recorder, usage, self._budget, phase="initial")
        if plan_policy.disposition is not PolicyDisposition.ALLOW:
            return self._stopped(
                request=request,
                usage=_with_duration(usage, started, self._monotonic_ns),
                results=(),
                policy=plan_policy.disposition,
                reason_codes=plan_policy.reason_codes,
                recorder=recorder,
            )

        results: list[AgentStepResult] = []
        pending_factory_requests = list(request.factory_requests)
        for step in request.intake_decision.planner_decision.steps:
            usage = _with_duration(usage, started, self._monotonic_ns)
            step_policy = self._policy_gate.authorize(
                SkillPolicyCheck(
                    turn=request.turn,
                    step=step,
                    budget=self._budget,
                    usage=usage,
                )
            )
            _record(
                recorder,
                AgentNodeName.STEP_POLICY_EVALUATED,
                input_facts=(
                    ("step_id", step.step_id),
                    ("skill", step.skill.value),
                    ("policy_version", self._policy_gate.policy_version),
                ),
                output_facts=(
                    ("disposition", step_policy.disposition.value),
                    ("reason_codes", _joined(step_policy.reason_codes)),
                ),
            )
            if step_policy.disposition not in {
                PolicyDisposition.ALLOW,
                PolicyDisposition.REQUIRE_OWNER,
            }:
                return self._stopped(
                    request=request,
                    usage=usage,
                    results=tuple(results),
                    policy=step_policy.disposition,
                    reason_codes=step_policy.reason_codes,
                    recorder=recorder,
                )

            tool_request = None
            tool_result = None
            tool_review_required = False
            matching_request = next(
                (
                    candidate
                    for candidate in pending_factory_requests
                    if _owner_skill(candidate) is step.skill
                ),
                None,
            )
            if matching_request is not None:
                tool_request = matching_request
                tool_policy = self._policy_gate.authorize(
                    ToolPolicyCheck(
                        turn=request.turn,
                        step=step,
                        request=tool_request,
                        budget=self._budget,
                        usage=usage,
                    )
                )
                _record(
                    recorder,
                    AgentNodeName.TOOL_POLICY_EVALUATED,
                    input_facts=(
                        ("step_id", step.step_id),
                        ("skill", step.skill.value),
                        ("query_kind", factory_query_kind(tool_request).value),
                    ),
                    output_facts=(
                        ("disposition", tool_policy.disposition.value),
                        ("reason_codes", _joined(tool_policy.reason_codes)),
                    ),
                )
                if tool_policy.disposition not in {
                    PolicyDisposition.ALLOW,
                    PolicyDisposition.REQUIRE_OWNER,
                }:
                    return self._stopped(
                        request=request,
                        usage=usage,
                        results=tuple(results),
                        policy=tool_policy.disposition,
                        reason_codes=tool_policy.reason_codes,
                        recorder=recorder,
                    )
                if self._factory_tool is None:
                    return self._stopped(
                        request=request,
                        usage=usage,
                        results=tuple(results),
                        policy=PolicyDisposition.DENY,
                        reason_codes=("factory_tool_not_configured",),
                        recorder=recorder,
                        stop_reason=AgentLoopStopReason.TOOL_FAILED,
                    )
                query_kind = factory_query_kind(tool_request)
                _record(
                    recorder,
                    AgentNodeName.FACTORY_TOOL_REQUESTED,
                    input_facts=(
                        ("step_id", step.step_id),
                        ("tool_id", self._factory_tool.tool_id),
                        ("query_kind", query_kind.value),
                    ),
                )
                tool_started = self._monotonic_ns()
                try:
                    tool_result = self._factory_tool.execute(tool_request)
                except Exception:
                    tool_result = FactoryInquiryResult(
                        inquiry_id=tool_request.inquiry_id,
                        inquiry_version=tool_request.inquiry_version,
                        query_kind=query_kind,
                        status=FactoryDataStatus.FAILED,
                        reason_codes=("factory_tool_execution_failed",),
                    )
                usage = replace(
                    usage,
                    tool_calls=usage.tool_calls + 1,
                    duration_ms=_elapsed_ms(started, self._monotonic_ns),
                )
                pending_factory_requests.remove(tool_request)
                _record(
                    recorder,
                    AgentNodeName.FACTORY_TOOL_COMPLETED,
                    duration_ms=_elapsed_ms(tool_started, self._monotonic_ns),
                    output_facts=(
                        ("step_id", step.step_id),
                        ("query_kind", query_kind.value),
                        ("status", tool_result.status.value),
                        ("record_count", str(tool_result.record_count)),
                    ),
                )
                tool_verification = self._verifier.verify(
                    ToolVerificationCheck(
                        turn=request.turn,
                        step=step,
                        request=tool_request,
                        result=tool_result,
                    )
                )
                _record(
                    recorder,
                    AgentNodeName.FACTORY_TOOL_RESULT_VALIDATED,
                    output_facts=(
                        ("step_id", step.step_id),
                        ("disposition", tool_verification.disposition.value),
                        ("reason_codes", _joined(tool_verification.reason_codes)),
                    ),
                    evidence_refs=(
                        tool_result.evidence_refs
                        if tool_verification.disposition
                        is VerificationDisposition.ACCEPT
                        else ()
                    ),
                )
                if tool_verification.disposition is VerificationDisposition.HANDOFF:
                    return self._stopped(
                        request=request,
                        usage=usage,
                        results=tuple(results),
                        policy=PolicyDisposition.REQUIRE_OWNER,
                        reason_codes=tool_verification.reason_codes,
                        recorder=recorder,
                        stop_reason=AgentLoopStopReason.VERIFICATION_FAILED,
                    )
                tool_review_required = tool_verification.human_review_required
                usage = _with_duration(usage, started, self._monotonic_ns)
                _record_budget(
                    recorder,
                    usage,
                    self._budget,
                    phase=f"{step.step_id}:after_tool",
                )
                if usage.duration_ms >= self._budget.max_duration_ms:
                    return self._stopped(
                        request=request,
                        usage=usage,
                        results=tuple(results),
                        policy=PolicyDisposition.STOP_BUDGET,
                        reason_codes=("duration_budget_exhausted",),
                        recorder=recorder,
                    )

            skill = self._skills[step.skill]
            skill_started = self._monotonic_ns()
            try:
                result = skill.execute(
                    AgentSkillContext(
                        turn=request.turn,
                        intake_decision=request.intake_decision,
                        step=step,
                        previous_results=tuple(results),
                        tool_request=tool_request,
                        tool_result=tool_result,
                    )
                )
            except Exception:
                return self._stopped(
                    request=request,
                    usage=_with_duration(usage, started, self._monotonic_ns),
                    results=tuple(results),
                    policy=PolicyDisposition.REQUIRE_OWNER,
                    reason_codes=("skill_execution_failed",),
                    recorder=recorder,
                    stop_reason=AgentLoopStopReason.SKILL_FAILED,
                )
            usage = replace(
                usage,
                skill_steps=usage.skill_steps + 1,
                duration_ms=_elapsed_ms(started, self._monotonic_ns),
            )
            _record(
                recorder,
                AgentNodeName.SKILL_STEP_EXECUTED,
                duration_ms=_elapsed_ms(skill_started, self._monotonic_ns),
                input_facts=(
                    ("step_id", step.step_id),
                    ("skill", step.skill.value),
                    ("skill_id", skill.skill_id),
                ),
                output_facts=(
                    ("reason_codes", _joined(result.reason_codes)),
                    ("human_review_required", str(result.human_review_required).lower()),
                ),
                evidence_refs=result.evidence_refs,
            )
            verification = self._verifier.verify(
                StepVerificationCheck(
                    turn=request.turn,
                    step=step,
                    result=result,
                    available_evidence_refs=tuple(
                        dict.fromkeys(
                            (
                                *(
                                    ref
                                    for previous in results
                                    for ref in previous.evidence_refs
                                ),
                                *(tool_result.evidence_refs if tool_result else ()),
                            )
                        )
                    ),
                )
            )
            _record(
                recorder,
                AgentNodeName.STEP_VERIFIED,
                input_facts=(
                    ("step_id", step.step_id),
                    ("skill", step.skill.value),
                    ("verifier_version", self._verifier.verifier_version),
                ),
                output_facts=(
                    ("disposition", verification.disposition.value),
                    ("reason_codes", _joined(verification.reason_codes)),
                ),
                evidence_refs=result.evidence_refs,
            )
            if verification.disposition is VerificationDisposition.HANDOFF:
                return self._stopped(
                    request=request,
                    usage=usage,
                    results=tuple(results),
                    policy=PolicyDisposition.REQUIRE_OWNER,
                    reason_codes=verification.reason_codes,
                    recorder=recorder,
                    stop_reason=AgentLoopStopReason.VERIFICATION_FAILED,
                )
            result = replace(
                result,
                human_review_required=(
                    result.human_review_required
                    or tool_review_required
                    or verification.human_review_required
                    or step_policy.disposition is PolicyDisposition.REQUIRE_OWNER
                ),
            )
            results.append(result)
            usage = _with_duration(usage, started, self._monotonic_ns)
            _record_budget(recorder, usage, self._budget, phase=step.step_id)
            if usage.duration_ms >= self._budget.max_duration_ms:
                return self._stopped(
                    request=request,
                    usage=usage,
                    results=tuple(results),
                    policy=PolicyDisposition.STOP_BUDGET,
                    reason_codes=("duration_budget_exhausted",),
                    recorder=recorder,
                )

        if pending_factory_requests:
            return self._stopped(
                request=request,
                usage=_with_duration(usage, started, self._monotonic_ns),
                results=tuple(results),
                policy=PolicyDisposition.DENY,
                reason_codes=("planned_factory_requests_not_executed",),
                recorder=recorder,
            )
        usage = _with_duration(usage, started, self._monotonic_ns)
        if usage.duration_ms >= self._budget.max_duration_ms:
            return self._stopped(
                request=request,
                usage=usage,
                results=tuple(results),
                policy=PolicyDisposition.STOP_BUDGET,
                reason_codes=("duration_budget_exhausted",),
                recorder=recorder,
            )
        return self._completed(
            request=request,
            usage=usage,
            results=tuple(results),
            recorder=recorder,
        )

    def _completed(
        self,
        *,
        request: AgentLoopRequest,
        usage: AgentLoopUsage,
        results: tuple[AgentStepResult, ...],
        recorder: AgentNodeRecorder | None,
    ) -> AgentLoopOutcome:
        response = next(
            (
                result
                for result in reversed(results)
                if result.skill is PlannedSkillName.RESPONSE_COMPOSITION
            ),
            None,
        )
        human_review = any(result.human_review_required for result in results)
        action = (
            ConversationAction.HANDOFF
            if human_review or response is None
            else response.recommended_action or request.intake_decision.action
        )
        response_text = (
            response.response_text
            if response is not None
            else "已转人工处理，请稍候。"
        )
        reasons = _unique(
            tuple(reason for result in results for reason in result.reason_codes)
            or ("agent_loop_completed",)
        )
        outcome = AgentLoopOutcome(
            stop_reason=AgentLoopStopReason.COMPLETED,
            results=results,
            usage=usage,
            action=action,
            response_text=response_text,
            reason_codes=reasons,
            human_review_required=human_review,
        )
        _record_loop_completed(recorder, outcome)
        return outcome

    def _stopped(
        self,
        *,
        request: AgentLoopRequest,
        usage: AgentLoopUsage,
        results: tuple[AgentStepResult, ...],
        policy: PolicyDisposition,
        reason_codes: tuple[str, ...],
        recorder: AgentNodeRecorder | None,
        stop_reason: AgentLoopStopReason | None = None,
    ) -> AgentLoopOutcome:
        if stop_reason is None:
            stop_reason = (
                AgentLoopStopReason.BUDGET_EXHAUSTED
                if policy is PolicyDisposition.STOP_BUDGET
                else AgentLoopStopReason.POLICY_DENIED
            )
        outcome = AgentLoopOutcome(
            stop_reason=stop_reason,
            results=results,
            usage=usage,
            action=ConversationAction.HANDOFF,
            response_text="已转人工处理，请稍候。",
            reason_codes=_unique(reason_codes),
            human_review_required=True,
        )
        _record_loop_completed(recorder, outcome)
        return outcome


def _owner_skill(request: FactoryInquiryRequest) -> PlannedSkillName:
    query_kind = factory_query_kind(request)
    if query_kind in {
        FactoryQueryKind.MATERIAL,
        FactoryQueryKind.MACHINE,
        FactoryQueryKind.PROCESS_CAPABILITY,
    }:
        return PlannedSkillName.PROCESS_ASSESSMENT
    if query_kind is FactoryQueryKind.QUALITY_BOUNDARY:
        return PlannedSkillName.QUALITY_ASSESSMENT
    if query_kind in {FactoryQueryKind.CAPACITY, FactoryQueryKind.DELIVERY}:
        return PlannedSkillName.DELIVERY_ASSESSMENT
    if query_kind in {
        FactoryQueryKind.MATERIAL_PRICE,
        FactoryQueryKind.COST,
        FactoryQueryKind.AUTO_QUOTE_READINESS,
    }:
        return PlannedSkillName.QUOTE_READINESS
    return PlannedSkillName.RESPONSE_COMPOSITION


def _record(
    recorder: AgentNodeRecorder | None,
    node: AgentNodeName,
    *,
    duration_ms: int = 0,
    input_facts: tuple[tuple[str, str], ...] = (),
    output_facts: tuple[tuple[str, str], ...] = (),
    evidence_refs: tuple[str, ...] = (),
) -> None:
    if recorder is not None:
        recorder.record(
            node,
            duration_ms=duration_ms,
            input_facts=input_facts,
            output_facts=output_facts,
            evidence_refs=evidence_refs,
        )


def _record_budget(
    recorder: AgentNodeRecorder | None,
    usage: AgentLoopUsage,
    budget: AgentLoopBudget,
    *,
    phase: str,
) -> None:
    _record(
        recorder,
        AgentNodeName.LOOP_BUDGET_EVALUATED,
        input_facts=(
            ("phase", phase),
            ("max_skill_steps", str(budget.max_skill_steps)),
            ("max_tool_calls", str(budget.max_tool_calls)),
            ("max_model_calls", str(budget.max_model_calls)),
            ("max_total_tokens", str(budget.max_total_tokens)),
        ),
        output_facts=(
            ("skill_steps", str(usage.skill_steps)),
            ("tool_calls", str(usage.tool_calls)),
            ("model_calls", str(usage.model_calls)),
            ("total_tokens", str(usage.total_tokens)),
            ("duration_ms", str(usage.duration_ms)),
        ),
    )


def _record_loop_completed(
    recorder: AgentNodeRecorder | None,
    outcome: AgentLoopOutcome,
) -> None:
    _record(
        recorder,
        AgentNodeName.LOOP_COMPLETED,
        output_facts=(
            ("stop_reason", outcome.stop_reason.value),
            ("action", outcome.action.value),
            ("human_review_required", str(outcome.human_review_required).lower()),
            ("skill_steps", str(outcome.usage.skill_steps)),
            ("tool_calls", str(outcome.usage.tool_calls)),
            ("reason_codes", _joined(outcome.reason_codes)),
        ),
    )


def _with_duration(
    usage: AgentLoopUsage,
    started_ns: int,
    monotonic_ns: Callable[[], int],
) -> AgentLoopUsage:
    return replace(usage, duration_ms=_elapsed_ms(started_ns, monotonic_ns))


def _elapsed_ms(started_ns: int, monotonic_ns: Callable[[], int]) -> int:
    return max(0, (monotonic_ns() - started_ns) // 1_000_000)


def _joined(values: tuple[str, ...]) -> str:
    return ",".join(values) or "none"


def _unique(values: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(values)) or ("agent_loop_stopped",)
