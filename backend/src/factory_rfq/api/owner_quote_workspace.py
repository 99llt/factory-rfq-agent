"""Inquiry-level owner quote workspace projected from persisted analysis."""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256

from factory_rfq.drawing.part_summary import PartSummaryCard
from factory_rfq.manufacturing import (
    ManualWorkItem,
    ManualWorkState,
    ManualWorkType,
    ManufacturingAnalysisSnapshot,
    QuoteAnalysisStatus,
)


@dataclass(frozen=True, slots=True, order=True)
class QuoteIssueKey:
    """Stable identity for one normalized quote-affecting issue."""

    value: str

    @classmethod
    def from_parts(
        cls,
        *,
        field: str,
        candidate_values: tuple[str, ...] = (),
        subject_ref: str | None = None,
        impact_code: str,
    ) -> QuoteIssueKey:
        normalized_field = _normalized_text(field)
        normalized_impact = _normalized_text(impact_code)
        if not normalized_field or not normalized_impact:
            raise ValueError("quote issue field and impact code must not be empty")
        payload = {
            "field": normalized_field,
            "candidate_values": sorted(
                {_normalized_text(value) for value in candidate_values if value.strip()}
            ),
            "subject_ref": _normalized_text(subject_ref or ""),
            "impact_code": normalized_impact,
        }
        digest = sha256(
            json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        return cls(value=f"quote-issue:{digest}")

    def __str__(self) -> str:
        return self.value


class CostDataCompleteness(StrEnum):
    NONE = "none"
    PARTIAL = "partial"
    COMPLETE = "complete"


class WorkspaceFreshness(StrEnum):
    FRESH = "fresh"
    RECOMPUTING = "recomputing"
    STALE = "stale"


@dataclass(frozen=True, slots=True)
class WorkspaceProjectionState:
    """Current input identity supplied by the caller without performing I/O."""

    current_case_fingerprint: str | None = None
    recomputing: bool = False
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class QuoteEstimate:
    """Persisted, server-calculated quote values available to the read module."""

    case_fingerprint: str
    quantity: int | None = None
    currency: str = "CNY"
    suggested_unit_price: float | None = None
    suggested_total_price: float | None = None
    target_margin_rate: float | None = None
    expected_margin_rate: float | None = None
    cost_data_completeness: CostDataCompleteness = CostDataCompleteness.NONE
    requested_delivery: str | None = None
    delivery_impact: str | None = None

    def __post_init__(self) -> None:
        if self.quantity is not None and self.quantity < 1:
            raise ValueError("quote estimate quantity must be positive")
        if not self.currency.strip():
            raise ValueError("quote estimate currency must not be empty")


@dataclass(frozen=True, slots=True)
class OwnerQuoteCostDriver:
    issue_key: QuoteIssueKey
    source_key: str
    label: str
    reason: str
    impact: str
    evidence_refs: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class OwnerQuoteRisk:
    issue_key: QuoteIssueKey
    source_key: str
    title: str
    why_important: str
    impact: str
    handling: str
    severity: str
    evidence_refs: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class OwnerQuoteIssue:
    issue_key: QuoteIssueKey
    source_key: str
    title: str
    detail: str
    priority: int
    evidence_refs: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TechnicalTraceSummary:
    available: bool
    counts: tuple[tuple[str, int], ...]


@dataclass(frozen=True, slots=True)
class OwnerQuoteWorkspace:
    analysis_id: str
    conversation_id: str
    inquiry_id: str | None
    case_fingerprint: str
    freshness: WorkspaceFreshness
    freshness_reason: str | None
    quote_status: QuoteAnalysisStatus
    quantity: int | None
    requested_delivery: str | None
    currency: str
    suggested_unit_price: float | None
    suggested_total_price: float | None
    target_margin_rate: float | None
    expected_margin_rate: float | None
    cost_data_completeness: CostDataCompleteness
    part_summary: PartSummaryCard | None
    process_summary: str
    delivery_impact: str
    core_conclusions: tuple[str, ...]
    missing_inputs: tuple[str, ...]
    cost_drivers: tuple[OwnerQuoteCostDriver, ...]
    risks: tuple[OwnerQuoteRisk, ...]
    quote_blockers: tuple[OwnerQuoteIssue, ...]
    customer_questions: tuple[OwnerQuoteIssue, ...]
    internal_reviews: tuple[OwnerQuoteIssue, ...]
    next_actions: tuple[OwnerQuoteIssue, ...]
    recommended_reply: str
    technical_trace: TechnicalTraceSummary
    can_send_recommended_reply: bool
    can_generate_quote: bool
    can_approve_quote: bool


def project_owner_quote_workspace(
    analysis: ManufacturingAnalysisSnapshot,
    quote_estimate: QuoteEstimate | None = None,
    *,
    part_summary: PartSummaryCard | None = None,
    state: WorkspaceProjectionState | None = None,
) -> OwnerQuoteWorkspace:
    """Project the persisted manufacturing result without doing any I/O."""

    freshness, freshness_reason = _workspace_freshness(
        analysis=analysis,
        quote_estimate=quote_estimate,
        state=state,
    )
    quote_blockers = _quote_blockers(analysis)
    customer_questions = _text_issues(
        analysis.customer_questions,
        title="向客户确认",
        impact_code=ManualWorkType.CUSTOMER_QUESTION.value,
        starting_priority=70,
    )
    internal_reviews = _text_issues(
        analysis.internal_reviews,
        title="内部工程复核",
        impact_code=ManualWorkType.INTERNAL_ENGINEERING.value,
        starting_priority=80,
    )
    trusted_quote = (
        quote_estimate
        if quote_estimate is not None
        and quote_estimate.cost_data_completeness is CostDataCompleteness.COMPLETE
        and quote_estimate.case_fingerprint == analysis.case_fingerprint
        and freshness is WorkspaceFreshness.FRESH
        else None
    )
    reliable_costs = trusted_quote is not None
    quote_actions_allowed = (
        freshness is WorkspaceFreshness.FRESH
        and reliable_costs
        and analysis.quote_status is QuoteAnalysisStatus.FORMAL_READY
        and not quote_blockers
    )
    return OwnerQuoteWorkspace(
        analysis_id=analysis.id,
        conversation_id=analysis.conversation_id,
        inquiry_id=analysis.inquiry_id,
        case_fingerprint=analysis.case_fingerprint,
        freshness=freshness,
        freshness_reason=freshness_reason,
        quote_status=analysis.quote_status,
        quantity=quote_estimate.quantity if quote_estimate is not None else None,
        requested_delivery=(
            quote_estimate.requested_delivery if quote_estimate is not None else None
        ),
        currency=quote_estimate.currency if quote_estimate is not None else "CNY",
        suggested_unit_price=(trusted_quote.suggested_unit_price if trusted_quote else None),
        suggested_total_price=(trusted_quote.suggested_total_price if trusted_quote else None),
        target_margin_rate=(trusted_quote.target_margin_rate if trusted_quote else None),
        expected_margin_rate=(trusted_quote.expected_margin_rate if trusted_quote else None),
        cost_data_completeness=(
            quote_estimate.cost_data_completeness
            if quote_estimate is not None
            else CostDataCompleteness.NONE
        ),
        part_summary=part_summary,
        process_summary=" → ".join(step.label for step in analysis.process_route),
        delivery_impact=_delivery_impact(analysis, quote_estimate),
        core_conclusions=analysis.core_conclusions,
        missing_inputs=analysis.missing_inputs,
        cost_drivers=_cost_drivers(analysis),
        risks=_risks(analysis),
        quote_blockers=quote_blockers,
        customer_questions=customer_questions,
        internal_reviews=internal_reviews,
        next_actions=_merge_issues((*customer_questions, *internal_reviews)),
        recommended_reply=analysis.recommended_reply,
        technical_trace=_technical_trace(analysis),
        can_send_recommended_reply=freshness is WorkspaceFreshness.FRESH,
        can_generate_quote=quote_actions_allowed,
        can_approve_quote=quote_actions_allowed,
    )


def _normalized_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    normalized = normalized.replace("×", "x").replace("*", "x")
    return re.sub(r"\s+", " ", normalized).strip()


def _impact_rank(value: str) -> int:
    return {
        "critical": 4,
        "blocker": 4,
        "high": 3,
        "medium": 2,
        "warning": 2,
        "low": 1,
    }.get(_normalized_text(value), 0)


def _text_issues(
    values: tuple[str, ...],
    *,
    title: str,
    impact_code: str,
    starting_priority: int,
) -> tuple[OwnerQuoteIssue, ...]:
    return _merge_issues(
        tuple(
            OwnerQuoteIssue(
                issue_key=QuoteIssueKey.from_parts(
                    field=title,
                    candidate_values=(value,),
                    impact_code=impact_code,
                ),
                source_key=f"{impact_code}:{index}",
                title=title,
                detail=value,
                priority=max(0, starting_priority - index),
                evidence_refs=(),
            )
            for index, value in enumerate(values)
        )
    )


def _quote_blockers(
    analysis: ManufacturingAnalysisSnapshot,
) -> tuple[OwnerQuoteIssue, ...]:
    open_blockers = tuple(
        item
        for item in analysis.manual_work_items
        if item.work_type is ManualWorkType.QUOTE_BLOCKER
        and item.state is ManualWorkState.OPEN
    )
    drawing_blockers = tuple(
        item
        for item in open_blockers
        if item.key.startswith("quote-blocker:drawing-review:")
    )
    direct_blockers = tuple(item for item in open_blockers if item not in drawing_blockers)
    return _merge_issues(
        (
            *_business_drawing_blockers(drawing_blockers),
            *(
            OwnerQuoteIssue(
                issue_key=QuoteIssueKey.from_parts(
                    field=item.affected_field or item.title,
                    candidate_values=(
                        item.candidate_values or (item.detail,)
                    ),
                    subject_ref=item.subject_ref,
                    impact_code=item.work_type.value,
                ),
                source_key=item.key,
                title=item.title,
                detail=item.detail,
                priority=item.priority,
                evidence_refs=item.evidence_refs,
            )
            for item in direct_blockers
            ),
        )
    )


_DRAWING_CUSTOMER_INPUT_LABELS = {
    "drawing_requires_3d_model": "与图纸版本一致的 STEP 模型",
    "drawing_unit_not_declared": "图纸单位",
    "declared_unit": "图纸标注单位",
    "cad_unit": "3D 模型单位",
}

_DRAWING_ENGINEERING_LABELS = {
    "drawing_annotation_requires_visual_review": "关键图纸标注",
    "possible_geometric_tolerance_graphics_require_visual_review": "形位公差",
    "general_tolerance": "一般公差范围",
    "dimensional_tolerance": "关键尺寸公差",
    "geometric_tolerance": "形位公差",
    "unresolved_annotation": "未分类的关键标注",
    "material": "材料牌号或状态",
    "surface_roughness": "关键表面粗糙度",
    "thread": "螺纹位置或规格",
    "surface_treatment": "表面处理范围",
    "heat_treatment": "热处理要求",
    "inspection_requirement": "检验要求",
}


def _business_drawing_blockers(
    items: tuple[ManualWorkItem, ...],
) -> tuple[OwnerQuoteIssue, ...]:
    """Compress technical review rows into at most two owner-readable actions."""

    customer_labels: list[str] = []
    customer_refs: list[str] = []
    customer_priority = 0
    engineering_labels: list[str] = []
    engineering_refs: list[str] = []
    engineering_priority = 0

    for item in items:
        field = _normalized_text(item.affected_field or "")
        customer_label = _DRAWING_CUSTOMER_INPUT_LABELS.get(field)
        if customer_label is not None:
            customer_labels.append(customer_label)
            customer_refs.extend(item.evidence_refs)
            customer_priority = max(customer_priority, item.priority)
            continue
        engineering_labels.append(
            _DRAWING_ENGINEERING_LABELS.get(field, "其他影响核价的图纸要求")
        )
        engineering_refs.extend(item.evidence_refs)
        engineering_priority = max(engineering_priority, item.priority)

    grouped: list[OwnerQuoteIssue] = []
    unique_customer_labels = tuple(dict.fromkeys(customer_labels))
    if unique_customer_labels:
        grouped.append(
            OwnerQuoteIssue(
                issue_key=QuoteIssueKey.from_parts(
                    field="drawing_customer_input",
                    impact_code=ManualWorkType.QUOTE_BLOCKER.value,
                ),
                source_key="quote-blocker:drawing-customer-input",
                title="还缺客户资料",
                detail=(
                    "请客户补充或确认："
                    + "、".join(unique_customer_labels)
                    + "。收到后再继续正式核价。"
                ),
                priority=customer_priority,
                evidence_refs=tuple(dict.fromkeys(customer_refs)),
            )
        )

    unique_engineering_labels = tuple(dict.fromkeys(engineering_labels))
    if unique_engineering_labels:
        grouped.append(
            OwnerQuoteIssue(
                issue_key=QuoteIssueKey.from_parts(
                    field="drawing_engineering_review",
                    impact_code=ManualWorkType.QUOTE_BLOCKER.value,
                ),
                source_key="quote-blocker:drawing-engineering-review",
                title="关键工艺要求待集中复核",
                detail=(
                    "需要工程人员一次确认："
                    + "、".join(unique_engineering_labels)
                    + "。原始标注和证据已放入技术追溯。"
                ),
                priority=engineering_priority,
                evidence_refs=tuple(dict.fromkeys(engineering_refs)),
            )
        )
    return tuple(grouped)


def _cost_drivers(
    analysis: ManufacturingAnalysisSnapshot,
) -> tuple[OwnerQuoteCostDriver, ...]:
    merged: dict[QuoteIssueKey, OwnerQuoteCostDriver] = {}
    for item in analysis.cost_drivers:
        issue_key = QuoteIssueKey.from_parts(
            field=item.key,
            candidate_values=(item.label, item.reason),
            impact_code=item.impact,
        )
        existing = merged.get(issue_key)
        merged[issue_key] = OwnerQuoteCostDriver(
            issue_key=issue_key,
            source_key=min(existing.source_key, item.key) if existing else item.key,
            label=existing.label if existing else item.label,
            reason=existing.reason if existing else item.reason,
            impact=existing.impact if existing else item.impact,
            evidence_refs=(
                tuple(dict.fromkeys((*existing.evidence_refs, *item.evidence_refs)))
                if existing
                else item.evidence_refs
            ),
        )
    return tuple(
        sorted(
            merged.values(),
            key=lambda item: (-_impact_rank(item.impact), item.source_key),
        )
    )


def _risks(analysis: ManufacturingAnalysisSnapshot) -> tuple[OwnerQuoteRisk, ...]:
    merged: dict[QuoteIssueKey, OwnerQuoteRisk] = {}
    for item in analysis.risks:
        issue_key = QuoteIssueKey.from_parts(
            field=item.key,
            candidate_values=(item.title, item.why_important, item.handling),
            impact_code=f"{item.impact}:{item.severity}",
        )
        existing = merged.get(issue_key)
        merged[issue_key] = OwnerQuoteRisk(
            issue_key=issue_key,
            source_key=min(existing.source_key, item.key) if existing else item.key,
            title=existing.title if existing else item.title,
            why_important=(existing.why_important if existing else item.why_important),
            impact=existing.impact if existing else item.impact,
            handling=existing.handling if existing else item.handling,
            severity=existing.severity if existing else item.severity,
            evidence_refs=(
                tuple(dict.fromkeys((*existing.evidence_refs, *item.evidence_refs)))
                if existing
                else item.evidence_refs
            ),
        )
    return tuple(
        sorted(
            merged.values(),
            key=lambda item: (-_impact_rank(item.severity), item.source_key),
        )
    )


def _workspace_freshness(
    *,
    analysis: ManufacturingAnalysisSnapshot,
    quote_estimate: QuoteEstimate | None,
    state: WorkspaceProjectionState | None,
) -> tuple[WorkspaceFreshness, str | None]:
    if state is not None and state.recomputing:
        return (
            WorkspaceFreshness.RECOMPUTING,
            state.reason or "询盘输入正在重新计算。",
        )
    if (
        state is not None
        and state.current_case_fingerprint is not None
        and state.current_case_fingerprint != analysis.case_fingerprint
    ):
        return (
            WorkspaceFreshness.STALE,
            state.reason or "当前客户、附件或裁决输入已变化，旧分析已失效。",
        )
    if quote_estimate is not None and quote_estimate.case_fingerprint != analysis.case_fingerprint:
        return (
            WorkspaceFreshness.STALE,
            "报价估算与当前制造分析的输入版本不一致。",
        )
    return WorkspaceFreshness.FRESH, None


def _delivery_impact(
    analysis: ManufacturingAnalysisSnapshot,
    quote_estimate: QuoteEstimate | None,
) -> str:
    if quote_estimate is not None and quote_estimate.delivery_impact:
        return quote_estimate.delivery_impact.strip()
    keywords = ("交期", "产能", "加急", "周期", "delivery", "capacity", "lead time")
    statements: list[str] = []
    for risk in analysis.risks:
        searchable = " ".join(
            (risk.key, risk.title, risk.why_important, risk.impact, risk.handling)
        ).casefold()
        if any(keyword in searchable for keyword in keywords):
            statements.append(f"{risk.title}：{risk.handling}")
    for driver in analysis.cost_drivers:
        searchable = " ".join((driver.key, driver.label, driver.reason, driver.impact)).casefold()
        if any(keyword in searchable for keyword in keywords):
            statements.append(f"{driver.label}：{driver.reason}")
    if statements:
        return "；".join(dict.fromkeys(statements))
    if any("交期" in item or "delivery" in item.casefold() for item in analysis.missing_inputs):
        return "目标交期尚未确认，暂不能评估加急、产能和外协周期影响。"
    return "当前持久化分析未记录交期对成本或风险的额外影响。"


def _technical_trace(analysis: ManufacturingAnalysisSnapshot) -> TechnicalTraceSummary:
    counts = (
        ("evidence", len(analysis.evidence_refs)),
        ("process_steps", len(analysis.process_route)),
        ("cost_drivers", len(analysis.cost_drivers)),
        ("risks", len(analysis.risks)),
        ("manual_work_items", len(analysis.manual_work_items)),
        ("customer_questions", len(analysis.customer_questions)),
        ("internal_reviews", len(analysis.internal_reviews)),
        ("auto_handled", len(analysis.auto_handled)),
    )
    return TechnicalTraceSummary(
        available=any(count for _, count in counts),
        counts=counts,
    )


def _merge_issues(items: tuple[OwnerQuoteIssue, ...]) -> tuple[OwnerQuoteIssue, ...]:
    merged: dict[QuoteIssueKey, OwnerQuoteIssue] = {}
    for item in items:
        existing = merged.get(item.issue_key)
        if existing is None:
            merged[item.issue_key] = item
            continue
        merged[item.issue_key] = OwnerQuoteIssue(
            issue_key=item.issue_key,
            source_key=min(existing.source_key, item.source_key),
            title=existing.title,
            detail=existing.detail,
            priority=max(existing.priority, item.priority),
            evidence_refs=tuple(dict.fromkeys((*existing.evidence_refs, *item.evidence_refs))),
        )
    return tuple(sorted(merged.values(), key=lambda item: (-item.priority, item.source_key)))
