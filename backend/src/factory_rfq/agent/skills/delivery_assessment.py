"""Pure delivery-readiness assessment over typed intake facts."""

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


class DeliveryAssessmentSkill:
    skill_name = PlannedSkillName.DELIVERY_ASSESSMENT
    skill_id = "delivery-assessment-v1"

    def execute(self, context: AgentSkillContext) -> AgentStepResult:
        if context.step.skill is not self.skill_name:
            raise ValueError("Delivery Skill received a step for another capability.")

        requested_date_known = (
            RequirementField.REQUESTED_DELIVERY_DATE in context.known_fields
            and RequirementField.REQUESTED_DELIVERY_DATE not in context.conflict_fields
        )
        urgent = ConversationRiskSignal.URGENT_DELIVERY in context.turn.risk_signals
        reason_codes: list[str] = []
        if urgent:
            reason_codes.append("urgent_delivery_requires_owner")
        if not requested_date_known:
            reason_codes.append("delivery_information_incomplete")

        evidence_refs: tuple[str, ...] = ()
        human_review_required = urgent
        if context.tool_result is not None:
            reason_codes.append("delivery_result_requires_owner")
            reason_codes.append(
                "delivery_factory_evidence_available"
                if context.tool_result.status is FactoryDataStatus.AVAILABLE
                else "delivery_factory_evidence_unavailable"
            )
            evidence_refs = context.tool_result.evidence_refs
            human_review_required = True
        elif requested_date_known:
            reason_codes.append("delivery_factory_evidence_not_requested")
            if context.intake_decision.action is ConversationAction.NO_REPLY:
                reason_codes.append("delivery_evidence_missing_requires_owner")
                human_review_required = True

        return AgentStepResult(
            step_id=context.step.step_id,
            skill=self.skill_name,
            reason_codes=tuple(reason_codes),
            human_review_required=human_review_required,
            evidence_refs=evidence_refs,
        )
