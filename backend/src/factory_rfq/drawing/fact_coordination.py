"""Deterministic coordination of drawing facts before business policy is applied.

The module is intentionally pure: it normalizes values, classifies relationships,
and returns replayable reasons.  It never reads files, calls a model, promotes a
technical fact, or decides whether an owner must act.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
from itertools import combinations

from .model import DrawingFactKind

FACT_COORDINATION_POLICY_VERSION = "machining-fact-coordination-v2"
_MAX_OBSERVATIONS = 4_096
_MAX_VALUE_LENGTH = 500
_MAX_EXACT_PAIRWISE_COMPARISONS = 20_000
_MAX_RELATIONSHIP_TRACE = 64


class FactCoordinationContractError(ValueError):
    """The caller supplied an invalid observation, not an uncertain fact."""


class FactRelation(StrEnum):
    SAME = "same"
    COMPLEMENTARY = "complementary"
    DIFFERENT_SUBJECT = "different_subject"
    TRUE_CONFLICT = "true_conflict"
    SCOPE_UNCERTAIN = "scope_uncertain"


class FactDisposition(StrEnum):
    """Technical disposition after considering every relation for one fact."""

    ACCEPTED = "accepted"
    SCOPE_UNCERTAIN = "scope_uncertain"
    CONFLICT = "conflict"


@dataclass(frozen=True, slots=True)
class FactAnchor:
    attachment_id: str
    page: int
    reference: str
    line: int | None = None
    normalized_bbox: tuple[float, float, float, float] | None = None

    def __post_init__(self) -> None:
        if not self.attachment_id.strip() or not self.reference.strip():
            raise FactCoordinationContractError("fact anchors require identity")
        if self.page < 1 or (self.line is not None and self.line < 1):
            raise FactCoordinationContractError("fact anchor locations must be positive")
        if self.normalized_bbox is not None:
            x, y, width, height = self.normalized_bbox
            if (
                not all(0 <= item <= 1 for item in self.normalized_bbox)
                or width <= 0
                or height <= 0
                or x + width > 1
                or y + height > 1
            ):
                raise FactCoordinationContractError(
                    "fact anchor bounding boxes must be normalized"
                )


@dataclass(frozen=True, slots=True)
class FactObservation:
    id: str
    kind: DrawingFactKind
    value: str
    confidence: float
    anchors: tuple[FactAnchor, ...]
    subject_ref: str | None = None
    subject_hint: str | None = None

    def __post_init__(self) -> None:
        if not self.id.strip() or not self.value.strip() or not self.anchors:
            raise FactCoordinationContractError(
                "fact observations require identity, value, and evidence"
            )
        if len(self.value) > _MAX_VALUE_LENGTH:
            raise FactCoordinationContractError("fact observation value is too long")
        if not 0 <= self.confidence <= 1:
            raise FactCoordinationContractError(
                "fact observation confidence must be between zero and one"
            )
        if len({item.reference for item in self.anchors}) != len(self.anchors):
            raise FactCoordinationContractError("fact anchor references must be unique")
        if len({item.attachment_id for item in self.anchors}) != 1:
            raise FactCoordinationContractError(
                "one fact observation cannot span multiple attachments"
            )
        if self.subject_ref is not None and not self.subject_ref.strip():
            raise FactCoordinationContractError("fact subject refs cannot be empty")
        if self.subject_hint is not None and not self.subject_hint.strip():
            raise FactCoordinationContractError("fact subject hints cannot be empty")

    @property
    def attachment_id(self) -> str:
        return self.anchors[0].attachment_id


@dataclass(frozen=True, slots=True)
class CoordinatedFact:
    observation_id: str
    kind: DrawingFactKind
    canonical_value: str
    subject_ref: str | None
    subject_hint: str | None


@dataclass(frozen=True, slots=True)
class FactRelationship:
    id: str
    kind: DrawingFactKind
    relation: FactRelation
    observation_ids: tuple[str, ...]
    reason_code: str
    subject_ref: str | None = None


@dataclass(frozen=True, slots=True)
class FactCoordinationCandidate:
    """One physical occurrence, with cross-source aliases kept in the same group."""

    id: str
    kind: DrawingFactKind
    value: str
    observation_ids: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    subject_ref: str | None = None
    subject_hint: str | None = None


@dataclass(frozen=True, slots=True)
class FactCoordinationIssue:
    id: str
    code: str
    affected_field: DrawingFactKind
    relation: FactRelation
    observation_ids: tuple[str, ...]
    candidate_values: tuple[str, ...]
    candidates: tuple[FactCoordinationCandidate, ...]
    evidence_refs: tuple[str, ...]
    reason_code: str
    subject_ref: str | None = None


@dataclass(frozen=True, slots=True)
class FactObservationOutcome:
    observation_id: str
    disposition: FactDisposition
    same_observation_ids: tuple[str, ...]
    reason_codes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class FactCoordination:
    facts: tuple[CoordinatedFact, ...]
    relationships: tuple[FactRelationship, ...]
    issues: tuple[FactCoordinationIssue, ...]
    outcomes: tuple[FactObservationOutcome, ...]
    relationship_trace_complete: bool = True
    policy_version: str = FACT_COORDINATION_POLICY_VERSION

    def outcome_for(self, observation_id: str) -> FactObservationOutcome:
        for outcome in self.outcomes:
            if outcome.observation_id == observation_id:
                return outcome
        raise KeyError(observation_id)


def stable_observation_id(
    *,
    kind: DrawingFactKind,
    value: str,
    anchors: Sequence[FactAnchor],
    subject_ref: str | None = None,
    source_ref: str = "",
) -> str:
    """Derive replay-stable identity from meaning and evidence, never list order."""

    if not value.strip() or not anchors:
        raise FactCoordinationContractError(
            "stable fact identity requires value and evidence"
        )
    anchor_tokens = tuple(sorted(_anchor_token(anchor) for anchor in anchors))
    return _stable_id(
        "fact-observation",
        FACT_COORDINATION_POLICY_VERSION,
        kind.value,
        _canonical_value(kind, value),
        subject_ref.strip() if subject_ref is not None else "unknown-scope",
        source_ref.strip(),
        *anchor_tokens,
    )


def coordinate_facts(
    observations: Sequence[FactObservation],
) -> FactCoordination:
    """Classify relationships without changing or promoting source observations."""

    if len(observations) > _MAX_OBSERVATIONS:
        raise FactCoordinationContractError("fact coordination budget exceeded")
    ordered = tuple(sorted(observations, key=lambda item: item.id))
    if len({item.id for item in ordered}) != len(ordered):
        raise FactCoordinationContractError("fact observation ids must be unique")

    canonical = {item.id: _canonical_value(item.kind, item.value) for item in ordered}
    surface_processes = {
        item.id: _surface_processes(item.value)
        for item in ordered
        if item.kind is DrawingFactKind.SURFACE_TREATMENT
    }
    facts = tuple(
        CoordinatedFact(
            observation_id=item.id,
            kind=item.kind,
            canonical_value=canonical[item.id],
            subject_ref=item.subject_ref,
            subject_hint=item.subject_hint,
        )
        for item in ordered
    )
    relationships: list[FactRelationship] = []
    issue_groups: dict[
        tuple[str, DrawingFactKind, FactRelation, str, str | None],
        set[str],
    ] = {}
    dispositions = {
        item.id: FactDisposition.ACCEPTED
        for item in ordered
    }
    same_ids = {item.id: set[str]() for item in ordered}
    reason_codes = {item.id: set[str]() for item in ordered}
    relationship_trace_complete = True
    buckets: dict[DrawingFactKind, list[FactObservation]] = {}
    for item in ordered:
        buckets.setdefault(item.kind, []).append(item)

    for bucket_key in sorted(buckets, key=lambda item: item.value):
        bucket = tuple(buckets[bucket_key])
        pair_count = len(bucket) * (len(bucket) - 1) // 2
        if pair_count > _MAX_EXACT_PAIRWISE_COMPARISONS:
            relationship_trace_complete = False
            for item in bucket:
                dispositions[item.id] = _stronger_disposition(
                    dispositions[item.id],
                    FactDisposition.SCOPE_UNCERTAIN,
                )
                reason_codes[item.id].add("coordination_budget_conservative_scope")
            issue_groups.setdefault(
                (
                    "drawing_fact_scope_uncertain",
                    bucket_key,
                    FactRelation.SCOPE_UNCERTAIN,
                    "coordination_budget_conservative_scope",
                    None,
                ),
                set(),
            ).update(item.id for item in bucket)
            if len(relationships) < _MAX_RELATIONSHIP_TRACE:
                relationships.append(
                    _relationship_record(
                        bucket,
                        relation=FactRelation.SCOPE_UNCERTAIN,
                        reason_code="coordination_budget_conservative_scope",
                        subject_ref=None,
                    )
                )
            continue

        trace_capacity = _MAX_RELATIONSHIP_TRACE - len(relationships)
        if _bulk_distinct_subject_bucket(
            bucket,
            relationships=relationships,
            reason_codes=reason_codes,
        ):
            if pair_count > trace_capacity:
                relationship_trace_complete = False
            continue
        if _bulk_unscoped_bucket(
            bucket,
            canonical=canonical,
            surface_processes=surface_processes,
            relationships=relationships,
            issue_groups=issue_groups,
            dispositions=dispositions,
            same_ids=same_ids,
            reason_codes=reason_codes,
        ):
            if pair_count > trace_capacity:
                relationship_trace_complete = False
            continue

        for left, right in combinations(bucket, 2):
            relation, reason_code, shared_subject = _relationship(
                left,
                right,
                left_value=canonical[left.id],
                right_value=canonical[right.id],
                left_processes=surface_processes.get(left.id, frozenset()),
                right_processes=surface_processes.get(right.id, frozenset()),
            )
            reason_codes[left.id].add(reason_code)
            reason_codes[right.id].add(reason_code)
            if relation is FactRelation.SAME:
                same_ids[left.id].add(right.id)
                same_ids[right.id].add(left.id)
            elif relation is FactRelation.TRUE_CONFLICT:
                dispositions[left.id] = FactDisposition.CONFLICT
                dispositions[right.id] = FactDisposition.CONFLICT
            elif relation is FactRelation.SCOPE_UNCERTAIN:
                dispositions[left.id] = _stronger_disposition(
                    dispositions[left.id],
                    FactDisposition.SCOPE_UNCERTAIN,
                )
                dispositions[right.id] = _stronger_disposition(
                    dispositions[right.id],
                    FactDisposition.SCOPE_UNCERTAIN,
                )
            if relation in {FactRelation.TRUE_CONFLICT, FactRelation.SCOPE_UNCERTAIN}:
                code = (
                    "drawing_fact_conflict"
                    if relation is FactRelation.TRUE_CONFLICT
                    else "drawing_fact_scope_uncertain"
                )
                issue_groups.setdefault(
                    (
                        code,
                        bucket_key,
                        relation,
                        reason_code,
                        shared_subject,
                    ),
                    set(),
                ).update((left.id, right.id))
            if len(relationships) < _MAX_RELATIONSHIP_TRACE:
                relationships.append(
                    _relationship_record(
                        (left, right),
                        relation=relation,
                        reason_code=reason_code,
                        subject_ref=shared_subject,
                    )
                )
            else:
                relationship_trace_complete = False

    ordered_relationships = tuple(sorted(relationships, key=lambda item: item.id))
    by_id = {item.id: item for item in ordered}
    issues = tuple(
        sorted(
            (
                _issue_record(
                    tuple(by_id[item_id] for item_id in sorted(observation_ids)),
                    relation=key[2],
                    reason_code=key[3],
                    subject_ref=key[4],
                    canonical=canonical,
                )
                for key, observation_ids in sorted(
                    issue_groups.items(),
                    key=lambda item: (
                        item[0][0],
                        item[0][1].value,
                        item[0][2].value,
                        item[0][3],
                        item[0][4] or "",
                    ),
                )
            ),
            key=lambda item: item.id,
        )
    )
    return FactCoordination(
        facts=facts,
        relationships=ordered_relationships,
        issues=issues,
        outcomes=tuple(
            FactObservationOutcome(
                observation_id=item.id,
                disposition=dispositions[item.id],
                same_observation_ids=tuple(sorted(same_ids[item.id])),
                reason_codes=tuple(sorted(reason_codes[item.id])),
            )
            for item in ordered
        ),
        relationship_trace_complete=relationship_trace_complete,
    )


def _relationship_record(
    observations: tuple[FactObservation, ...],
    *,
    relation: FactRelation,
    reason_code: str,
    subject_ref: str | None,
) -> FactRelationship:
    observation_ids = tuple(item.id for item in observations)
    relationship_id = _stable_id(
        "fact-relationship",
        FACT_COORDINATION_POLICY_VERSION,
        observations[0].kind.value,
        relation.value,
        *observation_ids,
        subject_ref or "unknown-scope",
    )
    return FactRelationship(
        id=relationship_id,
        kind=observations[0].kind,
        relation=relation,
        observation_ids=observation_ids,
        reason_code=reason_code,
        subject_ref=subject_ref,
    )


def _issue_record(
    observations: tuple[FactObservation, ...],
    *,
    relation: FactRelation,
    reason_code: str,
    subject_ref: str | None,
    canonical: dict[str, str],
) -> FactCoordinationIssue:
    code = (
        "drawing_fact_conflict"
        if relation is FactRelation.TRUE_CONFLICT
        else "drawing_fact_scope_uncertain"
    )
    observation_ids = tuple(item.id for item in observations)
    issue_identity = _stable_id(
        "fact-coordination-issue",
        FACT_COORDINATION_POLICY_VERSION,
        observations[0].kind.value,
        relation.value,
        reason_code,
        subject_ref or "unknown-scope",
        *observation_ids,
    )
    candidates = _coordination_candidates(observations, canonical)
    return FactCoordinationIssue(
        id=issue_identity,
        code=code,
        affected_field=observations[0].kind,
        relation=relation,
        observation_ids=observation_ids,
        candidate_values=tuple(item.value for item in candidates),
        candidates=candidates,
        evidence_refs=tuple(
            sorted(
                {
                    anchor.reference
                    for observation in observations
                    for anchor in observation.anchors
                }
            )
        ),
        reason_code=reason_code,
        subject_ref=subject_ref,
    )


def _coordination_candidates(
    observations: tuple[FactObservation, ...],
    canonical: dict[str, str],
) -> tuple[FactCoordinationCandidate, ...]:
    parents = {item.id: item.id for item in observations}

    def root(observation_id: str) -> str:
        current = observation_id
        while parents[current] != current:
            parents[current] = parents[parents[current]]
            current = parents[current]
        return current

    def union(left_id: str, right_id: str) -> None:
        left_root = root(left_id)
        right_root = root(right_id)
        if left_root == right_root:
            return
        first, second = sorted((left_root, right_root))
        parents[second] = first

    for left, right in combinations(observations, 2):
        if canonical[left.id] != canonical[right.id]:
            continue
        if _resolve_scope(left.kind, left, right).relation in {
            _ScopeRelation.SAME,
            _ScopeRelation.HINT_SAME,
        }:
            union(left.id, right.id)

    groups: dict[str, list[FactObservation]] = {}
    for observation in observations:
        groups.setdefault(root(observation.id), []).append(observation)

    candidates: list[FactCoordinationCandidate] = []
    for group in groups.values():
        ordered = tuple(sorted(group, key=lambda item: item.id))
        canonical_value = canonical[ordered[0].id]
        value = min(
            (item.value.strip() for item in ordered),
            key=lambda item: (unicodedata.normalize("NFKC", item).casefold(), item),
        )
        subject_refs = {item.subject_ref for item in ordered if item.subject_ref is not None}
        subject_ref = next(iter(subject_refs)) if len(subject_refs) == 1 else None
        subject_hints = {
            item.subject_hint for item in ordered if item.subject_hint is not None
        }
        subject_hint = next(iter(subject_hints)) if len(subject_hints) == 1 else None
        evidence_refs = tuple(
            sorted({anchor.reference for item in ordered for anchor in item.anchors})
        )
        observation_ids = tuple(item.id for item in ordered)
        candidates.append(
            FactCoordinationCandidate(
                id=_stable_id(
                    "fact-coordination-candidate",
                    FACT_COORDINATION_POLICY_VERSION,
                    ordered[0].kind.value,
                    canonical_value,
                    subject_ref or "unknown-scope",
                    *observation_ids,
                ),
                kind=ordered[0].kind,
                value=value,
                observation_ids=observation_ids,
                evidence_refs=evidence_refs,
                subject_ref=subject_ref,
                subject_hint=subject_hint,
            )
        )
    return tuple(sorted(candidates, key=lambda item: item.observation_ids))


def _stronger_disposition(
    current: FactDisposition,
    candidate: FactDisposition,
) -> FactDisposition:
    if current is FactDisposition.CONFLICT or candidate is FactDisposition.CONFLICT:
        return FactDisposition.CONFLICT
    if (
        current is FactDisposition.SCOPE_UNCERTAIN
        or candidate is FactDisposition.SCOPE_UNCERTAIN
    ):
        return FactDisposition.SCOPE_UNCERTAIN
    return FactDisposition.ACCEPTED


def _bulk_distinct_subject_bucket(
    observations: tuple[FactObservation, ...],
    *,
    relationships: list[FactRelationship],
    reason_codes: dict[str, set[str]],
) -> bool:
    subject_refs = tuple(item.subject_ref for item in observations)
    if any(item is None for item in subject_refs):
        return False
    if len(set(subject_refs)) != len(subject_refs):
        return False
    if len(observations) > 1:
        for observation in observations:
            reason_codes[observation.id].add("subjects_clearly_differ")
    remaining_trace = _MAX_RELATIONSHIP_TRACE - len(relationships)
    if remaining_trace > 0:
        for left, right in combinations(observations, 2):
            relationships.append(
                _relationship_record(
                    (left, right),
                    relation=FactRelation.DIFFERENT_SUBJECT,
                    reason_code="subjects_clearly_differ",
                    subject_ref=None,
                )
            )
            remaining_trace -= 1
            if remaining_trace == 0:
                break
    return True


def _bulk_unscoped_bucket(
    observations: tuple[FactObservation, ...],
    *,
    canonical: dict[str, str],
    surface_processes: dict[str, frozenset[str]],
    relationships: list[FactRelationship],
    issue_groups: dict[
        tuple[str, DrawingFactKind, FactRelation, str, str | None],
        set[str],
    ],
    dispositions: dict[str, FactDisposition],
    same_ids: dict[str, set[str]],
    reason_codes: dict[str, set[str]],
) -> bool:
    """Coordinate an unscoped bucket exactly without materializing every pair."""

    if not observations or observations[0].kind in _GLOBAL_SINGLE_VALUE_KINDS:
        return False
    if any(item.subject_ref is not None for item in observations):
        return False
    all_references = [
        anchor.reference
        for observation in observations
        for anchor in observation.anchors
    ]
    if len(all_references) != len(set(all_references)):
        return False
    spatial_subjects = _conservative_spatial_subjects(observations)

    canonical_groups: dict[str, tuple[FactObservation, ...]] = {}
    pending_groups: dict[str, list[FactObservation]] = {}
    for observation in observations:
        pending_groups.setdefault(canonical[observation.id], []).append(observation)
    for value, pending_group in pending_groups.items():
        canonical_groups[value] = tuple(pending_group)

    canonical_scope_members: set[str] = set()
    for canonical_group in canonical_groups.values():
        if len(canonical_group) < 2:
            continue
        for left, right in combinations(canonical_group, 2):
            pair = (left.id, right.id) if left.id < right.id else (right.id, left.id)
            if pair in spatial_subjects or left.kind in _UNSCOPED_EQUAL_VALUE_MERGE_KINDS:
                same_ids[left.id].add(right.id)
                same_ids[right.id].add(left.id)
                reason_codes[left.id].add("canonical_values_equal")
                reason_codes[right.id].add("canonical_values_equal")
                continue
            dispositions[left.id] = _stronger_disposition(
                dispositions[left.id],
                FactDisposition.SCOPE_UNCERTAIN,
            )
            dispositions[right.id] = _stronger_disposition(
                dispositions[right.id],
                FactDisposition.SCOPE_UNCERTAIN,
            )
            reason_codes[left.id].add("canonical_value_scope_not_proven")
            reason_codes[right.id].add("canonical_value_scope_not_proven")
            canonical_scope_members.update((left.id, right.id))
    if canonical_scope_members:
        issue_groups.setdefault(
            (
                "drawing_fact_scope_uncertain",
                observations[0].kind,
                FactRelation.SCOPE_UNCERTAIN,
                "canonical_value_scope_not_proven",
                None,
            ),
            set(),
        ).update(canonical_scope_members)

    kind = observations[0].kind
    groups = tuple(
        canonical_groups[value]
        for value in sorted(canonical_groups)
    )
    if len(groups) > 1:
        if kind in _MULTI_VALUE_KINDS:
            for observation in observations:
                reason_codes[observation.id].add("field_allows_multiple_values")
        else:
            _coordinate_unscoped_differences(
                observations,
                canonical=canonical,
                canonical_groups=canonical_groups,
                spatial_subjects=spatial_subjects,
                surface_processes=surface_processes,
                issue_groups=issue_groups,
                dispositions=dispositions,
                reason_codes=reason_codes,
            )

    remaining_trace = _MAX_RELATIONSHIP_TRACE - len(relationships)
    if remaining_trace > 0:
        for left, right in combinations(observations, 2):
            relation, reason_code, subject_ref = _unscoped_relation(
                kind,
                left_value=canonical[left.id],
                right_value=canonical[right.id],
                left_processes=surface_processes.get(left.id, frozenset()),
                right_processes=surface_processes.get(right.id, frozenset()),
                spatial_subject_ref=spatial_subjects.get((left.id, right.id)),
            )
            relationships.append(
                _relationship_record(
                    (left, right),
                    relation=relation,
                    reason_code=reason_code,
                    subject_ref=subject_ref,
                )
            )
            remaining_trace -= 1
            if remaining_trace == 0:
                break
    return True


def _coordinate_unscoped_differences(
    observations: tuple[FactObservation, ...],
    *,
    canonical: dict[str, str],
    canonical_groups: dict[str, tuple[FactObservation, ...]],
    spatial_subjects: dict[tuple[str, str], str],
    surface_processes: dict[str, frozenset[str]],
    issue_groups: dict[
        tuple[str, DrawingFactKind, FactRelation, str, str | None],
        set[str],
    ],
    dispositions: dict[str, FactDisposition],
    reason_codes: dict[str, set[str]],
) -> None:
    kind = observations[0].kind
    incompatible_counts = {item.id: 0 for item in observations}
    canonical_values = tuple(sorted(canonical_groups))
    for left_value, right_value in combinations(canonical_values, 2):
        left_group = canonical_groups[left_value]
        right_group = canonical_groups[right_value]
        compatible = (
            kind is DrawingFactKind.SURFACE_TREATMENT
            and _surface_pair_is_approved(
                surface_processes[left_group[0].id],
                surface_processes[right_group[0].id],
            )
        )
        if compatible:
            for observation in (*left_group, *right_group):
                reason_codes[observation.id].add("approved_process_compatibility")
            continue
        for observation in left_group:
            incompatible_counts[observation.id] += len(right_group)
        for observation in right_group:
            incompatible_counts[observation.id] += len(left_group)

    scope_members: set[str] = set()
    for observation in observations:
        if incompatible_counts[observation.id] > 0:
            dispositions[observation.id] = _stronger_disposition(
                dispositions[observation.id],
                FactDisposition.SCOPE_UNCERTAIN,
            )
            reason_codes[observation.id].add("same_field_scope_not_proven")
            scope_members.add(observation.id)
    if scope_members:
        issue_groups.setdefault(
            (
                "drawing_fact_scope_uncertain",
                kind,
                FactRelation.SCOPE_UNCERTAIN,
                "same_field_scope_not_proven",
                None,
            ),
            set(),
        ).update(scope_members)

def _unscoped_relation(
    kind: DrawingFactKind,
    *,
    left_value: str,
    right_value: str,
    left_processes: frozenset[str],
    right_processes: frozenset[str],
    spatial_subject_ref: str | None,
) -> tuple[FactRelation, str, str | None]:
    if left_value == right_value:
        if (
            spatial_subject_ref is not None
            or kind in _UNSCOPED_EQUAL_VALUE_MERGE_KINDS
        ):
            return FactRelation.SAME, "canonical_values_equal", None
        return FactRelation.SCOPE_UNCERTAIN, "canonical_value_scope_not_proven", None
    if kind in _MULTI_VALUE_KINDS:
        return FactRelation.COMPLEMENTARY, "field_allows_multiple_values", None
    if kind is DrawingFactKind.SURFACE_TREATMENT and _surface_pair_is_approved(
        left_processes, right_processes
    ):
        return FactRelation.COMPLEMENTARY, "approved_process_compatibility", None
    return FactRelation.SCOPE_UNCERTAIN, "same_field_scope_not_proven", None


def _conservative_spatial_subjects(
    observations: tuple[FactObservation, ...],
) -> dict[tuple[str, str], str]:
    grouped: dict[
        tuple[str, int],
        list[tuple[str, tuple[float, float, float, float]]],
    ] = {}
    for observation in observations:
        for anchor in observation.anchors:
            if anchor.normalized_bbox is not None:
                grouped.setdefault(
                    (anchor.attachment_id, anchor.page),
                    [],
                ).append((observation.id, anchor.normalized_bbox))
    by_id = {item.id: item for item in observations}
    matches: dict[tuple[str, str], str] = {}
    for anchors in grouped.values():
        ordered = sorted(anchors, key=lambda item: (item[1][0], item[0]))
        for index, (left_id, left_bbox) in enumerate(ordered):
            left_right = left_bbox[0] + left_bbox[2]
            right_index = index + 1
            while right_index < len(ordered):
                right_id, right_bbox = ordered[right_index]
                if right_bbox[0] > left_right:
                    break
                if left_id != right_id and _bbox_is_conservative_match(
                    left_bbox, right_bbox
                ):
                    pair = (
                        (left_id, right_id)
                        if left_id < right_id
                        else (right_id, left_id)
                    )
                    left = by_id[pair[0]]
                    right = by_id[pair[1]]
                    matches[pair] = _stable_id(
                        "fact-subject",
                        *sorted(
                            _anchor_token(anchor)
                            for anchor in (*left.anchors, *right.anchors)
                        ),
                    )
                right_index += 1
    return matches


_GLOBAL_SINGLE_VALUE_KINDS = frozenset(
    {
        DrawingFactKind.DRAWING_NUMBER,
        DrawingFactKind.REVISION,
        DrawingFactKind.PART_NAME,
        DrawingFactKind.MATERIAL,
        DrawingFactKind.DECLARED_UNIT,
        DrawingFactKind.CAD_UNIT,
    }
)
_MULTI_VALUE_KINDS = frozenset(
    {
        DrawingFactKind.TECHNICAL_NOTE,
        DrawingFactKind.INSPECTION_REQUIREMENT,
        DrawingFactKind.CAD_BASIC_FEATURE,
        DrawingFactKind.CAD_EXPLICIT_PMI,
    }
)
_UNSCOPED_EQUAL_VALUE_MERGE_KINDS = frozenset(
    {
        # General tolerances are document-level rules. Repeated OCR/vision
        # readings of the same normalized rule add evidence, while different
        # rules remain scope-uncertain for conservative review.
        DrawingFactKind.GENERAL_TOLERANCE,
        # Repeated identical roughness marks add evidence but do not create a
        # business choice. Different roughness values remain scope-uncertain.
        DrawingFactKind.SURFACE_ROUGHNESS,
    }
)
_APPROVED_COMPLEMENTARY_PROCESSES = frozenset(
    {
        frozenset({"sandblast", "anodize"}),
        frozenset({"sandblast", "hard_anodize"}),
    }
)


class _ScopeRelation(StrEnum):
    SAME = "same"
    HINT_SAME = "hint_same"
    DIFFERENT = "different"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class _ScopeResolution:
    relation: _ScopeRelation
    subject_ref: str | None = None


def _relationship(
    left: FactObservation,
    right: FactObservation,
    *,
    left_value: str,
    right_value: str,
    left_processes: frozenset[str],
    right_processes: frozenset[str],
) -> tuple[FactRelation, str, str | None]:
    scope = _resolve_scope(left.kind, left, right)
    if scope.relation is _ScopeRelation.DIFFERENT:
        return FactRelation.DIFFERENT_SUBJECT, "subjects_clearly_differ", None
    if left_value == right_value:
        if (
            scope.relation in {_ScopeRelation.SAME, _ScopeRelation.HINT_SAME}
            or (
                scope.relation is _ScopeRelation.UNKNOWN
                and left.kind in _UNSCOPED_EQUAL_VALUE_MERGE_KINDS
            )
        ):
            return (
                FactRelation.SAME,
                "canonical_values_equal",
                scope.subject_ref if scope.relation is _ScopeRelation.SAME else None,
            )
        return (
            FactRelation.SCOPE_UNCERTAIN,
            "canonical_value_scope_not_proven",
            None,
        )
    if (
        left.kind is DrawingFactKind.THREAD
        and _thread_designations(left_value).intersection(
            _thread_designations(right_value)
        )
    ):
        return (
            FactRelation.SCOPE_UNCERTAIN,
            "thread_values_overlap_without_equivalence",
            scope.subject_ref,
        )
    if left.kind in _MULTI_VALUE_KINDS:
        return FactRelation.COMPLEMENTARY, "field_allows_multiple_values", None
    if left.kind is DrawingFactKind.SURFACE_TREATMENT and _surface_pair_is_approved(
        left_processes, right_processes
    ):
        return FactRelation.COMPLEMENTARY, "approved_process_compatibility", None
    if scope.relation is _ScopeRelation.SAME:
        reason_code = (
            "document_single_value_differs"
            if left.kind in _GLOBAL_SINGLE_VALUE_KINDS
            else "same_subject_values_are_incompatible"
        )
        return FactRelation.TRUE_CONFLICT, reason_code, scope.subject_ref
    return FactRelation.SCOPE_UNCERTAIN, "same_field_scope_not_proven", None


def _resolve_scope(
    kind: DrawingFactKind,
    left: FactObservation,
    right: FactObservation,
) -> _ScopeResolution:
    if left.subject_ref is not None and right.subject_ref is not None:
        if left.subject_ref == right.subject_ref:
            return _ScopeResolution(_ScopeRelation.SAME, left.subject_ref)
        return _ScopeResolution(_ScopeRelation.DIFFERENT)
    if kind in _GLOBAL_SINGLE_VALUE_KINDS:
        if left.subject_ref is not None or right.subject_ref is not None:
            return _ScopeResolution(_ScopeRelation.UNKNOWN)
        if left.attachment_id == right.attachment_id:
            return _ScopeResolution(
                _ScopeRelation.SAME,
                f"document:{left.attachment_id}",
            )
        return _ScopeResolution(_ScopeRelation.UNKNOWN)

    common_refs = sorted(
        {item.reference for item in left.anchors}
        & {item.reference for item in right.anchors}
    )
    if common_refs:
        return _ScopeResolution(_ScopeRelation.HINT_SAME)
    spatial = _spatial_scope(left.anchors, right.anchors)
    if spatial is _ScopeRelation.SAME:
        return _ScopeResolution(_ScopeRelation.HINT_SAME)
    if spatial is _ScopeRelation.DIFFERENT:
        return _ScopeResolution(_ScopeRelation.DIFFERENT)
    return _ScopeResolution(_ScopeRelation.UNKNOWN)


def _spatial_scope(
    left: tuple[FactAnchor, ...],
    right: tuple[FactAnchor, ...],
) -> _ScopeRelation:
    for left_anchor in left:
        if left_anchor.normalized_bbox is None:
            continue
        for right_anchor in right:
            if (
                right_anchor.normalized_bbox is None
                or left_anchor.attachment_id != right_anchor.attachment_id
                or left_anchor.page != right_anchor.page
            ):
                continue
            pair = (left_anchor.normalized_bbox, right_anchor.normalized_bbox)
            if _bbox_is_conservative_match(*pair):
                return _ScopeRelation.SAME
    # Separation alone is not proof of different machining features: a note and
    # its callout can be far apart.  Only an explicit subject may prove DIFFERENT.
    return _ScopeRelation.UNKNOWN


def _bbox_is_conservative_match(
    left: tuple[float, float, float, float],
    right: tuple[float, float, float, float],
) -> bool:
    left_x, left_y, left_width, left_height = left
    right_x, right_y, right_width, right_height = right
    intersection_width = max(
        0.0,
        min(left_x + left_width, right_x + right_width) - max(left_x, right_x),
    )
    intersection_height = max(
        0.0,
        min(left_y + left_height, right_y + right_height) - max(left_y, right_y),
    )
    intersection = intersection_width * intersection_height
    left_area = left_width * left_height
    right_area = right_width * right_height
    union = left_area + right_area - intersection
    if union <= 0:
        return False
    iou = intersection / union
    left_coverage = intersection / left_area
    right_coverage = intersection / right_area
    left_center = (left_x + left_width / 2, left_y + left_height / 2)
    right_center = (right_x + right_width / 2, right_y + right_height / 2)
    normalized_center_dx = abs(left_center[0] - right_center[0]) / min(
        left_width, right_width
    )
    normalized_center_dy = abs(left_center[1] - right_center[1]) / min(
        left_height, right_height
    )
    return (
        iou >= 0.55
        and left_coverage >= 0.70
        and right_coverage >= 0.70
        and normalized_center_dx <= 0.25
        and normalized_center_dy <= 0.25
    )


def canonical_fact_value(kind: DrawingFactKind, value: str) -> str:
    """Return the coordinator's sole field-aware value identity."""

    return _canonical_value(kind, value)


def _canonical_value(kind: DrawingFactKind, value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).strip().casefold()
    normalized = normalized.translate(str.maketrans("–—−", "---"))
    normalized = re.sub(r"(?<=\d),(?=\d)", ".", normalized)
    normalized = " ".join(normalized.split())
    if kind is DrawingFactKind.SURFACE_TREATMENT:
        normalized = _canonical_surface_treatment(normalized)
    elif kind is DrawingFactKind.THREAD:
        callout = normalize_thread_callout(value)
        normalized = (
            callout.casefold()
            if callout is not None
            else re.sub(
                r"\s+",
                "",
                re.sub(
                    r"(?<=[0-9m])\s*[x×*]\s*(?=[0-9m])",
                    "×",
                    normalized,
                ),
            )
        )
    elif kind is DrawingFactKind.MATERIAL:
        normalized = re.sub(r"[\W_]+", "", normalized)
    elif kind in {DrawingFactKind.DECLARED_UNIT, DrawingFactKind.CAD_UNIT}:
        normalized = normalized.rstrip(".")
        normalized = {
            "millimeter": "mm",
            "millimetre": "mm",
            "毫米": "mm",
            "inch": "in",
            "inches": "in",
            "英寸": "in",
        }.get(normalized, normalized)
    elif kind is DrawingFactKind.REVISION:
        normalized = re.sub(r"^(?:rev(?:ision)?|版本)\s*[:：-]?\s*", "", normalized)
    elif kind is DrawingFactKind.GENERAL_TOLERANCE:
        normalized = re.sub(r"\s+", "", normalized).rstrip(".。")
    elif kind is DrawingFactKind.SURFACE_ROUGHNESS:
        normalized = re.sub(r"\s+", "", normalized)
    return normalized


_METRIC_THREAD_CALLOUT_PATTERN = re.compile(
    r"^(?P<count>\d+×)?"
    r"(?P<diameter>M\d+(?:\.\d+)?)"
    r"(?:×(?P<lead>\d+(?:\.\d+)?))?"
    r"(?:\(P(?P<pitch>\d+(?:\.\d+)?)\))?"
    r"-(?P<tolerance>\d+[HhGg])"
    r"(?:/(?P<chamfer>\d+(?:\.\d+)?)×45(?:°|DEG)?)?$",
    re.IGNORECASE,
)
_METRIC_THREAD_STEM_PATTERN = re.compile(
    r"^(?P<count>\d+×)?"
    r"(?P<diameter>M\d+(?:\.\d+)?)"
    r"(?:×(?P<lead>\d+(?:\.\d+)?))?",
    re.IGNORECASE,
)


def _compact_thread_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).strip()
    normalized = normalized.translate(str.maketrans("–—−", "---"))
    normalized = re.sub(r"(?<=\d),(?=\d)", ".", normalized)
    normalized = re.sub(
        r"(?<=[0-9M])\s*[xX×*]\s*(?=[0-9M])",
        "×",
        normalized,
        flags=re.IGNORECASE,
    )
    normalized = re.sub(r"\s+", "", normalized)
    return normalized.removesuffix("*")


def normalize_thread_callout(value: str) -> str | None:
    """Return one strict, owner-facing metric-thread callout.

    Malformed OCR such as ``M42x4P11-6g`` intentionally stays unparsed; callers
    may retain it as raw evidence while preferring a valid callout for the same
    thread stem.
    """

    match = _METRIC_THREAD_CALLOUT_PATTERN.fullmatch(_compact_thread_text(value))
    if match is None:
        return None
    count = match.group("count") or ""
    diameter = match.group("diameter").upper()
    lead = f"×{match.group('lead')}" if match.group("lead") else ""
    pitch = f"(P{match.group('pitch')})" if match.group("pitch") else ""
    tolerance = match.group("tolerance")
    chamfer = (
        f"/{match.group('chamfer')}×45°"
        if match.group("chamfer")
        else ""
    )
    return f"{count}{diameter}{lead}{pitch}-{tolerance}{chamfer}"


def thread_callout_stem(value: str) -> str | None:
    """Return the count/diameter/lead identity used to spot OCR lookalikes."""

    match = _METRIC_THREAD_STEM_PATTERN.match(_compact_thread_text(value))
    if match is None:
        return None
    lead = f"×{match.group('lead')}" if match.group("lead") else ""
    return (
        f"{match.group('count') or ''}{match.group('diameter')}{lead}"
    ).casefold()


def normalized_thread_candidate_values(
    values: Sequence[str],
) -> tuple[str, ...]:
    """Collapse equivalent OCR spellings without promoting malformed lookalikes."""

    prepared = tuple(
        (
            value.strip(),
            normalize_thread_callout(value),
            thread_callout_stem(value),
        )
        for value in values
        if value.strip()
    )
    valid_stems = {
        stem
        for _, normalized, stem in prepared
        if normalized is not None and stem is not None
    }
    unique: dict[str, str] = {}
    for raw, normalized, stem in prepared:
        if normalized is None and stem is not None and stem in valid_stems:
            continue
        display = normalized or raw
        unique.setdefault(
            canonical_fact_value(DrawingFactKind.THREAD, display),
            display,
        )
    return tuple(unique.values())


_THREAD_DESIGNATION_PATTERN = re.compile(
    r"m\d+(?:\.\d+)?(?:[x\u00d7*]\d+(?:\.\d+)?(?:\([^)]*\))?)?-\d+[a-z]",
    re.IGNORECASE,
)


def _thread_designations(canonical_value: str) -> frozenset[str]:
    """Return thread callouts embedded in a longer annotation.

    A visual source may return only ``M2.5-6H`` while PDF text keeps the
    quantity and chamfer suffix.  Their overlap is evidence of a partial or
    complementary reading, not evidence that one value contradicts the other.
    """

    return frozenset(
        match.group(0).replace("*", "×").casefold()
        for match in _THREAD_DESIGNATION_PATTERN.finditer(canonical_value)
    )


def _canonical_surface_treatment(value: str) -> str:
    normalized = re.sub(
        r"hard\s*(?:coat(?:ed)?\s*)?anodi(?:z(?:ing|ed|e)?|s(?:ing|ed|e)?)"
        r"|硬质\s*阳极(?:氧化)?",
        "hard_anodize",
        value,
    )
    normalized = re.sub(
        r"\banodi(?:z(?:ing|ed|e)?|s(?:ing|ed|e)?)\b|阳极(?:氧化)?",
        "anodize",
        normalized,
    )
    normalized = re.sub(
        r"\bsand\s*blast(?:ed|ing)?\b|喷\s*[砂沙]",
        "sandblast",
        normalized,
    )
    normalized = re.sub(r"sand\s*type\s*[:：]?|砂型\s*[:：]?", "", normalized)
    normalized = re.sub(r"黑色|\bblack\b", "black", normalized)
    normalized = re.sub(r"[\s,，;；:：()（）/]+", "", normalized)
    return normalized


def _surface_pair_is_approved(
    left_processes: frozenset[str],
    right_processes: frozenset[str],
) -> bool:
    return any(
        frozenset({left_process, right_process})
        in _APPROVED_COMPLEMENTARY_PROCESSES
        for left_process in left_processes
        for right_process in right_processes
        if left_process != right_process
    )


def _surface_processes(value: str) -> frozenset[str]:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    processes: set[str] = set()
    if re.search(r"sand\s*blast|bead\s*blast|喷砂", normalized):
        processes.add("sandblast")
    if re.search(r"hard\s*(?:coat\s*)?anodi|硬质\s*阳极", normalized):
        processes.add("hard_anodize")
    elif re.search(r"anodi|阳极氧化", normalized):
        processes.add("anodize")
    return frozenset(processes)


def _anchor_token(anchor: FactAnchor) -> str:
    bbox = (
        ",".join(f"{value:.6f}" for value in anchor.normalized_bbox)
        if anchor.normalized_bbox is not None
        else ""
    )
    return "|".join(
        (
            anchor.attachment_id,
            str(anchor.page),
            anchor.reference,
            str(anchor.line or 0),
            bbox,
        )
    )


def _stable_id(namespace: str, *parts: str) -> str:
    digest = sha256("\x1f".join((namespace, *parts)).encode("utf-8")).hexdigest()
    return f"{namespace}:{digest}"
