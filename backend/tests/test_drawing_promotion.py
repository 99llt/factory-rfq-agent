from __future__ import annotations

import unittest
from pathlib import Path

from factory_rfq.drawing.evaluation import load_evaluation_cases
from factory_rfq.drawing.model import DrawingFactKind
from factory_rfq.drawing.promotion import (
    DrawingEvaluationObservation,
    DrawingPromotionGate,
)
from factory_rfq.drawing.vision import (
    DrawingVisionCandidate,
    DrawingVisionCompletion,
    RenderedDrawingPage,
)
from factory_rfq.drawing.vision_evaluation_cli import _analyze_case

ROOT = Path(__file__).resolve().parents[2]


class RevisionDVisionModel:
    def analyze(self, image: RenderedDrawingPage) -> DrawingVisionCompletion:
        return DrawingVisionCompletion(
            model_id="blind-test-model",
            candidates=(
                DrawingVisionCandidate(
                    kind=DrawingFactKind.REVISION,
                    value="D",
                    visible_text="REV D",
                    page=image.page,
                    normalized_bbox=(0.8, 0.8, 0.15, 0.1),
                    confidence=0.99,
                ),
            ),
        )


def _perfect_observations(
    *,
    dataset: str,
    count: int,
    start: int = 0,
) -> tuple[DrawingEvaluationObservation, ...]:
    return tuple(
        DrawingEvaluationObservation(
            case_id=f"{dataset}-{index:03d}",
            sequence=start + index,
            dataset=dataset,
            input_type="pdf_vector",
            field=DrawingFactKind.MATERIAL,
            expected_value="6061-T6",
            predicted_value="6061-T6",
            evidence_located=True,
            unsupported_input=False,
            conflict=False,
        )
        for index in range(count)
    )


class DrawingPromotionTests(unittest.TestCase):
    def test_blind_evaluation_scores_the_same_evidence_verifier_used_in_runtime(
        self,
    ) -> None:
        case = load_evaluation_cases(
            ROOT / "data" / "drawing-evaluation" / "cases.jsonl",
            dataset_root=ROOT / "data" / "drawing-evaluation",
        )[0]

        facts, conflicts, visual_failed = _analyze_case(case, RevisionDVisionModel())

        revision = next(fact for fact in facts if fact.kind is DrawingFactKind.REVISION)
        self.assertEqual(revision.technical_status.value, "verified")
        self.assertTrue(
            any(item.kind.value == "vision_region" for item in revision.evidence)
        )
        self.assertFalse(conflicts)
        self.assertFalse(visual_failed)

    def test_field_and_input_type_promote_only_after_all_production_thresholds(self) -> None:
        gate = DrawingPromotionGate()
        observations = (
            *_perfect_observations(dataset="development", count=150),
            *_perfect_observations(dataset="shadow", count=300, start=150),
        )

        result = gate.evaluate(observations)

        self.assertTrue(result.eligible)
        self.assertEqual(result.development_case_count, 150)
        self.assertEqual(result.shadow_case_count, 300)
        self.assertEqual(result.precision, 1.0)
        self.assertEqual(result.recall, 1.0)
        self.assertEqual(result.evidence_rate, 1.0)
        self.assertEqual(result.unsupported_hallucination_rate, 0.0)
        self.assertEqual(result.reason_codes, ())

    def test_critical_false_value_in_latest_one_hundred_blocks_promotion(self) -> None:
        gate = DrawingPromotionGate()
        development = _perfect_observations(dataset="development", count=150)
        shadow = list(_perfect_observations(dataset="shadow", count=300, start=150))
        shadow[-1] = DrawingEvaluationObservation(
            case_id="shadow-critical-false",
            sequence=999,
            dataset="shadow",
            input_type="pdf_vector",
            field=DrawingFactKind.MATERIAL,
            expected_value="6061-T6",
            predicted_value="7075-T6",
            evidence_located=True,
            unsupported_input=False,
            conflict=False,
        )

        result = gate.evaluate((*development, *shadow))

        self.assertFalse(result.eligible)
        self.assertIn("recent_critical_false_value", result.reason_codes)
        self.assertEqual(result.recent_critical_false_value_count, 1)

    def test_shadow_sample_below_three_hundred_never_promotes(self) -> None:
        result = DrawingPromotionGate().evaluate(
            (
                *_perfect_observations(dataset="development", count=150),
                *_perfect_observations(dataset="shadow", count=299, start=150),
            )
        )

        self.assertFalse(result.eligible)
        self.assertIn("insufficient_shadow_cases", result.reason_codes)


if __name__ == "__main__":
    unittest.main()
