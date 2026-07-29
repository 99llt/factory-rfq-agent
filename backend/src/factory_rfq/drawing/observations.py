"""M3 conversion from coordinated facts to evidence-addressable observations."""

from __future__ import annotations

from dataclasses import replace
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
_VIEW_FACTS = frozenset(
    {
        DrawingFactKind.THREAD,
        DrawingFactKind.DIMENSIONAL_TOLERANCE,
        DrawingFactKind.GEOMETRIC_TOLERANCE,
        DrawingFactKind.SURFACE_ROUGHNESS,
        DrawingFactKind.UNRESOLVED_ANNOTATION,
    }
)
_REGION_FACT_KINDS = {
    DrawingRegionType.TITLE_BLOCK: _TITLE_FACTS,
    DrawingRegionType.TECHNICAL_REQUIREMENTS: _TECHNICAL_FACTS,
    DrawingRegionType.GENERAL_TOLERANCE: frozenset(
        {DrawingFactKind.GENERAL_TOLERANCE}
    ),
    DrawingRegionType.DRAWING_VIEW: _VIEW_FACTS,
    DrawingRegionType.DIMENSION_CLUSTER: _VIEW_FACTS,
}


def region_type_accepts_fact(
    region_type: DrawingRegionType,
    fact_kind: DrawingFactKind,
) -> bool:
    """Validate an observed field against drawing-region semantics, not prompt policy."""

    if region_type is DrawingRegionType.UNKNOWN:
        return True
    return fact_kind in _REGION_FACT_KINDS[region_type]


def build_drawing_observations(
    report: DrawingAnalysisReport,
    pages: tuple[DrawingPagePlan, ...],
    *,
    extraction_hints: tuple[DrawingExtractionHint, ...] = (),
) -> tuple[DrawingObservation, ...]:
    plans = {(item.attachment_id, item.page): item for item in pages}
    observations: dict[str, DrawingObservation] = {}
    extractor_version = f"{report.versions.analyzer}/{report.versions.model}"
    for fact in report.facts:
        for evidence_group in _evidence_clusters(fact.evidence):
            primary = _primary_evidence(evidence_group)
            hint = _matching_hint(
                fact.kind,
                fact.value,
                evidence_group,
                extraction_hints,
            )
            plan = plans.get((primary.attachment_id, primary.page))
            region_type = (
                hint.region_type
                if hint is not None and hint.region_type is not None
                else _region_type(fact.kind, primary)
            )
            region = _best_region(plan, region_type, primary)
            evidence_refs = tuple(sorted({item.ref for item in evidence_group}))
            sources = tuple(
                sorted({_source(item.kind).value for item in evidence_group})
            )
            observation = DrawingObservation(
                id=_observation_id(fact.kind, fact.value, evidence_refs),
                kind=fact.kind,
                value=fact.value,
                attachment_id=primary.attachment_id,
                page=primary.page,
                evidence_ref=primary.ref,
                evidence_text=primary.text,
                normalized_bbox=primary.normalized_bbox,
                source=_source(primary.kind),
                source_confidence=fact.confidence,
                technical_status=fact.technical_status.value,
                region_id=region.id if region is not None else None,
                region_type=region_type,
                subject_ref=fact.subject_ref,
                subject_hint=fact.subject_hint,
                feature_type_hint=hint.feature_type if hint is not None else None,
                feature_label_hint=hint.feature_label if hint is not None else None,
                binding_confidence_hint=(hint.binding_confidence if hint is not None else None),
                evidence_refs=evidence_refs,
                sources=sources,
                extractor_version=extractor_version,
                binding_basis_hint=(hint.binding_basis if hint is not None else None),
                binding_evidence_bbox=(
                    hint.binding_evidence_bbox if hint is not None else None
                ),
            )
            existing = observations.get(observation.id)
            if existing is None or _observation_priority(observation) > _observation_priority(
                existing
            ):
                observations[observation.id] = observation
    return _coalesce_cross_source_aliases(
        tuple(sorted(observations.values(), key=lambda item: item.id))
    )


def _matching_hint(
    kind: DrawingFactKind,
    value: str,
    evidence: tuple[DrawingEvidence, ...],
    hints: tuple[DrawingExtractionHint, ...],
) -> DrawingExtractionHint | None:
    exact = tuple(
        item
        for item in hints
        if any(
            item.attachment_id == anchor.attachment_id
            and item.page == anchor.page
            and _bbox_close(item.normalized_bbox, anchor.normalized_bbox)
            for anchor in evidence
        )
        and item.kind is kind
        and _normalized(item.value) == _normalized(value)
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
    evidence_refs: tuple[str, ...],
) -> str:
    raw = f"{kind.value}|{_normalized(value)}|{'|'.join(evidence_refs)}"
    return f"observation-{sha256(raw.encode()).hexdigest()[:20]}"


def _evidence_clusters(
    evidence: tuple[DrawingEvidence, ...],
) -> tuple[tuple[DrawingEvidence, ...], ...]:
    """Merge only aliases backed by the same page location or exact evidence ref."""

    clusters: list[list[DrawingEvidence]] = []
    for item in evidence:
        matching = next(
            (
                cluster
                for cluster in clusters
                if any(_same_physical_annotation(item, existing) for existing in cluster)
            ),
            None,
        )
        if matching is None:
            clusters.append([item])
        elif all(existing.ref != item.ref for existing in matching):
            matching.append(item)
    return tuple(tuple(cluster) for cluster in clusters)


def _same_physical_annotation(
    left: DrawingEvidence,
    right: DrawingEvidence,
) -> bool:
    if left.ref == right.ref:
        return True
    return (
        left.attachment_id == right.attachment_id
        and left.page == right.page
        and left.kind is not right.kind
        and _bbox_alias_match(left.normalized_bbox, right.normalized_bbox)
    )


def _coalesce_cross_source_aliases(
    observations: tuple[DrawingObservation, ...],
) -> tuple[DrawingObservation, ...]:
    merged: list[DrawingObservation] = []
    for observation in observations:
        index = next(
            (
                candidate_index
                for candidate_index, candidate in enumerate(merged)
                if _same_observation_alias(candidate, observation)
            ),
            None,
        )
        if index is None:
            merged.append(observation)
            continue
        merged[index] = _merge_observations(merged[index], observation)
    return tuple(sorted(merged, key=lambda item: item.id))


def _same_observation_alias(
    left: DrawingObservation,
    right: DrawingObservation,
) -> bool:
    if (
        left.kind is not right.kind
        or _normalized(left.value) != _normalized(right.value)
        or left.attachment_id != right.attachment_id
        or left.page != right.page
        or not set(left.sources).isdisjoint(right.sources)
        or not _bbox_alias_match(left.normalized_bbox, right.normalized_bbox)
    ):
        return False
    if (
        left.subject_ref is not None
        and right.subject_ref is not None
        and left.subject_ref != right.subject_ref
    ):
        return False
    return not (
        left.feature_label_hint is not None
        and right.feature_label_hint is not None
        and left.feature_label_hint != right.feature_label_hint
    )


def _merge_observations(
    left: DrawingObservation,
    right: DrawingObservation,
) -> DrawingObservation:
    primary = max((left, right), key=_observation_priority)
    evidence_refs = tuple(sorted({*left.evidence_refs, *right.evidence_refs}))
    sources = tuple(sorted({*left.sources, *right.sources}))
    return replace(
        primary,
        id=_observation_id(primary.kind, primary.value, evidence_refs),
        source_confidence=max(left.source_confidence, right.source_confidence),
        evidence_refs=evidence_refs,
        sources=sources,
    )


def _primary_evidence(
    evidence: tuple[DrawingEvidence, ...],
) -> DrawingEvidence:
    priority = {
        DrawingEvidenceKind.CAD_PROPERTY: 4,
        DrawingEvidenceKind.PDF_TEXT: 3,
        DrawingEvidenceKind.VISION_REGION: 2,
        DrawingEvidenceKind.OCR_TEXT: 1,
    }
    return max(
        evidence,
        key=lambda item: (
            item.normalized_bbox is not None,
            priority[item.kind],
            item.ref,
        ),
    )


def _normalized(value: str) -> str:
    normalized = (
        value.casefold()
        .replace("×", "x")
        .replace("，", ",")
        .replace("–", "-")
        .replace("−", "-")
    )
    return " ".join(normalized.split())


def _bbox_close(
    left: tuple[float, float, float, float] | None,
    right: tuple[float, float, float, float] | None,
) -> bool:
    return left is not None and right is not None and all(
        abs(a - b) <= 0.015 for a, b in zip(left, right, strict=True)
    )


def _bbox_alias_match(
    left: tuple[float, float, float, float] | None,
    right: tuple[float, float, float, float] | None,
) -> bool:
    if left is None or right is None:
        return False
    left_right = left[0] + left[2]
    left_bottom = left[1] + left[3]
    right_right = right[0] + right[2]
    right_bottom = right[1] + right[3]
    intersection_width = max(
        0.0,
        min(left_right, right_right) - max(left[0], right[0]),
    )
    intersection_height = max(
        0.0,
        min(left_bottom, right_bottom) - max(left[1], right[1]),
    )
    intersection = intersection_width * intersection_height
    union = left[2] * left[3] + right[2] * right[3] - intersection
    return union > 0 and intersection / union >= 0.6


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
