"""Versioned gold-set evaluation for the pure drawing fact coordinator."""

from __future__ import annotations

import json
import math
import random
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter_ns

from .fact_coordination import (
    FACT_COORDINATION_POLICY_VERSION,
    FactAnchor,
    FactObservation,
    FactRelation,
    coordinate_facts,
)
from .model import DrawingFactKind

_MAX_CASES = 5_000
_MAX_LINE_CHARS = 100_000


@dataclass(frozen=True, slots=True)
class FactCoordinationGoldObservation:
    id: str
    kind: DrawingFactKind
    value: str
    attachment_id: str = "gold-attachment"
    page: int = 1
    subject_ref: str | None = None
    normalized_bbox: tuple[float, float, float, float] | None = None


@dataclass(frozen=True, slots=True)
class ExpectedFactRelationship:
    relation: FactRelation
    reason_code: str
    observation_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ExpectedFactIssue:
    code: str
    affected_field: DrawingFactKind
    relation: FactRelation
    reason_code: str
    observation_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class FactCoordinationGoldCase:
    case_id: str
    tags: tuple[str, ...]
    observations: tuple[FactCoordinationGoldObservation, ...]
    expected_relationships: tuple[ExpectedFactRelationship, ...]
    expected_issues: tuple[ExpectedFactIssue, ...]


@dataclass(frozen=True, slots=True)
class FactCoordinationEvaluationReport:
    case_count: int
    semantic_accuracy: float
    permutation_accuracy: float
    failures: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class FactCoordinationCohortBenchmark:
    name: str
    observation_count: int
    iterations: int
    median_ms: float
    p95_ms: float
    max_ms: float


@dataclass(frozen=True, slots=True)
class FactCoordinationBenchmark:
    observation_count: int
    iterations: int
    median_ms: float
    p95_ms: float
    max_ms: float
    cohorts: tuple[FactCoordinationCohortBenchmark, ...]


def load_fact_coordination_cases(path: Path) -> tuple[FactCoordinationGoldCase, ...]:
    lines = path.read_text(encoding="utf-8").splitlines()
    if len(lines) > _MAX_CASES:
        raise ValueError("fact coordination evaluation case budget exceeded")
    cases: list[FactCoordinationGoldCase] = []
    for line_number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        if len(line) > _MAX_LINE_CHARS:
            raise ValueError(f"fact coordination case line {line_number} is too long")
        payload = json.loads(line)
        if not isinstance(payload, dict):
            raise ValueError(f"fact coordination case line {line_number} must be an object")
        cases.append(_gold_case(payload, line_number=line_number))
    if len({item.case_id for item in cases}) != len(cases):
        raise ValueError("fact coordination case ids must be unique")
    return tuple(cases)


def evaluate_fact_coordination_cases(
    cases: tuple[FactCoordinationGoldCase, ...],
) -> FactCoordinationEvaluationReport:
    semantic_failures: list[str] = []
    permutation_failures: list[str] = []
    for case in cases:
        observations = _observations(case)
        result = coordinate_facts(observations)
        actual_relationships = tuple(
            sorted(
                (
                    item.relation.value,
                    item.reason_code,
                    item.observation_ids,
                )
                for item in result.relationships
            )
        )
        expected_relationships = tuple(
            sorted(
                (
                    item.relation.value,
                    item.reason_code,
                    item.observation_ids,
                )
                for item in case.expected_relationships
            )
        )
        actual_issues = tuple(
            sorted(
                (
                    item.code,
                    item.affected_field.value,
                    item.relation.value,
                    item.reason_code,
                    item.observation_ids,
                )
                for item in result.issues
            )
        )
        expected_issues = tuple(
            sorted(
                (
                    item.code,
                    item.affected_field.value,
                    item.relation.value,
                    item.reason_code,
                    item.observation_ids,
                )
                for item in case.expected_issues
            )
        )
        if actual_relationships != expected_relationships:
            semantic_failures.append(
                f"{case.case_id}: relationships {actual_relationships!r}"
            )
        if actual_issues != expected_issues:
            semantic_failures.append(f"{case.case_id}: issues {actual_issues!r}")

        reversed_result = coordinate_facts(tuple(reversed(observations)))
        shuffled = list(observations)
        random.Random(case.case_id).shuffle(shuffled)
        shuffled_result = coordinate_facts(tuple(shuffled))
        if result != reversed_result or result != shuffled_result:
            permutation_failures.append(f"{case.case_id}: permutation changed output")

    case_count = len(cases)
    semantic_failed_cases = {item.split(":", 1)[0] for item in semantic_failures}
    permutation_failed_cases = {
        item.split(":", 1)[0] for item in permutation_failures
    }
    return FactCoordinationEvaluationReport(
        case_count=case_count,
        semantic_accuracy=(
            (case_count - len(semantic_failed_cases)) / case_count
            if case_count
            else 0.0
        ),
        permutation_accuracy=(
            (case_count - len(permutation_failed_cases)) / case_count
            if case_count
            else 0.0
        ),
        failures=tuple((*semantic_failures, *permutation_failures)),
    )


def benchmark_fact_coordination(
    *,
    observation_count: int,
    warmups: int,
    iterations: int,
) -> FactCoordinationBenchmark:
    if observation_count < 2 or warmups < 0 or iterations < 1:
        raise ValueError("fact coordination benchmark budgets are invalid")
    cohorts: list[FactCoordinationCohortBenchmark] = []
    for name, observations in _benchmark_cohorts(observation_count):
        for _ in range(warmups):
            coordinate_facts(observations)
        elapsed_ms: list[float] = []
        for _ in range(iterations):
            started = perf_counter_ns()
            coordinate_facts(observations)
            elapsed_ms.append((perf_counter_ns() - started) / 1_000_000)
        ordered = sorted(elapsed_ms)
        p95_index = max(0, math.ceil(len(ordered) * 0.95) - 1)
        median_index = len(ordered) // 2
        cohorts.append(
            FactCoordinationCohortBenchmark(
                name=name,
                observation_count=observation_count,
                iterations=iterations,
                median_ms=ordered[median_index],
                p95_ms=ordered[p95_index],
                max_ms=ordered[-1],
            )
        )
    return FactCoordinationBenchmark(
        observation_count=observation_count,
        iterations=iterations,
        median_ms=max(item.median_ms for item in cohorts),
        p95_ms=max(item.p95_ms for item in cohorts),
        max_ms=max(item.max_ms for item in cohorts),
        cohorts=tuple(cohorts),
    )


def _benchmark_cohorts(
    observation_count: int,
) -> tuple[tuple[str, tuple[FactObservation, ...]], ...]:
    return (
        (
            "homogeneous",
            tuple(
                _benchmark_observation(index, value=f"M{index + 1}x1-6H")
                for index in range(observation_count)
            ),
        ),
        (
            "cross_attachment",
            tuple(
                _benchmark_observation(
                    index,
                    value=f"M{index + 1}x1-6H",
                    attachment_id=f"benchmark-attachment-{index % 4}",
                )
                for index in range(observation_count)
            ),
        ),
        (
            "explicit_subject",
            tuple(
                _benchmark_observation(
                    index,
                    value=f"M{index + 1}x1-6H",
                    subject_ref=f"feature:{index:03d}",
                )
                for index in range(observation_count)
            ),
        ),
        (
            "bbox",
            tuple(
                _benchmark_observation(
                    index,
                    value=f"M{index + 1}x1-6H",
                    normalized_bbox=_benchmark_bbox(index, observation_count),
                )
                for index in range(observation_count)
            ),
        ),
        (
            "surface",
            tuple(
                _benchmark_observation(
                    index,
                    kind=DrawingFactKind.SURFACE_TREATMENT,
                    value=(
                        "sand blast #120"
                        if index % 3 == 0
                        else "hard coat anodize black"
                        if index % 3 == 1
                        else "clear anodize"
                    ),
                )
                for index in range(observation_count)
            ),
        ),
    )


def _benchmark_bbox(
    index: int,
    observation_count: int,
) -> tuple[float, float, float, float]:
    feature_index = index // 2
    side = math.ceil(math.sqrt(math.ceil(observation_count / 2)))
    cell = 0.90 / side
    offset = 0.01 * cell if index % 2 else 0.0
    return (
        0.02 + (feature_index % side) * cell + offset,
        0.02 + (feature_index // side) * cell + offset,
        cell * (0.39 if index % 2 else 0.40),
        cell * (0.29 if index % 2 else 0.30),
    )


def _benchmark_observation(
    index: int,
    *,
    value: str,
    kind: DrawingFactKind = DrawingFactKind.THREAD,
    attachment_id: str = "benchmark-attachment",
    subject_ref: str | None = None,
    normalized_bbox: tuple[float, float, float, float] | None = None,
) -> FactObservation:
    return FactObservation(
        id=f"benchmark:{index:03d}",
        kind=kind,
        value=value,
        confidence=0.95,
        anchors=(
            FactAnchor(
                attachment_id=attachment_id,
                page=1,
                reference=f"benchmark:{index:03d}",
                normalized_bbox=normalized_bbox,
            ),
        ),
        subject_ref=subject_ref,
    )


def _gold_case(
    payload: dict[str, object],
    *,
    line_number: int,
) -> FactCoordinationGoldCase:
    _require_keys(
        payload,
        required={
            "schema_version",
            "policy_version",
            "case_id",
            "tags",
            "observations",
            "expected_relationships",
            "expected_issues",
        },
        context=f"case line {line_number}",
    )
    if payload["schema_version"] != 1:
        raise ValueError(f"fact coordination case line {line_number} schema is unsupported")
    if payload["policy_version"] != FACT_COORDINATION_POLICY_VERSION:
        raise ValueError(f"fact coordination case line {line_number} policy is stale")
    case_id = _text(payload, "case_id")
    observations = tuple(
        _gold_observation(item, context=f"case {case_id} observation")
        for item in _objects(payload, "observations")
    )
    if len(observations) < 2:
        raise ValueError(f"fact coordination case {case_id} needs two observations")
    if len({item.id for item in observations}) != len(observations):
        raise ValueError(f"fact coordination case {case_id} observation ids repeat")
    return FactCoordinationGoldCase(
        case_id=case_id,
        tags=_strings(payload, "tags"),
        observations=observations,
        expected_relationships=tuple(
            _expected_relationship(item, context=f"case {case_id} relationship")
            for item in _objects(payload, "expected_relationships")
        ),
        expected_issues=tuple(
            _expected_issue(item, context=f"case {case_id} issue")
            for item in _objects(payload, "expected_issues")
        ),
    )


def _gold_observation(
    payload: dict[str, object],
    *,
    context: str,
) -> FactCoordinationGoldObservation:
    _require_keys(
        payload,
        required={"id", "kind", "value"},
        optional={"attachment_id", "page", "subject_ref", "normalized_bbox"},
        context=context,
    )
    bbox_value = payload.get("normalized_bbox")
    bbox: tuple[float, float, float, float] | None = None
    if bbox_value is not None:
        if not isinstance(bbox_value, list) or len(bbox_value) != 4:
            raise ValueError(f"{context} bbox must contain four numbers")
        bbox = tuple(float(item) for item in bbox_value)  # type: ignore[assignment]
    subject = payload.get("subject_ref")
    if subject is not None and not isinstance(subject, str):
        raise ValueError(f"{context} subject_ref must be text or null")
    page = payload.get("page", 1)
    if not isinstance(page, int) or isinstance(page, bool):
        raise ValueError(f"{context} page must be an integer")
    return FactCoordinationGoldObservation(
        id=_text(payload, "id"),
        kind=DrawingFactKind(_text(payload, "kind")),
        value=_text(payload, "value"),
        attachment_id=str(payload.get("attachment_id", "gold-attachment")),
        page=page,
        subject_ref=subject,
        normalized_bbox=bbox,
    )


def _expected_relationship(
    payload: dict[str, object],
    *,
    context: str,
) -> ExpectedFactRelationship:
    _require_keys(
        payload,
        required={"relation", "reason_code", "observation_ids"},
        context=context,
    )
    return ExpectedFactRelationship(
        relation=FactRelation(_text(payload, "relation")),
        reason_code=_text(payload, "reason_code"),
        observation_ids=tuple(sorted(_strings(payload, "observation_ids"))),
    )


def _expected_issue(
    payload: dict[str, object],
    *,
    context: str,
) -> ExpectedFactIssue:
    _require_keys(
        payload,
        required={
            "code",
            "affected_field",
            "relation",
            "reason_code",
            "observation_ids",
        },
        context=context,
    )
    return ExpectedFactIssue(
        code=_text(payload, "code"),
        affected_field=DrawingFactKind(_text(payload, "affected_field")),
        relation=FactRelation(_text(payload, "relation")),
        reason_code=_text(payload, "reason_code"),
        observation_ids=tuple(sorted(_strings(payload, "observation_ids"))),
    )


def _observations(
    case: FactCoordinationGoldCase,
) -> tuple[FactObservation, ...]:
    return tuple(
        FactObservation(
            id=item.id,
            kind=item.kind,
            value=item.value,
            confidence=0.95,
            anchors=(
                FactAnchor(
                    attachment_id=item.attachment_id,
                    page=item.page,
                    reference=f"gold:{case.case_id}:{item.id}",
                    normalized_bbox=item.normalized_bbox,
                ),
            ),
            subject_ref=item.subject_ref,
        )
        for item in case.observations
    )


def _require_keys(
    payload: dict[str, object],
    *,
    required: set[str],
    context: str,
    optional: set[str] | None = None,
) -> None:
    optional = optional or set()
    missing = required - payload.keys()
    unexpected = payload.keys() - required - optional
    if missing or unexpected:
        raise ValueError(
            f"{context} keys invalid; missing={sorted(missing)}, "
            f"unexpected={sorted(unexpected)}"
        )


def _text(payload: dict[str, object], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"fact coordination {key} must be non-empty text")
    return value


def _objects(payload: dict[str, object], key: str) -> list[dict[str, object]]:
    value = payload.get(key)
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ValueError(f"fact coordination {key} must be an object list")
    return value


def _strings(payload: dict[str, object], key: str) -> tuple[str, ...]:
    value = payload.get(key)
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not item.strip() for item in value
    ):
        raise ValueError(f"fact coordination {key} must be a text list")
    return tuple(value)
