"""M2 regional fact extraction output and evidence-addressable observations."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from hashlib import sha256

from .analysis_module import DrawingAnalysisReport
from .fact_coordination import normalize_thread_callout
from .ir import (
    DrawingCropPlan,
    DrawingCropProcessingStatus,
    DrawingExtractionHint,
    DrawingLayoutSemanticRole,
    DrawingObservation,
    DrawingObservationRegionOutcome,
    DrawingObservationRegionStatus,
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
    DrawingRegionType.GENERAL_TOLERANCE: frozenset({DrawingFactKind.GENERAL_TOLERANCE}),
    DrawingRegionType.DRAWING_VIEW: _VIEW_FACTS,
    DrawingRegionType.DIMENSION_CLUSTER: _VIEW_FACTS,
}
_TEXTUAL_SUBSUMPTION_FACTS = frozenset(
    {
        DrawingFactKind.SURFACE_TREATMENT,
        DrawingFactKind.HEAT_TREATMENT,
        DrawingFactKind.INSPECTION_REQUIREMENT,
        DrawingFactKind.TECHNICAL_NOTE,
    }
)
_NON_FACT_SECTION_LABELS = frozenset(
    {
        "绘图视角",
        "基本尺寸",
        "重要尺寸标示",
        "视图",
        "尺寸",
        "技术要求",
        "标题栏",
        "drawingview",
        "basicdimension",
        "importantdimension",
        "importantdimensions",
        "technicalrequirements",
        "titleblock",
        "其他",
        "other",
    }
)


@dataclass(frozen=True, slots=True)
class DrawingObservationBatch:
    """Complete M2 result; M3 binding and M4 inference are deliberately absent."""

    observations: tuple[DrawingObservation, ...]
    region_outcomes: tuple[DrawingObservationRegionOutcome, ...]
    unassigned_observation_ids: tuple[str, ...]
    fingerprint: str


class DrawingObservationExtractor:
    """Deep M2 interface from M1 page maps and evidence to an observation batch."""

    def extract(
        self,
        *,
        report: DrawingAnalysisReport,
        pages: tuple[DrawingPagePlan, ...],
        extraction_hints: tuple[DrawingExtractionHint, ...] = (),
    ) -> DrawingObservationBatch:
        observations = _build_drawing_observations(
            report,
            pages,
            extraction_hints=extraction_hints,
            include_binding_hints=False,
        )
        outcomes = _region_outcomes(pages, observations)
        assigned_ids = {
            observation_id for outcome in outcomes for observation_id in outcome.observation_ids
        }
        unassigned = tuple(item.id for item in observations if item.id not in assigned_ids)
        return DrawingObservationBatch(
            observations=observations,
            region_outcomes=outcomes,
            unassigned_observation_ids=unassigned,
            fingerprint=_observation_fingerprint(
                observations,
                outcomes,
                unassigned,
            ),
        )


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
    """Compatibility adapter for callers that only need the M2 observations."""

    return _build_drawing_observations(
        report,
        pages,
        extraction_hints=extraction_hints,
        include_binding_hints=True,
    )


def project_binding_observations(
    *,
    observations: tuple[DrawingObservation, ...],
    report: DrawingAnalysisReport,
    pages: tuple[DrawingPagePlan, ...],
    extraction_hints: tuple[DrawingExtractionHint, ...] = (),
) -> tuple[DrawingObservation, ...]:
    """Enrich the authoritative M2 facts without changing their identity.

    This is a transitional adapter for the frozen M3 graph.  Conflicting legacy
    binding hints are discarded rather than splitting or renumbering an M2 fact.
    """

    candidates = _build_drawing_observations(
        report,
        pages,
        extraction_hints=extraction_hints,
        include_binding_hints=True,
    )
    projected: list[DrawingObservation] = []
    for observation in observations:
        matches = tuple(
            candidate
            for candidate in candidates
            if candidate.kind is observation.kind
            and _normalized(candidate.value) == _normalized(observation.value)
            and not set(candidate.evidence_refs).isdisjoint(observation.evidence_refs)
        )
        signatures = {
            (
                item.subject_ref,
                item.subject_hint,
                item.feature_type_hint,
                item.feature_label_hint,
                item.binding_confidence_hint,
                item.binding_basis_hint,
                item.binding_evidence_bbox,
            )
            for item in matches
            if any(
                (
                    item.subject_ref,
                    item.subject_hint,
                    item.feature_type_hint,
                    item.feature_label_hint,
                    item.binding_confidence_hint,
                    item.binding_basis_hint,
                    item.binding_evidence_bbox,
                )
            )
        }
        if len(signatures) != 1:
            projected.append(observation)
            continue
        selected = max(
            matches,
            key=lambda item: (
                len(set(item.evidence_refs).intersection(observation.evidence_refs)),
                _observation_priority(item),
            ),
        )
        projected.append(
            replace(
                observation,
                subject_ref=selected.subject_ref,
                subject_hint=selected.subject_hint,
                feature_type_hint=selected.feature_type_hint,
                feature_label_hint=selected.feature_label_hint,
                binding_confidence_hint=selected.binding_confidence_hint,
                binding_basis_hint=selected.binding_basis_hint,
                binding_evidence_bbox=selected.binding_evidence_bbox,
            )
        )
    return tuple(projected)


def _build_drawing_observations(
    report: DrawingAnalysisReport,
    pages: tuple[DrawingPagePlan, ...],
    *,
    extraction_hints: tuple[DrawingExtractionHint, ...] = (),
    include_binding_hints: bool,
) -> tuple[DrawingObservation, ...]:
    plans = {(item.attachment_id, item.page): item for item in pages}
    observations: dict[str, DrawingObservation] = {}
    extractor_version = f"{report.versions.analyzer}/{report.versions.model}"
    for fact in report.facts:
        for evidence_group in _evidence_clusters(fact.evidence):
            primary = _primary_evidence(evidence_group)
            if not fact_matches_m2_type(
                fact.kind,
                fact.value,
                evidence_text=primary.text,
            ):
                continue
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
            region = (
                next(
                    (
                        item
                        for item in plan.regions
                        if hint is not None
                        and hint.region_id is not None
                        and item.id == hint.region_id
                    ),
                    None,
                )
                if plan is not None
                else None
            )
            if region is None:
                region = _best_region(plan, region_type, primary)
            evidence_refs = tuple(sorted({item.ref for item in evidence_group}))
            sources = tuple(sorted({_source(item.kind).value for item in evidence_group}))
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
                subject_ref=fact.subject_ref if include_binding_hints else None,
                subject_hint=fact.subject_hint if include_binding_hints else None,
                feature_type_hint=(
                    hint.feature_type if include_binding_hints and hint is not None else None
                ),
                feature_label_hint=(
                    hint.feature_label if include_binding_hints and hint is not None else None
                ),
                binding_confidence_hint=(
                    hint.binding_confidence if include_binding_hints and hint is not None else None
                ),
                evidence_refs=evidence_refs,
                sources=sources,
                extractor_version=extractor_version,
                binding_basis_hint=(
                    hint.binding_basis if include_binding_hints and hint is not None else None
                ),
                binding_evidence_bbox=(
                    hint.binding_evidence_bbox
                    if include_binding_hints and hint is not None
                    else None
                ),
                normalized_value=_normalized_observation_value(
                    fact.kind,
                    fact.value,
                    evidence_text=primary.text,
                ),
            )
            existing = observations.get(observation.id)
            if existing is None or _observation_priority(observation) > _observation_priority(
                existing
            ):
                observations[observation.id] = observation
    return _assemble_split_dimension_callouts(
        _coalesce_subsumed_observations(
            _coalesce_cross_source_aliases(
                tuple(sorted(observations.values(), key=lambda item: item.id))
            )
        )
    )


def _region_outcomes(
    pages: tuple[DrawingPagePlan, ...],
    observations: tuple[DrawingObservation, ...],
) -> tuple[DrawingObservationRegionOutcome, ...]:
    observations_by_region: dict[str, list[DrawingObservation]] = {}
    for observation in observations:
        if observation.region_id is not None:
            observations_by_region.setdefault(observation.region_id, []).append(observation)

    outcomes: list[DrawingObservationRegionOutcome] = []
    for page in pages:
        for region in page.regions:
            region_observations = tuple(
                sorted(
                    observations_by_region.get(region.id, ()),
                    key=lambda item: item.id,
                )
            )
            crops = tuple(
                crop
                for crop in page.crops
                if crop.region_id == region.id or region.id in crop.source_region_ids
            )
            if not region_observations and crops:
                shared_region_ids = {
                    source_region_id
                    for crop in crops
                    for source_region_id in (
                        crop.region_id,
                        *crop.source_region_ids,
                    )
                }
                shared_observations = {
                    observation.id: observation
                    for source_region_id in shared_region_ids
                    for observation in observations_by_region.get(
                        source_region_id,
                        (),
                    )
                }
                region_observations = tuple(
                    sorted(
                        shared_observations.values(),
                        key=lambda item: item.id,
                    )
                )
            if (
                not region_observations
                and any(crop.candidate_count > 0 for crop in crops)
            ):
                coalesced_observations = {
                    observation.id: observation
                    for observation in observations
                    if observation.attachment_id == page.attachment_id
                    and observation.page == page.page
                    and _bbox_containment_match(
                        observation.normalized_bbox,
                        region.normalized_bbox,
                    )
                }
                region_observations = tuple(
                    sorted(
                        coalesced_observations.values(),
                        key=lambda item: item.id,
                    )
                )
            status, issue_codes = _region_outcome_status(
                region.semantic_role,
                region_type=region.region_type,
                crops=crops,
                observations=region_observations,
            )
            outcomes.append(
                DrawingObservationRegionOutcome(
                    region_id=region.id,
                    attachment_id=page.attachment_id,
                    page=page.page,
                    status=status,
                    observation_ids=tuple(item.id for item in region_observations),
                    crop_ids=tuple(sorted(crop.id for crop in crops)),
                    issue_codes=issue_codes,
                )
            )
    return tuple(
        sorted(
            outcomes,
            key=lambda item: (item.attachment_id, item.page, item.region_id),
        )
    )


def _normalized_observation_value(
    kind: DrawingFactKind,
    value: str,
    *,
    evidence_text: str,
) -> str:
    """Normalize visible notation without adding facts or mechanical meaning."""

    stripped = value.strip()
    if kind is DrawingFactKind.THREAD:
        return normalize_thread_callout(stripped) or stripped
    if kind in {DrawingFactKind.DECLARED_UNIT, DrawingFactKind.CAD_UNIT}:
        return {
            "millimeter": "mm",
            "millimetre": "mm",
            "毫米": "mm",
            "inch": "in",
            "inches": "in",
            "英寸": "in",
        }.get(stripped.casefold().rstrip("."), stripped)
    if (
        kind is DrawingFactKind.DIMENSIONAL_TOLERANCE
        and re.search(r"[φ⌀Ø]\s*\d", evidence_text, re.IGNORECASE)
        and re.search(r"[φ⌀Ø]\s*\d", stripped, re.IGNORECASE) is None
    ):
        return f"φ{_canonical_dimension_text(stripped)}"
    return stripped


def fact_matches_m2_type(
    kind: DrawingFactKind,
    value: str,
    *,
    evidence_text: str,
) -> bool:
    """Reject values whose visible evidence cannot satisfy the declared M2 fact type."""

    visible = evidence_text.strip().casefold().rstrip(".")
    if visible in {
        "none",
        "n/a",
        "na",
        "null",
        "unknown",
        "not visible",
        "not specified",
        "unspecified",
        "blank",
        "absent",
    }:
        return False
    if kind is DrawingFactKind.GENERAL_TOLERANCE:
        combined = f"{value} {evidence_text}"
        if general_tolerance_row_is_incomplete(value):
            return False
        return bool(
            re.search(r"\d", combined)
            and (
                any(token in combined for token in ("<", "≤", "＜", "~", "～", "±", "+/-"))
                or re.search(r"\b(?:ISO|DIN|GB/?T|IT)\b", combined, re.IGNORECASE) is not None
            )
        )
    if kind in {
        DrawingFactKind.DIMENSIONAL_TOLERANCE,
    }:
        return bool(re.search(r"\d", value) and re.search(r"\d", evidence_text))
    if kind is DrawingFactKind.SURFACE_ROUGHNESS:
        return bool(re.search(r"\d", value) and re.search(r"\d", evidence_text))
    if (
        kind is DrawingFactKind.PART_NAME
        and _compact_annotation_text(value) in {"其他", "other"}
    ):
        return False
    return not (
        kind is DrawingFactKind.TECHNICAL_NOTE
        and _compact_annotation_text(value) in _NON_FACT_SECTION_LABELS
    )


def _region_outcome_status(
    semantic_role: DrawingLayoutSemanticRole,
    *,
    region_type: DrawingRegionType,
    crops: tuple[DrawingCropPlan, ...],
    observations: tuple[DrawingObservation, ...],
) -> tuple[DrawingObservationRegionStatus, tuple[str, ...]]:
    if semantic_role is DrawingLayoutSemanticRole.DOCUMENT_CONTROL:
        return (
            DrawingObservationRegionStatus.EXCLUDED,
            ("document_control_excluded_from_m2",),
        )
    if not crops:
        return (
            DrawingObservationRegionStatus.NEEDS_REVIEW,
            ("region_not_scheduled_for_m2",),
        )

    statuses = {crop.processing_status for crop in crops}
    incomplete = statuses.intersection(
        {
            DrawingCropProcessingStatus.PLANNED,
            DrawingCropProcessingStatus.DEFERRED,
            DrawingCropProcessingStatus.UNREADABLE,
            DrawingCropProcessingStatus.FAILED,
        }
    )
    issues: list[str] = []
    if incomplete:
        issues.extend(
            f"crop_{status.value}" for status in sorted(incomplete, key=lambda item: item.value)
        )
        issues.extend(
            sorted(
                {
                    crop.failure_code
                    for crop in crops
                    if crop.processing_status in incomplete and crop.failure_code is not None
                }
            )
        )
    if any(item.normalized_bbox is None or not item.evidence_ref.strip() for item in observations):
        issues.append("observation_image_evidence_missing")
    issues.extend(
        issue
        for issue in _region_completeness_issues(
            region_type,
            observations,
        )
        if issue not in issues
    )

    if observations:
        if issues:
            return DrawingObservationRegionStatus.NEEDS_REVIEW, tuple(issues)
        return DrawingObservationRegionStatus.EXTRACTED, ()
    if DrawingCropProcessingStatus.FAILED in statuses:
        return DrawingObservationRegionStatus.FAILED, tuple(issues)
    if incomplete:
        return DrawingObservationRegionStatus.NEEDS_REVIEW, tuple(issues)
    candidate_count = sum(crop.candidate_count for crop in crops)
    if candidate_count:
        return (
            DrawingObservationRegionStatus.NEEDS_REVIEW,
            ("crop_candidates_missing_from_observation_batch",),
        )
    return DrawingObservationRegionStatus.EMPTY, ()


def _region_completeness_issues(
    region_type: DrawingRegionType,
    observations: tuple[DrawingObservation, ...],
) -> tuple[str, ...]:
    if region_type is DrawingRegionType.GENERAL_TOLERANCE and any(
        observation.kind is DrawingFactKind.GENERAL_TOLERANCE
        and general_tolerance_row_is_incomplete(observation.value)
        for observation in observations
    ):
        return ("general_tolerance_row_incomplete",)
    if region_type is DrawingRegionType.TECHNICAL_REQUIREMENTS:
        line_numbers = {
            int(match.group(1))
            for observation in observations
            if (
                match := re.match(
                    r"\s*(\d{1,2})\s*[.、)]",
                    observation.evidence_text,
                )
            )
        }
        if (
            len(line_numbers) >= 2
            and set(range(min(line_numbers), max(line_numbers) + 1)) != line_numbers
        ):
            return ("technical_requirement_numbering_gap",)
    return ()


def general_tolerance_row_is_incomplete(value: str) -> bool:
    """Return whether a visible tolerance-table row lost its tolerance cell."""

    if not any(token in value for token in ("<", "≤", "＜", "~", "～")):
        return False
    if "±" in value or "+/-" in value:
        return False
    if "|" in value:
        _, tolerance = value.rsplit("|", 1)
        return re.search(r"[+-]?\s*\d", tolerance) is None
    return re.search(r"\+\s*\d+(?:[.,]\d+)?\s*/\s*-\s*\d", value) is None


def _observation_fingerprint(
    observations: tuple[DrawingObservation, ...],
    outcomes: tuple[DrawingObservationRegionOutcome, ...],
    unassigned: tuple[str, ...],
) -> str:
    payload = {
        "observations": [
            {
                "id": item.id,
                "kind": item.kind.value,
                "normalized_value": item.normalized_value or item.value,
                "evidence_ref": item.evidence_ref,
                "region_id": item.region_id,
            }
            for item in observations
        ],
        "outcomes": [
            {
                "region_id": item.region_id,
                "status": item.status.value,
                "observation_ids": item.observation_ids,
                "issue_codes": item.issue_codes,
            }
            for item in outcomes
        ],
        "unassigned": unassigned,
    }
    return sha256(
        json.dumps(
            payload,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()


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
    if evidence.normalized_bbox is None:
        return None
    center_x = evidence.normalized_bbox[0] + evidence.normalized_bbox[2] / 2
    center_y = evidence.normalized_bbox[1] + evidence.normalized_bbox[3] / 2
    containing = tuple(
        item
        for item in plan.regions
        if item.semantic_role is not DrawingLayoutSemanticRole.DOCUMENT_CONTROL
        and _contains(item.normalized_bbox, center_x, center_y)
    )
    return max(
        containing,
        key=lambda item: (
            int(item.region_type is region_type),
            int(item.semantic_role is DrawingLayoutSemanticRole.MANUFACTURING),
            item.confidence,
            -(item.normalized_bbox[2] * item.normalized_bbox[3]),
        ),
        default=None,
    )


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


def _coalesce_subsumed_observations(
    observations: tuple[DrawingObservation, ...],
) -> tuple[DrawingObservation, ...]:
    """Collapse OCR spacing aliases and fragments of the same textual annotation."""

    clusters: list[list[DrawingObservation]] = []
    for observation in sorted(
        observations,
        key=lambda item: (-len(_compact_annotation_text(item.value)), item.id),
    ):
        cluster = next(
            (
                candidate_cluster
                for candidate_cluster in clusters
                if any(
                    _same_subsumed_annotation(candidate, observation)
                    for candidate in candidate_cluster
                )
            ),
            None,
        )
        if cluster is None:
            clusters.append([observation])
        else:
            cluster.append(observation)
    merged = tuple(_merge_subsumed_cluster(cluster) for cluster in clusters)
    return tuple(sorted(merged, key=lambda item: item.id))


def _merge_subsumed_cluster(
    observations: list[DrawingObservation],
) -> DrawingObservation:
    merged = observations[0]
    for observation in observations[1:]:
        merged = _merge_subsumed_observations(
            merged,
            observation,
        )
    return merged


def _same_subsumed_annotation(
    left: DrawingObservation,
    right: DrawingObservation,
) -> bool:
    if (
        left.kind is not right.kind
        or left.kind not in _TEXTUAL_SUBSUMPTION_FACTS
        or left.attachment_id != right.attachment_id
        or left.page != right.page
        or not _bbox_text_annotation_match(
            left.normalized_bbox,
            right.normalized_bbox,
        )
    ):
        return False
    left_text = _compact_annotation_text(left.value)
    right_text = _compact_annotation_text(right.value)
    shorter, longer = sorted((left_text, right_text), key=len)
    return len(shorter) >= 4 and shorter in longer


def _merge_subsumed_observations(
    left: DrawingObservation,
    right: DrawingObservation,
) -> DrawingObservation:
    primary = max(
        (left, right),
        key=lambda item: (
            len(_compact_annotation_text(item.value)),
            _observation_priority(item),
        ),
    )
    evidence_refs = tuple(sorted({*left.evidence_refs, *right.evidence_refs}))
    return replace(
        primary,
        id=_observation_id(primary.kind, primary.value, evidence_refs),
        source_confidence=primary.source_confidence,
        evidence_refs=evidence_refs,
        sources=tuple(sorted({*left.sources, *right.sources})),
    )


def _compact_annotation_text(value: str) -> str:
    return re.sub(r"[\s,，。.;；:：、]+", "", value.casefold())


def _assemble_split_dimension_callouts(
    observations: tuple[DrawingObservation, ...],
) -> tuple[DrawingObservation, ...]:
    """Rejoin a nominal and its stacked deviations into one physical annotation."""

    consumed: set[str] = set()
    assembled: list[DrawingObservation] = []
    for nominal in (
        observation for observation in observations if _is_dimension_nominal(observation)
    ):
        if nominal.id in consumed:
            continue
        deviations = tuple(
            sorted(
                (
                    candidate
                    for candidate in observations
                    if candidate.id not in consumed
                    and candidate.id != nominal.id
                    and _is_nearby_deviation(nominal, candidate)
                ),
                key=lambda item: (
                    item.normalized_bbox[1] if item.normalized_bbox is not None else 0,
                    item.id,
                ),
            )
        )
        selected_deviations: tuple[DrawingObservation, ...]
        if len(deviations) == 1 and _is_symmetric_deviation(deviations[0].value):
            selected_deviations = deviations
            suffix = deviations[0].value.strip()
        elif len(deviations) == 2 and _is_valid_stacked_deviation_pair(
            deviations[0].value,
            deviations[1].value,
        ):
            selected_deviations = deviations
            suffix = f"{deviations[0].value.strip()}/{deviations[1].value.strip()}"
        else:
            continue
        value = f"{_canonical_nominal_text(nominal)} {suffix}"
        evidence_refs = tuple(
            sorted(
                {
                    *nominal.evidence_refs,
                    *(
                        evidence_ref
                        for deviation in selected_deviations
                        for evidence_ref in deviation.evidence_refs
                    ),
                }
            )
        )
        annotation_bbox = _union_observation_bboxes((nominal, *selected_deviations))
        annotation_evidence_ref = _region_evidence_ref(
            nominal.evidence_ref,
            annotation_bbox,
        )
        evidence_refs = tuple(sorted({annotation_evidence_ref, *evidence_refs}))
        assembled.append(
            replace(
                nominal,
                id=_observation_id(nominal.kind, value, evidence_refs),
                value=value,
                evidence_ref=annotation_evidence_ref,
                evidence_text=" | ".join(
                    (
                        nominal.evidence_text.strip(),
                        *(deviation.evidence_text.strip() for deviation in selected_deviations),
                    )
                ),
                normalized_bbox=annotation_bbox,
                source_confidence=min(
                    (
                        nominal.source_confidence,
                        *(deviation.source_confidence for deviation in selected_deviations),
                    )
                ),
                evidence_refs=evidence_refs,
                sources=tuple(
                    sorted(
                        {
                            *nominal.sources,
                            *(
                                source
                                for deviation in selected_deviations
                                for source in deviation.sources
                            ),
                        }
                    )
                ),
                normalized_value=value,
            )
        )
        consumed.update(
            {
                nominal.id,
                *(deviation.id for deviation in selected_deviations),
            }
        )
    assembled.extend(observation for observation in observations if observation.id not in consumed)
    return tuple(sorted(assembled, key=lambda item: item.id))


def _is_dimension_nominal(observation: DrawingObservation) -> bool:
    value = observation.value.strip()
    return (
        observation.kind is DrawingFactKind.DIMENSIONAL_TOLERANCE
        and observation.region_id is not None
        and observation.normalized_bbox is not None
        and bool(
            re.fullmatch(
                r"(?:[φ⌀ØRr]\s*)?(?!0(?:[.,]0+)?$)\d+(?:[.,]\d+)?",
                value,
            )
        )
    )


def _is_nearby_deviation(
    nominal: DrawingObservation,
    candidate: DrawingObservation,
) -> bool:
    if (
        nominal.region_id is None
        or candidate.kind is not DrawingFactKind.DIMENSIONAL_TOLERANCE
        or candidate.attachment_id != nominal.attachment_id
        or candidate.page != nominal.page
        or candidate.region_id != nominal.region_id
        or candidate.normalized_bbox is None
        or nominal.normalized_bbox is None
        or re.fullmatch(
            r"(?:±|[+-])?(?:\d+(?:[.,]\d+)?|[.,]\d+)",
            candidate.value.strip(),
        )
        is None
    ):
        return False
    nominal_right = nominal.normalized_bbox[0] + nominal.normalized_bbox[2]
    candidate_center_y = candidate.normalized_bbox[1] + candidate.normalized_bbox[3] / 2
    nominal_center_y = nominal.normalized_bbox[1] + nominal.normalized_bbox[3] / 2
    horizontal_gap = candidate.normalized_bbox[0] - nominal_right
    return -0.01 <= horizontal_gap <= 0.04 and abs(candidate_center_y - nominal_center_y) <= max(
        0.035, nominal.normalized_bbox[3] * 1.25
    )


def _union_observation_bboxes(
    observations: tuple[DrawingObservation, ...],
) -> tuple[float, float, float, float]:
    boxes = tuple(item.normalized_bbox for item in observations if item.normalized_bbox is not None)
    if not boxes:
        raise ValueError("Dimension assembly requires bounded visual evidence.")
    left = min(box[0] for box in boxes)
    top = min(box[1] for box in boxes)
    right = max(box[0] + box[2] for box in boxes)
    bottom = max(box[1] + box[3] for box in boxes)
    return left, top, right - left, bottom - top


def _region_evidence_ref(
    evidence_ref: str,
    bbox: tuple[float, float, float, float],
) -> str:
    match = re.fullmatch(
        r"(drawing:[0-9a-f]{64}:page:\d+):(?:region:[^:]+|line:\d+)",
        evidence_ref,
    )
    if match is None:
        return evidence_ref
    locator = ",".join(f"{value:.6f}".rstrip("0").rstrip(".") for value in bbox)
    return f"{match.group(1)}:region:{locator}"


def _is_symmetric_deviation(value: str) -> bool:
    return (
        re.fullmatch(
            r"±(?:\d+(?:[.,]\d+)?|[.,]\d+)",
            value.strip(),
        )
        is not None
    )


def _is_valid_stacked_deviation_pair(
    upper: str,
    lower: str,
) -> bool:
    try:
        upper_value = float(upper.strip().replace(",", "."))
        lower_value = float(lower.strip().replace(",", "."))
    except ValueError:
        return False
    return upper_value >= 0 and lower_value <= 0


def _canonical_nominal_text(observation: DrawingObservation) -> str:
    value = _canonical_dimension_text(observation.value)
    if re.search(r"[φ⌀Ø]", observation.evidence_text, re.IGNORECASE):
        return value if re.match(r"φ", value, re.IGNORECASE) else f"φ{value}"
    if re.search(r"(?<![A-Za-z])R\s*\d", observation.evidence_text):
        return value if re.match(r"R", value, re.IGNORECASE) else f"R{value}"
    return value


def _canonical_dimension_text(value: str) -> str:
    return re.sub(r"[⌀Ø]", "φ", value.strip())


def _same_observation_alias(
    left: DrawingObservation,
    right: DrawingObservation,
) -> bool:
    same_sources = not set(left.sources).isdisjoint(right.sources)
    if (
        left.kind is not right.kind
        or _normalized(left.normalized_value or left.value)
        != _normalized(right.normalized_value or right.value)
        or left.attachment_id != right.attachment_id
        or left.page != right.page
        or (
            not (
                _bbox_strict_alias_match(
                    left.normalized_bbox,
                    right.normalized_bbox,
                )
                or _bbox_containment_match(
                    left.normalized_bbox,
                    right.normalized_bbox,
                )
            )
            if same_sources
            else not _bbox_alias_match(
                left.normalized_bbox,
                right.normalized_bbox,
            )
        )
    ):
        return False
    if (
        left.subject_ref is not None
        and right.subject_ref is not None
        and left.subject_ref != right.subject_ref
    ):
        return False
    left_binding = _binding_hint_signature(left)
    right_binding = _binding_hint_signature(right)
    return not (any(left_binding) and any(right_binding) and left_binding != right_binding)


def _binding_hint_signature(
    observation: DrawingObservation,
) -> tuple[
    str | None,
    str | None,
    object,
    str | None,
    float | None,
    str | None,
    tuple[float, float, float, float] | None,
]:
    return (
        observation.subject_ref,
        observation.subject_hint,
        observation.feature_type_hint,
        observation.feature_label_hint,
        observation.binding_confidence_hint,
        observation.binding_basis_hint,
        observation.binding_evidence_bbox,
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
        value.casefold().replace("×", "x").replace("，", ",").replace("–", "-").replace("−", "-")
    )
    return " ".join(normalized.split())


def _bbox_close(
    left: tuple[float, float, float, float] | None,
    right: tuple[float, float, float, float] | None,
) -> bool:
    return (
        left is not None
        and right is not None
        and all(abs(a - b) <= 0.015 for a, b in zip(left, right, strict=True))
    )


def _bbox_alias_match(
    left: tuple[float, float, float, float] | None,
    right: tuple[float, float, float, float] | None,
) -> bool:
    return _bbox_iou(left, right) >= 0.6


def _bbox_strict_alias_match(
    left: tuple[float, float, float, float] | None,
    right: tuple[float, float, float, float] | None,
) -> bool:
    return _bbox_iou(left, right) >= 0.8


def _bbox_iou(
    left: tuple[float, float, float, float] | None,
    right: tuple[float, float, float, float] | None,
) -> float:
    if left is None or right is None:
        return 0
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
    return intersection / union if union > 0 else 0


def _bbox_containment_match(
    left: tuple[float, float, float, float] | None,
    right: tuple[float, float, float, float] | None,
) -> bool:
    if left is None or right is None:
        return False
    left_right = left[0] + left[2]
    left_bottom = left[1] + left[3]
    right_right = right[0] + right[2]
    right_bottom = right[1] + right[3]
    intersection = max(
        0.0,
        min(left_right, right_right) - max(left[0], right[0]),
    ) * max(
        0.0,
        min(left_bottom, right_bottom) - max(left[1], right[1]),
    )
    smaller = min(left[2] * left[3], right[2] * right[3])
    return smaller > 0 and intersection / smaller >= 0.70


def _bbox_text_annotation_match(
    left: tuple[float, float, float, float] | None,
    right: tuple[float, float, float, float] | None,
) -> bool:
    if _bbox_containment_match(left, right):
        return True
    if left is None or right is None:
        return False
    left_center_y = left[1] + left[3] / 2
    right_center_y = right[1] + right[3] / 2
    horizontal_overlap = max(
        0.0,
        min(left[0] + left[2], right[0] + right[2]) - max(left[0], right[0]),
    )
    return (
        abs(left_center_y - right_center_y) <= max(left[3], right[3]) * 0.8
        and horizontal_overlap / min(left[2], right[2]) >= 0.5
    )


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
