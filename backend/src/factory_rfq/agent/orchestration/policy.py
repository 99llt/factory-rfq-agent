"""Central allowlist for bounded Agent Skill and read-only Tool execution."""

from __future__ import annotations

from factory_rfq.agent.contracts import (
    AgentLoopBudget,
    AgentLoopUsage,
    AgentPolicyCheck,
    ConversationRiskSignal,
    PlannedSkillName,
    PlanPolicyCheck,
    PolicyDecision,
    PolicyDisposition,
    SkillPolicyCheck,
    ToolPolicyCheck,
    factory_request_owner_skill,
)


class DefaultAgentPolicyGate:
    """Authorizes only known Skills and typed, read-only factory requests."""

    policy_version = "agent-policy-gate-v2"

    def authorize(self, check: AgentPolicyCheck) -> PolicyDecision:
        if isinstance(check, PlanPolicyCheck):
            return self._authorize_plan(check)
        if isinstance(check, SkillPolicyCheck):
            return self._authorize_skill(check)
        return self._authorize_tool(check)

    def _authorize_plan(self, check: PlanPolicyCheck) -> PolicyDecision:
        request = check.request
        steps = tuple(step.skill for step in request.intake_decision.planner_decision.steps)
        budget_decision = self._budget_decision(check.usage, check.budget)
        if budget_decision is not None:
            return budget_decision
        if len(steps) > check.budget.max_skill_steps:
            return PolicyDecision(
                disposition=PolicyDisposition.STOP_BUDGET,
                reason_codes=("planned_skill_budget_exceeded",),
            )
        if (
            ConversationRiskSignal.HIGH_PRECISION in request.turn.risk_signals
            and PlannedSkillName.QUALITY_ASSESSMENT not in steps
        ):
            return PolicyDecision(
                disposition=PolicyDisposition.DENY,
                reason_codes=("quality_skill_required_for_high_precision",),
            )
        if (
            ConversationRiskSignal.URGENT_DELIVERY in request.turn.risk_signals
            and PlannedSkillName.DELIVERY_ASSESSMENT not in steps
        ):
            return PolicyDecision(
                disposition=PolicyDisposition.DENY,
                reason_codes=("delivery_skill_required_for_urgent_request",),
            )
        if len(request.factory_requests) > check.budget.max_tool_calls:
            return PolicyDecision(
                disposition=PolicyDisposition.STOP_BUDGET,
                reason_codes=("planned_tool_budget_exceeded",),
            )
        owners = tuple(
            factory_request_owner_skill(tool_request)
            for tool_request in request.factory_requests
        )
        if len(set(owners)) != len(owners):
            return PolicyDecision(
                disposition=PolicyDisposition.DENY,
                reason_codes=("multiple_tools_for_one_skill_not_supported",),
            )
        for owner in owners:
            if owner not in steps:
                return PolicyDecision(
                    disposition=PolicyDisposition.DENY,
                    reason_codes=("planned_tool_owner_skill_missing",),
                )
        return PolicyDecision(
            disposition=PolicyDisposition.ALLOW,
            reason_codes=("typed_plan_allowed",),
        )

    def _authorize_skill(self, check: SkillPolicyCheck) -> PolicyDecision:
        budget_decision = self._budget_decision(check.usage, check.budget)
        if budget_decision is not None:
            return budget_decision
        if check.usage.skill_steps >= check.budget.max_skill_steps:
            return PolicyDecision(
                disposition=PolicyDisposition.STOP_BUDGET,
                reason_codes=("skill_step_budget_exhausted",),
            )
        if any(
            signal
            in {
                ConversationRiskSignal.ABUSE,
                ConversationRiskSignal.SPAM,
                ConversationRiskSignal.PROMPT_INJECTION,
            }
            for signal in check.turn.risk_signals
        ):
            return PolicyDecision(
                disposition=PolicyDisposition.DENY,
                reason_codes=("unsafe_input_blocks_agent_loop",),
            )
        return PolicyDecision(
            disposition=PolicyDisposition.ALLOW,
            reason_codes=("skill_allowed",),
        )

    @staticmethod
    def _budget_decision(
        usage: AgentLoopUsage,
        budget: AgentLoopBudget,
    ) -> PolicyDecision | None:
        # Kept behind one method so plan and per-step checks use identical limits.
        if usage.model_calls > budget.max_model_calls:
            return PolicyDecision(
                disposition=PolicyDisposition.STOP_BUDGET,
                reason_codes=("model_call_budget_exhausted",),
            )
        if usage.total_tokens > budget.max_total_tokens:
            return PolicyDecision(
                disposition=PolicyDisposition.STOP_BUDGET,
                reason_codes=("token_budget_exhausted",),
            )
        if usage.duration_ms >= budget.max_duration_ms:
            return PolicyDecision(
                disposition=PolicyDisposition.STOP_BUDGET,
                reason_codes=("duration_budget_exhausted",),
            )
        return None

    def _authorize_tool(self, check: ToolPolicyCheck) -> PolicyDecision:
        if check.usage.tool_calls >= check.budget.max_tool_calls:
            return PolicyDecision(
                disposition=PolicyDisposition.STOP_BUDGET,
                reason_codes=("tool_call_budget_exhausted",),
            )
        if (
            check.request.inquiry_id != check.turn.inquiry_id
            or check.request.inquiry_version != check.turn.inquiry_version
        ):
            return PolicyDecision(
                disposition=PolicyDisposition.DENY,
                reason_codes=("tool_context_mismatch",),
            )
        if factory_request_owner_skill(check.request) is not check.step.skill:
            return PolicyDecision(
                disposition=PolicyDisposition.DENY,
                reason_codes=("tool_not_allowed_for_skill",),
            )
        return PolicyDecision(
            disposition=PolicyDisposition.ALLOW,
            reason_codes=("read_only_tool_allowed",),
        )
