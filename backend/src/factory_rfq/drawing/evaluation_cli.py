"""Command-line entry point for immutable drawing regression evaluation."""

from __future__ import annotations

import argparse
import json
import os
from collections.abc import Sequence
from pathlib import Path

from .evaluation import DrawingEvaluationReport, DrawingEvaluationRunner, load_evaluation_cases
from .parser import UniversalDrawingParser
from .windows_ocr import WindowsMediaOcrAdapter


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate the current drawing reader.")
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--with-windows-ocr", action="store_true")
    parser.add_argument("--fail-below-recall", type=float, default=0.0)
    args = parser.parse_args(argv)
    if not 0 <= args.fail_below_recall <= 1:
        parser.error("--fail-below-recall must be between zero and one")
    ocr = (
        WindowsMediaOcrAdapter()
        if args.with_windows_ocr and os.name == "nt"
        else None
    )
    cases = load_evaluation_cases(args.cases, dataset_root=args.dataset_root)
    report = DrawingEvaluationRunner(
        parser=UniversalDrawingParser(ocr=ocr)
    ).run(cases)
    print(json.dumps(_payload(report), ensure_ascii=False, indent=2))
    return 2 if report.recall < args.fail_below_recall else 0


def _payload(report: DrawingEvaluationReport) -> dict[str, object]:
    return {
        "case_count": report.case_count,
        "expected_fact_count": report.expected_fact_count,
        "predicted_fact_count": report.predicted_fact_count,
        "matched_fact_count": report.matched_fact_count,
        "complete_case_count": report.complete_case_count,
        "annotation_scope": (
            "complete"
            if report.complete_case_count == report.case_count
            else "sentinel_or_mixed"
        ),
        "precision": report.precision,
        "expected_fact_recall": report.recall,
        "f1": report.f1,
        "exact_case_rate": report.exact_case_rate,
        "evidence_bbox_rate": report.evidence_bbox_rate,
        "cases": [
            {
                "case_id": case.case_id,
                "annotation_scope": case.annotation_scope,
                "disposition": case.disposition,
                "expected_facts": case.expected_facts,
                "predicted_facts": case.predicted_facts,
                "missing_facts": case.missing_facts,
                "unexpected_facts": case.unexpected_facts,
                "unscored_predicted_facts": case.unscored_predicted_facts,
                "blocker_codes": case.blocker_codes,
                "warnings": case.warnings,
                "exact": case.exact,
            }
            for case in report.cases
        ],
    }


if __name__ == "__main__":
    raise SystemExit(main())
