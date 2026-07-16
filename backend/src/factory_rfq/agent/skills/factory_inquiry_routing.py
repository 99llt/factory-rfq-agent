"""Pure authorization and result policy for read-only factory tools."""

from __future__ import annotations

import re
from dataclasses import replace

from factory_rfq.agent.contracts import (
    REQUIRED_INTAKE_FIELDS,
    ConversationAction,
    ConversationRiskSignal,
    ConversationSkillDecision,
    FactoryDataStatus,
    FactoryInquiryRequest,
    FactoryInquiryResult,
    FactoryQueryKind,
    FactoryRoutingRequest,
    KnowledgeLookupRequest,
    ReferenceLookupRequest,
    RequirementField,
    ServiceAvailabilityRequest,
)

_KNOWLEDGE_TOPIC = re.compile(
    r"(?:付款|支付|账期|发票|开票|包装|物流方式|运输方式|售后流程|对公转账|"
    r"payment|invoice|packaging|shipping)",
    re.IGNORECASE,
)
_KNOWLEDGE_BLOCKED_TOPIC = re.compile(
    r"(?:报价|价格|多少钱|单价|交期|几天|公差|精度|产能|能不能做|是否能做|"
    r"材料价|机台能力|质量承诺|quote|price|lead\s*time|tolerance|capacity)",
    re.IGNORECASE,
)
_COST_QUERY = re.compile(r"(?:报价|价格|多少钱|单价|quote|price)", re.IGNORECASE)
_MATERIAL_PRICE_QUERY = re.compile(
    r"(?:材料价|原材料价格|material\s+price)",
    re.IGNORECASE,
)
_CAPACITY_QUERY = re.compile(r"(?:产能|capacity)", re.IGNORECASE)
_DELIVERY_QUERY = re.compile(
    r"(?:交期|几天交|多久交|加急|赶货|lead\s*time|delivery)",
    re.IGNORECASE,
)
_MACHINE_CODE_QUERY = re.compile(
    r"(?:机台|设备|machine)\s*(?:编号|编码|代码|code)?\s*[:：]?\s*"
    r"([A-Z][A-Z0-9._-]*\d[A-Z0-9._-]*)"
    r"|([A-Z][A-Z0-9._-]*\d[A-Z0-9._-]*)\s*(?:机台|设备|machine)",
    re.IGNORECASE,
)
_PROCESS_CODE_QUERY = re.compile(
    r"(?:工艺|process)\s*(?:编号|编码|代码|code)?\s*[:：]\s*"
    r"([A-Z0-9][A-Z0-9._-]{2,})",
    re.IGNORECASE,
)
_QUALITY_QUERY = re.compile(
    r"(?:质量特性|检验特性|characteristic)\s*[:：]\s*"
    r"([A-Z0-9._-]{2,}|[\u4e00-\u9fff]{2,12})"
    r"|(平面度|粗糙度|同轴度|圆度|垂直度|flatness|roughness|concentricity)",
    re.IGNORECASE,
)
_UNKNOWN_VALUES = frozenset({"unknown", "不知道", "不清楚"})


class FactoryInquiryRoutingSkill:
    """Plans narrow read-only queries, with at most one query owned by each Skill."""

    skill_id = "factory-inquiry-routing-v2"

    def plan(self, request: FactoryRoutingRequest) -> FactoryInquiryRequest | None:
        return next(iter(self.plan_many(request)), None)

    def plan_many(
        self, request: FactoryRoutingRequest
    ) -> tuple[FactoryInquiryRequest, ...]:
        message = request.message_text
        if _KNOWLEDGE_TOPIC.search(message) and not _KNOWLEDGE_BLOCKED_TOPIC.search(
            message
        ):
            return (
                KnowledgeLookupRequest(
                    inquiry_id=request.inquiry_id,
                    inquiry_version=request.inquiry_version,
                    question=message,
                ),
            )

        known_fields = {
            candidate.field
            for candidate in request.candidates
            if candidate.value.strip().casefold() not in _UNKNOWN_VALUES
        }
        conflict_fields = {conflict.field for conflict in request.conflicts}
        requirements_complete = all(
            field in known_fields and field not in conflict_fields
            for field in REQUIRED_INTAKE_FIELDS
        )
        known_material_values = tuple(
            dict.fromkeys(
                candidate.value.strip()
                for candidate in request.candidates
                if candidate.field is RequirementField.MATERIAL
                and candidate.value.strip().casefold() not in _UNKNOWN_VALUES
            )
        )
        new_material_values = tuple(
            dict.fromkeys(
                candidate.value.strip()
                for candidate in request.candidates
                if candidate.field is RequirementField.MATERIAL
                and candidate.source_message_id == request.message_id
                and candidate.value.strip().casefold() not in _UNKNOWN_VALUES
            )
        )
        planned: list[FactoryInquiryRequest] = []
        machine_code = _matched_value(_MACHINE_CODE_QUERY, message)
        if machine_code is not None:
            planned.append(
                ReferenceLookupRequest(
                    inquiry_id=request.inquiry_id,
                    inquiry_version=request.inquiry_version,
                    kind=FactoryQueryKind.MACHINE,
                    lookup_key=machine_code,
                    as_of=request.as_of,
                )
            )
        else:
            process_code = _matched_value(_PROCESS_CODE_QUERY, message)
            if process_code is not None:
                planned.append(
                    ReferenceLookupRequest(
                        inquiry_id=request.inquiry_id,
                        inquiry_version=request.inquiry_version,
                        kind=FactoryQueryKind.PROCESS_CAPABILITY,
                        lookup_key=process_code,
                        as_of=request.as_of,
                    )
                )

        quality_characteristic = _matched_value(_QUALITY_QUERY, message)
        if quality_characteristic is not None:
            planned.append(
                ReferenceLookupRequest(
                    inquiry_id=request.inquiry_id,
                    inquiry_version=request.inquiry_version,
                    kind=FactoryQueryKind.QUALITY_BOUNDARY,
                    lookup_key=quality_characteristic,
                    as_of=request.as_of,
                )
            )

        if _CAPACITY_QUERY.search(message):
            planned.append(
                ServiceAvailabilityRequest(
                    inquiry_id=request.inquiry_id,
                    inquiry_version=request.inquiry_version,
                    kind=FactoryQueryKind.CAPACITY,
                    as_of=request.as_of,
                )
            )
        elif _DELIVERY_QUERY.search(message) and (
            requirements_complete
            or ConversationRiskSignal.URGENT_DELIVERY in request.risk_signals
        ):
            planned.append(
                ServiceAvailabilityRequest(
                    inquiry_id=request.inquiry_id,
                    inquiry_version=request.inquiry_version,
                    kind=FactoryQueryKind.DELIVERY,
                    as_of=request.as_of,
                )
            )

        if (
            _MATERIAL_PRICE_QUERY.search(message)
            and RequirementField.MATERIAL not in conflict_fields
            and len(known_material_values) == 1
        ):
            planned.append(
                ReferenceLookupRequest(
                    inquiry_id=request.inquiry_id,
                    inquiry_version=request.inquiry_version,
                    kind=FactoryQueryKind.MATERIAL_PRICE,
                    lookup_key=known_material_values[0],
                    as_of=request.as_of,
                )
            )
        elif _COST_QUERY.search(message) and requirements_complete:
            planned.append(
                ServiceAvailabilityRequest(
                    inquiry_id=request.inquiry_id,
                    inquiry_version=request.inquiry_version,
                    kind=FactoryQueryKind.COST,
                    as_of=request.as_of,
                )
            )
        if (
            not planned
            and RequirementField.MATERIAL not in conflict_fields
            and len(new_material_values) == 1
        ):
            planned.append(
                ReferenceLookupRequest(
                    inquiry_id=request.inquiry_id,
                    inquiry_version=request.inquiry_version,
                    kind=FactoryQueryKind.MATERIAL,
                    lookup_key=new_material_values[0],
                    as_of=request.as_of,
                )
            )
        return tuple(planned)

    def apply(
        self,
        decision: ConversationSkillDecision,
        result: FactoryInquiryResult,
    ) -> ConversationSkillDecision:
        reason_codes = tuple(
            dict.fromkeys(
                (
                    *decision.reason_codes,
                    *result.reason_codes,
                    f"factory_data:{result.query_kind.value}:{result.status.value}",
                )
            )
        )
        if result.query_kind is FactoryQueryKind.KNOWLEDGE:
            restricted_answer = (
                result.answer is not None
                and _KNOWLEDGE_BLOCKED_TOPIC.search(result.answer) is not None
            )
            if (
                result.status is FactoryDataStatus.AVAILABLE
                and result.answer is not None
                and result.evidence_refs
                and not restricted_answer
            ):
                return _handoff(
                    decision,
                    draft_response=result.answer,
                    reason_codes=(*reason_codes, "knowledge_answer_requires_owner_approval"),
                )
            if restricted_answer:
                reason_codes = (*reason_codes, "knowledge_answer_contains_restricted_topic")
            return _handoff(
                decision,
                draft_response="该项工厂资料需要负责人确认，请稍候。",
                reason_codes=reason_codes,
            )

        if result.query_kind in {
            FactoryQueryKind.COST,
            FactoryQueryKind.CAPACITY,
            FactoryQueryKind.DELIVERY,
            FactoryQueryKind.AUTO_QUOTE_READINESS,
        }:
            return _handoff(
                decision,
                draft_response="报价、产能和交期需要负责人确认，请稍候。",
                reason_codes=reason_codes,
            )

        if (
            result.status is not FactoryDataStatus.AVAILABLE
            and decision.action is ConversationAction.NO_REPLY
        ):
            return _handoff(
                decision,
                draft_response="该项工厂资料需要负责人确认，请稍候。",
                reason_codes=reason_codes,
            )
        return replace(decision, reason_codes=reason_codes)


def _handoff(
    decision: ConversationSkillDecision,
    *,
    draft_response: str,
    reason_codes: tuple[str, ...],
) -> ConversationSkillDecision:
    return replace(
        decision,
        action=ConversationAction.HANDOFF,
        questions=(),
        draft_response=draft_response,
        reason_codes=reason_codes,
    )


def _matched_value(pattern: re.Pattern[str], message: str) -> str | None:
    match = pattern.search(message)
    if match is None:
        return None
    return next((value.strip() for value in match.groups() if value), None)
