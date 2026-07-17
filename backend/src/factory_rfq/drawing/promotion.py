"""Per-field promotion gate for drawing automation shadow reviews."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from .model import DrawingFactKind

EvaluationDataset = Literal["development", "shadow"]

_CRITICAL_FIELDS = frozenset(
    {
        DrawingFactKind.DRAWING_NUMBER,
        DrawingFactKind.REVISION,
        DrawingFactKind.PART_NAME,
        DrawingFactKind.MATERIAL,
        DrawingFactKind.DECLARED_UNIT,
    }
)


@dataclass(frozen=True, slots=True)
class DrawingEvaluationObservation:
    case_id: str
    sequence: int
    dataset: EvaluationDataset
    input_type: str
    field: DrawingFactKind
    expected_value: str | None
    predicted_value: str | None
    evidence_located: bool
    unsupported_input: bool
    conflict: bool

    def __post_init__(self) -> None:
        if not self.case_id.strip() or not self.input_type.strip():
            raise ValueError("Drawing evaluation observations require case and input identity.")
        if self.sequence < 0:
            raise ValueError("Drawing evaluation sequence must not be negative.")
        if self.dataset not in {"development", "shadow"}:
            raise ValueError("Unknown drawing evaluation dataset.")
        if self.expected_value is not None and not self.expected_value.strip():
            raise ValueError("Expected drawing values cannot be empty.")
        if self.predicted_value is not None and not self.predicted_value.strip():
            raise ValueError("Predicted drawing values cannot be empty.")
        if self.evidence_located and self.predicted_value is None:
            raise ValueError("Evidence positioning requires a predicted value.")


@dataclass(frozen=True, slots=True)
class DrawingPromotionResult:
    field: DrawingFactKind
    input_type: str
    eligible: bool
    development_case_count: int
    shadow_case_count: int
    precision: float
    recall: float
    evidence_rate: float
    unsupported_hallucination_rate: float
    conflict_count: int
    recent_critical_false_value_count: int
    reason_codes: tuple[str, ...]


class DrawingPromotionGate:
    """Evaluate one field/input-type cohort; this does not mutate production policy."""

    min_development_cases = 150
    min_shadow_cases = 300
    min_precision = 0.98
    min_recall = 0.90
    min_evidence_rate = 0.95
    max_unsupported_hallucination_rate = 0.01
    recent_critical_window = 100

    def evaluate(
        self,
        observations: Sequence[DrawingEvaluationObservation],
    ) -> DrawingPromotionResult:
        if not observations:
            raise ValueError("Drawing promotion requires at least one observation.")
        fields = {item.field for item in observations}
        input_types = {item.input_type for item in observations}
        if len(fields) != 1 or len(input_types) != 1:
            raise ValueError("Drawing promotion must evaluate one field and input type.")
        field = next(iter(fields))
        input_type = next(iter(input_types))
        development = tuple(item for item in observations if item.dataset == "development")
        shadow = tuple(item for item in observations if item.dataset == "shadow")
        development_count = len({item.case_id for item in development})
        shadow_count = len({item.case_id for item in shadow})

        predictions = tuple(item for item in shadow if item.predicted_value is not None)
        expected = tuple(item for item in shadow if item.expected_value is not None)
        correct = sum(_correct(item) for item in predictions)
        precision = correct / len(predictions) if predictions else 1.0
        recall = correct / len(expected) if expected else 1.0
        evidence_rate = (
            sum(item.evidence_located for item in predictions) / len(predictions)
            if predictions
            else 1.0
        )
        unsupported = tuple(item for item in shadow if item.unsupported_input)
        unsupported_hallucinations = sum(
            item.predicted_value is not None for item in unsupported
        )
        hallucination_rate = (
            unsupported_hallucinations / len(unsupported) if unsupported else 0.0
        )
        conflict_count = sum(item.conflict for item in shadow)

        reasons: list[str] = []
        if development_count < self.min_development_cases:
            reasons.append("insufficient_development_cases")
        if shadow_count < self.min_shadow_cases:
            reasons.append("insufficient_shadow_cases")
        if precision < self.min_precision:
            reasons.append("critical_precision_below_threshold")
        if recall < self.min_recall:
            reasons.append("critical_recall_below_threshold")
        if evidence_rate < self.min_evidence_rate:
            reasons.append("evidence_positioning_below_threshold")
        if hallucination_rate >= self.max_unsupported_hallucination_rate:
            reasons.append("unsupported_hallucination_above_threshold")
        if conflict_count:
            reasons.append("conflict_observed")
        recent = tuple(
            sorted(shadow, key=lambda item: item.sequence)[-self.recent_critical_window :]
        )
        recent_critical_false_value_count = (
            sum(_false_value(item) for item in recent)
            if field in _CRITICAL_FIELDS
            else 0
        )
        if recent_critical_false_value_count:
            reasons.append("recent_critical_false_value")
        return DrawingPromotionResult(
            field=field,
            input_type=input_type,
            eligible=not reasons,
            development_case_count=development_count,
            shadow_case_count=shadow_count,
            precision=precision,
            recall=recall,
            evidence_rate=evidence_rate,
            unsupported_hallucination_rate=hallucination_rate,
            conflict_count=conflict_count,
            recent_critical_false_value_count=recent_critical_false_value_count,
            reason_codes=tuple(reasons),
        )


def _correct(observation: DrawingEvaluationObservation) -> bool:
    if observation.expected_value is None or observation.predicted_value is None:
        return False
    return _normalize(observation.expected_value) == _normalize(observation.predicted_value)


def _false_value(observation: DrawingEvaluationObservation) -> bool:
    return observation.predicted_value is not None and not _correct(observation)


def _normalize(value: str) -> str:
    return " ".join(value.casefold().split())
