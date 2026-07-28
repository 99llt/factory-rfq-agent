"""M4 feature binding with distinct extraction and binding confidence."""

from __future__ import annotations

import re
from collections import defaultdict
from hashlib import sha256

from .ir import (
    DrawingBindingStatus,
    DrawingFeature,
    DrawingFeatureBinding,
    DrawingFeatureGraph,
    DrawingFeatureType,
    DrawingObservation,
)
from .model import DrawingFactKind

_PART_LEVEL_FACTS = frozenset(
    {
        DrawingFactKind.DRAWING_NUMBER,
        DrawingFactKind.REVISION,
        DrawingFactKind.PART_NAME,
        DrawingFactKind.MATERIAL,
        DrawingFactKind.WEIGHT,
        DrawingFactKind.DECLARED_UNIT,
        DrawingFactKind.GENERAL_TOLERANCE,
        DrawingFactKind.HEAT_TREATMENT,
        DrawingFactKind.INSPECTION_REQUIREMENT,
        DrawingFactKind.TECHNICAL_NOTE,
        DrawingFactKind.CAD_UNIT,
        DrawingFactKind.CAD_BODY_COUNT,
        DrawingFactKind.CAD_BOUNDING_BOX,
        DrawingFactKind.CAD_VOLUME,
        DrawingFactKind.CAD_SURFACE_AREA,
    }
)


def build_feature_graph(
    observations: tuple[DrawingObservation, ...],
) -> DrawingFeatureGraph:
    features_by_key: dict[str, list[DrawingObservation]] = defaultdict(list)
    feature_meta: dict[str, tuple[DrawingFeatureType, str, str, int | None]] = {}
    bindings: list[DrawingFeatureBinding] = []

    for observation in observations:
        feature_type = observation.feature_type_hint or _feature_type(observation)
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
    if observation.kind in _PART_LEVEL_FACTS:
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
