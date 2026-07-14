from __future__ import annotations

from dataclasses import dataclass

from factory_rfq.agent.contracts import (
    AgentAction,
    InquiryContext,
    SkillDecision,
)


@dataclass(frozen=True, slots=True)
class RequirementIntakeSkill:
    """Pure intake decision; it performs no I/O and changes no authoritative state."""

    skill_id: str = "requirement-intake-v1"

    def evaluate(self, context: InquiryContext) -> SkillDecision:
        if context.missing_fields:
            return SkillDecision(
                action=AgentAction.REQUEST_INFORMATION,
                reason_codes=tuple(
                    f"missing_requirement:{field}" for field in context.missing_fields
                ),
                required_fields=context.missing_fields,
            )
        return SkillDecision(
            action=AgentAction.HANDOFF_TO_HUMAN,
            reason_codes=context.manual_reason_codes or ("manual_only",),
        )
