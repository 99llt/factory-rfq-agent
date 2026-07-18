"""Pure customer-response composition over verified Skill results."""

from __future__ import annotations

from factory_rfq.agent.contracts import (
    REQUIRED_INTAKE_FIELDS,
    AgentSkillContext,
    AgentStepResult,
    ConversationAction,
    ConversationModelRequest,
    ConversationSkillDecision,
    DrawingAnalysisContext,
    FactoryDataStatus,
    FactoryQueryKind,
    PlannedSkillName,
    RequirementField,
)

_SAFE_OWNER_HANDOFF = "该项询盘需要老板确认，我们整理后再回复您。"

REQUIREMENT_FIELD_LABELS: dict[RequirementField, str] = {
    RequirementField.PART_NAME_OR_USE: "零件名称或用途",
    RequirementField.MATERIAL: "材料",
    RequirementField.QUANTITY: "数量",
    RequirementField.PROCESS: "加工工艺",
    RequirementField.TOLERANCE: "关键尺寸或公差",
    RequirementField.SURFACE_TREATMENT: "表面处理",
    RequirementField.REQUESTED_DELIVERY_DATE: "期望交期",
}


def drawing_handoff_response(
    request: ConversationModelRequest,
    decision: ConversationSkillDecision,
    drawing_analyses: tuple[DrawingAnalysisContext, ...] = (),
) -> str:
    """Drawing handoff notice that keeps the information-collection loop alive.

    The fixed notice must not leak unverified drawing claims, but fields that are
    still missing after this turn's extraction are explicitly asked about.
    """
    if drawing_analyses and all(
        analysis.disposition == "failed" for analysis in drawing_analyses
    ):
        return "图纸分析未能完成，请重新上传图纸或稍后再试。"
    notice = "图纸已收到并完成初步识别，识别结果将由老板确认后再进入报价。"
    known_fields = {
        candidate.field
        for candidate in (*request.candidates, *decision.candidate_requirements)
        if candidate.value.strip().casefold() not in {"unknown", "不知道", "不清楚"}
    }
    known_fields -= {conflict.field for conflict in decision.conflicts}
    missing_fields = tuple(
        field for field in REQUIRED_INTAKE_FIELDS if field not in known_fields
    )
    if not missing_fields:
        return notice
    labels = "、".join(REQUIREMENT_FIELD_LABELS[field] for field in missing_fields[:3])
    return f"{notice}另外，报价前还需要您确认：{labels}。"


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
