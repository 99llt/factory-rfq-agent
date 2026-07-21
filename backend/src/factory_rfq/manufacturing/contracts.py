"""Stable output contracts for manufacturing analysis."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import cast


class QuoteAnalysisStatus(StrEnum):
    PRELIMINARY_READY = "preliminary_ready"
    FORMAL_BLOCKED = "formal_blocked"
    FORMAL_READY = "formal_ready"
    MANUAL_REQUIRED = "manual_required"


@dataclass(frozen=True, slots=True)
class ManufacturingProcessStep:
    key: str
    label: str
    basis: str
    evidence_refs: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ManufacturingCostDriver:
    key: str
    label: str
    reason: str
    impact: str
    evidence_refs: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ManufacturingRisk:
    key: str
    title: str
    why_important: str
    impact: str
    handling: str
    severity: str
    evidence_refs: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ManufacturingAnalysisSnapshot:
    id: str
    conversation_id: str
    inquiry_id: str | None
    case_fingerprint: str
    module_version: str
    knowledge_version: str
    created_at: datetime
    core_conclusions: tuple[str, ...]
    process_route: tuple[ManufacturingProcessStep, ...]
    cost_drivers: tuple[ManufacturingCostDriver, ...]
    risks: tuple[ManufacturingRisk, ...]
    missing_inputs: tuple[str, ...]
    customer_questions: tuple[str, ...]
    internal_reviews: tuple[str, ...]
    auto_handled: tuple[str, ...]
    quote_status: QuoteAnalysisStatus
    recommended_reply: str
    evidence_refs: tuple[str, ...]

    def __post_init__(self) -> None:
        if not 3 <= len(self.cost_drivers) <= 5:
            raise ValueError("manufacturing analysis requires three to five cost drivers")
        if len(self.customer_questions) > 2:
            raise ValueError("manufacturing analysis may ask at most two customer questions")
        if not self.recommended_reply.strip():
            raise ValueError("manufacturing analysis requires a recommended reply")


def manufacturing_analysis_payload(
    snapshot: ManufacturingAnalysisSnapshot,
) -> dict[str, object]:
    return {
        "id": snapshot.id,
        "conversation_id": snapshot.conversation_id,
        "inquiry_id": snapshot.inquiry_id,
        "case_fingerprint": snapshot.case_fingerprint,
        "module_version": snapshot.module_version,
        "knowledge_version": snapshot.knowledge_version,
        "core_conclusions": list(snapshot.core_conclusions),
        "process_route": [
            {
                "key": item.key,
                "label": item.label,
                "basis": item.basis,
                "evidence_refs": list(item.evidence_refs),
            }
            for item in snapshot.process_route
        ],
        "cost_drivers": [
            {
                "key": item.key,
                "label": item.label,
                "reason": item.reason,
                "impact": item.impact,
                "evidence_refs": list(item.evidence_refs),
            }
            for item in snapshot.cost_drivers
        ],
        "risks": [
            {
                "key": item.key,
                "title": item.title,
                "why_important": item.why_important,
                "impact": item.impact,
                "handling": item.handling,
                "severity": item.severity,
                "evidence_refs": list(item.evidence_refs),
            }
            for item in snapshot.risks
        ],
        "missing_inputs": list(snapshot.missing_inputs),
        "customer_questions": list(snapshot.customer_questions),
        "internal_reviews": list(snapshot.internal_reviews),
        "auto_handled": list(snapshot.auto_handled),
        "quote_status": snapshot.quote_status.value,
        "recommended_reply": snapshot.recommended_reply,
        "evidence_refs": list(snapshot.evidence_refs),
    }


def manufacturing_analysis_from_payload(
    payload: dict[str, object],
    *,
    created_at: datetime,
) -> ManufacturingAnalysisSnapshot:
    def rows(name: str) -> list[dict[str, object]]:
        value = payload.get(name, [])
        if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
            raise ValueError(f"manufacturing analysis {name} must be an object list")
        return cast(list[dict[str, object]], value)

    def texts(name: str) -> tuple[str, ...]:
        value = payload.get(name, [])
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            raise ValueError(f"manufacturing analysis {name} must be a string list")
        return tuple(value)

    def refs(item: dict[str, object]) -> tuple[str, ...]:
        value = item.get("evidence_refs", [])
        if not isinstance(value, list) or any(not isinstance(ref, str) for ref in value):
            raise ValueError("manufacturing analysis evidence refs must be a string list")
        return tuple(value)

    return ManufacturingAnalysisSnapshot(
        id=str(payload["id"]),
        conversation_id=str(payload["conversation_id"]),
        inquiry_id=(
            str(payload["inquiry_id"]) if payload.get("inquiry_id") is not None else None
        ),
        case_fingerprint=str(payload["case_fingerprint"]),
        module_version=str(payload["module_version"]),
        knowledge_version=str(payload["knowledge_version"]),
        created_at=created_at,
        core_conclusions=texts("core_conclusions"),
        process_route=tuple(
            ManufacturingProcessStep(
                key=str(item["key"]),
                label=str(item["label"]),
                basis=str(item["basis"]),
                evidence_refs=refs(item),
            )
            for item in rows("process_route")
        ),
        cost_drivers=tuple(
            ManufacturingCostDriver(
                key=str(item["key"]),
                label=str(item["label"]),
                reason=str(item["reason"]),
                impact=str(item["impact"]),
                evidence_refs=refs(item),
            )
            for item in rows("cost_drivers")
        ),
        risks=tuple(
            ManufacturingRisk(
                key=str(item["key"]),
                title=str(item["title"]),
                why_important=str(item["why_important"]),
                impact=str(item["impact"]),
                handling=str(item["handling"]),
                severity=str(item["severity"]),
                evidence_refs=refs(item),
            )
            for item in rows("risks")
        ),
        missing_inputs=texts("missing_inputs"),
        customer_questions=texts("customer_questions"),
        internal_reviews=texts("internal_reviews"),
        auto_handled=texts("auto_handled"),
        quote_status=QuoteAnalysisStatus(str(payload["quote_status"])),
        recommended_reply=str(payload["recommended_reply"]),
        evidence_refs=texts("evidence_refs"),
    )
