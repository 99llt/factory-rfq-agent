"""Controlled natural-language intake for one customer conversation turn."""

from __future__ import annotations

import json
import re
from typing import cast

from factory_rfq.agent.contracts import (
    CandidateRequirement,
    ConversationAction,
    ConversationSkillAttempt,
    ConversationSkillDecision,
    CustomerIntent,
    ModelFormatError,
    NegotiationDetails,
    RequirementConflict,
    RequirementField,
)


class ConversationIntakeSkill:
    """Purely interprets one typed model attempt as an intake proposal."""

    skill_id = "conversation-intake-v1"
    prompt_version = "conversation-intake-prompt-v1"

    def evaluate(self, attempt: ConversationSkillAttempt) -> ConversationSkillDecision:
        request = attempt.request
        completion = attempt.completion
        payload = _json_object(completion.content)
        action = _action(payload.get("action"))
        customer_intent = request.required_intent or _customer_intent(
            payload.get("customer_intent")
        )
        candidates = _candidates(payload.get("candidate_requirements"), request.message_id)
        explicit_unknowns = _explicit_unknown_candidates(
            request.message_text,
            request.message_id,
        )
        explicit_unknown_fields = {candidate.field for candidate in explicit_unknowns}
        candidates = (
            *(
                candidate
                for candidate in candidates
                if candidate.field not in explicit_unknown_fields
            ),
            *explicit_unknowns,
        )
        negotiation_details = _negotiation(
            payload.get("negotiation"), request.negotiation_details
        )
        questions = _strings(payload.get("questions"), label="questions")[:3]
        draft_response = _optional_string(payload.get("draft_response"), "draft_response")
        reason_codes = _strings(payload.get("reason_codes"), label="reason_codes")
        if not reason_codes:
            reason_codes = ("model_decision",)
        conflicts = _find_conflicts(request.candidates, candidates)
        if conflicts:
            action = ConversationAction.ASK_INFORMATION
            questions = _unique_questions(
                (*(_conflict_question(conflict) for conflict in conflicts), *questions)
            )[:3]
            reason_codes = (
                *reason_codes,
                *(f"conflicting_requirement:{conflict.field.value}" for conflict in conflicts),
            )

        unknown_fields = tuple(
            candidate.field
            for candidate in candidates
            if candidate.value.strip().lower() in {"unknown", "不知道", "不清楚"}
        )
        attempt_by_field = {
            attempt.field: attempt.attempts for attempt in request.clarification_attempts
        }
        exhausted_unknowns = tuple(
            field for field in unknown_fields if attempt_by_field.get(field, 0) >= 1
        )
        if exhausted_unknowns:
            action = ConversationAction.HANDOFF
            questions = ()
            draft_response = "这项信息仍需负责人协助确认，已为您转交。"
            reason_codes = (
                *reason_codes,
                *(f"unknown_after_clarification:{field.value}" for field in exhausted_unknowns),
            )
        elif unknown_fields:
            action = ConversationAction.ASK_INFORMATION
            questions = _unique_questions(
                (*(_clarification_question(field) for field in unknown_fields), *questions)
            )[:3]
            draft_response = " ".join(questions)
            reason_codes = (
                *reason_codes,
                *(f"guided_clarification:{field.value}" for field in unknown_fields),
            )
        if customer_intent is CustomerIntent.PRICE_NEGOTIATION:
            negotiation_questions = _negotiation_questions(negotiation_details)
            if request.price_negotiation_attempts >= 1 or not negotiation_questions:
                action = ConversationAction.HANDOFF
                questions = ()
                reason_codes = (*reason_codes, "price_negotiation_requires_owner")
            else:
                action = ConversationAction.ASK_INFORMATION
                questions = negotiation_questions[:3]
                draft_response = " ".join(questions)
                reason_codes = (*reason_codes, "collect_negotiation_conditions")
        if action is ConversationAction.ASK_INFORMATION and not questions:
            raise ModelFormatError("An ask-information result must include a question.")
        return ConversationSkillDecision(
            action=action,
            customer_intent=customer_intent,
            candidate_requirements=candidates,
            conflicts=conflicts,
            negotiation_details=negotiation_details,
            questions=questions,
            draft_response=draft_response,
            reason_codes=reason_codes,
        )


_UNKNOWN_MARKER = r"(?:不知道|不清楚|未确定|还没定|没定|待定)"
_UNKNOWN_FIELD_ALIASES: dict[RequirementField, tuple[str, ...]] = {
    RequirementField.PART_NAME_OR_USE: ("零件名称", "零件用途", "用途", "做什么"),
    RequirementField.MATERIAL: ("材料", "材质"),
    RequirementField.QUANTITY: ("数量", "多少件", "多少个"),
    RequirementField.TOLERANCE: ("公差", "精度", "关键尺寸"),
    RequirementField.SURFACE_TREATMENT: ("表面处理", "表处"),
    RequirementField.REQUESTED_DELIVERY_DATE: ("交期", "交货时间", "什么时候要"),
}


def _explicit_unknown_candidates(
    message: str,
    source_message_id: str,
) -> tuple[CandidateRequirement, ...]:
    """Preserve an explicit unknown even when the model omits it from JSON."""

    detected: list[CandidateRequirement] = []
    for field, aliases in _UNKNOWN_FIELD_ALIASES.items():
        field_terms = "|".join(re.escape(alias) for alias in aliases)
        pattern = re.compile(
            rf"(?:(?:{field_terms}).{{0,8}}{_UNKNOWN_MARKER}"
            rf"|{_UNKNOWN_MARKER}.{{0,8}}(?:{field_terms}))"
        )
        if pattern.search(message):
            detected.append(
                CandidateRequirement(
                    field=field,
                    value="unknown",
                    source_message_id=source_message_id,
                )
            )
    return tuple(detected)


def _json_object(content: str) -> dict[str, object]:
    try:
        parsed: object = json.loads(content)
    except json.JSONDecodeError as error:
        raise ModelFormatError("Model response is not valid JSON.") from error
    if not isinstance(parsed, dict) or any(not isinstance(key, str) for key in parsed):
        raise ModelFormatError("Model response must be a JSON object.")
    return cast(dict[str, object], parsed)


def _action(value: object) -> ConversationAction:
    if not isinstance(value, str):
        raise ModelFormatError("Model response action must be a string.")
    try:
        action = ConversationAction(value)
    except ValueError as error:
        raise ModelFormatError("Model response action is unsupported.") from error
    if action is ConversationAction.CLOSE_SESSION:
        raise ModelFormatError("The model cannot select an orchestration-only action.")
    return action


def _customer_intent(value: object) -> CustomerIntent:
    if not isinstance(value, str):
        raise ModelFormatError("Model response customer_intent must be a string.")
    try:
        return CustomerIntent(value)
    except ValueError as error:
        raise ModelFormatError("Model response customer_intent is unsupported.") from error


def _candidates(value: object, source_message_id: str) -> tuple[CandidateRequirement, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ModelFormatError("Candidate requirements must be a list.")
    candidates: list[CandidateRequirement] = []
    for item in value:
        if not isinstance(item, dict):
            raise ModelFormatError("Each candidate requirement must be an object.")
        item_object = cast(dict[object, object], item)
        raw_field = item_object.get("field")
        raw_value = item_object.get("value")
        if not isinstance(raw_field, str) or not isinstance(raw_value, str):
            raise ModelFormatError("Candidate field and value must be strings.")
        try:
            field = RequirementField(raw_field)
        except ValueError as error:
            raise ModelFormatError("Candidate requirement field is unsupported.") from error
        candidates.append(
            CandidateRequirement(
                field=field,
                value=raw_value,
                source_message_id=source_message_id,
            )
        )
    return tuple(candidates)


def _strings(value: object, *, label: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ModelFormatError(f"Model response {label} must be a string list.")
    values = cast(list[str], value)
    if any(not item.strip() for item in values):
        raise ModelFormatError(f"Model response {label} cannot contain empty values.")
    return tuple(values)


def _optional_string(value: object, label: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ModelFormatError(f"Model response {label} must be a string or null.")
    return value or None


def _negotiation(value: object, current: NegotiationDetails) -> NegotiationDetails:
    if value is None:
        return current
    if not isinstance(value, dict):
        raise ModelFormatError("Model response negotiation must be an object.")
    data = cast(dict[object, object], value)
    target_budget = _optional_string(data.get("target_budget"), "target_budget")
    quantity = _optional_string(data.get("quantity"), "quantity")
    adjustable_conditions = _strings(
        data.get("adjustable_conditions"), label="adjustable_conditions"
    )
    return NegotiationDetails(
        target_budget=target_budget or current.target_budget,
        quantity=quantity or current.quantity,
        adjustable_conditions=tuple(
            dict.fromkeys((*current.adjustable_conditions, *adjustable_conditions))
        ),
    )


def _negotiation_questions(details: NegotiationDetails) -> tuple[str, ...]:
    questions: list[str] = []
    if details.target_budget is None:
        questions.append("方便说明您的目标预算吗？")
    if details.quantity is None:
        questions.append("这次和后续预计的采购数量分别是多少？")
    if not details.adjustable_conditions:
        questions.append("材料、交期、公差或表面处理里，哪些条件可以调整？")
    return tuple(questions)


def _find_conflicts(
    current: tuple[CandidateRequirement, ...],
    updates: tuple[CandidateRequirement, ...],
) -> tuple[RequirementConflict, ...]:
    conflicts: list[RequirementConflict] = []
    for update in updates:
        values = tuple(
            dict.fromkeys(
                (
                    *(candidate.value for candidate in current if candidate.field is update.field),
                    update.value,
                )
            )
        )
        if len(values) > 1:
            conflicts.append(RequirementConflict(field=update.field, values=values))
    return tuple(conflicts)


_FIELD_LABELS = {
    RequirementField.PART_NAME_OR_USE: "零件名称或用途",
    RequirementField.MATERIAL: "材料",
    RequirementField.QUANTITY: "数量",
    RequirementField.TOLERANCE: "关键尺寸或公差",
    RequirementField.SURFACE_TREATMENT: "表面处理",
    RequirementField.REQUESTED_DELIVERY_DATE: "期望交期",
}

_CLARIFICATION_QUESTIONS = {
    RequirementField.PART_NAME_OR_USE: "可以说明零件的使用场景或配合对象吗？",
    RequirementField.MATERIAL: "可以说明使用环境、强度、重量或耐腐蚀偏好吗？",
    RequirementField.QUANTITY: "可以给出试制数量和后续预计批量吗？",
    RequirementField.TOLERANCE: "可以说明关键尺寸的配合对象以及固定或运动用途吗？",
    RequirementField.SURFACE_TREATMENT: "更关注外观、耐磨、防腐还是导电要求？",
    RequirementField.REQUESTED_DELIVERY_DATE: "期望日期和最迟可接受日期分别是什么？",
}


def _clarification_question(field: RequirementField) -> str:
    return _CLARIFICATION_QUESTIONS[field]


def _conflict_question(conflict: RequirementConflict) -> str:
    choices = "、".join(f"“{value}”" for value in conflict.values)
    return f"{_FIELD_LABELS[conflict.field]}先后出现了{choices}，请确认最终以哪个为准？"


def _unique_questions(questions: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(questions))
