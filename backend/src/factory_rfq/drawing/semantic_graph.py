"""Evidence-linked M4 semantic relations built from observations and bindings."""

from __future__ import annotations

from hashlib import sha256

from .ir import (
    DrawingBindingStatus,
    DrawingFeatureGraph,
    DrawingObservation,
    DrawingPagePlan,
    DrawingRelation,
    DrawingRelationType,
    DrawingRequirement,
    DrawingRequirementKind,
    DrawingUncertainty,
    DrawingView,
)
from .model import DrawingFactKind

_NON_QUOTE_FIELDS = frozenset(
    {
        DrawingFactKind.DRAWING_NUMBER,
        DrawingFactKind.REVISION,
        DrawingFactKind.PART_NAME,
    }
)


def build_semantic_graph(
    *,
    pages: tuple[DrawingPagePlan, ...],
    observations: tuple[DrawingObservation, ...],
    feature_graph: DrawingFeatureGraph,
) -> tuple[
    tuple[DrawingView, ...],
    tuple[DrawingRelation, ...],
    tuple[DrawingRequirement, ...],
    tuple[DrawingUncertainty, ...],
]:
    views = _views(pages)
    bindings_by_observation = {
        item.observation_id: item for item in feature_graph.bindings
    }
    relations: list[DrawingRelation] = []
    relation_ids_by_observation: dict[str, list[str]] = {
        item.id: [] for item in observations
    }

    for observation in observations:
        view = _containing_view(observation, views)
        if view is not None:
            relation = _relation(
                relation_type=DrawingRelationType.SHOWN_IN_VIEW,
                observation=observation,
                target_id=view.id,
                confidence=min(observation.source_confidence, view.confidence),
                status=DrawingBindingStatus.BOUND,
                reasons=("spatially_inside_view_region",),
            )
            relations.append(relation)
            relation_ids_by_observation[observation.id].append(relation.id)

        binding = bindings_by_observation[observation.id]
        relation_type = _scope_relation_type(observation.kind)
        if binding.feature_id is not None and relation_type is not None:
            relation = _relation(
                relation_type=relation_type,
                observation=observation,
                target_id=binding.feature_id,
                confidence=binding.confidence,
                status=binding.status,
                reasons=binding.reason_codes,
                binding_evidence_bbox=observation.binding_evidence_bbox,
            )
            relations.append(relation)
            relation_ids_by_observation[observation.id].append(relation.id)

    observations_by_subject: dict[str, list[DrawingObservation]] = {}
    for observation in observations:
        if observation.subject_ref is not None:
            observations_by_subject.setdefault(observation.subject_ref, []).append(
                observation
            )
    for grouped in observations_by_subject.values():
        if len({item.page for item in grouped}) < 2:
            continue
        for observation in grouped:
            binding = bindings_by_observation[observation.id]
            if binding.feature_id is None:
                continue
            relation = _relation(
                relation_type=DrawingRelationType.SAME_FEATURE_ACROSS_VIEWS,
                observation=observation,
                target_id=binding.feature_id,
                confidence=binding.confidence,
                status=binding.status,
                reasons=("stable_subject_ref_across_views",),
            )
            relations.append(relation)
            relation_ids_by_observation[observation.id].append(relation.id)

    general_tolerances = tuple(
        item
        for item in observations
        if item.kind is DrawingFactKind.GENERAL_TOLERANCE
    )
    for observation in observations:
        if observation.kind not in {
            DrawingFactKind.DIMENSIONAL_TOLERANCE,
            DrawingFactKind.GEOMETRIC_TOLERANCE,
        }:
            continue
        general = next(
            (
                item
                for item in general_tolerances
                if item.attachment_id == observation.attachment_id
            ),
            None,
        )
        if general is None:
            continue
        binding = bindings_by_observation[observation.id]
        relation = DrawingRelation(
            id=_stable_id(
                "relation",
                DrawingRelationType.EXCEPTION_TO_GENERAL_RULE.value,
                observation.id,
                general.id,
            ),
            relation_type=DrawingRelationType.EXCEPTION_TO_GENERAL_RULE,
            source_id=observation.id,
            target_id=general.id,
            confidence=min(
                observation.source_confidence,
                general.source_confidence,
                binding.confidence,
            ),
            status=binding.status,
            evidence_refs=tuple(
                sorted(
                    {
                        *_evidence_refs(observation),
                        *_evidence_refs(general),
                    }
                )
            ),
            reason_codes=("explicit_tolerance_overrides_general_candidate",),
            binding_evidence_bbox=observation.binding_evidence_bbox,
        )
        relations.append(relation)
        relation_ids_by_observation[observation.id].append(relation.id)

    requirements = tuple(
        DrawingRequirement(
            id=_stable_id(
                "requirement",
                observation.kind.value,
                observation.value,
                observation.id,
            ),
            kind=(
                DrawingRequirementKind.FACT
                if bindings_by_observation[observation.id].status
                is DrawingBindingStatus.BOUND
                else DrawingRequirementKind.UNKNOWN
            ),
            field=observation.kind,
            value=observation.value,
            observation_ids=(observation.id,),
            relation_ids=tuple(relation_ids_by_observation[observation.id]),
            evidence_refs=_evidence_refs(observation),
        )
        for observation in observations
    )
    uncertainties = tuple(
        DrawingUncertainty(
            id=_stable_id(
                "uncertainty",
                binding.status.value,
                observation.id,
            ),
            code=(
                "feature_binding_ambiguous"
                if binding.status is DrawingBindingStatus.AMBIGUOUS
                else "feature_binding_unbound"
            ),
            detail=f"“{observation.value}”尚不能可靠绑定到唯一物理特征。",
            observation_ids=(observation.id,),
            relation_ids=tuple(relation_ids_by_observation[observation.id]),
            evidence_refs=_evidence_refs(observation),
            impacts_quote=observation.kind not in _NON_QUOTE_FIELDS,
            retryable=True,
            required_input="复核标注箭头、尺寸界线或所属视图",
        )
        for observation in observations
        if (binding := bindings_by_observation[observation.id]).status
        is not DrawingBindingStatus.BOUND
    )
    return (
        views,
        tuple(sorted(relations, key=lambda item: item.id)),
        requirements,
        uncertainties,
    )


def _views(pages: tuple[DrawingPagePlan, ...]) -> tuple[DrawingView, ...]:
    return tuple(
        DrawingView(
            id=_stable_id("view", region.id),
            attachment_id=page.attachment_id,
            page=page.page,
            view_type="drawing_view_candidate",
            label=region.label,
            normalized_bbox=region.normalized_bbox,
            confidence=region.confidence,
            region_id=region.id,
        )
        for page in pages
        for region in page.regions
        if region.region_type.value == "drawing_view"
    )


def _containing_view(
    observation: DrawingObservation,
    views: tuple[DrawingView, ...],
) -> DrawingView | None:
    if observation.normalized_bbox is None:
        return None
    center_x = (
        observation.normalized_bbox[0] + observation.normalized_bbox[2] / 2
    )
    center_y = (
        observation.normalized_bbox[1] + observation.normalized_bbox[3] / 2
    )
    candidates = tuple(
        item
        for item in views
        if item.attachment_id == observation.attachment_id
        and item.page == observation.page
        and _contains(item.normalized_bbox, center_x, center_y)
    )
    return max(candidates, key=lambda item: item.confidence, default=None)


def _scope_relation_type(kind: DrawingFactKind) -> DrawingRelationType | None:
    if kind in {
        DrawingFactKind.GENERAL_TOLERANCE,
        DrawingFactKind.DIMENSIONAL_TOLERANCE,
        DrawingFactKind.GEOMETRIC_TOLERANCE,
    }:
        return DrawingRelationType.TOLERANCE_APPLIES_TO
    if kind is DrawingFactKind.SURFACE_ROUGHNESS:
        return DrawingRelationType.ROUGHNESS_APPLIES_TO
    if kind in {
        DrawingFactKind.SURFACE_TREATMENT,
        DrawingFactKind.HEAT_TREATMENT,
    }:
        return DrawingRelationType.TREATMENT_APPLIES_TO
    if kind in {
        DrawingFactKind.THREAD,
        DrawingFactKind.UNRESOLVED_ANNOTATION,
        DrawingFactKind.CAD_BASIC_FEATURE,
        DrawingFactKind.CAD_EXPLICIT_PMI,
    }:
        return DrawingRelationType.DIMENSION_APPLIES_TO
    return None


def _relation(
    *,
    relation_type: DrawingRelationType,
    observation: DrawingObservation,
    target_id: str,
    confidence: float,
    status: DrawingBindingStatus,
    reasons: tuple[str, ...],
    binding_evidence_bbox: tuple[float, float, float, float] | None = None,
) -> DrawingRelation:
    return DrawingRelation(
        id=_stable_id(
            "relation",
            relation_type.value,
            observation.id,
            target_id,
        ),
        relation_type=relation_type,
        source_id=observation.id,
        target_id=target_id,
        confidence=round(confidence, 4),
        status=status,
        evidence_refs=_evidence_refs(observation),
        reason_codes=reasons,
        binding_evidence_bbox=binding_evidence_bbox,
    )


def _evidence_refs(observation: DrawingObservation) -> tuple[str, ...]:
    return observation.evidence_refs or (observation.evidence_ref,)


def _contains(
    bbox: tuple[float, float, float, float],
    x: float,
    y: float,
) -> bool:
    return bbox[0] <= x <= bbox[0] + bbox[2] and bbox[1] <= y <= bbox[1] + bbox[3]


def _stable_id(prefix: str, *parts: str) -> str:
    value = "|".join(parts)
    return f"{prefix}-{sha256(value.encode()).hexdigest()[:20]}"
