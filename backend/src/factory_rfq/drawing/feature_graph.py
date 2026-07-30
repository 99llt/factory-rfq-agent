"""M3 annotation-to-feature binding with independent visual evidence."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping
from hashlib import sha256
from typing import cast

from .ir import (
    DrawingBindingEvaluation,
    DrawingBindingEvaluationStatus,
    DrawingBindingStatus,
    DrawingFeature,
    DrawingFeatureBinding,
    DrawingFeatureBindingHint,
    DrawingFeatureGraph,
    DrawingFeatureType,
    DrawingObservation,
    NormalizedBbox,
    drawing_binding_evaluation_fingerprint,
)
from .model import DrawingFactKind

M3_PART_LEVEL_FACTS = frozenset(
    {
        DrawingFactKind.DRAWING_NUMBER,
        DrawingFactKind.REVISION,
        DrawingFactKind.PART_NAME,
        DrawingFactKind.MATERIAL,
        DrawingFactKind.WEIGHT,
        DrawingFactKind.DECLARED_UNIT,
        DrawingFactKind.GENERAL_TOLERANCE,
        DrawingFactKind.CAD_UNIT,
        DrawingFactKind.CAD_BODY_COUNT,
        DrawingFactKind.CAD_BOUNDING_BOX,
        DrawingFactKind.CAD_VOLUME,
        DrawingFactKind.CAD_SURFACE_AREA,
    }
)


def build_feature_graph(
    observations: tuple[DrawingObservation, ...],
    *,
    binding_hints: tuple[DrawingFeatureBindingHint, ...] | None = None,
    valid_view_regions: Mapping[
        str,
        tuple[str, int, NormalizedBbox],
    ]
    | None = None,
) -> DrawingFeatureGraph:
    features_by_key: dict[str, list[DrawingObservation]] = defaultdict(list)
    feature_meta: dict[str, tuple[DrawingFeatureType, str, str, int | None]] = {}
    bindings: list[DrawingFeatureBinding] = []
    hints_by_observation: dict[str, list[DrawingFeatureBindingHint]] = defaultdict(list)
    if binding_hints is not None:
        for hint in binding_hints:
            hints_by_observation[hint.observation_id].append(hint)
    canonical_feature_refs = _m3_canonical_feature_refs(binding_hints or ())

    for observation in observations:
        feature_type = observation.feature_type_hint or _feature_type(observation)
        view_region_id: str | None = None
        binding_evidence_bbox = None
        if binding_hints is not None and observation.kind not in M3_PART_LEVEL_FACTS:
            (
                key,
                label,
                page,
                feature_type,
                status,
                confidence,
                reasons,
                view_region_id,
                binding_evidence_bbox,
            ) = _m3_binding_decision(
                observation,
                tuple(hints_by_observation.get(observation.id, ())),
                valid_view_regions=valid_view_regions or {},
                canonical_feature_ref=canonical_feature_refs.get(observation.id),
            )
        else:
            key, label, page, status, confidence, reasons = _binding_decision(
                observation,
                feature_type,
            )
        feature_id: str | None = None
        if key is not None:
            feature_id = _feature_id(key)
            features_by_key[key].append(observation)
            feature_meta[key] = (
                (
                    feature_type
                    if status is DrawingBindingStatus.BOUND
                    else DrawingFeatureType.UNKNOWN_FEATURE
                ),
                label,
                observation.attachment_id,
                page,
            )
        bindings.append(
            DrawingFeatureBinding(
                observation_id=observation.id,
                feature_id=feature_id,
                confidence=confidence,
                status=status,
                reason_codes=reasons,
                view_region_id=view_region_id,
                binding_evidence_bbox=binding_evidence_bbox,
            )
        )

    features = tuple(
        DrawingFeature(
            id=_feature_id(key),
            feature_type=feature_meta[key][0],
            label=feature_meta[key][1],
            attachment_id=feature_meta[key][2],
            page=feature_meta[key][3],
            observation_ids=tuple(sorted(item.id for item in grouped)),
        )
        for key, grouped in sorted(features_by_key.items())
    )
    return DrawingFeatureGraph(
        features=features,
        bindings=tuple(sorted(bindings, key=lambda item: item.observation_id)),
    )


def evaluate_feature_bindings(
    graph: DrawingFeatureGraph,
    *,
    executed: bool,
    issue_codes: tuple[str, ...],
    eligible_observation_ids: tuple[str, ...],
) -> DrawingBindingEvaluation:
    eligible_ids = frozenset(eligible_observation_ids)
    evaluated_bindings = tuple(
        item for item in graph.bindings if item.observation_id in eligible_ids
    )
    counts = {
        status: sum(1 for item in evaluated_bindings if item.status is status)
        for status in DrawingBindingStatus
    }
    status = (
        DrawingBindingEvaluationStatus.NOT_RUN
        if not executed
        else DrawingBindingEvaluationStatus.FAILED
        if issue_codes
        else DrawingBindingEvaluationStatus.COMPLETED
    )
    return DrawingBindingEvaluation(
        status=status,
        observation_count=len(evaluated_bindings),
        bound_count=counts[DrawingBindingStatus.BOUND],
        ambiguous_count=counts[DrawingBindingStatus.AMBIGUOUS],
        unbound_count=counts[DrawingBindingStatus.UNBOUND],
        issue_codes=issue_codes,
        fingerprint=drawing_binding_evaluation_fingerprint(
            status=status,
            issue_codes=issue_codes,
            bindings=evaluated_bindings,
        ),
        eligible_observation_ids=tuple(sorted(eligible_ids)),
    )


def _m3_binding_decision(
    observation: DrawingObservation,
    hints: tuple[DrawingFeatureBindingHint, ...],
    *,
    valid_view_regions: Mapping[
        str,
        tuple[str, int, NormalizedBbox],
    ],
    canonical_feature_ref: str | None,
) -> tuple[
    str | None,
    str,
    int | None,
    DrawingFeatureType,
    DrawingBindingStatus,
    float,
    tuple[str, ...],
    str | None,
    tuple[float, float, float, float] | None,
]:
    if len(hints) != 1:
        return (
            None,
            "未绑定特征",
            observation.page,
            DrawingFeatureType.UNKNOWN_FEATURE,
            DrawingBindingStatus.UNBOUND,
            0.0,
            (
                "m3_binding_not_returned"
                if not hints
                else "m3_conflicting_binding_results",
            ),
            None,
            None,
        )
    hint = hints[0]
    if hint.status is DrawingBindingStatus.AMBIGUOUS:
        view_region = (
            valid_view_regions.get(hint.view_region_id)
            if hint.view_region_id is not None
            else None
        )
        return (
            None,
            "未绑定特征",
            observation.page,
            DrawingFeatureType.UNKNOWN_FEATURE,
            DrawingBindingStatus.AMBIGUOUS,
            round(min(hint.confidence, 0.81), 4),
            ("m3_spatial_view_binding", "feature_identity_unconfirmed"),
            hint.view_region_id if view_region is not None else None,
            hint.evidence_bbox,
        )
    if hint.status is not DrawingBindingStatus.BOUND:
        return (
            None,
            "未绑定特征",
            observation.page,
            DrawingFeatureType.UNKNOWN_FEATURE,
            DrawingBindingStatus.UNBOUND,
            round(hint.confidence, 4),
            ("m3_explicitly_unbound",),
            None,
            None,
        )
    view_region = (
        valid_view_regions.get(hint.view_region_id)
        if hint.view_region_id is not None
        else None
    )
    evidence_covers_annotation = (
        hint.evidence_bbox is not None
        and observation.normalized_bbox is not None
        and _bbox_overlap_ratio(
            hint.evidence_bbox,
            observation.normalized_bbox,
        )
        >= 0.5
    )
    evidence_reaches_view = (
        hint.evidence_bbox is not None
        and view_region is not None
        and _bbox_intersection_area(
            hint.evidence_bbox,
            view_region[2],
        )
        > 0
    )
    feature_is_in_view = (
        hint.feature_bbox is not None
        and view_region is not None
        and _bbox_overlap_ratio(
            view_region[2],
            hint.feature_bbox,
        )
        >= 0.5
    )
    evidence_covers_feature = (
        hint.evidence_bbox is not None
        and hint.feature_bbox is not None
        and _bbox_overlap_ratio(
            hint.evidence_bbox,
            hint.feature_bbox,
        )
        >= 0.5
    )
    evidence_is_independent = (
        hint.confidence >= 0.82
        and hint.feature_type
        not in {
            None,
            DrawingFeatureType.UNKNOWN,
            DrawingFeatureType.UNKNOWN_FEATURE,
        }
        and hint.feature_label is not None
        and hint.feature_ref is not None
        and hint.feature_bbox is not None
        and canonical_feature_ref is not None
        and view_region is not None
        and view_region[0] == observation.attachment_id
        and view_region[1] == observation.page
        and hint.binding_basis
        in {
            "leader",
            "arrow",
            "extension_lines",
            "view_geometry",
            "explicit_callout",
        }
        and hint.evidence_bbox is not None
        and evidence_covers_annotation
        and evidence_reaches_view
        and feature_is_in_view
        and evidence_covers_feature
    )
    if not evidence_is_independent:
        return (
            None,
            "未绑定特征",
            observation.page,
            DrawingFeatureType.UNKNOWN_FEATURE,
            DrawingBindingStatus.UNBOUND,
            round(min(hint.confidence, 0.81), 4),
            ("m3_binding_rejected", "independent_binding_evidence_missing"),
            hint.view_region_id if view_region is not None else None,
            hint.evidence_bbox,
        )
    assert hint.feature_type is not None
    assert hint.feature_label is not None
    assert hint.feature_ref is not None
    assert canonical_feature_ref is not None
    assert hint.view_region_id is not None
    return (
        _m3_feature_key(
            observation,
            hint.feature_type,
            canonical_feature_ref,
            hint.view_region_id,
        ),
        hint.feature_label,
        observation.page,
        hint.feature_type,
        DrawingBindingStatus.BOUND,
        round(hint.confidence, 4),
        ("m3_visual_binding", f"binding_basis:{hint.binding_basis}"),
        hint.view_region_id,
        hint.evidence_bbox,
    )


def _binding_decision(
    observation: DrawingObservation,
    feature_type: DrawingFeatureType,
) -> tuple[
    str | None,
    str,
    int | None,
    DrawingBindingStatus,
    float,
    tuple[str, ...],
]:
    if observation.kind in M3_PART_LEVEL_FACTS:
        key = f"{observation.attachment_id}|part"
        return (
            key,
            "零件整体",
            None,
            DrawingBindingStatus.BOUND,
            0.98,
            ("part_level_fact",),
        )

    if observation.subject_ref is not None:
        confidence = observation.binding_confidence_hint or 0.96
        return (
            f"{observation.attachment_id}|subject-ref|{observation.subject_ref}",
            observation.feature_label_hint
            or observation.subject_hint
            or observation.subject_ref,
            observation.page,
            DrawingBindingStatus.BOUND,
            round(confidence, 4),
            ("confirmed_subject_reference",),
        )

    if observation.feature_label_hint is not None:
        confidence = observation.binding_confidence_hint or 0.8
        independently_supported = (
            confidence >= 0.82
            and observation.binding_basis_hint
            in {
                "leader",
                "arrow",
                "extension_lines",
                "view_geometry",
                "explicit_callout",
            }
            and observation.binding_evidence_bbox is not None
        )
        status = (
            DrawingBindingStatus.BOUND
            if independently_supported
            else DrawingBindingStatus.AMBIGUOUS
        )
        resolved_type = (
            feature_type
            if independently_supported
            else DrawingFeatureType.UNKNOWN_FEATURE
        )
        return (
            _localized_key(
                observation,
                resolved_type,
                observation.feature_label_hint,
            ),
            observation.feature_label_hint,
            observation.page,
            status,
            round(confidence, 4),
            (
                ("vision_feature_binding", "independent_binding_evidence")
                if independently_supported
                else (
                    "vision_feature_binding",
                    "binding_evidence_missing",
                    "feature_identity_unconfirmed",
                )
            ),
        )

    if observation.subject_hint is not None:
        # Legacy subject_hint is a model-generated candidate label.  It is not
        # evidence that arrows or extension lines actually prove the scope.
        confidence = min(0.69, max(0.4, observation.source_confidence * 0.68))
        return (
            _localized_key(
                observation,
                DrawingFeatureType.UNKNOWN_FEATURE,
                observation.subject_hint,
            ),
            observation.subject_hint,
            observation.page,
            DrawingBindingStatus.AMBIGUOUS,
            round(confidence, 4),
            ("legacy_subject_hint", "feature_identity_unconfirmed"),
        )

    if observation.normalized_bbox is not None:
        label = f"{_feature_label(feature_type)}（第 {observation.page} 页局部）"
        return (
            _localized_key(
                observation,
                DrawingFeatureType.UNKNOWN_FEATURE,
                label,
            ),
            label,
            observation.page,
            (
                DrawingBindingStatus.AMBIGUOUS
                if feature_type is not DrawingFeatureType.UNKNOWN_FEATURE
                else DrawingBindingStatus.UNBOUND
            ),
            0.45 if feature_type is not DrawingFeatureType.UNKNOWN_FEATURE else 0.2,
            ("spatial_occurrence_only", "feature_identity_unconfirmed"),
        )

    return (
        _localized_key(observation, DrawingFeatureType.UNKNOWN_FEATURE, "未知特征"),
        "未知特征",
        observation.page,
        DrawingBindingStatus.UNBOUND,
        0.1,
        ("missing_feature_evidence",),
    )


def _feature_type(observation: DrawingObservation) -> DrawingFeatureType:
    if observation.kind is DrawingFactKind.THREAD:
        return DrawingFeatureType.THREAD
    if observation.kind is DrawingFactKind.SURFACE_TREATMENT:
        return DrawingFeatureType.SURFACE
    if observation.kind is DrawingFactKind.SURFACE_ROUGHNESS:
        return DrawingFeatureType.SURFACE
    if observation.kind in {
        DrawingFactKind.DIMENSIONAL_TOLERANCE,
        DrawingFactKind.GEOMETRIC_TOLERANCE,
        DrawingFactKind.CAD_BASIC_FEATURE,
        DrawingFactKind.CAD_EXPLICIT_PMI,
    }:
        text = " ".join(
            item
            for item in (
                observation.value,
                observation.subject_hint or "",
                observation.feature_label_hint or "",
            )
            if item
        ).casefold()
        if re.search(r"(孔|hole|bore|⌀|ø|φ)", text):
            return DrawingFeatureType.BORE
        if re.search(r"(槽|slot|groove)", text):
            return DrawingFeatureType.SLOT
        if re.search(r"(轴|shaft|外圆)", text):
            return DrawingFeatureType.OUTER_CYLINDER
        if re.search(r"(台阶|step|shoulder)", text):
            return DrawingFeatureType.STEP
        if re.search(r"(外形|overall|envelope|包络)", text):
            return DrawingFeatureType.OVERALL_ENVELOPE
        if re.search(r"(基准|datum)", text):
            return DrawingFeatureType.DATUM
    return DrawingFeatureType.UNKNOWN_FEATURE


def _localized_key(
    observation: DrawingObservation,
    feature_type: DrawingFeatureType,
    label: str,
) -> str:
    bbox = (
        ",".join(f"{item:.3f}" for item in observation.normalized_bbox)
        if observation.normalized_bbox is not None
        else "no-bbox"
    )
    return (
        f"{observation.attachment_id}|{observation.page}|{feature_type.value}|"
        f"{label.casefold().strip()}|{bbox}"
    )


def _m3_feature_key(
    observation: DrawingObservation,
    feature_type: DrawingFeatureType,
    feature_ref: str,
    view_region_id: str,
) -> str:
    return (
        f"{observation.attachment_id}|{observation.page}|{view_region_id}|"
        f"{feature_type.value}|{feature_ref.casefold().strip()}"
    )


def _m3_canonical_feature_refs(
    hints: tuple[DrawingFeatureBindingHint, ...],
) -> dict[str, str]:
    grouped: dict[
        tuple[str, DrawingFeatureType],
        list[dict[str, object]],
    ] = defaultdict(list)
    for hint in sorted(hints, key=lambda item: item.observation_id):
        if (
            hint.status is not DrawingBindingStatus.BOUND
            or hint.view_region_id is None
            or hint.feature_type is None
            or hint.feature_bbox is None
        ):
            continue
        clusters = grouped[(hint.view_region_id, hint.feature_type)]
        matched = next(
            (
                cluster
                for cluster in clusters
                if _bbox_iou(
                    cast(NormalizedBbox, cluster["bbox"]),
                    hint.feature_bbox,
                )
                >= 0.6
            ),
            None,
        )
        if matched is None:
            clusters.append(
                {
                    "bbox": hint.feature_bbox,
                    "observation_ids": [hint.observation_id],
                }
            )
            continue
        matched["bbox"] = _bbox_union(
            cast(NormalizedBbox, matched["bbox"]),
            hint.feature_bbox,
        )
        cast(list[str], matched["observation_ids"]).append(hint.observation_id)

    canonical: dict[str, str] = {}
    for (view_region_id, feature_type), clusters in grouped.items():
        for cluster in clusters:
            bbox = cast(NormalizedBbox, cluster["bbox"])
            bbox_key = ",".join(f"{value:.4f}" for value in bbox)
            feature_ref = sha256(
                f"{view_region_id}|{feature_type.value}|{bbox_key}".encode()
            ).hexdigest()[:20]
            for observation_id in cast(list[str], cluster["observation_ids"]):
                canonical[observation_id] = feature_ref
    return canonical


def _bbox_intersection_area(
    left: NormalizedBbox,
    right: NormalizedBbox,
) -> float:
    overlap_width = max(
        0.0,
        min(left[0] + left[2], right[0] + right[2]) - max(left[0], right[0]),
    )
    overlap_height = max(
        0.0,
        min(left[1] + left[3], right[1] + right[3]) - max(left[1], right[1]),
    )
    return overlap_width * overlap_height


def _bbox_union(
    left: NormalizedBbox,
    right: NormalizedBbox,
) -> NormalizedBbox:
    x = min(left[0], right[0])
    y = min(left[1], right[1])
    right_edge = max(left[0] + left[2], right[0] + right[2])
    bottom_edge = max(left[1] + left[3], right[1] + right[3])
    return (
        x,
        y,
        right_edge - x,
        bottom_edge - y,
    )


def _bbox_iou(
    left: NormalizedBbox,
    right: NormalizedBbox,
) -> float:
    intersection = _bbox_intersection_area(left, right)
    return intersection / max(
        left[2] * left[3] + right[2] * right[3] - intersection,
        1e-9,
    )


def _bbox_overlap_ratio(
    evidence: NormalizedBbox,
    target: NormalizedBbox,
) -> float:
    return _bbox_intersection_area(evidence, target) / max(
        target[2] * target[3],
        1e-9,
    )


def _feature_id(key: str) -> str:
    return f"feature-{sha256(key.encode()).hexdigest()[:20]}"


def _feature_label(value: DrawingFeatureType) -> str:
    return {
        DrawingFeatureType.PART: "零件整体",
        DrawingFeatureType.THREAD: "螺纹特征",
        DrawingFeatureType.BORE: "孔特征",
        DrawingFeatureType.OUTER_CYLINDER: "外圆特征",
        DrawingFeatureType.SLOT: "槽特征",
        DrawingFeatureType.STEP: "台阶特征",
        DrawingFeatureType.OVERALL_ENVELOPE: "整体包络",
        DrawingFeatureType.SURFACE: "表面特征",
        DrawingFeatureType.DATUM: "基准特征",
        DrawingFeatureType.HOLE_PATTERN: "孔组特征",
        DrawingFeatureType.UNKNOWN_FEATURE: "未知特征",
        DrawingFeatureType.UNKNOWN: "未知特征",
    }[value]
