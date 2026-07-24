"""Deterministic manufacturing-analysis deep module.

This first version deliberately produces no prices.  It turns bounded inquiry
facts into a quote-readiness brief and exposes evidence for every important
judgment; factory-specific rates and controlled RAG remain replaceable inputs.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from datetime import datetime
from hashlib import sha256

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


class ManufacturingAnalysisModule:
    module_version = "manufacturing-analysis-rules-v1"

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
        combined_threads = "；".join(threads)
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
        missing_inputs = list(dict.fromkeys(missing_inputs))

        internal_reviews: list[str] = []
        if re.search(r"M\s*42\s*[x×*]\s*4\s*\(\s*P\s*1", combined_threads, re.I):
            internal_reviews.append("确认 M42×4(P1) 的螺纹定义、刀具与检测方式")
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

        questions: list[str] = []
        for item in missing_inputs:
            question = _question_for(item)
            if question is not None:
                questions.append(question)
        customer_questions = tuple(questions)
        has_material = bool(material)
        has_quantity = any(
            field.field == "quantity" and field.value for field in active
        ) or quantity_in_latest_message
        # Review blockers are effective/versioned in the case snapshot. Raw
        # report blocker codes remain immutable after an owner resolves them,
        # so consulting them here would keep a completed review blocked forever.
        has_hard_blocker = bool(case.open_quote_review_ids) or any(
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
        recommended_reply = _recommended_reply(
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
            )
        )

    for index, question in enumerate(customer_questions):
        add(
            ManualWorkType.CUSTOMER_QUESTION,
            f"customer-question:{index}",
            "向客户补充确认",
            question,
            priority=70 - index,
            owner_action_required=False,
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
    for analysis in failed_analyses:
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

    if case.open_quote_review_ids:
        review_items_by_id = {
            review_item.id: review_item
            for analysis in case.drawing_analyses
            for review_item in analysis.review_items
        }
        for review_id in case.open_quote_review_ids:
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
            candidate_values = tuple(
                dict.fromkeys(candidate.value for candidate in review_item.candidates)
            )
            subject_refs = tuple(
                dict.fromkeys(
                    candidate.subject_ref
                    for candidate in review_item.candidates
                    if candidate.subject_ref is not None
                )
            )
            affected_field = review_item.affected_field or review_item.code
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
    elif quote_status is QuoteAnalysisStatus.MANUAL_REQUIRED:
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


def _recommended_reply(
    *,
    quote_status: QuoteAnalysisStatus,
    questions: tuple[str, ...],
    has_internal_reviews: bool,
) -> str:
    if quote_status is QuoteAnalysisStatus.MANUAL_REQUIRED:
        return "图纸分析已完成，但有关键内容需要工程人员复核，我们确认后尽快回复您。"
    if questions:
        return "图纸分析已完成。为了继续核价，" + "".join(questions)
    if has_internal_reviews:
        return "图纸分析已完成，我们正在复核关键加工和检测要求，完成后尽快回复您。"
    return "资料已基本齐全，我们正在进行核价，完成后尽快回复您。"
