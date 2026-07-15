"""Pure process-readiness assessment over typed intake and Tool evidence."""

from __future__ import annotations

from factory_rfq.agent.contracts import (
    AgentSkillContext,
    AgentStepResult,
    ConversationAction,
    FactoryDataStatus,
    PlannedSkillName,
    RequirementField,
)


class ProcessAssessmentSkill:
    skill_name = PlannedSkillName.PROCESS_ASSESSMENT
    skill_id = "process-assessment-v1"

    def execute(self, context: AgentSkillContext) -> AgentStepResult:
        if context.step.skill is not self.skill_name:
            raise ValueError("Process Skill received a step for another capability.")
        required = {RequirementField.PART_NAME_OR_USE, RequirementField.MATERIAL}
        if not required.issubset(context.known_fields) or required & context.conflict_fields:
            return AgentStepResult(
                step_id=context.step.step_id,
                skill=self.skill_name,
                reason_codes=("process_information_incomplete",),
            )
        if context.tool_result is None:
            return AgentStepResult(
                step_id=context.step.step_id,
                skill=self.skill_name,
                reason_codes=("process_factory_evidence_not_requested",),
                human_review_required=(
                    context.intake_decision.action is ConversationAction.NO_REPLY
                ),
            )
        result = context.tool_result
        available = result.status is FactoryDataStatus.AVAILABLE
        return AgentStepResult(
            step_id=context.step.step_id,
            skill=self.skill_name,
            reason_codes=(
                "process_factory_evidence_available"
                if available
                else "process_factory_evidence_unavailable",
            ),
            human_review_required=(
                not available
                and context.intake_decision.action is ConversationAction.NO_REPLY
            ),
            evidence_refs=result.evidence_refs,
        )
