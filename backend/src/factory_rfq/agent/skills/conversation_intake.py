"""Controlled natural-language intake for one customer conversation turn."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from math import isfinite
from typing import cast

from factory_rfq.agent.contracts import (
    CandidateRequirement,
    ConversationAction,
    ConversationContextStage,
    ConversationMessage,
    ConversationModelRequest,
    ConversationRole,
    ConversationSkillAttempt,
    ConversationSkillDecision,
    CustomerIntent,
    ModelFormatError,
    NegotiationDetails,
    PlannedSkillName,
    PlannedSkillStep,
    PlannerDecision,
    RequirementConflict,
    RequirementField,
)


class ConversationIntakeSkill:
    """Purely interprets one typed model attempt as an intake proposal."""

    skill_id = "conversation-intake-v5"
    prompt_version = "conversation-intake-prompt-v6"

    def evaluate(self, attempt: ConversationSkillAttempt) -> ConversationSkillDecision:
        request = attempt.request
        completion = attempt.completion
        payload = _json_object(completion.content)
        action = _action(payload.get("action"))
        customer_intent = request.required_intent or _customer_intent(
            payload.get("customer_intent")
        )
        candidates = _candidates(payload.get("candidate_requirements"), request.message_id)
        non_asserted_fields = _non_asserted_source_fields(request.message_text)
        rejected_candidate_fields = tuple(
            dict.fromkeys(
                candidate.field
                for candidate in candidates
                if candidate.field in non_asserted_fields
            )
        )
        candidates = tuple(
            candidate
            for candidate in candidates
            if candidate.field not in non_asserted_fields
        )
        source_facts = _explicit_source_fact_candidates(
            request.message_text,
            request.message_id,
        )
        (
            candidates,
            guarded_fields,
            accepted_source_fields,
            source_conflicts,
        ) = _prefer_explicit_source_facts(candidates, source_facts)
        explicit_unknowns = _explicit_unknown_candidates(
            request.message_text,
            request.message_id,
        )
        explicit_unknown_fields = {candidate.field for candidate in explicit_unknowns}
        source_fact_fields = frozenset(
            field
            for field in accepted_source_fields
            if field not in explicit_unknown_fields
        )
        guarded_fields = tuple(
            field for field in guarded_fields if field not in explicit_unknown_fields
        )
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
        draft_response = _optional_string(payload.get("draft_response"), "draft_response")
        questions = _question_strings(
            payload.get("questions"),
            fallback=draft_response if action is ConversationAction.ASK_INFORMATION else None,
        )[:3]
        original_questions = questions
        known_context_fields = _known_context_fields(request)
        satisfied_question_fields = frozenset(
            (*source_fact_fields, *known_context_fields)
        )
        context_question_fields = (
            _question_fields(original_questions) & known_context_fields
        )
        questions = _remove_satisfied_field_questions(
            questions,
            satisfied_question_fields,
        )
        reason_codes = _strings(payload.get("reason_codes"), label="reason_codes")
        if not reason_codes:
            reason_codes = ("model_decision",)
        if questions != original_questions:
            if action is ConversationAction.ASK_INFORMATION and not questions:
                action = ConversationAction.REPLY
                draft_response = _known_fact_acknowledgement(
                    satisfied_question_fields
                )
            elif questions:
                draft_response = " ".join(questions)
            reason_codes = _remove_stale_field_reason_codes(
                reason_codes,
                satisfied_question_fields,
            )
            if context_question_fields:
                reason_codes = (*reason_codes, "stale_known_fact_question")
        reason_codes = (
            *reason_codes,
            *(f"source_fact_guardrail:{field.value}" for field in guarded_fields),
        )
        conflicts = (*_find_conflicts(request.candidates, candidates), *source_conflicts)
        if conflicts:
            action = ConversationAction.ASK_INFORMATION
            questions = _unique_questions(
                (*(_conflict_question(conflict) for conflict in conflicts), *questions)
            )[:3]
            reason_codes = (
                *reason_codes,
                *(f"conflicting_requirement:{conflict.field.value}" for conflict in conflicts),
            )
        if rejected_candidate_fields:
            action = ConversationAction.ASK_INFORMATION
            questions = _unique_questions(
                (
                    *(
                        _non_asserted_requirement_question(field)
                        for field in rejected_candidate_fields
                    ),
                    *questions,
                )
            )[:3]
            draft_response = " ".join(questions)
            reason_codes = (
                *reason_codes,
                *(
                    f"source_fact_non_asserted:{field.value}"
                    for field in rejected_candidate_fields
                ),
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
        if (
            customer_intent is CustomerIntent.PRICE_NEGOTIATION
            and request.business_context.stage is ConversationContextStage.PRE_RFQ
        ):
            if candidates:
                if action is ConversationAction.HANDOFF:
                    action = ConversationAction.REPLY
                questions = questions[:1]
                if action is ConversationAction.ASK_INFORMATION and not questions:
                    action = ConversationAction.REPLY
                draft_response = draft_response or (
                    "我先按您这次提供的零件信息看看，有图纸的话也一起发我。"
                )
                reason_codes = (*reason_codes, "new_rfq_price_discussion")
            else:
                customer_intent = CustomerIntent.UNRELATED
                action = ConversationAction.REPLY
                questions = ()
                draft_response = draft_response or (
                    "把具体零件或图纸发我，我先帮您看看能从哪里优化成本。"
                )
                reason_codes = (*reason_codes, "pre_rfq_price_conversation")
        elif (
            customer_intent is CustomerIntent.PRICE_NEGOTIATION
            and request.business_context.stage
            is ConversationContextStage.RFQ_DISCOVERY
        ):
            if action is ConversationAction.HANDOFF:
                action = ConversationAction.REPLY
            questions = questions[:1]
            draft_response = draft_response or (
                "我先按现有零件信息看看材料、工艺和批量上有哪些降本空间。"
            )
            reason_codes = (*reason_codes, "pre_quote_cost_discussion")
        elif customer_intent is CustomerIntent.PRICE_NEGOTIATION:
            negotiation_questions = _negotiation_questions(negotiation_details)
            if request.price_negotiation_attempts >= 1 or not negotiation_questions:
                action = ConversationAction.HANDOFF
                questions = ()
                reason_codes = (*reason_codes, "price_negotiation_requires_owner")
            else:
                action = ConversationAction.ASK_INFORMATION
                questions = negotiation_questions[:1]
                draft_response = " ".join(questions)
                reason_codes = (*reason_codes, "collect_negotiation_conditions")
        if (
            action is ConversationAction.ASK_INFORMATION
            and draft_response
            and _is_general_information_question(request.message_text)
        ):
            direct_answer = _direct_explanatory_sentence(draft_response)
            if direct_answer is not None:
                action = ConversationAction.REPLY
                questions = ()
                draft_response = direct_answer
                reason_codes = (*reason_codes, "informational_question_answered")
            else:
                reason_codes = (*reason_codes, "informational_question_not_answered")
        unmapped_fragments = _unmapped_customer_fragments(
            request.message_text,
            candidates,
            questions,
            draft_response,
            non_asserted_fields=non_asserted_fields,
        )
        if unmapped_fragments:
            reason_codes = (
                *reason_codes,
                *(f"unmapped_customer_fragment:{value}" for value in unmapped_fragments),
            )
            if request.thinking:
                questions = tuple(
                    f"您说的 {value} 具体指什么？"
                    "是材料牌号、零件或图纸编号，还是其他要求？"
                    for value in unmapped_fragments[:1]
                )
                action = ConversationAction.ASK_INFORMATION
                draft_response = " ".join(questions)
        if draft_response and _duplicates_recent_assistant_response(
            draft_response,
            request.recent_messages,
        ):
            reason_codes = (*reason_codes, "duplicate_recent_response")
        if action is ConversationAction.ASK_INFORMATION and not questions:
            raise ModelFormatError("An ask-information result must include a question.")
        planner_decision = _planner_decision(
            payload.get("next_skills"),
            payload.get("plan_reason_codes"),
            request=request,
            candidates=candidates,
        )
        return ConversationSkillDecision(
            action=action,
            customer_intent=customer_intent,
            candidate_requirements=candidates,
            conflicts=conflicts,
            negotiation_details=negotiation_details,
            questions=questions,
            draft_response=draft_response,
            reason_codes=reason_codes,
            planner_decision=planner_decision,
            verified_requirement_fields=tuple(dict.fromkeys(accepted_source_fields)),
        )

    def merge_review(
        self,
        first: ConversationSkillDecision,
        review: ConversationSkillDecision,
    ) -> ConversationSkillDecision:
        """Merge a valid review without letting a later model pass erase facts."""

        return _merge_review_decisions(first, review)

    def merge_evidence_candidates(
        self,
        decision: ConversationSkillDecision,
        evidence_candidates: tuple[CandidateRequirement, ...],
    ) -> ConversationSkillDecision:
        """Merge typed evidence facts using the same RFQ value semantics."""

        return _merge_evidence_candidates(decision, evidence_candidates)

    def verified_requirements(
        self,
        decision: ConversationSkillDecision,
    ) -> tuple[CandidateRequirement, ...]:
        """Return only requirements independently verified from typed source facts."""

        verified = frozenset(decision.verified_requirement_fields)
        return tuple(
            candidate
            for candidate in decision.candidate_requirements
            if candidate.field in verified
        )


def _duplicates_recent_assistant_response(
    draft_response: str,
    recent_messages: tuple[ConversationMessage, ...],
) -> bool:
    normalized_draft = " ".join(draft_response.casefold().split())
    return any(
        normalized_draft == " ".join(message.text.casefold().split())
        for message in reversed(recent_messages)
        if message.role is ConversationRole.ASSISTANT
    )


_GENERAL_INFORMATION_QUESTION = re.compile(
    r"(?:是什么|什么意思|有什么用|做什么用|是干什么的|代表什么)"
)
_EXPLANATORY_TEXT = re.compile(r"(?:是|指|用于|格式|文件|代表|表示|一种)")
_INTERROGATIVE_TEXT = re.compile(
    r"(?:是否|有没有|能否|可否|要不要|是不是|什么|哪(?:个|种)?|如何|怎么)"
)
_FOLLOW_UP_CLAUSE = re.compile(
    r"[，,](?=(?:您|你)(?:是|想|要|方便)|是否|方便)"
)


def _is_general_information_question(message_text: str) -> bool:
    return bool(_GENERAL_INFORMATION_QUESTION.search(message_text))


def _direct_explanatory_sentence(draft_response: str) -> str | None:
    boundaries = [
        position
        for marker in ("。", "；", ";")
        for position in (draft_response.find(marker),)
        if position >= 0
    ]
    follow_up = _FOLLOW_UP_CLAUSE.search(draft_response)
    if follow_up is not None:
        boundaries.append(follow_up.start())
    if not boundaries:
        return None
    first = draft_response[: min(boundaries)].strip(" ，,。；;")
    if not first or "？" in first or "?" in first or first.endswith(("吗", "么", "呢")):
        return None
    if _INTERROGATIVE_TEXT.search(first):
        return None
    if not _EXPLANATORY_TEXT.search(first):
        return None
    return f"{first}。"


_UNMAPPED_FRAGMENT = re.compile(
    r"(?<![A-Za-z0-9])"
    r"(?=[A-Za-z0-9._/-]{3,16}(?![A-Za-z0-9]))"
    r"(?=[A-Za-z0-9._/-]*\d)"
    r"[A-Za-z0-9][A-Za-z0-9._/-]*"
)
_MEASURE_OR_COMMERCIAL_SUFFIX = re.compile(
    r"^(?:件|个|套|只|台|元|块|人民币|毫米|厘米|米|公斤|千克|克|"
    r"mm|cm|kg|g|年|月|日|号)",
    re.IGNORECASE,
)


def _unmapped_customer_fragments(
    message_text: str,
    candidates: tuple[CandidateRequirement, ...],
    questions: tuple[str, ...],
    draft_response: str | None,
    *,
    non_asserted_fields: frozenset[RequirementField],
) -> tuple[str, ...]:
    mapped_text = " ".join(
        (
            *(candidate.value for candidate in candidates),
            *questions,
            draft_response or "",
        )
    ).casefold()
    question_text = " ".join(questions)
    code_clarification_present = any(
        alias in question_text
        for alias in ("牌号", "型号", "编号", "图号", "订单")
    )
    fragments: list[str] = []
    for match in _UNMAPPED_FRAGMENT.finditer(message_text):
        value = match.group()
        if value.casefold() in mapped_text:
            continue
        if re.fullmatch(r"\d+(?:[./]\d+)+", value):
            continue
        if code_clarification_present:
            continue
        clause_start = max(
            message_text.rfind(separator, 0, match.start())
            for separator in ("，", ",", "。", "；", ";")
        )
        clause = message_text[clause_start + 1 : match.end()]
        if non_asserted_fields and not any(
            label in clause for label in ("图号", "型号", "编号", "订单")
        ):
            continue
        suffix = message_text[match.end() :].lstrip()
        if _MEASURE_OR_COMMERCIAL_SUFFIX.match(suffix):
            continue
        if value not in fragments:
            fragments.append(value)
    return tuple(fragments)


def _known_context_fields(
    request: ConversationModelRequest,
) -> frozenset[RequirementField]:
    values_by_field: dict[RequirementField, set[str]] = {}
    unknown_values = {"unknown", "不知道", "不清楚", "未确定", "待定"}
    for candidate in request.candidates:
        normalized = candidate.value.strip().casefold()
        if normalized in unknown_values:
            values_by_field.setdefault(candidate.field, set()).add("__unknown__")
        else:
            values_by_field.setdefault(candidate.field, set()).add(normalized)
    known_candidate_fields = {
        field
        for field, values in values_by_field.items()
        if len(values) == 1 and "__unknown__" not in values
    }
    drawing_fields = {
        fact.requirement_field
        for fact in request.drawing_facts
        if fact.requirement_field is not None
    }
    return frozenset((*known_candidate_fields, *drawing_fields))


def _known_fact_acknowledgement(
    fields: frozenset[RequirementField],
) -> str:
    if RequirementField.DRAWING_UNIT in fields:
        return "图纸单位已经识别，我会按图纸标注继续处理。"
    return "这项信息已经从图纸或前文读取到了，我会按现有资料继续处理。"


def _merge_review_decisions(
    first: ConversationSkillDecision,
    review: ConversationSkillDecision,
) -> ConversationSkillDecision:
    merged_candidates = list(review.candidate_requirements)
    review_by_field = {candidate.field: candidate for candidate in merged_candidates}
    verified_first_fields = frozenset(first.verified_requirement_fields)
    review_conflicts: list[RequirementConflict] = []
    preserved_first_fields: list[RequirementField] = []
    for candidate in first.candidate_requirements:
        if candidate.field not in verified_first_fields:
            continue
        reviewed = review_by_field.get(candidate.field)
        if reviewed is None:
            review_by_field[candidate.field] = candidate
            merged_candidates.append(candidate)
            preserved_first_fields.append(candidate.field)
        elif not _requirement_values_equivalent(
            candidate.field,
            candidate.value,
            reviewed.value,
        ):
            review_conflicts.append(
                RequirementConflict(
                    field=candidate.field,
                    values=(candidate.value, reviewed.value),
                )
            )
    conflicts = _merge_requirement_conflicts(
        (*first.conflicts, *review.conflicts, *review_conflicts)
    )
    intent_was_ambiguous = any(
        reason in {"ambiguous_intent", "low_confidence"}
        for reason in first.reason_codes
    )
    intent_conflict = (
        first.customer_intent is not review.customer_intent
        and not intent_was_ambiguous
    )
    requires_handoff = bool(review_conflicts) or intent_conflict
    requires_clarification = bool(conflicts) and not requires_handoff
    reason_codes = tuple(
        dict.fromkeys(
            (
                *first.reason_codes,
                *review.reason_codes,
                *(("thinking_review_candidate_conflict",) if review_conflicts else ()),
                *(
                    ("thinking_review_conflict_preserved",)
                    if conflicts and not review_conflicts
                    else ()
                ),
                *(("thinking_review_intent_conflict",) if intent_conflict else ()),
            )
        )
    )
    merged_questions = _merged_review_questions(first.questions, review.questions)
    return replace(
        review,
        action=(
            ConversationAction.HANDOFF
            if requires_handoff
            else ConversationAction.ASK_INFORMATION
            if requires_clarification
            else review.action
        ),
        customer_intent=(
            first.customer_intent if intent_conflict else review.customer_intent
        ),
        candidate_requirements=tuple(merged_candidates),
        conflicts=conflicts,
        questions=(
            ()
            if requires_handoff
            else merged_questions
            if requires_clarification
            else review.questions
        ),
        draft_response=(
            "已转人工处理，请稍候。"
            if requires_handoff
            else " ".join(merged_questions)
            if requires_clarification
            else review.draft_response
        ),
        reason_codes=reason_codes,
        verified_requirement_fields=tuple(
            dict.fromkeys(
                (*review.verified_requirement_fields, *preserved_first_fields)
            )
        ),
    )


def _merge_evidence_candidates(
    decision: ConversationSkillDecision,
    evidence_candidates: tuple[CandidateRequirement, ...],
) -> ConversationSkillDecision:
    if not evidence_candidates:
        return decision
    candidates = list(decision.candidate_requirements)
    for evidence in evidence_candidates:
        equivalent_index = next(
            (
                index
                for index, current in enumerate(candidates)
                if current.field is evidence.field
                and _requirement_values_equivalent(
                    evidence.field,
                    current.value,
                    evidence.value,
                )
            ),
            None,
        )
        if equivalent_index is None:
            candidates.append(evidence)
        elif (
            candidates[equivalent_index].evidence_ref is None
            and not _is_more_specific_surface_value(
                candidates[equivalent_index],
                evidence,
            )
        ):
            candidates[equivalent_index] = evidence
    values_by_field: dict[RequirementField, list[str]] = {}
    for candidate in candidates:
        values = values_by_field.setdefault(candidate.field, [])
        if not any(
            _requirement_values_equivalent(candidate.field, value, candidate.value)
            for value in values
        ):
            values.append(candidate.value)
    evidence_conflicts = tuple(
        RequirementConflict(field=field, values=tuple(values))
        for field, values in values_by_field.items()
        if len(values) > 1
    )
    return replace(
        decision,
        candidate_requirements=tuple(candidates),
        conflicts=_merge_requirement_conflicts(
            (*decision.conflicts, *evidence_conflicts)
        ),
        reason_codes=tuple(
            dict.fromkeys((*decision.reason_codes, "drawing_candidates_added"))
        ),
    )


def _merged_review_questions(
    first: tuple[str, ...],
    review: tuple[str, ...],
) -> tuple[str, ...]:
    return tuple(dict.fromkeys((*first, *review)))[:3]


def _merge_requirement_conflicts(
    conflicts: tuple[RequirementConflict, ...],
) -> tuple[RequirementConflict, ...]:
    values_by_field: dict[RequirementField, list[str]] = {}
    for conflict in conflicts:
        values = values_by_field.setdefault(conflict.field, [])
        for value in conflict.values:
            if not any(
                _requirement_values_equivalent(conflict.field, existing, value)
                for existing in values
            ):
                values.append(value)
    return tuple(
        RequirementConflict(field=field, values=tuple(values))
        for field, values in values_by_field.items()
        if len(values) > 1
    )


def _requirement_values_equivalent(
    field: RequirementField,
    first: str,
    second: str,
) -> bool:
    if field is RequirementField.SURFACE_TREATMENT:
        first_surface = _compact_requirement_value(first)
        second_surface = _compact_requirement_value(second)
        return (
            first_surface == second_surface
            or first_surface.startswith(second_surface)
            or second_surface.startswith(first_surface)
        )
    return _normalized_requirement_value(field, first) == _normalized_requirement_value(
        field,
        second,
    )


def _is_more_specific_surface_value(
    current: CandidateRequirement,
    evidence: CandidateRequirement,
) -> bool:
    if current.field is not RequirementField.SURFACE_TREATMENT:
        return False
    current_value = _compact_requirement_value(current.value)
    evidence_value = _compact_requirement_value(evidence.value)
    return current_value.startswith(evidence_value) and len(current_value) > len(
        evidence_value
    )


def _normalized_requirement_value(field: RequirementField, value: str) -> str:
    normalized = _compact_requirement_value(value)
    if field is RequirementField.MATERIAL:
        return re.sub(r"(?:铝合金)$", "", normalized)
    if field is RequirementField.QUANTITY:
        return re.sub(r"(?:件|个|套|pcs)$", "", normalized)
    if field is RequirementField.TOLERANCE:
        return normalized.replace("毫米", "mm").replace("+/-", "±").replace("+-", "±")
    if field is RequirementField.REQUESTED_DELIVERY_DATE:
        normalized = normalized.replace("星期", "周").replace("日", "天")
        return re.sub(r"(?:以内|内)?(?:交付|交货|完成|到货)?$", "", normalized)
    return normalized


def _compact_requirement_value(value: str) -> str:
    return re.sub(r"\s+", "", value).casefold()


def _planner_decision(
    raw_skills: object,
    raw_reason_codes: object,
    *,
    request: ConversationModelRequest,
    candidates: tuple[CandidateRequirement, ...],
) -> PlannerDecision:
    reason_codes = _strings(raw_reason_codes, label="plan_reason_codes")
    if raw_skills is None:
        selected = _fallback_planned_skills(request, candidates)
        reason_codes = reason_codes or ("planner_compatibility_fallback",)
    else:
        if not isinstance(raw_skills, list) or any(
            not isinstance(item, str) for item in raw_skills
        ):
            raise ModelFormatError("Model response next_skills must be a string list.")
        try:
            selected = tuple(PlannedSkillName(item) for item in cast(list[str], raw_skills))
        except ValueError as error:
            raise ModelFormatError("Model response selected an unsupported Skill.") from error
        if len(set(selected)) != len(selected):
            raise ModelFormatError("Model response cannot repeat a planned Skill.")
        reason_codes = reason_codes or ("model_planned_next_skills",)
    selected_without_response = tuple(
        skill for skill in selected if skill is not PlannedSkillName.RESPONSE_COMPOSITION
    )
    selected = (*selected_without_response, PlannedSkillName.RESPONSE_COMPOSITION)
    return PlannerDecision(
        planner_version="rfq-planner-v1",
        steps=tuple(
            PlannedSkillStep(
                step_id=f"step-{index}",
                skill=skill,
                reason_codes=("planner_selected_skill",),
            )
            for index, skill in enumerate(selected, start=1)
        ),
        reason_codes=reason_codes,
    )


def _fallback_planned_skills(
    request: ConversationModelRequest,
    candidates: tuple[CandidateRequirement, ...],
) -> tuple[PlannedSkillName, ...]:
    # Old frozen completions did not contain a plan. Keep those replays useful while
    # every new model prompt is required to propose one explicitly.
    known_fields = {candidate.field for candidate in candidates}
    known_fields.update(candidate.field for candidate in request.candidates)
    selected: list[PlannedSkillName] = []
    if known_fields & {
        RequirementField.PART_NAME_OR_USE,
        RequirementField.MATERIAL,
        RequirementField.PROCESS,
    }:
        selected.append(PlannedSkillName.PROCESS_ASSESSMENT)
    if RequirementField.TOLERANCE in known_fields:
        selected.append(PlannedSkillName.QUALITY_ASSESSMENT)
    if RequirementField.REQUESTED_DELIVERY_DATE in known_fields:
        selected.append(PlannedSkillName.DELIVERY_ASSESSMENT)
    selected.append(PlannedSkillName.QUOTE_READINESS)
    return tuple(dict.fromkeys(selected))


_MATERIAL_PART_PREFIX = (
    r"(?:[1-9]\d{3}(?:-[A-Z]\d+)?\s*铝合金|"
    r"SUS\s*\d{3}\s*不锈钢|\d{3}\s*不锈钢|不锈钢|碳钢|黄铜)"
)
_SOURCE_MATERIAL = re.compile(rf"(?P<value>{_MATERIAL_PART_PREFIX})", re.IGNORECASE)
_SOURCE_PART_AFTER_MATERIAL = re.compile(
    rf"{_MATERIAL_PART_PREFIX}\s*"
    r"(?P<value>[\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z0-9_-]{1,19})"
    r"(?=\s*[，,、]\s*\d+\s*(?:件|个|套|pcs))",
    re.IGNORECASE,
)
_SOURCE_NAMED_PART = re.compile(
    r"(?:零件名称|产品名称|工件名称|品名)\s*(?:是|为|[:：])\s*"
    r"(?P<value>[^，,。；;\n]{1,30})"
)
_SOURCE_QUANTITY_ENTITY = re.compile(
    r"(?<![\d.])(?P<value>\d+)\s*(?:件|个|套|pcs)(?![A-Za-z])",
    re.IGNORECASE,
)
_QUANTITY_FEATURE_COUNT_PREFIX = re.compile(
    r"(?:孔|洞|螺纹|牙|槽|穴|工位|测点)(?:数|数量|共|有)?"
    r"\s*[:：为是]?\s*$",
    re.IGNORECASE,
)
_QUANTITY_FEATURE_COUNT_SUFFIX = re.compile(
    r"^\s*(?:(?:M|G|R|NPT|Φ|φ|⌀)\s*[\d.]+\s*)?"
    r"(?:孔|洞|螺纹|牙|槽|穴|工位|测点)",
    re.IGNORECASE,
)
_SOURCE_PROCESS = re.compile(
    r"(?P<value>CNC\s*(?:铣削|车削|加工)|五轴加工|车铣复合|"
    r"数控铣削|数控车削|线切割|磨削|铣削|车削)",
    re.IGNORECASE,
)
_SOURCE_TOLERANCE = re.compile(
    r"(?:关键尺寸\s*)?(?:公差|精度)?\s*"
    r"(?P<value>(?:±|\+/-|\+-)\s*\d+(?:\.\d+)?\s*(?:mm|毫米|μm|um)?)",
    re.IGNORECASE,
)
_SOURCE_SURFACE = re.compile(
    r"(?P<value>喷砂\s*(?:\+|并|后)?\s*阳极氧化|硬质阳极氧化|"
    r"彩色阳极氧化|阳极氧化|喷砂|电镀|镀镍|镀锌|发黑|喷粉|钝化|抛光)"
)
_SOURCE_DRAWING_UNIT = re.compile(
    r"(?:图纸|尺寸|长度)(?:的)?单位\s*[:：为是]?\s*"
    r"(?P<value>mm|毫米|inch|inches|英寸)",
    re.IGNORECASE,
)
_SOURCE_WEIGHT_UNIT = re.compile(
    r"(?:重量|净重)(?:的)?单位\s*[:：为是]?\s*"
    r"(?P<value>kg|g|千克|公斤|克)",
    re.IGNORECASE,
)
_SOURCE_DELIVERY = re.compile(
    r"(?<![\d.])(?P<count>\d{1,3})\s*(?P<unit>天|日|周|星期|个月)\s*"
    r"(?P<within>内|以内)?\s*(?:交付|交货|完成|到货)"
)
_SOURCE_LABELED_DELIVERY = re.compile(
    r"(?:交期|交货期|工期)\s*[:：为是]?\s*"
    r"(?P<count>\d{1,3})\s*(?P<unit>天|日|周|星期|个月)\s*"
    r"(?P<within>内|以内)?"
)
_SOURCE_CONTEXTUAL_DELIVERY = re.compile(
    r"(?:^|[，,；;、])\s*"
    r"(?P<count>\d{1,3})\s*(?P<unit>天|日|周|星期|个月)\s*"
    r"(?P<within>内|以内|左右)?"
    r"(?=\s*(?:[，,；;、。]|$))"
)
_SOURCE_DELIVERY_PATTERNS = (
    _SOURCE_DELIVERY,
    _SOURCE_LABELED_DELIVERY,
    _SOURCE_CONTEXTUAL_DELIVERY,
)
_SOURCE_VALUE_PATTERNS: tuple[
    tuple[RequirementField, tuple[re.Pattern[str], ...]],
    ...,
] = (
    (
        RequirementField.PART_NAME_OR_USE,
        (_SOURCE_NAMED_PART, _SOURCE_PART_AFTER_MATERIAL),
    ),
    (RequirementField.MATERIAL, (_SOURCE_MATERIAL,)),
    (
        RequirementField.QUANTITY,
        (_SOURCE_QUANTITY_ENTITY,),
    ),
    (RequirementField.PROCESS, (_SOURCE_PROCESS,)),
    (RequirementField.TOLERANCE, (_SOURCE_TOLERANCE,)),
    (RequirementField.SURFACE_TREATMENT, (_SOURCE_SURFACE,)),
    (RequirementField.DRAWING_UNIT, (_SOURCE_DRAWING_UNIT,)),
    (RequirementField.WEIGHT_UNIT, (_SOURCE_WEIGHT_UNIT,)),
)


def _explicit_source_fact_candidates(
    message: str,
    source_message_id: str,
) -> tuple[CandidateRequirement, ...]:
    facts: list[tuple[RequirementField, str]] = []
    for field, patterns in _SOURCE_VALUE_PATTERNS:
        if (
            field is RequirementField.SURFACE_TREATMENT
            and _SURFACE_CATEGORY_NEGATION.search(message) is not None
        ):
            continue
        value = _unique_source_value(
            message,
            patterns,
            field=field,
            rejected_values=(
                _GENERIC_PART_VALUES
                if field is RequirementField.PART_NAME_OR_USE
                else frozenset()
            ),
        )
        if value is not None:
            facts.append((field, value))
    delivery = _unique_delivery_value(
        message,
        _SOURCE_DELIVERY_PATTERNS,
    )
    if delivery is not None:
        facts.append((RequirementField.REQUESTED_DELIVERY_DATE, delivery))
    return tuple(
        CandidateRequirement(
            field=field,
            value=value,
            source_message_id=source_message_id,
        )
        for field, value in facts
    )


def _normalized_source_value(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


_NEGATED_SOURCE_PREFIX = re.compile(
    r"(?:不要|不用|不做|不需要|无需|不是|不接受|取消|排除|改掉|禁止|避免|"
    r"不能|不可|不想|不愿|无法|别|不建议)"
    r"(?:再|继续)?(?:在|按|以)?(?:使用|用|采用|选择|选|做|接受|要|是)?\s*$"
)
_UNCERTAIN_SOURCE_PREFIX = re.compile(
    r"(?:可能|也许|或许|不一定|暂定|考虑|倾向(?:于)?|大概|估计)"
    r"(?:会|要|是|使用|用|采用|选择|选|做)?\s*$"
)
_SURFACE_CATEGORY_NEGATION = re.compile(
    r"(?:不要|不用|不做|不需要|无需|取消|禁止|避免)(?:任何)?表面处理"
)
_ALTERNATIVE_SOURCE_PREFIX = re.compile(r"(?:或(?:者)?|还是|/)\s*$")
_ALTERNATIVE_SOURCE_SUFFIX = re.compile(r"^\s*(?:或(?:者)?|还是|/)")
_COMPACT_ALLOY_ALTERNATIVE_PREFIX = re.compile(
    r"[1-9]\d{3}(?:-[A-Z]\d+)?(?:\s*铝合金)?\s*(?:、|以及|和|与|及)\s*$",
    re.IGNORECASE,
)
_PART_VALUE_ALTERNATIVE = re.compile(r"(?:或(?:者)?|还是|/|、)")
_GENERIC_PART_VALUES = frozenset(
    {
        "材料",
        "材质",
        "零件",
        "工件",
        "产品",
        "部件",
        "配件",
        "样件",
        "加工件",
        "制件",
        "物料",
        "成品",
        "半成品",
        "都可以",
        "均可",
        "任选",
    }
)
_SINGLE_VALUE_SOURCE_FIELDS = frozenset(
    {
        RequirementField.PART_NAME_OR_USE,
        RequirementField.MATERIAL,
        RequirementField.QUANTITY,
        RequirementField.REQUESTED_DELIVERY_DATE,
        RequirementField.DRAWING_UNIT,
        RequirementField.WEIGHT_UNIT,
    }
)


def _unique_source_value(
    message: str,
    patterns: tuple[re.Pattern[str], ...],
    *,
    field: RequirementField,
    rejected_values: frozenset[str] | None = None,
) -> str | None:
    values: list[str] = []
    for pattern in patterns:
        for match in pattern.finditer(message):
            if _source_match_is_irrelevant(field, message, match):
                continue
            if _source_match_is_non_asserted(field, message, match):
                return None
            value = _normalized_source_value(match.group("value"))
            if rejected_values is None or value.casefold() not in rejected_values:
                values.append(value)
    distinct = _semantically_distinct_values(field, values)
    return distinct[0] if len(distinct) == 1 else None


def _unique_delivery_value(
    message: str,
    patterns: tuple[re.Pattern[str], ...],
) -> str | None:
    values: list[str] = []
    for pattern in patterns:
        for match in pattern.finditer(message):
            if _source_match_is_non_asserted(
                RequirementField.REQUESTED_DELIVERY_DATE,
                message,
                match,
            ):
                return None
            suffix = match.group("within") or ""
            values.append(f"{match.group('count')} {match.group('unit')}{suffix}")
    distinct = _semantically_distinct_values(
        RequirementField.REQUESTED_DELIVERY_DATE,
        values,
    )
    return distinct[0] if len(distinct) == 1 else None


def _source_match_is_negated(message: str, match: re.Match[str]) -> bool:
    prefix = message[max(0, match.start() - 24) : match.start()]
    return _NEGATED_SOURCE_PREFIX.search(prefix) is not None


def _source_match_is_uncertain(message: str, match: re.Match[str]) -> bool:
    prefix = message[max(0, match.start() - 24) : match.start()]
    return _UNCERTAIN_SOURCE_PREFIX.search(prefix) is not None


def _source_match_is_non_asserted(
    field: RequirementField,
    message: str,
    match: re.Match[str],
) -> bool:
    if _source_match_is_negated(message, match) or _source_match_is_uncertain(
        message, match
    ):
        return True
    if (
        field is not RequirementField.PART_NAME_OR_USE
        and _source_match_has_alternative(message, match)
    ):
        return True
    if field is RequirementField.MATERIAL and _material_match_has_compact_alternative(
        message, match
    ):
        return True
    if field is RequirementField.PART_NAME_OR_USE:
        value = _normalized_source_value(match.group("value"))
        return (
            _PART_VALUE_ALTERNATIVE.search(value) is not None
            or value.casefold() in _GENERIC_PART_VALUES
        )
    return False


def _source_match_is_irrelevant(
    field: RequirementField,
    message: str,
    match: re.Match[str],
) -> bool:
    if field is not RequirementField.QUANTITY:
        return False
    prefix = message[max(0, match.start() - 24) : match.start()]
    suffix = message[match.end() : min(len(message), match.end() + 24)]
    return (
        _QUANTITY_FEATURE_COUNT_PREFIX.search(prefix) is not None
        or _QUANTITY_FEATURE_COUNT_SUFFIX.search(suffix) is not None
    )


def _non_asserted_source_fields(message: str) -> frozenset[RequirementField]:
    fields: set[RequirementField] = set()
    for field, patterns in _SOURCE_VALUE_PATTERNS:
        matches = tuple(
            match
            for pattern in patterns
            for match in pattern.finditer(message)
            if not _source_match_is_irrelevant(field, message, match)
        )
        has_non_asserted_match = any(
            _source_match_is_non_asserted(field, message, match)
            for match in matches
        )
        asserted_values = tuple(
            _normalized_source_value(match.group("value"))
            for match in matches
            if not _source_match_is_non_asserted(field, message, match)
        )
        if has_non_asserted_match or (
            field in _SINGLE_VALUE_SOURCE_FIELDS
            and len(_semantically_distinct_values(field, asserted_values)) > 1
        ):
            fields.add(field)
    delivery_matches = tuple(
        match
        for pattern in _SOURCE_DELIVERY_PATTERNS
        for match in pattern.finditer(message)
    )
    delivery_has_non_asserted_match = any(
        _source_match_is_non_asserted(
            RequirementField.REQUESTED_DELIVERY_DATE,
            message,
            match,
        )
        for match in delivery_matches
    )
    asserted_delivery_values = tuple(
        f"{match.group('count')} {match.group('unit')}{match.group('within') or ''}"
        for match in delivery_matches
        if not _source_match_is_non_asserted(
            RequirementField.REQUESTED_DELIVERY_DATE,
            message,
            match,
        )
    )
    if delivery_has_non_asserted_match or len(
        _semantically_distinct_values(
            RequirementField.REQUESTED_DELIVERY_DATE,
            asserted_delivery_values,
        )
    ) > 1:
        fields.add(RequirementField.REQUESTED_DELIVERY_DATE)
    if _SURFACE_CATEGORY_NEGATION.search(message) is not None:
        fields.add(RequirementField.SURFACE_TREATMENT)
    return frozenset(fields)


def _semantically_distinct_values(
    field: RequirementField,
    values: tuple[str, ...] | list[str],
) -> tuple[str, ...]:
    distinct: list[str] = []
    for value in values:
        if not any(
            _requirement_values_equivalent(field, existing, value)
            for existing in distinct
        ):
            distinct.append(value)
    return tuple(distinct)


def _source_match_has_alternative(message: str, match: re.Match[str]) -> bool:
    prefix = message[max(0, match.start() - 24) : match.start()]
    suffix = message[match.end() : min(len(message), match.end() + 24)]
    return (
        _ALTERNATIVE_SOURCE_PREFIX.search(prefix) is not None
        or _ALTERNATIVE_SOURCE_SUFFIX.search(suffix) is not None
    )


def _material_match_has_compact_alternative(
    message: str,
    match: re.Match[str],
) -> bool:
    prefix = message[max(0, match.start() - 32) : match.start()]
    return _COMPACT_ALLOY_ALTERNATIVE_PREFIX.search(prefix) is not None


def _prefer_explicit_source_facts(
    model_candidates: tuple[CandidateRequirement, ...],
    source_facts: tuple[CandidateRequirement, ...],
) -> tuple[
    tuple[CandidateRequirement, ...],
    tuple[RequirementField, ...],
    tuple[RequirementField, ...],
    tuple[RequirementConflict, ...],
]:
    merged = {candidate.field: candidate for candidate in model_candidates}
    guarded_fields: list[RequirementField] = []
    accepted_fields: list[RequirementField] = []
    conflicts: list[RequirementConflict] = []
    for source_fact in source_facts:
        current = merged.get(source_fact.field)
        if current is None:
            guarded_fields.append(source_fact.field)
            merged[source_fact.field] = source_fact
            accepted_fields.append(source_fact.field)
        elif _source_fact_matches_model_candidate(current, source_fact, source_facts):
            accepted_fields.append(source_fact.field)
        else:
            conflicts.append(
                RequirementConflict(
                    field=source_fact.field,
                    values=(current.value, source_fact.value),
                )
            )
    return (
        tuple(merged.values()),
        tuple(guarded_fields),
        tuple(accepted_fields),
        tuple(conflicts),
    )


def _source_fact_matches_model_candidate(
    model_candidate: CandidateRequirement,
    source_fact: CandidateRequirement,
    all_source_facts: tuple[CandidateRequirement, ...],
) -> bool:
    if _requirement_values_equivalent(
        source_fact.field,
        model_candidate.value,
        source_fact.value,
    ):
        return True
    if source_fact.field is not RequirementField.PART_NAME_OR_USE:
        return False
    first = _compact_requirement_value(model_candidate.value)
    second = _compact_requirement_value(source_fact.value)
    shorter, longer = sorted((first, second), key=len)
    material_prefixes = {
        normalized
        for material in all_source_facts
        if material.field is RequirementField.MATERIAL
        for normalized in (
            _compact_requirement_value(material.value),
            _normalized_requirement_value(RequirementField.MATERIAL, material.value),
        )
    }
    return any(longer == f"{prefix}{shorter}" for prefix in material_prefixes)


_QUESTION_FIELD_ALIASES: dict[RequirementField, tuple[str, ...]] = {
    RequirementField.PART_NAME_OR_USE: ("零件名称", "产品名称", "工件名称", "用途"),
    RequirementField.MATERIAL: ("材料", "材质", "牌号"),
    RequirementField.QUANTITY: ("数量", "多少件", "多少个"),
    RequirementField.PROCESS: ("加工工艺", "工艺", "加工方式"),
    RequirementField.TOLERANCE: ("公差", "精度", "关键尺寸"),
    RequirementField.SURFACE_TREATMENT: ("表面处理", "表处"),
    RequirementField.REQUESTED_DELIVERY_DATE: ("交期", "交货时间", "多久交付"),
    RequirementField.DRAWING_UNIT: ("图纸单位", "尺寸单位", "长度单位"),
    RequirementField.WEIGHT_UNIT: ("重量单位", "净重单位"),
}
_REASON_FIELD_TOKENS: dict[RequirementField, tuple[str, ...]] = {
    RequirementField.PART_NAME_OR_USE: ("PART_NAME", "PART_USE"),
    RequirementField.MATERIAL: ("MATERIAL",),
    RequirementField.QUANTITY: ("QUANTITY",),
    RequirementField.PROCESS: ("PROCESS",),
    RequirementField.TOLERANCE: ("TOLERANCE", "PRECISION"),
    RequirementField.SURFACE_TREATMENT: ("SURFACE",),
    RequirementField.REQUESTED_DELIVERY_DATE: ("DELIVERY", "LEAD_TIME"),
    RequirementField.DRAWING_UNIT: ("DRAWING_UNIT", "DIMENSION_UNIT"),
    RequirementField.WEIGHT_UNIT: ("WEIGHT_UNIT",),
}
_STALE_FIELD_QUESTION_BOILERPLATE = re.compile(
    r"(?:请问|烦请|麻烦|请|您|补充|提供|告知|确认|说明|明确|填写|给出|"
    r"一下|最终|具体|相关|要求|信息|内容|是什么|是多少|是否|需要|正确|"
    r"未提供|没有|缺少|还需|的|是|为|或|和|与|及|以及|"
    r"[\s，,、。；;：:？?])+"
)


def _question_fields(questions: tuple[str, ...]) -> frozenset[RequirementField]:
    return frozenset(
        field
        for question in questions
        for field, aliases in _QUESTION_FIELD_ALIASES.items()
        if any(alias in question for alias in aliases)
    )


def _remove_satisfied_field_questions(
    questions: tuple[str, ...],
    satisfied_fields: frozenset[RequirementField],
) -> tuple[str, ...]:
    remaining: list[str] = []
    for question in questions:
        target_fields = {
            field
            for field, aliases in _QUESTION_FIELD_ALIASES.items()
            if any(alias in question for alias in aliases)
        }
        if not target_fields or not target_fields <= satisfied_fields:
            remaining.append(question)
            continue
        if target_fields <= {
            RequirementField.DRAWING_UNIT,
            RequirementField.WEIGHT_UNIT,
        }:
            continue
        remainder = question
        for field in target_fields:
            for alias in _QUESTION_FIELD_ALIASES[field]:
                remainder = remainder.replace(alias, "")
        remainder = _STALE_FIELD_QUESTION_BOILERPLATE.sub("", remainder)
        if remainder:
            remaining.append(question)
    return tuple(remaining)


def _remove_stale_field_reason_codes(
    reason_codes: tuple[str, ...],
    satisfied_fields: frozenset[RequirementField],
) -> tuple[str, ...]:
    stale_markers = ("MISSING", "AMBIGU", "UNCERTAIN")
    remaining: list[str] = []
    for reason in reason_codes:
        normalized = reason.upper()
        target_fields = {
            field
            for field, tokens in _REASON_FIELD_TOKENS.items()
            if any(token in normalized for token in tokens)
        }
        stale = any(marker in normalized for marker in stale_markers)
        if not stale or not target_fields or not target_fields <= satisfied_fields:
            remaining.append(reason)
    return tuple(remaining)


_UNKNOWN_MARKER = r"(?:不知道|不清楚|未确定|还没定|没定|待定)"
_UNKNOWN_FIELD_ALIASES: dict[RequirementField, tuple[str, ...]] = {
    RequirementField.PART_NAME_OR_USE: ("零件名称", "零件用途", "用途", "做什么"),
    RequirementField.MATERIAL: ("材料", "材质"),
    RequirementField.QUANTITY: ("数量", "多少件", "多少个"),
    RequirementField.PROCESS: ("加工工艺", "工艺", "加工方式"),
    RequirementField.TOLERANCE: ("公差", "精度", "关键尺寸"),
    RequirementField.SURFACE_TREATMENT: ("表面处理", "表处"),
    RequirementField.REQUESTED_DELIVERY_DATE: ("交期", "交货时间", "什么时候要"),
    RequirementField.DRAWING_UNIT: ("图纸单位", "尺寸单位", "长度单位"),
    RequirementField.WEIGHT_UNIT: ("重量单位", "净重单位"),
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
    normalized: dict[RequirementField, str] = {}
    for raw_field, raw_value in _candidate_pairs(value):
        field = _candidate_field(raw_field)
        scalar = _candidate_scalar(raw_value)
        previous = normalized.get(field)
        if previous is not None and previous != scalar:
            raise ModelFormatError("Candidate field has conflicting duplicate values.")
        normalized[field] = scalar
    return tuple(
        CandidateRequirement(
            field=field,
            value=scalar,
            source_message_id=source_message_id,
        )
        for field, scalar in normalized.items()
    )


def _candidate_pairs(value: object) -> tuple[tuple[object, object], ...]:
    if not isinstance(value, list):
        raise ModelFormatError("Candidate requirements must be a list.")
    if not value:
        return ()
    if any(not isinstance(item, dict) for item in value):
        raise ModelFormatError("Each candidate requirement must be an object.")
    items = tuple(cast(dict[object, object], item) for item in value)
    canonical_keys = {"field", "value"}
    legacy_keys = {*canonical_keys, "source_message_id"}
    if all(canonical_keys <= set(item) <= legacy_keys for item in items):
        return tuple((item["field"], item["value"]) for item in items)
    if len(items) == 1 and "field" not in items[0] and "value" not in items[0]:
        if not items[0]:
            raise ModelFormatError("Wide candidate requirement object must not be empty.")
        return tuple(items[0].items())
    raise ModelFormatError("Candidate requirements must use one supported JSON shape.")


def _candidate_field(value: object) -> RequirementField:
    if not isinstance(value, str):
        raise ModelFormatError("Candidate field must be a string.")
    try:
        return RequirementField(value)
    except ValueError as error:
        raise ModelFormatError("Candidate requirement field is unsupported.") from error


def _candidate_scalar(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ModelFormatError("Candidate value must be a safe scalar.")
    if isinstance(value, float) and not isfinite(value):
        raise ModelFormatError("Candidate numeric value must be finite.")
    normalized = str(value).strip()
    if not normalized:
        raise ModelFormatError("Candidate value must not be empty.")
    return normalized


def _strings(value: object, *, label: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ModelFormatError(f"Model response {label} must be a string list.")
    values = cast(list[str], value)
    if any(not item.strip() for item in values):
        raise ModelFormatError(f"Model response {label} cannot contain empty values.")
    return tuple(values)


def _question_strings(
    value: object,
    *,
    fallback: str | None,
) -> tuple[str, ...]:
    if value is None:
        return (fallback,) if fallback else ()
    if not isinstance(value, list):
        raise ModelFormatError("Model response questions must be a list.")
    result: list[str] = []
    for item in value:
        if isinstance(item, str) and item.strip():
            result.append(item.strip())
            continue
        if isinstance(item, dict):
            customer_text = item.get("text") or item.get("question")
            if isinstance(customer_text, str) and customer_text.strip():
                result.append(customer_text.strip())
            continue
        raise ModelFormatError("Model response questions must contain strings.")
    if not result and fallback:
        return (fallback,)
    return tuple(result)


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
        values: list[str] = []
        for value in (
            *(candidate.value for candidate in current if candidate.field is update.field),
            update.value,
        ):
            if not any(
                _requirement_values_equivalent(update.field, existing, value)
                for existing in values
            ):
                values.append(value)
        if len(values) > 1:
            conflicts.append(
                RequirementConflict(field=update.field, values=tuple(values))
            )
    return tuple(conflicts)


_FIELD_LABELS = {
    RequirementField.PART_NAME_OR_USE: "零件名称或用途",
    RequirementField.MATERIAL: "材料",
    RequirementField.QUANTITY: "数量",
    RequirementField.PROCESS: "加工工艺",
    RequirementField.TOLERANCE: "关键尺寸或公差",
    RequirementField.SURFACE_TREATMENT: "表面处理",
    RequirementField.REQUESTED_DELIVERY_DATE: "期望交期",
    RequirementField.DRAWING_UNIT: "图纸尺寸单位",
    RequirementField.WEIGHT_UNIT: "重量单位",
}

_CLARIFICATION_QUESTIONS = {
    RequirementField.PART_NAME_OR_USE: "可以说明零件的使用场景或配合对象吗？",
    RequirementField.MATERIAL: "可以说明使用环境、强度、重量或耐腐蚀偏好吗？",
    RequirementField.QUANTITY: "可以给出试制数量和后续预计批量吗？",
    RequirementField.PROCESS: "是否已有指定工艺，还是由工厂根据图纸评估？",
    RequirementField.TOLERANCE: "可以说明关键尺寸的配合对象以及固定或运动用途吗？",
    RequirementField.SURFACE_TREATMENT: "更关注外观、耐磨、防腐还是导电要求？",
    RequirementField.REQUESTED_DELIVERY_DATE: "期望日期和最迟可接受日期分别是什么？",
    RequirementField.DRAWING_UNIT: "请确认图纸尺寸单位是 mm 还是 inch。",
    RequirementField.WEIGHT_UNIT: (
        "请确认图纸重量单位是 g（克）还是 kg（千克）。"
    ),
}


def _clarification_question(field: RequirementField) -> str:
    return _CLARIFICATION_QUESTIONS[field]


def _non_asserted_requirement_question(field: RequirementField) -> str:
    return f"{_FIELD_LABELS[field]}包含否定、备选或未确定表述，请确认最终要求。"


def _conflict_question(conflict: RequirementConflict) -> str:
    choices = "、".join(f"“{value}”" for value in conflict.values)
    return f"{_FIELD_LABELS[conflict.field]}先后出现了{choices}，请确认最终以哪个为准？"


def _unique_questions(questions: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(questions))
