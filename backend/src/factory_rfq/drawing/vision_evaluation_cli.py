"""Run one blinded external vision candidate against hash-pinned drawing cases."""

from __future__ import annotations

import argparse
import json
import os
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO

from .analysis_module import (
    DrawingAnalysisTask,
    DrawingAnalysisVersions,
    DrawingAttachmentRole,
    DrawingPackage,
    DrawingPackageAttachment,
    DrawingTaskStatus,
    DrawingTechnicalStatus,
    LegacyDrawingPackageProcessor,
    PackageDrawingFact,
)
from .application import DrawingUnderstandingApplication
from .evaluation import DrawingEvaluationCase, load_evaluation_cases
from .fact_coordination import FACT_COORDINATION_POLICY_VERSION
from .model import DrawingFactKind
from .parser import UniversalDrawingParser
from .promotion import DrawingEvaluationObservation
from .vision import (
    DEFAULT_DRAWING_VISION_MAX_PAGES_PER_TASK,
    DEFAULT_DRAWING_VISION_MAX_PROVIDER_CALLS_PER_TASK,
    DEFAULT_DRAWING_VISION_MAX_RECHECKS_PER_TASK,
    DrawingVisionApiProfile,
    DrawingVisionConfig,
    DrawingVisionError,
    DrawingVisionModel,
    EvidenceVerifiedDrawingPackageProcessor,
    OpenAICompatibleDrawingVisionModel,
    PdfiumDrawingPageRenderer,
)


@dataclass(frozen=True, slots=True)
class _CaseFileSource:
    storage_key: str
    path: Path

    @contextmanager
    def open_read(self, storage_key: str) -> Iterator[BinaryIO]:
        if storage_key != self.storage_key:
            raise FileNotFoundError(storage_key)
        with self.path.open("rb") as stream:
            yield stream


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run one anonymized drawing-vision model candidate."
    )
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--candidate-label", choices=("A", "B"), required=True)
    parser.add_argument("--dataset", choices=("development", "shadow"), required=True)
    parser.add_argument(
        "--input-type",
        choices=("pdf_vector", "pdf_scan", "image"),
        required=True,
    )
    parser.add_argument("--api-key-env", required=True)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument(
        "--api-profile",
        choices=tuple(profile.value for profile in DrawingVisionApiProfile),
        default=DrawingVisionApiProfile.GENERIC.value,
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--shadow-data-attested", action="store_true")
    args = parser.parse_args(argv)
    if args.dataset == "shadow" and not args.shadow_data_attested:
        parser.error("shadow evaluation requires --shadow-data-attested")
    api_key = os.environ.get(args.api_key_env, "")
    if not api_key:
        parser.error(f"environment variable {args.api_key_env!r} is empty")

    cases = load_evaluation_cases(args.cases, dataset_root=args.dataset_root)
    model = OpenAICompatibleDrawingVisionModel(
        config=DrawingVisionConfig(
            api_key=api_key,
            base_url=args.base_url,
            model_id=args.model,
            api_profile=DrawingVisionApiProfile(args.api_profile),
        )
    )
    lines: list[str] = []
    sequence = 0
    failed_cases = 0
    for case in cases:
        try:
            facts, conflict_fields, visual_failed = _analyze_case(case, model)
        except DrawingVisionError:
            facts = ()
            conflict_fields = frozenset()
            visual_failed = True
        if visual_failed:
            failed_cases += 1
        expected_by_field = {fact.kind: fact.value for fact in case.expected_facts}
        facts_by_field: dict[DrawingFactKind, list[PackageDrawingFact]] = {}
        for fact in facts:
            if fact.kind is DrawingFactKind.UNRESOLVED_ANNOTATION:
                continue
            facts_by_field.setdefault(fact.kind, []).append(fact)
        for field, expected_value in expected_by_field.items():
            predicted = [
                fact
                for fact in facts_by_field.get(field, [])
                if fact.technical_status is DrawingTechnicalStatus.VERIFIED
            ]
            first = predicted[0] if predicted else None
            observation = DrawingEvaluationObservation(
                case_id=case.case_id,
                sequence=sequence,
                dataset=args.dataset,
                input_type=args.input_type,
                field=field,
                expected_value=expected_value,
                predicted_value=first.value if first is not None else None,
                evidence_located=(
                    first is not None
                    and any(item.normalized_bbox is not None for item in first.evidence)
                ),
                unsupported_input=False,
                conflict=field in conflict_fields,
            )
            lines.append(_observation_line(args.candidate_label, case, observation))
            sequence += 1
        if case.annotation_scope == "complete":
            for field, predicted in facts_by_field.items():
                if field in expected_by_field:
                    continue
                for fact in predicted:
                    if fact.technical_status is not DrawingTechnicalStatus.VERIFIED:
                        continue
                    observation = DrawingEvaluationObservation(
                        case_id=case.case_id,
                        sequence=sequence,
                        dataset=args.dataset,
                        input_type=args.input_type,
                        field=fact.kind,
                        expected_value=None,
                        predicted_value=fact.value,
                        evidence_located=any(
                            item.normalized_bbox is not None for item in fact.evidence
                        ),
                        unsupported_input=True,
                        conflict=field in conflict_fields,
                    )
                    lines.append(_observation_line(args.candidate_label, case, observation))
                    sequence += 1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    print(
        json.dumps(
            {
                "candidate_label": args.candidate_label,
                "case_count": len(cases),
                "observation_count": len(lines),
                "failed_case_count": failed_cases,
                "output": str(args.output),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 2 if failed_cases else 0


def _analyze_case(
    case: DrawingEvaluationCase,
    model: DrawingVisionModel,
) -> tuple[
    tuple[PackageDrawingFact, ...],
    frozenset[DrawingFactKind],
    bool,
]:
    payload = case.path.read_bytes()
    storage_key = f"accepted/evaluation/{case.sha256}"
    attachment = DrawingPackageAttachment(
        attachment_id=f"evaluation:{case.case_id}",
        role=DrawingAttachmentRole.PRIMARY_DRAWING,
        filename=case.path.name,
        media_type=case.media_type,
        size_bytes=len(payload),
        sha256=case.sha256,
        storage_key=storage_key,
    )
    files = _CaseFileSource(storage_key=storage_key, path=case.path)
    task = DrawingAnalysisTask(
        task_id=f"evaluation-task:{case.case_id}",
        package=DrawingPackage(
            package_id=f"evaluation-package:{case.case_id}",
            package_version=1,
            customer_ref="evaluation",
            inquiry_id=f"evaluation-inquiry:{case.case_id}",
            inquiry_version=1,
            attachments=(attachment,),
        ),
        fingerprint=case.sha256,
        versions=DrawingAnalysisVersions(
            analyzer="package-analysis-v2",
            model="blind-candidate",
            prompt="drawing-vision-v2",
            verifier="drawing-verifier-v3",
            policy=(
                "drawing-review-policy-v3:vision-budget-"
                f"{DEFAULT_DRAWING_VISION_MAX_PAGES_PER_TASK}-"
                f"{DEFAULT_DRAWING_VISION_MAX_RECHECKS_PER_TASK}-"
                f"{DEFAULT_DRAWING_VISION_MAX_PROVIDER_CALLS_PER_TASK}:"
                f"coordination-{FACT_COORDINATION_POLICY_VERSION}"
            ),
        ),
        status=DrawingTaskStatus.RUNNING,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    processor = EvidenceVerifiedDrawingPackageProcessor(
        deterministic=LegacyDrawingPackageProcessor(
            DrawingUnderstandingApplication(
                files=files,
                parser=UniversalDrawingParser(),
            )
        ),
        renderer=PdfiumDrawingPageRenderer(files=files),
        vision=model,
    )
    report = processor.process(
        task,
        report_id=f"evaluation-report:{case.case_id}",
        completed_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    conflict_fields = frozenset(
        issue.affected_field
        for issue in report.issues
        if issue.technical_status is DrawingTechnicalStatus.CONFLICT
        and issue.affected_field is not None
    )
    visual_failed = any(
        issue.code in {"visual_analysis_failed", "visual_analysis_internal_error"}
        for issue in report.issues
    )
    return report.facts, conflict_fields, visual_failed


def _observation_line(
    candidate_label: str,
    case: DrawingEvaluationCase,
    observation: DrawingEvaluationObservation,
) -> str:
    payload = asdict(observation)
    payload["field"] = observation.field.value
    payload["candidate_label"] = candidate_label
    payload["license_source"] = case.license_source
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


if __name__ == "__main__":
    raise SystemExit(main())
