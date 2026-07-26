"""Deterministic manufacturing-analysis deep module.

This first version deliberately produces no prices.  It turns bounded inquiry
facts into a quote-readiness brief and exposes evidence for every important
judgment; factory-specific rates and controlled RAG remain replaceable inputs.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256

from factory_rfq.drawing.fact_coordination import (
    normalized_thread_candidate_values,
)
from factory_rfq.trial.inquiry_case import (
    InquiryCaseSnapshot,
    InquiryFieldSnapshot,
    InquiryFieldSource,
    InquiryFieldStatus,
    is_authoritative_inquiry_requirement,
)

from .contracts import (
    ManualWorkItem,
    ManualWorkState,
    ManualWorkType,
    ManufacturingAnalysisSnapshot,
    ManufacturingCostDriver,
    ManufacturingProcessStep,
    ManufacturingRisk,
    QuoteAnalysisStatus,
)


@dataclass(frozen=True, slots=True)
class _CustomerClarification:
    key: str
    missing_input: str
    question: str
    affected_field: str
    candidate_values: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    subject_ref: str | None = None
    source_review_ids: tuple[str, ...] = ()
    suggested_value: str | None = None


class ManufacturingAnalysisModule:
    module_version = "manufacturing-analysis-rules-v3"

    def __init__(self, *, clock: Callable[[], datetime]) -> None:
        self._clock = clock

    def analyze(self, case: InquiryCaseSnapshot) -> ManufacturingAnalysisSnapshot:
        active_candidates = tuple(
            field
            for field in case.fields
            if field.value is not None
            and field.status
            in {InquiryFieldStatus.OBSERVED, InquiryFieldStatus.CONFIRMED}
        )
        authoritative_by_field: dict[str, InquiryFieldSnapshot] = {}
        for field in active_candidates:
            if not is_authoritative_inquiry_requirement(field):
                continue
            previous_authoritative = authoritative_by_field.get(field.field)
            if previous_authoritative is None or (
                field.updated_at,
                field.evidence_refs,
            ) > (
                previous_authoritative.updated_at,
                previous_authoritative.evidence_refs,
            ):
                authoritative_by_field[field.field] = field
        active = tuple(
            field
            for field in active_candidates
            if field.field not in authoritative_by_field
            or field is authoritative_by_field[field.field]
        )
        material = _values(active, field="material")
        deliveries = _values(active, field="requested_delivery_date")
        threads = _values(active, kind="thread", fallback_field="thread")
        surfaces = _values(
            active,
            kind="surface_treatment",
            fallback_field="surface_treatment",
        )
        tolerances = tuple(
            field
            for field in active
            if field.field == "tolerance"
            or field.observation_kind in {
                "dimensional_tolerance",
                "geometric_tolerance",
            }
        )
        notes = _values(active, kind="technical_note", fallback_field="technical_note")
        inspections = _values(
            active,
            kind="inspection_requirement",
            fallback_field="inspection_requirement",
        )
        combined_surface = "；".join(surfaces)
        combined_notes = "；".join(notes)
        combined_inspections = "；".join(inspections)
        anodized = bool(re.search(r"anodiz|阳极|氧化", combined_surface, re.IGNORECASE))
        hard_anodized = bool(re.search(r"hard|硬质", combined_surface, re.IGNORECASE))
        evidence = tuple(
            dict.fromkeys(ref for field in active for ref in field.evidence_refs)
        )

        process_route = _process_route(
            material=material,
            threads=threads,
            surfaces=surfaces,
            notes=notes,
            fields=active,
        )
        cost_drivers = _cost_drivers(
            material=material,
            threads=threads,
            surfaces=surfaces,
            tolerances=tolerances,
            deliveries=deliveries,
            fields=active,
        )
        risks = _risks(
            threads=threads,
            anodized=anodized,
            tolerances=tolerances,
            notes=combined_notes,
            fields=active,
        )

        missing_inputs: list[str] = []
        explicit_missing = {
            field.field
            for field in case.fields
            if field.status is InquiryFieldStatus.MISSING
        }
        drawing_review_fields = {
            field.field
            for field in case.fields
            if field.source is InquiryFieldSource.DRAWING
            and field.status
            in {InquiryFieldStatus.UNCERTAIN, InquiryFieldStatus.CONFLICT}
        }
        explicit_missing -= drawing_review_fields
        missing_labels = {
            "part_name_or_use": "零件名称或用途",
            "material": "材料要求",
            "quantity": "数量",
            "tolerance": "关键公差",
            "surface_treatment": "表面处理",
            "requested_delivery_date": "期望交期",
        }
        quantity_in_latest_message = bool(
            re.search(r"\d+\s*(?:件|pcs?\b)", case.latest_message_text, re.I)
        )
        delivery_in_latest_message = bool(
            re.search(r"\d+\s*(?:天|日|days?\b)", case.latest_message_text, re.I)
        )
        missing_inputs.extend(
            label
            for key, label in missing_labels.items()
            if key in explicit_missing
            and not (key == "quantity" and quantity_in_latest_message)
            and not (
                key == "requested_delivery_date" and delivery_in_latest_message
            )
        )
        has_step = any(
            attachment.filename.casefold().endswith((".step", ".stp"))
            for attachment in case.attachments
        )
        if re.search(r"3d|三维|模型", combined_notes, re.IGNORECASE) and not has_step:
            missing_inputs.append("STEP模型")
        if hard_anodized and not re.search(
            r"膜厚|\d+(?:\.\d+)?\s*(?:μm|um|微米)",
            f"{combined_surface}；{combined_notes}；{combined_inspections}",
            re.IGNORECASE,
        ):
            missing_inputs.append("硬质阳极膜厚")
        drawing_clarifications = _drawing_customer_clarifications(case)
        customer_review_ids = frozenset(
            review_id
            for clarification in drawing_clarifications
            for review_id in clarification.source_review_ids
        )
        owner_review_ids = tuple(
            review_id
            for review_id in case.open_quote_review_ids
            if review_id not in customer_review_ids
        )
        missing_inputs.extend(
            item.missing_input for item in drawing_clarifications
        )
        missing_inputs = list(dict.fromkeys(missing_inputs))

        internal_reviews: list[str] = []
        tightest = _tightest_tolerance(tolerances)
        if tightest is not None and tightest <= 0.05:
            internal_reviews.append(
                f"确认 {tightest:g} mm 级关键公差的装夹方案和检测能力"
            )
        if anodized and threads:
            internal_reviews.append("确认阳极前螺纹预留量、遮蔽和通止规方案")
        if re.search(r"不允许.*(?:接触|痕)|contact spots? are not allowed", combined_notes, re.I):
            internal_reviews.append("确认外观面的阳极挂点和运输保护方案")
        internal_reviews = list(dict.fromkeys(internal_reviews))

        # Concrete questions derived from drawing evidence outrank generic intake
        # prompts, so the bounded immediate reply asks what the drawing actually
        # needs instead of hiding it behind broad form-style questions.
        questions: list[str] = [
            item.question for item in drawing_clarifications
        ]
        for item in missing_inputs:
            question = _question_for(item)
            if question is not None:
                questions.append(question)
        questions = list(dict.fromkeys(questions))
        customer_questions = tuple(questions)
        has_material = bool(material)
        has_quantity = any(
            field.field == "quantity" and field.value for field in active
        ) or quantity_in_latest_message
        # Review blockers are effective/versioned in the case snapshot. Raw
        # report blocker codes remain immutable after an owner resolves them,
        # so consulting them here would keep a completed review blocked forever.
        has_hard_blocker = bool(owner_review_ids) or any(
            analysis.disposition in {"failed", "unsupported"}
            for analysis in case.drawing_analyses
        )
        if has_hard_blocker:
            quote_status = QuoteAnalysisStatus.MANUAL_REQUIRED
        elif not (has_material and has_quantity):
            quote_status = QuoteAnalysisStatus.FORMAL_BLOCKED
        elif missing_inputs or internal_reviews:
            quote_status = QuoteAnalysisStatus.PRELIMINARY_READY
        else:
            quote_status = QuoteAnalysisStatus.FORMAL_READY

        route_text = " → ".join(step.label for step in process_route)
        core_conclusions = (
            (
                f"材料按图纸识别为{'、'.join(material)}，当前按机加工件评估。"
                if material
                else "材料尚未形成可靠结论，正式核价前必须补齐。"
            ),
            f"建议工艺路线：{route_text}。",
            (
                f"当前识别出 {len(risks)} 项主要制造或质量风险。"
                if risks
                else "当前未发现需要单独升级的制造风险。"
            ),
        )
        auto_handled = tuple(
            item
            for item in (
                f"材料：{'、'.join(material)}" if material else None,
                f"螺纹：已区分 {len(threads)} 个规格/特征" if threads else None,
                f"表面处理：{'、'.join(surfaces)}" if surfaces else None,
            )
            if item is not None
        )
        recommended_reply = recommended_reply_for_customer_questions(
            quote_status=quote_status,
            questions=customer_questions[:2],
            has_internal_reviews=bool(internal_reviews),
        )
        manual_work_items = _manual_work_items(
            case=case,
            quote_status=quote_status,
            missing_inputs=tuple(missing_inputs),
            customer_questions=customer_questions,
            internal_reviews=tuple(internal_reviews),
            auto_handled=auto_handled,
            evidence_refs=evidence,
            drawing_clarifications=drawing_clarifications,
            owner_review_ids=owner_review_ids,
        )
        analysis_identity = f"{case.input_fingerprint}:{self.module_version}"
        if case.analysis_context_fingerprint is not None:
            analysis_identity = (
                f"{case.input_fingerprint}:{case.analysis_context_fingerprint}:"
                f"{self.module_version}"
            )
        analysis_id = "manufacturing-analysis:" + sha256(
            analysis_identity.encode()
        ).hexdigest()
        return ManufacturingAnalysisSnapshot(
            id=analysis_id,
            conversation_id=case.conversation_id,
            inquiry_id=case.inquiry_id,
            case_fingerprint=case.input_fingerprint,
            module_version=self.module_version,
            knowledge_version=case.knowledge_version,
            created_at=self._clock(),
            core_conclusions=core_conclusions,
            process_route=process_route,
            cost_drivers=cost_drivers,
            risks=risks,
            missing_inputs=tuple(missing_inputs),
            customer_questions=customer_questions,
            internal_reviews=tuple(internal_reviews),
            auto_handled=auto_handled,
            quote_status=quote_status,
            recommended_reply=recommended_reply,
            evidence_refs=evidence,
            manual_work_items=manual_work_items,
            source_message_id=case.latest_message_id,
            source_analysis_revision_id=case.analysis_revision_id,
            source_decision_ids=case.decision_ids,
            source_inquiry_version=case.inquiry_version,
            source_inquiry_input_fingerprint=case.inquiry_input_fingerprint,
        )


def _manual_work_items(
    *,
    case: InquiryCaseSnapshot,
    quote_status: QuoteAnalysisStatus,
    missing_inputs: tuple[str, ...],
    customer_questions: tuple[str, ...],
    internal_reviews: tuple[str, ...],
    auto_handled: tuple[str, ...],
    evidence_refs: tuple[str, ...],
    drawing_clarifications: tuple[_CustomerClarification, ...] = (),
    owner_review_ids: tuple[str, ...] | None = None,
) -> tuple[ManualWorkItem, ...]:
    items: list[ManualWorkItem] = []

    def add(
        work_type: ManualWorkType,
        key: str,
        title: str,
        detail: str,
        *,
        priority: int,
        owner_action_required: bool,
        state: ManualWorkState = ManualWorkState.OPEN,
        refs: tuple[str, ...] = (),
        affected_field: str | None = None,
        candidate_values: tuple[str, ...] = (),
        subject_ref: str | None = None,
        source_review_ids: tuple[str, ...] = (),
        suggested_value: str | None = None,
    ) -> None:
        items.append(
            ManualWorkItem(
                key=key,
                work_type=work_type,
                title=title,
                detail=detail,
                priority=priority,
                owner_action_required=owner_action_required,
                state=state,
                evidence_refs=refs,
                affected_field=affected_field,
                candidate_values=candidate_values,
                subject_ref=subject_ref,
                source_review_ids=source_review_ids,
                suggested_value=suggested_value,
            )
        )

    drawing_clarification_by_question = {
        item.question: item for item in drawing_clarifications
    }
    for index, question in enumerate(customer_questions):
        clarification = drawing_clarification_by_question.get(question)
        add(
            ManualWorkType.CUSTOMER_QUESTION,
            (
                f"customer-question:{clarification.key}"
                if clarification is not None
                else (
                    "customer-question:generic:"
                    + sha256(question.strip().encode("utf-8")).hexdigest()[:16]
                )
            ),
            "向客户补充确认",
            question,
            priority=70 - index,
            owner_action_required=False,
            refs=clarification.evidence_refs if clarification is not None else (),
            affected_field=(
                clarification.affected_field if clarification is not None else None
            ),
            candidate_values=(
                clarification.candidate_values if clarification is not None else ()
            ),
            subject_ref=(
                clarification.subject_ref if clarification is not None else None
            ),
            source_review_ids=(
                clarification.source_review_ids if clarification is not None else ()
            ),
            suggested_value=(
                clarification.suggested_value if clarification is not None else None
            ),
        )
    for index, review in enumerate(internal_reviews):
        add(
            ManualWorkType.INTERNAL_ENGINEERING,
            f"internal-engineering:{index}",
            "内部工程复核",
            review,
            priority=80 - index,
            owner_action_required=True,
            refs=evidence_refs,
        )
    for index, handled in enumerate(auto_handled):
        add(
            ManualWorkType.QUICK_CONFIRM,
            f"quick-confirm:{index}",
            "系统已自动采用",
            handled,
            priority=20,
            owner_action_required=False,
            state=ManualWorkState.AUTO_HANDLED,
            refs=evidence_refs,
        )

    failed_analyses = tuple(
        analysis
        for analysis in case.drawing_analyses
        if analysis.disposition in {"failed", "unsupported"}
    )
    retry_allowed = (
        case.drawing_analysis_version is None
        or case.drawing_analysis_version < 3
    )
    for analysis in failed_analyses if retry_allowed else ():
        add(
            ManualWorkType.SYSTEM_RETRY,
            f"system-retry:{analysis.attachment_id}",
            "图纸需要重新识别",
            "本次图纸解析失败或格式暂不支持，请重新识别；连续失败后再转人工。",
            priority=90,
            owner_action_required=False,
            refs=tuple(
                dict.fromkeys(
                    ref
                    for item in analysis.review_items
                    for ref in item.evidence_refs
                )
            ),
        )

    hidden_review_ids = tuple(
        item.id
        for analysis in case.drawing_analyses
        for item in analysis.review_items
        if item.id not in case.open_quote_review_ids
        and item.affected_field
        in {"drawing_number", "revision", "scale", "technical_note"}
    )
    if hidden_review_ids:
        add(
            ManualWorkType.HIDDEN,
            "hidden:drawing-low-value",
            "低价值图纸信息",
            f"已隐藏 {len(hidden_review_ids)} 项不影响当前报价的图框或普通备注。",
            priority=0,
            owner_action_required=False,
            state=ManualWorkState.HIDDEN,
            refs=tuple(f"drawing-review:{item_id}" for item_id in hidden_review_ids),
        )

    effective_owner_review_ids = (
        case.open_quote_review_ids
        if owner_review_ids is None
        else owner_review_ids
    )
    if effective_owner_review_ids:
        review_items_by_id = {
            review_item.id: review_item
            for analysis in case.drawing_analyses
            for review_item in analysis.review_items
        }
        for review_id in effective_owner_review_ids:
            review_item = review_items_by_id.get(review_id)
            if review_item is None:
                add(
                    ManualWorkType.QUOTE_BLOCKER,
                    f"quote-blocker:drawing-review:{review_id}",
                    "报价关键图纸项尚未解决",
                    "该图纸复核项会影响报价，需确认后再继续。",
                    priority=100,
                    owner_action_required=True,
                    refs=(f"drawing-review:{review_id}",),
                )
                continue
            affected_field = review_item.affected_field or review_item.code
            raw_candidate_values = tuple(
                dict.fromkeys(candidate.value for candidate in review_item.candidates)
            )
            candidate_values = (
                normalized_thread_candidate_values(raw_candidate_values)
                if affected_field == "thread"
                else raw_candidate_values
            )
            subject_refs = tuple(
                dict.fromkeys(
                    candidate.subject_ref
                    for candidate in review_item.candidates
                    if candidate.subject_ref is not None
                )
            )
            detail = (
                f"{affected_field}：{' / '.join(candidate_values)}"
                if candidate_values
                else f"{affected_field} 尚无可安全采用的候选值。"
            )
            refs = tuple(
                dict.fromkeys(
                    (
                        f"drawing-review:{review_id}",
                        *review_item.evidence_refs,
                        *(
                            evidence.ref
                            for candidate in review_item.candidates
                            for evidence in candidate.evidence
                        ),
                    )
                )
            )
            add(
                ManualWorkType.QUOTE_BLOCKER,
                f"quote-blocker:drawing-review:{review_id}",
                "报价关键图纸项待确认",
                detail,
                priority=100,
                owner_action_required=True,
                refs=refs,
                affected_field=affected_field,
                candidate_values=candidate_values,
                subject_ref=subject_refs[0] if len(subject_refs) == 1 else None,
            )
    elif (
        quote_status is QuoteAnalysisStatus.MANUAL_REQUIRED
        and not (failed_analyses and retry_allowed)
    ):
        add(
            ManualWorkType.QUOTE_BLOCKER,
            "quote-blocker:drawing-analysis",
            "图纸分析异常阻塞报价",
            "关键图纸事实尚未形成可靠结论，请先重新识别或转内部工程复核。",
            priority=100,
            owner_action_required=True,
        )
    elif quote_status is QuoteAnalysisStatus.FORMAL_BLOCKED and missing_inputs:
        add(
            ManualWorkType.QUOTE_BLOCKER,
            "quote-blocker:customer-input",
            "报价条件尚未齐全",
            "等待客户补充：" + "、".join(missing_inputs[:3]),
            priority=100,
            owner_action_required=False,
        )

    return tuple(sorted(items, key=lambda item: (-item.priority, item.key)))


_WEIGHT_UNIT = re.compile(r"(?<![a-z])(?:kg|g)(?![a-z])|千克|公斤|克", re.IGNORECASE)
_DRAWING_UNIT = re.compile(
    r"(?<![a-z])(?:mm|millimet(?:er|re)s?|in(?:ch(?:es)?)?)(?![a-z])|毫米|英寸",
    re.IGNORECASE,
)
_DRAWING_UNIT_REVIEW_CODES = frozenset(
    {
        "drawing_unit_not_declared",
        "declared_unit",
        "cad_unit",
    }
)
_VOLUMETRIC_MODEL_NOTE = re.compile(
    r"未注.{0,6}(?:尺寸|公差).{0,12}(?:3d|模型)|"
    r"not indicated sizes.{0,40}(?:volumetric|3d).{0,12}model",
    re.IGNORECASE,
)
_COMPANION_MODEL_FILENAME = re.compile(r"\.(?:step|stp)$", re.IGNORECASE)
_MODEL_OVERALL_SIZE = re.compile(
    r"^overall size\s*\|\s*"
    r"(?P<first>\d+(?:[.,]\d+)?)\s*[x×X*]\s*"
    r"(?P<second>\d+(?:[.,]\d+)?)"
    r"(?:\s*[x×X*]\s*(?P<third>\d+(?:[.,]\d+)?))?"
    r"\s*(?P<unit>mm|inch|in)$",
    re.IGNORECASE,
)
_MODEL_DIMENSION_CLUSTER_NOMINAL = re.compile(
    r"dimension\s+text\s+cluster\s*\|\s*nominal\s+"
    r"(?:[Ø⌀R]\s*)?(?P<value>\d+(?:[.,]\d+)?)",
    re.IGNORECASE,
)


def _drawing_customer_clarifications(
    case: InquiryCaseSnapshot,
) -> tuple[_CustomerClarification, ...]:
    """Route only customer-answerable drawing uncertainty into the conversation.

    Engineering interpretation stays in ``internal_reviews`` and parser failures
    stay in ``system_retry``. This bounded registry prevents every low-confidence
    OCR observation from becoming a customer question.
    """

    clarifications: list[_CustomerClarification] = []
    known_weight_unit = any(
        field.value is not None
        and field.field == "weight_unit"
        and field.status
        in {InquiryFieldStatus.OBSERVED, InquiryFieldStatus.CONFIRMED}
        and _WEIGHT_UNIT.search(field.value)
        for field in case.fields
    )
    uncertain_weights = tuple(
        field
        for field in case.fields
        if field.value is not None
        and field.source is InquiryFieldSource.DRAWING
        and (
            field.field == "weight"
            or field.observation_kind == "weight"
        )
        and field.status is InquiryFieldStatus.UNCERTAIN
        and _WEIGHT_UNIT.search(field.value) is None
        and re.search(r"\d", field.value)
    )
    if uncertain_weights and not known_weight_unit:
        values = tuple(
            dict.fromkeys((field.value or "").strip() for field in uncertain_weights)
        )
        refs = _refs(uncertain_weights)
        value_text = " / ".join(values[:3])
        size_hypothesis = _model_size_hypothesis(case)
        guess = _weight_unit_guess(
            values=values,
            material_values=_values(case.fields, field="material"),
            size_hypothesis=size_hypothesis,
        )
        if guess == "g":
            question = (
                f"图纸上重量为 {value_text}。模型结合已识别尺寸"
                f"（{size_hypothesis.label}）判断单位更可能是 g（克）。"
                "请选择：A. 确认按 g；B. 改为 kg。"
            )
        elif guess == "kg":
            question = (
                f"图纸上重量为 {value_text}。模型结合已识别尺寸"
                f"（{size_hypothesis.label}）判断单位更可能是 kg（千克）。"
                "请选择：A. 确认按 kg；B. 改为 g。"
            )
        else:
            question = (
                f"图纸上重量为 {value_text}，现有尺寸信息不足以可靠排除单位。"
                "请选择：A. g（克）；B. kg（千克）。"
            )
        guess_refs = size_hypothesis.evidence_refs if guess is not None else ()
        identity = sha256(
            "\x1f".join((*values, *refs)).encode("utf-8")
        ).hexdigest()[:16]
        clarifications.append(
            _CustomerClarification(
                key=f"drawing-weight-unit:{identity}",
                missing_input="重量单位",
                question=question,
                affected_field="weight_unit",
                candidate_values=("g", "kg"),
                evidence_refs=tuple(dict.fromkeys((*refs, *guess_refs))),
                subject_ref=_single_subject_ref(uncertain_weights),
                suggested_value=guess,
            )
        )

    known_drawing_unit = any(
        field.value is not None
        and field.field in {"drawing_unit", "declared_unit", "cad_unit"}
        and field.status
        in {InquiryFieldStatus.OBSERVED, InquiryFieldStatus.CONFIRMED}
        and _DRAWING_UNIT.search(field.value)
        for field in case.fields
    )
    open_review_ids = set(case.open_quote_review_ids)
    unit_reviews = tuple(
        review
        for analysis in case.drawing_analyses
        for review in analysis.review_items
        if review.id in open_review_ids
        and (
            review.code in _DRAWING_UNIT_REVIEW_CODES
            or review.affected_field in _DRAWING_UNIT_REVIEW_CODES
        )
        and review.review_type.value == "uncertain"
    )
    if unit_reviews and not known_drawing_unit:
        refs = tuple(
            dict.fromkeys(
                ref
                for review in unit_reviews
                for ref in (
                    *review.evidence_refs,
                    *(
                        evidence.ref
                        for candidate in review.candidates
                        for evidence in candidate.evidence
                    ),
                )
            )
        )
        identity = sha256(
            "\x1f".join((*sorted(review.id for review in unit_reviews), *refs)).encode(
                "utf-8"
            )
        ).hexdigest()[:16]
        size_hypothesis = _model_size_hypothesis(case)
        inferred_unit = (
            size_hypothesis.unit
            if size_hypothesis.unit in {"mm", "inch"}
            else None
        )
        if inferred_unit == "mm":
            question = (
                f"模型结合已识别尺寸（{size_hypothesis.label}）"
                "判断图纸单位更可能是 mm。"
                "请选择：A. 确认按 mm；B. 改为 inch。"
            )
        elif inferred_unit == "inch":
            question = (
                f"模型结合已识别尺寸（{size_hypothesis.label}）"
                "判断图纸单位更可能是 inch。"
                "请选择：A. 确认按 inch；B. 改为 mm。"
            )
        else:
            question = (
                "图纸未明确标注尺寸单位，现有尺寸信息不足以可靠排除单位。"
                "请选择：A. mm；B. inch。"
            )
        clarifications.append(
            _CustomerClarification(
                key=f"drawing-dimension-unit:{identity}",
                missing_input="图纸尺寸单位",
                question=question,
                affected_field="drawing_unit",
                candidate_values=("mm", "inch"),
                evidence_refs=tuple(
                    dict.fromkeys((*refs, *size_hypothesis.evidence_refs))
                ),
                source_review_ids=tuple(
                    sorted(review.id for review in unit_reviews)
                ),
                suggested_value=inferred_unit,
            )
        )

    thread_reviews = tuple(
        review
        for analysis in case.drawing_analyses
        for review in analysis.review_items
        if review.id in open_review_ids
        and review.affected_field == "thread"
        and review.review_type.value == "uncertain"
    )
    if thread_reviews:
        values = normalized_thread_candidate_values(
            tuple(
                candidate.value.strip()
                for review in thread_reviews
                for candidate in review.candidates
                if candidate.value.strip()
            )
        )
        refs = tuple(
            dict.fromkeys(
                ref
                for review in thread_reviews
                for ref in (
                    *review.evidence_refs,
                    *(
                        evidence.ref
                        for candidate in review.candidates
                        for evidence in candidate.evidence
                    ),
                )
            )
        )
        identity = sha256(
            "\x1f".join((*sorted(review.id for review in thread_reviews), *refs)).encode(
                "utf-8"
            )
        ).hexdigest()[:16]
        label = " / ".join(values[:3]) or "规格"
        clarifications.append(
            _CustomerClarification(
                key=f"drawing-thread-spec:{identity}",
                missing_input="螺纹深度或牙底尺寸",
                question=(
                    f"图纸上螺纹（{label}）的深度或牙底尺寸无法唯一确定，"
                    "请确认数值或提供 STEP 模型。"
                ),
                affected_field="thread",
                candidate_values=values,
                evidence_refs=refs,
                source_review_ids=tuple(
                    sorted(review.id for review in thread_reviews)
                ),
            )
        )

    needs_3d_model = any(
        code == "drawing_requires_3d_model"
        for analysis in case.drawing_analyses
        for code in analysis.blocker_codes
    ) or any(
        _VOLUMETRIC_MODEL_NOTE.search(fact.value) is not None
        for analysis in case.drawing_analyses
        for fact in analysis.facts
        if fact.kind == "technical_note"
    )
    has_companion_model = any(
        _COMPANION_MODEL_FILENAME.search(attachment.filename) is not None
        for attachment in case.attachments
    )
    if needs_3d_model and not has_companion_model:
        model_refs = tuple(
            dict.fromkeys(
                fact.evidence_ref
                for analysis in case.drawing_analyses
                for fact in analysis.facts
                if fact.kind == "technical_note"
                and _VOLUMETRIC_MODEL_NOTE.search(fact.value) is not None
            )
        )
        clarifications.append(
            _CustomerClarification(
                key="drawing-needs-3d-model",
                missing_input="3D模型",
                question="请上传 STEP 格式 3D 模型，未注尺寸将按模型制作。",
                affected_field="drawing_3d_model",
                evidence_refs=model_refs,
            )
        )

    return tuple(clarifications)


@dataclass(frozen=True, slots=True)
class _ModelSizeHypothesis:
    label: str | None = None
    dimensions_mm: tuple[float, ...] = ()
    unit: str | None = None
    evidence_refs: tuple[str, ...] = ()


def _model_size_hypothesis(case: InquiryCaseSnapshot) -> _ModelSizeHypothesis:
    """Read a bounded size hypothesis from model-produced drawing observations."""

    dimension_clusters: list[tuple[float, tuple[str, ...]]] = []
    for field in case.fields:
        if (
            field.value is None
            or field.source is not InquiryFieldSource.DRAWING
            or field.observation_kind != "unresolved_annotation"
        ):
            continue
        match = _MODEL_OVERALL_SIZE.fullmatch(field.value.strip())
        if match is None:
            dimension_clusters.extend(
                (
                    float(cluster.group("value").replace(",", ".")),
                    field.evidence_refs,
                )
                for cluster in _MODEL_DIMENSION_CLUSTER_NOMINAL.finditer(
                    field.value
                )
            )
            continue
        unit = match.group("unit").casefold()
        values = tuple(
            float(value.replace(",", "."))
            for value in (
                match.group("first"),
                match.group("second"),
                match.group("third"),
            )
            if value is not None
        )
        millimetres = (
            tuple(value * 25.4 for value in values)
            if unit in {"inch", "in"}
            else values
        )
        display_unit = "inch" if unit in {"inch", "in"} else "mm"
        label = f"{' × '.join(f'{value:g}' for value in values)} {display_unit}"
        return _ModelSizeHypothesis(
            label=label,
            dimensions_mm=millimetres,
            unit=display_unit,
            evidence_refs=field.evidence_refs,
        )
    if dimension_clusters:
        maximum = max(value for value, _ in dimension_clusters)
        evidence_refs = tuple(
            dict.fromkeys(
                ref
                for _, refs in dimension_clusters
                for ref in refs
            )
        )
        return _ModelSizeHypothesis(
            label=f"最大标注约 {maximum:g}，按 mm 理解",
            dimensions_mm=(maximum, maximum, maximum),
            unit="mm",
            evidence_refs=evidence_refs,
        )
    return _ModelSizeHypothesis()


def _weight_unit_guess(
    *,
    values: tuple[str, ...],
    material_values: tuple[str, ...],
    size_hypothesis: _ModelSizeHypothesis,
) -> str | None:
    """Return a bounded hypothesis only when model-derived size makes one unit implausible."""

    if len(size_hypothesis.dimensions_mm) != 3:
        return None
    numeric = tuple(
        float(match.group().replace(",", "."))
        for value in values
        if (match := re.search(r"\d+(?:[.,]\d+)?", value)) is not None
    )
    if not numeric:
        return None
    material_text = " ".join(material_values).casefold()
    density_g_per_cm3 = (
        2.8
        if re.search(r"al|铝|6061|7075|5052", material_text)
        else 4.6
        if re.search(r"ti|钛", material_text)
        else 8.9
        if re.search(r"cu|铜|黄铜|紫铜", material_text)
        else 7.9
    )
    envelope_kg = (
        density_g_per_cm3
        * size_hypothesis.dimensions_mm[0]
        * size_hypothesis.dimensions_mm[1]
        * size_hypothesis.dimensions_mm[2]
        / 1_000_000
    )
    raw = max(numeric)
    grams_candidate_kg = raw / 1_000
    kilograms_candidate_kg = raw
    upper_bound = envelope_kg * 1.25
    if grams_candidate_kg <= upper_bound < kilograms_candidate_kg:
        return "g"
    if (
        kilograms_candidate_kg <= upper_bound
        and grams_candidate_kg < envelope_kg * 0.0001
    ):
        return "kg"
    return None


def _single_subject_ref(
    fields: Iterable[InquiryFieldSnapshot],
) -> str | None:
    refs = tuple(
        dict.fromkeys(
            field.subject_ref for field in fields if field.subject_ref is not None
        )
    )
    return refs[0] if len(refs) == 1 else None


def _values(
    fields: tuple[InquiryFieldSnapshot, ...],
    *,
    field: str | None = None,
    kind: str | None = None,
    fallback_field: str | None = None,
) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            item.value
            for item in fields
            if item.value is not None
            and (
                (field is not None and item.field == field)
                or (kind is not None and item.observation_kind == kind)
                or (fallback_field is not None and item.field == fallback_field)
            )
        )
    )


def _refs(fields: Iterable[InquiryFieldSnapshot]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(ref for field in fields for ref in field.evidence_refs))


def _matching_fields(
    fields: tuple[InquiryFieldSnapshot, ...],
    *names: str,
) -> tuple[InquiryFieldSnapshot, ...]:
    return tuple(
        item
        for item in fields
        if item.field in names or item.observation_kind in names
    )


def _process_route(
    *,
    material: tuple[str, ...],
    threads: tuple[str, ...],
    surfaces: tuple[str, ...],
    notes: tuple[str, ...],
    fields: tuple[InquiryFieldSnapshot, ...],
) -> tuple[ManufacturingProcessStep, ...]:
    result: list[ManufacturingProcessStep] = []
    material_refs = _refs(_matching_fields(fields, "material"))
    result.append(
        ManufacturingProcessStep(
            key="blank_preparation",
            label="毛坯准备",
            basis=(f"按{'、'.join(material)}选料" if material else "材料待确认"),
            evidence_refs=material_refs,
        )
    )
    thread_refs = _refs(_matching_fields(fields, "thread"))
    large_thread = any(
        int(match.group(1)) >= 20
        for value in threads
        for match in re.finditer(r"M\s*(\d+)", value, re.IGNORECASE)
    )
    if large_thread or any(item.observation_kind == "dimensional_tolerance" for item in fields):
        result.append(
            ManufacturingProcessStep(
                key="cnc_turning",
                label="CNC车削",
                basis="大直径螺纹或回转尺寸表明需先完成同轴基准与轮廓",
                evidence_refs=thread_refs,
            )
        )
    note_text = "；".join(notes)
    if re.search(r"槽|窗口|周向|侧孔|\bslot\b|\bwindow\b", note_text, re.I):
        result.append(
            ManufacturingProcessStep(
                key="cnc_milling",
                label="CNC铣削",
                basis="图纸包含非回转槽孔或周向结构",
                evidence_refs=_refs(_matching_fields(fields, "technical_note")),
            )
        )
    if threads:
        result.append(
            ManufacturingProcessStep(
                key="thread_machining",
                label="螺纹加工",
                basis=f"识别到 {len(threads)} 个螺纹规格/特征",
                evidence_refs=thread_refs,
            )
        )
    result.append(
        ManufacturingProcessStep(
            key="deburring",
            label="去毛刺与清洗",
            basis="螺纹和表面处理前的通用工序",
            evidence_refs=thread_refs,
        )
    )
    if surfaces:
        result.append(
            ManufacturingProcessStep(
                key="surface_finishing",
                label="表面处理",
                basis="；".join(surfaces),
                evidence_refs=_refs(_matching_fields(fields, "surface_treatment")),
            )
        )
    result.append(
        ManufacturingProcessStep(
            key="inspection",
            label="关键尺寸与外观检验",
            basis="报价前需覆盖螺纹、关键公差和表面要求",
            evidence_refs=_refs(_matching_fields(fields, "tolerance", "thread")),
        )
    )
    return tuple(result)


def _cost_drivers(
    *,
    material: tuple[str, ...],
    threads: tuple[str, ...],
    surfaces: tuple[str, ...],
    tolerances: tuple[InquiryFieldSnapshot, ...],
    deliveries: tuple[str, ...],
    fields: tuple[InquiryFieldSnapshot, ...],
) -> tuple[ManufacturingCostDriver, ...]:
    drivers = [
        ManufacturingCostDriver(
            key="material",
            label="材料与毛坯",
            reason=(
                f"材料为{'、'.join(material)}，仍需按成品包络核算毛坯"
                if material
                else "材料和毛坯尺寸待确认"
            ),
            impact="medium",
            evidence_refs=_refs(_matching_fields(fields, "material")),
        ),
        ManufacturingCostDriver(
            key="machine_time",
            label="车铣机时与装夹",
            reason="回转轮廓、螺纹及可能的多面特征决定主要加工工时",
            impact="high",
            evidence_refs=_refs(_matching_fields(fields, "thread", "dimensional_tolerance")),
        ),
    ]
    if threads:
        drivers.append(
            ManufacturingCostDriver(
                key="threads",
                label="特殊及细牙螺纹",
                reason=f"共识别 {len(threads)} 个规格/特征，涉及刀具、量规和试切",
                impact="high",
                evidence_refs=_refs(_matching_fields(fields, "thread")),
            )
        )
    if surfaces:
        drivers.append(
            ManufacturingCostDriver(
                key="surface_treatment",
                label="表面处理外发与保护",
                reason="；".join(surfaces),
                impact="medium",
                evidence_refs=_refs(_matching_fields(fields, "surface_treatment")),
            )
        )
    drivers.append(
        ManufacturingCostDriver(
            key="quality",
            label="检测与质量控制",
            reason=("关键公差需增加过程检测和终检" if tolerances else "需完成常规尺寸和外观检验"),
            impact="high" if _tightest_tolerance(tolerances) is not None else "medium",
            evidence_refs=_refs(tolerances),
        )
    )
    if deliveries:
        drivers.append(
            ManufacturingCostDriver(
                key="delivery_capacity",
                label="交期与产能",
                reason=(
                    f"目标交期为{'、'.join(deliveries)}，需结合材料采购、机台负载和"
                    "外协周期确认是否产生加急或外协成本"
                ),
                impact="medium",
                evidence_refs=_refs(
                    _matching_fields(fields, "requested_delivery_date")
                ),
            )
        )
    return tuple(drivers)


def _risks(
    *,
    threads: tuple[str, ...],
    anodized: bool,
    tolerances: tuple[InquiryFieldSnapshot, ...],
    notes: str,
    fields: tuple[InquiryFieldSnapshot, ...],
) -> tuple[ManufacturingRisk, ...]:
    result: list[ManufacturingRisk] = []
    thread_text = "；".join(threads)
    thread_refs = _refs(_matching_fields(fields, "thread"))
    if anodized and threads:
        result.append(
            ManufacturingRisk(
                key="thread_coating_allowance",
                title="阳极后螺纹配合可能变紧",
                why_important="硬质阳极膜会改变牙型有效尺寸，细牙螺纹尤为敏感。",
                impact="报价与生产",
                handling="工程复核预留量、遮蔽范围和阳极后量规验收方式。",
                severity="high" if re.search(r"[x×*]\s*0[.,]5", thread_text) else "medium",
                evidence_refs=thread_refs,
            )
        )
    if re.search(r"\(\s*P\s*\d", thread_text, re.I):
        result.append(
            ManufacturingRisk(
                key="special_thread_definition",
                title="特殊螺纹定义需要工程复核",
                why_important="括号节距写法可能对应多线螺纹，刀具、程序和检测口径不同。",
                impact="报价与质量",
                handling="按图纸局部证据确认导程、螺距、公差带和量规。",
                severity="high",
                evidence_refs=thread_refs,
            )
        )
    tightest = _tightest_tolerance(tolerances)
    if tightest is not None and tightest <= 0.05:
        result.append(
            ManufacturingRisk(
                key="tight_tolerance_capability",
                title="关键公差影响装夹和检测",
                why_important=f"识别到 {tightest:g} mm 级要求，普通一次装夹和抽检可能不足。",
                impact="报价与质量",
                handling="确认基准、装夹次数、测量方法和必要检具。",
                severity="high",
                evidence_refs=_refs(tolerances),
            )
        )
    if re.search(r"不允许.*(?:接触|痕)|contact spots? are not allowed", notes, re.I):
        result.append(
            ManufacturingRisk(
                key="appearance_protection",
                title="外观面不允许接触痕",
                why_important="阳极挂点、周转和包装都可能在外观面留下痕迹。",
                impact="生产与质量",
                handling="报价前确定非外观挂点，并计入保护和全检成本。",
                severity="medium",
                evidence_refs=_refs(_matching_fields(fields, "technical_note")),
            )
        )
    return tuple(result)


def _tightest_tolerance(fields: Iterable[InquiryFieldSnapshot]) -> float | None:
    values = [
        float(match.group(1).replace(",", "."))
        for field in fields
        for match in re.finditer(r"(?:±|度|差|tolerance)?\s*(0[.,]\d+)", field.value or "", re.I)
    ]
    return min(values) if values else None


def _question_for(item: str) -> str | None:
    return {
        "STEP模型": "请提供与当前图纸版本一致的 STEP 模型。",
        "硬质阳极膜厚": "请确认硬质阳极的膜厚要求。",
        "数量": "请告知本次询价数量。",
        "期望交期": "请告知期望交期。",
        "材料要求": "请确认材料牌号和状态。",
        "表面处理": "请确认表面处理要求。",
        "关键公差": "请确认关键尺寸和公差要求。",
        "零件名称或用途": "请补充零件名称或用途。",
    }.get(item)


def recommended_reply_for_customer_questions(
    *,
    quote_status: QuoteAnalysisStatus,
    questions: tuple[str, ...],
    has_internal_reviews: bool,
) -> str:
    if questions:
        reply = "图纸分析已完成。为了继续核价，" + "".join(questions)
        if quote_status is QuoteAnalysisStatus.MANUAL_REQUIRED or has_internal_reviews:
            reply += "其余关键加工要求我们会在内部复核。"
        return reply
    if quote_status is QuoteAnalysisStatus.MANUAL_REQUIRED:
        return "图纸分析已完成，但有关键内容需要工程人员复核，我们确认后尽快回复您。"
    if has_internal_reviews:
        return "图纸分析已完成，我们正在复核关键加工和检测要求，完成后尽快回复您。"
    return "资料已基本齐全，我们正在进行核价，完成后尽快回复您。"


def next_customer_question_reply(
    *,
    work_items: tuple[ManualWorkItem, ...],
    sent_question_keys: frozenset[str],
    quote_status: QuoteAnalysisStatus,
    has_internal_reviews: bool,
    batch_size: int = 2,
) -> tuple[str | None, tuple[str, ...]]:
    """Select and compose the next bounded batch of unsent customer questions."""

    if batch_size < 1:
        raise ValueError("customer question batch size must be positive")
    selected = tuple(
        item
        for item in work_items
        if item.work_type is ManualWorkType.CUSTOMER_QUESTION
        and item.state is ManualWorkState.OPEN
        and item.key not in sent_question_keys
    )[:batch_size]
    if not selected:
        return None, ()
    return (
        recommended_reply_for_customer_questions(
            quote_status=quote_status,
            questions=tuple(item.detail for item in selected),
            has_internal_reviews=has_internal_reviews,
        ),
        tuple(item.key for item in selected),
    )
