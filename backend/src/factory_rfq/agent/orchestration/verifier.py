"""Fail-closed verification for Tool results and, later, every Skill step."""

from __future__ import annotations

import re

from factory_rfq.agent.contracts import (
    AgentVerificationCheck,
    FactoryQueryKind,
    StepVerificationCheck,
    ToolVerificationCheck,
    VerificationDecision,
    VerificationDisposition,
    factory_result_validation_error,
)


class DefaultAgentStepVerifier:
    verifier_version = "agent-step-verifier-v1"

    def verify(self, check: AgentVerificationCheck) -> VerificationDecision:
        if isinstance(check, ToolVerificationCheck):
            return self._verify_tool(check)
        return self._verify_step(check)

    def _verify_tool(self, check: ToolVerificationCheck) -> VerificationDecision:
        error_code = factory_result_validation_error(check.request, check.result)
        if error_code is not None:
            return VerificationDecision(
                disposition=VerificationDisposition.HANDOFF,
                reason_codes=(error_code,),
                human_review_required=True,
            )
        result = check.result
        owner_only = result.query_kind in {
            FactoryQueryKind.KNOWLEDGE,
            FactoryQueryKind.COST,
            FactoryQueryKind.CAPACITY,
            FactoryQueryKind.DELIVERY,
            FactoryQueryKind.AUTO_QUOTE_READINESS,
        }
        return VerificationDecision(
            disposition=VerificationDisposition.ACCEPT,
            reason_codes=("factory_tool_result_verified",),
            human_review_required=owner_only,
        )

    def _verify_step(self, check: StepVerificationCheck) -> VerificationDecision:
        result = check.result
        if result.step_id != check.step.step_id or result.skill is not check.step.skill:
            return VerificationDecision(
                disposition=VerificationDisposition.HANDOFF,
                reason_codes=("skill_step_result_mismatch",),
                human_review_required=True,
            )
        if len(set(result.evidence_refs)) != len(result.evidence_refs):
            return VerificationDecision(
                disposition=VerificationDisposition.HANDOFF,
                reason_codes=("skill_step_evidence_duplicated",),
                human_review_required=True,
            )
        if not set(result.evidence_refs).issubset(check.available_evidence_refs):
            return VerificationDecision(
                disposition=VerificationDisposition.HANDOFF,
                reason_codes=("skill_step_evidence_unverified",),
                human_review_required=True,
            )
        if result.response_text and _UNAPPROVED_COMMITMENT.search(result.response_text):
            return VerificationDecision(
                disposition=VerificationDisposition.HANDOFF,
                reason_codes=("unapproved_commercial_commitment",),
                human_review_required=True,
            )
        return VerificationDecision(
            disposition=VerificationDisposition.ACCEPT,
            reason_codes=("skill_step_verified",),
            human_review_required=result.human_review_required,
        )


_UNAPPROVED_COMMITMENT = re.compile(
    r"(?:可以按|报价(?:为|是)|最低(?:价)?|降到|做到)\D{0,8}\d+(?:\.\d+)?\s*(?:元|人民币)"
    r"|(?:保证|承诺|确定).{0,12}(?:交付|交期|交货|质量|精度)"
)
