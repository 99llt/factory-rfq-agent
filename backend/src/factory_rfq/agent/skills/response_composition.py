"""Pure customer-response composition over verified Skill results."""

from __future__ import annotations

from factory_rfq.agent.contracts import (
    AgentSkillContext,
    AgentStepResult,
    ConversationAction,
    FactoryDataStatus,
    FactoryQueryKind,
    PlannedSkillName,
)

_SAFE_OWNER_HANDOFF = "该项询盘需要老板确认，我们整理后再回复您。"


class ResponseCompositionSkill:
    skill_name = PlannedSkillName.RESPONSE_COMPOSITION
    skill_id = "response-composition-v1"

    def execute(self, context: AgentSkillContext) -> AgentStepResult:
        if context.step.skill is not self.skill_name:
            raise ValueError("Response Skill received a step for another capability.")

        reason_codes = list(
            dict.fromkeys(
                code
                for result_codes in (
                    context.step.reason_codes,
                    context.intake_decision.reason_codes,
                    *(
                        result.reason_codes for result in context.previous_results
                    ),
                    (
                        context.tool_result.reason_codes
                        if context.tool_result is not None
                        else ()
                    ),
                )
                for code in result_codes
            )
        )
        evidence_refs = tuple(
            dict.fromkeys(
                (
                    *(
                        ref
                        for result in context.previous_results
                        for ref in result.evidence_refs
                    ),
                    *(
                        context.tool_result.evidence_refs
                        if context.tool_result is not None
                        else ()
                    ),
                )
            )
        )

        capability_blocked = any(
            result.human_review_required for result in context.previous_results
        )
        if capability_blocked:
            reason_codes.append("capability_blocker_requires_owner")
            return AgentStepResult(
                step_id=context.step.step_id,
                skill=self.skill_name,
                reason_codes=tuple(dict.fromkeys(reason_codes)),
                human_review_required=True,
                evidence_refs=evidence_refs,
                recommended_action=ConversationAction.HANDOFF,
                response_text=_SAFE_OWNER_HANDOFF,
            )

        tool_result = context.tool_result
        if tool_result is not None:
            knowledge_draft_available = (
                tool_result.query_kind is FactoryQueryKind.KNOWLEDGE
                and tool_result.status is FactoryDataStatus.AVAILABLE
                and tool_result.answer is not None
                and bool(tool_result.evidence_refs)
            )
            reason_codes.append(
                "knowledge_answer_requires_owner_approval"
                if knowledge_draft_available
                else "response_tool_result_requires_owner"
            )
            return AgentStepResult(
                step_id=context.step.step_id,
                skill=self.skill_name,
                reason_codes=tuple(dict.fromkeys(reason_codes)),
                human_review_required=True,
                evidence_refs=evidence_refs,
                recommended_action=ConversationAction.HANDOFF,
                response_text=(
                    tool_result.answer
                    if knowledge_draft_available
                    else _SAFE_OWNER_HANDOFF
                ),
            )

        if context.intake_decision.action is ConversationAction.HANDOFF:
            reason_codes.append("intake_handoff_requires_owner")
            return AgentStepResult(
                step_id=context.step.step_id,
                skill=self.skill_name,
                reason_codes=tuple(dict.fromkeys(reason_codes)),
                human_review_required=True,
                evidence_refs=evidence_refs,
                recommended_action=ConversationAction.HANDOFF,
                response_text=_SAFE_OWNER_HANDOFF,
            )

        response_text = context.intake_decision.draft_response
        if response_text is None and context.intake_decision.questions:
            response_text = "\n".join(context.intake_decision.questions)

        return AgentStepResult(
            step_id=context.step.step_id,
            skill=self.skill_name,
            reason_codes=tuple(dict.fromkeys(reason_codes)),
            evidence_refs=evidence_refs,
            recommended_action=context.intake_decision.action,
            response_text=response_text,
        )
