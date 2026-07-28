"""M3 conversion from coordinated facts to evidence-addressable observations."""

from __future__ import annotations

from hashlib import sha256

from .analysis_module import DrawingAnalysisReport
from .ir import (
    DrawingExtractionHint,
    DrawingObservation,
    DrawingObservationSource,
    DrawingPagePlan,
    DrawingRegion,
    DrawingRegionType,
)
from .model import DrawingEvidence, DrawingEvidenceKind, DrawingFactKind

_TITLE_FACTS = frozenset(
    {
        DrawingFactKind.DRAWING_NUMBER,
        DrawingFactKind.REVISION,
        DrawingFactKind.PART_NAME,
        DrawingFactKind.MATERIAL,
        DrawingFactKind.WEIGHT,
        DrawingFactKind.DECLARED_UNIT,
    }
)
_TECHNICAL_FACTS = frozenset(
    {
        DrawingFactKind.SURFACE_TREATMENT,
        DrawingFactKind.HEAT_TREATMENT,
        DrawingFactKind.INSPECTION_REQUIREMENT,
        DrawingFactKind.TECHNICAL_NOTE,
        DrawingFactKind.SURFACE_ROUGHNESS,
    }
)
_TOLERANCE_FACTS = frozenset(
    {
        DrawingFactKind.GENERAL_TOLERANCE,
        DrawingFactKind.DIMENSIONAL_TOLERANCE,
        DrawingFactKind.GEOMETRIC_TOLERANCE,
    }
)


def build_drawing_observations(
    report: DrawingAnalysisReport,
    pages: tuple[DrawingPagePlan, ...],
    *,
    extraction_hints: tuple[DrawingExtractionHint, ...] = (),
) -> tuple[DrawingObservation, ...]:
    plans = {(item.attachment_id, item.page): item for item in pages}
    observations: dict[str, DrawingObservation] = {}
    for fact in report.facts:
        for evidence in fact.evidence:
            hint = _matching_hint(fact.kind, fact.value, evidence, extraction_hints)
            plan = plans.get((evidence.attachment_id, evidence.page))
            region_type = (
                hint.region_type
                if hint is not None and hint.region_type is not None
                else _region_type(fact.kind, evidence)
            )
            region = _best_region(plan, region_type, evidence)
            observation = DrawingObservation(
                id=_observation_id(fact.kind, fact.value, evidence),
                kind=fact.kind,
                value=fact.value,
                attachment_id=evidence.attachment_id,
                page=evidence.page,
                evidence_ref=evidence.ref,
                evidence_text=evidence.text,
                normalized_bbox=evidence.normalized_bbox,
                source=_source(evidence.kind),
                source_confidence=fact.confidence,
                technical_status=fact.technical_status.value,
                region_id=region.id if region is not None else None,
                region_type=region_type,
                subject_ref=fact.subject_ref,
                subject_hint=fact.subject_hint,
                feature_type_hint=hint.feature_type if hint is not None else None,
                feature_label_hint=hint.feature_label if hint is not None else None,
                binding_confidence_hint=(hint.binding_confidence if hint is not None else None),
            )
            existing = observations.get(observation.id)
            if existing is None or _observation_priority(observation) > _observation_priority(
                existing
            ):
                observations[observation.id] = observation
    return tuple(sorted(observations.values(), key=lambda item: item.id))


def _matching_hint(
    kind: DrawingFactKind,
    value: str,
    evidence: DrawingEvidence,
    hints: tuple[DrawingExtractionHint, ...],
) -> DrawingExtractionHint | None:
    exact = tuple(
        item
        for item in hints
        if item.attachment_id == evidence.attachment_id
        and item.page == evidence.page
        and item.kind is kind
        and _normalized(item.value) == _normalized(value)
        and _bbox_close(item.normalized_bbox, evidence.normalized_bbox)
    )
    return max(
        exact,
        key=lambda item: item.binding_confidence or 0,
        default=None,
    )


def _best_region(
    plan: DrawingPagePlan | None,
    region_type: DrawingRegionType,
    evidence: DrawingEvidence,
) -> DrawingRegion | None:
    if plan is None:
        return None
    typed = tuple(item for item in plan.regions if item.region_type is region_type)
    if not typed:
        return None
    if evidence.normalized_bbox is None:
        return max(typed, key=lambda item: item.confidence)
    center_x = evidence.normalized_bbox[0] + evidence.normalized_bbox[2] / 2
    center_y = evidence.normalized_bbox[1] + evidence.normalized_bbox[3] / 2
    containing = tuple(
        item for item in typed if _contains(item.normalized_bbox, center_x, center_y)
    )
    return max(containing or typed, key=lambda item: item.confidence)


def _region_type(
    kind: DrawingFactKind,
    evidence: DrawingEvidence,
) -> DrawingRegionType:
    if kind in _TITLE_FACTS:
        return DrawingRegionType.TITLE_BLOCK
    if kind is DrawingFactKind.GENERAL_TOLERANCE:
        return DrawingRegionType.GENERAL_TOLERANCE
    if kind in _TECHNICAL_FACTS:
        return DrawingRegionType.TECHNICAL_REQUIREMENTS
    if kind in _TOLERANCE_FACTS or kind is DrawingFactKind.THREAD:
        return DrawingRegionType.DIMENSION_CLUSTER
    if kind.value.startswith("cad_"):
        return DrawingRegionType.DRAWING_VIEW
    if evidence.normalized_bbox is not None:
        return DrawingRegionType.DRAWING_VIEW
    return DrawingRegionType.UNKNOWN


def _source(kind: DrawingEvidenceKind) -> DrawingObservationSource:
    return {
        DrawingEvidenceKind.PDF_TEXT: DrawingObservationSource.PDF_TEXT,
        DrawingEvidenceKind.OCR_TEXT: DrawingObservationSource.OCR,
        DrawingEvidenceKind.VISION_REGION: DrawingObservationSource.VISION,
        DrawingEvidenceKind.CAD_PROPERTY: DrawingObservationSource.CAD,
    }[kind]


def _observation_id(
    kind: DrawingFactKind,
    value: str,
    evidence: DrawingEvidence,
) -> str:
    raw = f"{kind.value}|{_normalized(value)}|{evidence.ref}|{evidence.text.strip()}"
    return f"observation-{sha256(raw.encode()).hexdigest()[:20]}"


def _normalized(value: str) -> str:
    return " ".join(value.casefold().split())


def _bbox_close(
    left: tuple[float, float, float, float],
    right: tuple[float, float, float, float] | None,
) -> bool:
    return right is not None and all(abs(a - b) <= 0.015 for a, b in zip(left, right, strict=True))


def _contains(
    bbox: tuple[float, float, float, float],
    x: float,
    y: float,
) -> bool:
    return bbox[0] <= x <= bbox[0] + bbox[2] and bbox[1] <= y <= bbox[1] + bbox[3]


def _observation_priority(value: DrawingObservation) -> tuple[int, int, float, str]:
    return (
        value.subject_ref is not None,
        value.feature_label_hint is not None,
        value.source_confidence,
        value.technical_status,
    )
