"""Pure quote-readiness assessment over typed intake facts."""

from __future__ import annotations

from factory_rfq.agent.contracts import (
    AgentSkillContext,
    AgentStepResult,
    ConversationAction,
    ConversationRiskSignal,
    FactoryDataStatus,
    FactoryQueryKind,
    PlannedSkillName,
)


class QuoteReadinessSkill:
    skill_name = PlannedSkillName.QUOTE_READINESS
    skill_id = "quote-readiness-v1"

    def execute(self, context: AgentSkillContext) -> AgentStepResult:
        if context.step.skill is not self.skill_name:
            raise ValueError("Quote Skill received a step for another capability.")

        high_requirement = any(
            signal in context.turn.risk_signals
            for signal in (
                ConversationRiskSignal.HIGH_PRECISION,
                ConversationRiskSignal.URGENT_DELIVERY,
            )
        )
        reason_codes: list[str] = []
        if high_requirement:
            reason_codes.append("high_requirement_quote_requires_owner")
        reason_codes.append(
            "quote_information_ready"
            if context.requirements_complete
            else "quote_information_incomplete"
        )

        human_review_required = high_requirement
        evidence_refs: tuple[str, ...] = ()
        result = context.tool_result
        if result is not None:
            evidence_refs = result.evidence_refs
            human_review_required = True
            if result.query_kind is FactoryQueryKind.AUTO_QUOTE_READINESS:
                candidate_ready = (
                    result.status is FactoryDataStatus.AVAILABLE
                    and result.auto_quote_allowed is True
                )
                reason_codes.append(
                    "auto_quote_candidate_requires_owner"
                    if candidate_ready
                    else "auto_quote_blocked_requires_owner"
                )
            elif result.query_kind is FactoryQueryKind.COST:
                reason_codes.append("cost_result_requires_owner")
            elif result.query_kind is FactoryQueryKind.MATERIAL_PRICE:
                reason_codes.append("material_price_result_requires_owner")
            else:
                reason_codes.append("unexpected_quote_result_requires_owner")
        elif context.requirements_complete:
            reason_codes.append("quote_factory_evidence_not_requested")
            if context.intake_decision.action is ConversationAction.NO_REPLY:
                reason_codes.append("quote_evidence_missing_requires_owner")
                human_review_required = True

        return AgentStepResult(
            step_id=context.step.step_id,
            skill=self.skill_name,
            reason_codes=tuple(reason_codes),
            human_review_required=human_review_required,
            evidence_refs=evidence_refs,
        )
