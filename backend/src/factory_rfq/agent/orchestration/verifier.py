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
        if result.response_text and _contains_unapproved_commitment(
            result.response_text
        ):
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


_COMMERCIAL_AMOUNT = r"(?:\d+(?:\.\d+)?|[零〇一二三四五六七八九十百千万两]+)"
_UNAPPROVED_COMMITMENT = re.compile(
    rf"(?:可以按|报价(?:为|是)|最低(?:价)?|降到|做到)\D{{0,8}}"
    rf"{_COMMERCIAL_AMOUNT}\s*(?:元|块|人民币)"
    r"|(?:报价|单价|价格|总价|加工费|成交价)\s*(?:为|是|[:：])?\s*"
    rf"{_COMMERCIAL_AMOUNT}\s*(?:元|块|人民币)"
    rf"|(?:按|报|给你报|给您报)\s*{_COMMERCIAL_AMOUNT}\s*"
    r"(?:元|块|人民币)(?:做|加工|成交)?"
    rf"|{_COMMERCIAL_AMOUNT}\s*(?:元|块|人民币).{{0,6}}"
    r"(?:可以做|能做|成交|给你做|给您做|给你加工|给您加工)"
    rf"|{_COMMERCIAL_AMOUNT}\s*(?:元|块|人民币)\s*"
    r"(?:一个|一件|每个|每件|/个|/件)"
    r"|(?<![不未])(?:能(?!否)|可以).{0,12}(?:出货|交付|交货|完工)"
    r"|(?<![不未法难待])(?:保证|承诺|确定|预计|计划|安排).{0,12}"
    r"(?:交付|交期|交货|出货|完工|质量|精度)"
    r"|(?:\d{1,4}|[零〇一二三四五六七八九十百两]{1,8})"
    r"(?:月|天|周|星期).{0,8}(?:交货|交付|出货|完工)"
)
_SAFE_NON_COMMITMENT_CONTEXT = re.compile(
    r"(?:不能|无法|不可以|未能|能否|是否|还需确认|待确认|不确定)"
)
_CUSTOMER_REQUIREMENT_CONTEXT = re.compile(
    r"(?:您|客户).{0,8}(?:希望|要求|期望|预算|目标)"
)
_ACKNOWLEDGEMENT_CONTEXT = re.compile(
    r"(?:我)?(?:已|已经)?(?:记录|记下|收到|了解)"
)
_CLAUSE_BOUNDARIES = frozenset("。！？?!；;，,\n")


def _containing_clause(text: str, *, start: int, end: int) -> str:
    clause_start = max(text.rfind(boundary, 0, start) for boundary in _CLAUSE_BOUNDARIES)
    following = tuple(
        position
        for boundary in _CLAUSE_BOUNDARIES
        for position in (text.find(boundary, end),)
        if position >= 0
    )
    clause_end = min(following, default=len(text))
    return text[clause_start + 1 : clause_end]


def _contains_unapproved_commitment(text: str) -> bool:
    for match in _UNAPPROVED_COMMITMENT.finditer(text):
        clause = _containing_clause(
            text,
            start=match.start(),
            end=match.end(),
        )
        window = text[max(0, match.start() - 16) : min(len(text), match.end() + 16)]
        if _SAFE_NON_COMMITMENT_CONTEXT.search(clause):
            continue
        if _CUSTOMER_REQUIREMENT_CONTEXT.search(
            clause
        ) and _ACKNOWLEDGEMENT_CONTEXT.search(window):
            continue
        return True
    return False
