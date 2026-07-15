"""Pure quality-readiness assessment over typed intake facts."""

from __future__ import annotations

from factory_rfq.agent.contracts import (
    AgentSkillContext,
    AgentStepResult,
    ConversationAction,
    ConversationRiskSignal,
    FactoryDataStatus,
    PlannedSkillName,
    RequirementField,
)


class QualityAssessmentSkill:
    skill_name = PlannedSkillName.QUALITY_ASSESSMENT
    skill_id = "quality-assessment-v1"

    def execute(self, context: AgentSkillContext) -> AgentStepResult:
        if context.step.skill is not self.skill_name:
            raise ValueError("Quality Skill received a step for another capability.")

        high_precision = (
            ConversationRiskSignal.HIGH_PRECISION in context.turn.risk_signals
        )
        tolerance_known = (
            RequirementField.TOLERANCE in context.known_fields
            and RequirementField.TOLERANCE not in context.conflict_fields
        )
        reason_codes: list[str] = []
        if high_precision:
            reason_codes.append("high_precision_requires_owner")
        if not tolerance_known:
            reason_codes.append("quality_information_incomplete")

        evidence_refs: tuple[str, ...] = ()
        human_review_required = high_precision
        if tolerance_known:
            if context.tool_result is None:
                reason_codes.append("quality_factory_evidence_not_requested")
            else:
                available = context.tool_result.status is FactoryDataStatus.AVAILABLE
                reason_codes.append(
                    "quality_factory_evidence_available"
                    if available
                    else "quality_factory_evidence_unavailable"
                )
                evidence_refs = context.tool_result.evidence_refs
                human_review_required = human_review_required or (
                    not available
                    and context.intake_decision.action is ConversationAction.NO_REPLY
                )

        return AgentStepResult(
            step_id=context.step.step_id,
            skill=self.skill_name,
            reason_codes=tuple(reason_codes),
            human_review_required=human_review_required,
            evidence_refs=evidence_refs,
        )
