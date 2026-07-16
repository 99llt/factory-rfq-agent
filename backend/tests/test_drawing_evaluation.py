from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from factory_rfq.drawing import (
    DrawingEvidenceKind,
    ParsedDrawingPage,
    ParsedDrawingRegion,
    UniversalDrawingParser,
)
from factory_rfq.drawing.evaluation import DrawingEvaluationRunner, load_evaluation_cases


class DrawingEvaluationTests(unittest.TestCase):
    def test_public_nist_case_is_hash_verified_and_scores_expected_fields(self) -> None:
        root = Path(__file__).resolve().parents[2] / "data" / "drawing-evaluation"
        cases = load_evaluation_cases(root / "cases.jsonl", dataset_root=root)

        report = DrawingEvaluationRunner(parser=UniversalDrawingParser()).run(cases)

        self.assertEqual(report.case_count, 1)
        self.assertEqual(report.expected_fact_count, 3)
        self.assertEqual(report.matched_fact_count, 2)
        self.assertAlmostEqual(report.recall, 2 / 3)
        self.assertIsNone(report.precision)
        self.assertIsNone(report.exact_case_rate)
        self.assertEqual(report.cases[0].case_id, "nist-ftc-06-sentinel")
        self.assertEqual(
            report.cases[0].missing_facts,
            ("dimensional_tolerance=0.50 ± 0.05",),
        )

    def test_ocr_augmentation_recovers_the_nist_graphical_dimension_with_bbox(
        self,
    ) -> None:
        class NistDimensionOcr:
            adapter_version = "nist-dimension-ocr-v1"

            def recognize(self, *, filename: str, media_type: str, data: bytes):  # type: ignore[no-untyped-def]
                del filename, media_type, data
                return (
                    ParsedDrawingPage(
                        page=3,
                        text="． 50 ± ． 05",
                        kind=DrawingEvidenceKind.OCR_TEXT,
                        regions=(
                            ParsedDrawingRegion(
                                line=1,
                                text="． 50 ± ． 05",
                                normalized_bbox=(0.23, 0.56, 0.06, 0.02),
                            ),
                        ),
                    ),
                )

        root = Path(__file__).resolve().parents[2] / "data" / "drawing-evaluation"
        cases = load_evaluation_cases(root / "cases.jsonl", dataset_root=root)

        report = DrawingEvaluationRunner(
            parser=UniversalDrawingParser(ocr=NistDimensionOcr())
        ).run(cases)

        self.assertEqual(report.matched_fact_count, 3)
        self.assertEqual(report.recall, 1.0)
        self.assertIsNone(report.precision)
        self.assertIsNone(report.exact_case_rate)
        self.assertGreaterEqual(report.evidence_bbox_count, 1)

    def test_dataset_case_cannot_escape_its_root(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            cases = root / "cases.jsonl"
            cases.write_text(
                json.dumps(
                    {
                        "case_id": "escape",
                        "file": "../secret.pdf",
                        "media_type": "application/pdf",
                        "sha256": "a" * 64,
                        "license_source": "test",
                        "split": "eval",
                        "annotation_scope": "sentinel",
                        "expected_facts": [],
                    }
                ),
                encoding="utf-8",
            )

            with self.assertRaises(ValueError):
                load_evaluation_cases(cases, dataset_root=root)


if __name__ == "__main__":
    unittest.main()
