"""Command-line promotion gate for deterministic fact coordination."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from hashlib import sha256
from pathlib import Path

from .fact_coordination_evaluation import (
    benchmark_fact_coordination,
    evaluate_fact_coordination_cases,
    load_fact_coordination_cases,
)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--min-cases", type=int, default=50)
    parser.add_argument("--max-p95-ms", type=float, default=10.0)
    args = parser.parse_args(argv)

    cases = load_fact_coordination_cases(args.cases)
    report = evaluate_fact_coordination_cases(cases)
    benchmark = benchmark_fact_coordination(
        observation_count=100,
        warmups=30,
        iterations=200,
    )
    passed = (
        report.case_count >= args.min_cases
        and not report.failures
        and all(
            cohort.p95_ms <= args.max_p95_ms for cohort in benchmark.cohorts
        )
    )
    print(
        json.dumps(
            {
                "passed": passed,
                "dataset_sha256": sha256(args.cases.read_bytes()).hexdigest(),
                "case_count": report.case_count,
                "semantic_accuracy": report.semantic_accuracy,
                "permutation_accuracy": report.permutation_accuracy,
                "failures": list(report.failures),
                "benchmark": {
                    "observation_count": benchmark.observation_count,
                    "iterations": benchmark.iterations,
                    "median_ms": benchmark.median_ms,
                    "p95_ms": benchmark.p95_ms,
                    "max_ms": benchmark.max_ms,
                    "cohorts": [
                        {
                            "name": cohort.name,
                            "observation_count": cohort.observation_count,
                            "iterations": cohort.iterations,
                            "median_ms": cohort.median_ms,
                            "p95_ms": cohort.p95_ms,
                            "max_ms": cohort.max_ms,
                            "passed": cohort.p95_ms <= args.max_p95_ms,
                        }
                        for cohort in benchmark.cohorts
                    ],
                },
                "runtime_model_calls": 0,
                "runtime_token_usage": 0,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
