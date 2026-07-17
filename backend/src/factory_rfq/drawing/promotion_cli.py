"""Score blinded A/B observation ledgers against the production promotion gate."""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

from .model import DrawingFactKind
from .promotion import DrawingEvaluationObservation, DrawingPromotionGate


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Score blinded drawing model candidates.")
    parser.add_argument("--candidate-a", type=Path, required=True)
    parser.add_argument("--candidate-b", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    payloads = {
        "A": _load(args.candidate_a, expected_label="A"),
        "B": _load(args.candidate_b, expected_label="B"),
    }
    result: dict[str, object] = {}
    eligible: list[str] = []
    for label, observations in payloads.items():
        cohorts: dict[tuple[DrawingFactKind, str], list[DrawingEvaluationObservation]] = (
            defaultdict(list)
        )
        for observation in observations:
            cohorts[(observation.field, observation.input_type)].append(observation)
        scores = [DrawingPromotionGate().evaluate(items) for items in cohorts.values()]
        candidate_eligible = bool(scores) and all(score.eligible for score in scores)
        if candidate_eligible:
            eligible.append(label)
        result[label] = {
            "eligible": candidate_eligible,
            "cohorts": [
                {
                    "field": score.field.value,
                    "input_type": score.input_type,
                    "eligible": score.eligible,
                    "development_case_count": score.development_case_count,
                    "shadow_case_count": score.shadow_case_count,
                    "precision": score.precision,
                    "recall": score.recall,
                    "evidence_rate": score.evidence_rate,
                    "unsupported_hallucination_rate": (
                        score.unsupported_hallucination_rate
                    ),
                    "conflict_count": score.conflict_count,
                    "recent_critical_false_value_count": (
                        score.recent_critical_false_value_count
                    ),
                    "reason_codes": score.reason_codes,
                }
                for score in scores
            ],
        }
    recommended = _recommended(eligible, result)
    serialized = json.dumps(
        {
            "candidates": result,
            "recommended_candidate": recommended,
            "mapping_revealed": False,
        },
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    )
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(serialized + "\n", encoding="utf-8")
    print(serialized)
    return 0 if recommended is not None else 2


def _load(path: Path, *, expected_label: str) -> tuple[DrawingEvaluationObservation, ...]:
    observations: list[DrawingEvaluationObservation] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        decoded = json.loads(line)
        if not isinstance(decoded, dict):
            raise ValueError(f"Observation line {number} must be an object.")
        value = cast(dict[str, Any], decoded)
        if value.get("candidate_label") != expected_label:
            raise ValueError("Blind candidate label does not match its input slot.")
        observations.append(
            DrawingEvaluationObservation(
                case_id=str(value["case_id"]),
                sequence=int(value["sequence"]),
                dataset=value["dataset"],
                input_type=str(value["input_type"]),
                field=DrawingFactKind(str(value["field"])),
                expected_value=_optional_text(value.get("expected_value")),
                predicted_value=_optional_text(value.get("predicted_value")),
                evidence_located=value.get("evidence_located") is True,
                unsupported_input=value.get("unsupported_input") is True,
                conflict=value.get("conflict") is True,
            )
        )
    return tuple(observations)


def _recommended(eligible: list[str], result: dict[str, object]) -> str | None:
    if not eligible:
        return None
    if len(eligible) == 1:
        return eligible[0]

    def score(label: str) -> tuple[float, float, float, float]:
        candidate = cast(dict[str, Any], result[label])
        cohorts = cast(list[dict[str, Any]], candidate["cohorts"])
        return (
            min(float(item["precision"]) for item in cohorts),
            min(float(item["recall"]) for item in cohorts),
            min(float(item["evidence_rate"]) for item in cohorts),
            -max(float(item["unsupported_hallucination_rate"]) for item in cohorts),
        )

    ranked = sorted(eligible, key=score, reverse=True)
    return ranked[0] if score(ranked[0]) != score(ranked[1]) else None


def _optional_text(value: object) -> str | None:
    return str(value) if value is not None else None


if __name__ == "__main__":
    raise SystemExit(main())
