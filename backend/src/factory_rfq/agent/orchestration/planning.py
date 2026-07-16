"""Compile model-proposed Skills and deterministic Tool routes into one safe plan."""

from __future__ import annotations

from dataclasses import replace

from factory_rfq.agent.contracts import (
    FactoryInquiryRequest,
    PlannedSkillName,
    PlannedSkillStep,
    PlannerDecision,
    factory_request_owner_skill,
)


class DefaultAgentExecutionPlanCompiler:
    """Reconciles trusted Tool routes with the model's closed Skill proposal."""

    compiler_version = "agent-execution-plan-compiler-v1"

    def compile(
        self,
        model_plan: PlannerDecision,
        factory_requests: tuple[FactoryInquiryRequest, ...],
    ) -> PlannerDecision:
        """Add deterministic Tool-owner Skills while preserving model order and safety."""

        existing = {step.skill: step for step in model_plan.steps}
        ordered: list[PlannedSkillName] = [
            step.skill
            for step in model_plan.steps
            if step.skill is not PlannedSkillName.RESPONSE_COMPOSITION
        ]
        for request in factory_requests:
            owner = factory_request_owner_skill(request)
            if owner is not PlannedSkillName.RESPONSE_COMPOSITION and owner not in ordered:
                ordered.append(owner)
        ordered.append(PlannedSkillName.RESPONSE_COMPOSITION)
        if tuple(ordered) == tuple(step.skill for step in model_plan.steps):
            return model_plan

        steps = tuple(
            replace(existing[skill], step_id=f"step-{index}")
            if skill in existing
            else PlannedSkillStep(
                step_id=f"step-{index}",
                skill=skill,
                reason_codes=("factory_tool_owner_required",),
            )
            for index, skill in enumerate(ordered, start=1)
        )
        return replace(
            model_plan,
            steps=steps,
            reason_codes=tuple(
                dict.fromkeys((*model_plan.reason_codes, "factory_tool_owner_skills_compiled"))
            ),
        )
