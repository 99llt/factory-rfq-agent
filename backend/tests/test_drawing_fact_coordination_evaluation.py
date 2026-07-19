from __future__ import annotations

import ast
import unittest
from pathlib import Path
from unittest.mock import patch

from factory_rfq.drawing.fact_coordination_evaluation import (
    benchmark_fact_coordination,
    evaluate_fact_coordination_cases,
    load_fact_coordination_cases,
)

ROOT = Path(__file__).resolve().parents[2]
CASES = (
    ROOT
    / "data"
    / "drawing-evaluation"
    / "fact-coordination"
    / "v1"
    / "cases.jsonl"
)


class DrawingFactCoordinationEvaluationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cases = load_fact_coordination_cases(CASES)

    def test_gold_set_has_at_least_fifty_versioned_cases(self) -> None:
        self.assertGreaterEqual(len(self.cases), 50)
        self.assertEqual(len({item.case_id for item in self.cases}), len(self.cases))

    def test_gold_set_semantics_and_permutations_are_exact(self) -> None:
        report = evaluate_fact_coordination_cases(self.cases)

        self.assertEqual(report.case_count, len(self.cases))
        self.assertEqual(report.failures, ())
        self.assertEqual(report.semantic_accuracy, 1.0)
        self.assertEqual(report.permutation_accuracy, 1.0)

    def test_every_one_hundred_fact_cohort_p95_is_below_ten_milliseconds(self) -> None:
        benchmark = benchmark_fact_coordination(
            observation_count=100,
            warmups=30,
            iterations=200,
        )

        self.assertEqual(
            {item.name for item in benchmark.cohorts},
            {"homogeneous", "cross_attachment", "explicit_subject", "bbox", "surface"},
        )
        for cohort in benchmark.cohorts:
            with self.subTest(cohort=cohort.name):
                self.assertLessEqual(cohort.p95_ms, 10.0)
        self.assertEqual(
            benchmark.p95_ms,
            max(item.p95_ms for item in benchmark.cohorts),
        )

    def test_runtime_coordination_does_not_open_files(self) -> None:
        with patch("builtins.open", side_effect=AssertionError("runtime file I/O")):
            report = evaluate_fact_coordination_cases(self.cases)

        self.assertEqual(report.failures, ())

    def test_coordination_module_imports_only_stdlib_and_drawing_model(self) -> None:
        source = (
            ROOT
            / "backend"
            / "src"
            / "factory_rfq"
            / "drawing"
            / "fact_coordination.py"
        ).read_text(encoding="utf-8")
        imported: set[str] = set()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".", 1)[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add(
                    ".model" if node.level == 1 and node.module == "model" else node.module or ""
                )

        self.assertLessEqual(
            imported,
            {
                "__future__",
                "re",
                "unicodedata",
                "collections",
                "collections.abc",
                "dataclasses",
                "enum",
                "hashlib",
                "itertools",
                ".model",
            },
        )


if __name__ == "__main__":
    unittest.main()
