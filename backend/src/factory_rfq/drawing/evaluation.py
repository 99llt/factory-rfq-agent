"""License-aware, hash-pinned regression evaluation for drawing understanding."""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import BinaryIO, cast

from .application import DrawingParser, DrawingUnderstandingApplication
from .model import DrawingAnalysisRequest, DrawingFactKind

_MAX_CASES = 5_000
_MAX_CASE_LINE_CHARS = 100_000
_MAX_CASE_BYTES = 50 * 1024 * 1024
_ALLOWED_SPLITS = frozenset({"train", "validation", "eval"})
_ALLOWED_ANNOTATION_SCOPES = frozenset({"complete", "sentinel"})


@dataclass(frozen=True, slots=True)
class ExpectedDrawingFact:
    kind: DrawingFactKind
    value: str

    def __post_init__(self) -> None:
        if not self.value.strip():
            raise ValueError("Expected drawing fact value must not be empty.")

    @property
    def key(self) -> tuple[str, str]:
        return self.kind.value, _normalize(self.value)


@dataclass(frozen=True, slots=True)
class DrawingEvaluationCase:
    case_id: str
    path: Path
    media_type: str
    sha256: str
    license_source: str
    split: str
    annotation_scope: str
    expected_facts: tuple[ExpectedDrawingFact, ...]

    def __post_init__(self) -> None:
        if not self.case_id.strip() or not self.media_type.strip():
            raise ValueError("Drawing evaluation cases require identity and media type.")
        if not self.license_source.strip():
            raise ValueError("Drawing evaluation cases require a license source.")
        if self.split not in _ALLOWED_SPLITS:
            raise ValueError("Unknown drawing evaluation split.")
        if self.annotation_scope not in _ALLOWED_ANNOTATION_SCOPES:
            raise ValueError("Unknown drawing evaluation annotation scope.")
        if len(self.sha256) != 64 or any(
            character not in "0123456789abcdef" for character in self.sha256
        ):
            raise ValueError("Drawing evaluation sha256 must be lowercase hexadecimal.")
        keys = tuple(fact.key for fact in self.expected_facts)
        if len(set(keys)) != len(keys):
            raise ValueError("Expected drawing facts must be unique within a case.")


@dataclass(frozen=True, slots=True)
class DrawingCaseEvaluation:
    case_id: str
    annotation_scope: str
    disposition: str
    expected_facts: tuple[str, ...]
    predicted_facts: tuple[str, ...]
    missing_facts: tuple[str, ...]
    unexpected_facts: tuple[str, ...]
    unscored_predicted_facts: tuple[str, ...]
    blocker_codes: tuple[str, ...]
    warnings: tuple[str, ...]

    @property
    def exact(self) -> bool | None:
        if self.annotation_scope != "complete":
            return None
        return not self.missing_facts and not self.unexpected_facts


@dataclass(frozen=True, slots=True)
class DrawingEvaluationReport:
    cases: tuple[DrawingCaseEvaluation, ...]
    expected_fact_count: int
    predicted_fact_count: int
    matched_fact_count: int
    evidence_bbox_count: int
    complete_case_count: int
    scored_predicted_fact_count: int
    scored_matched_fact_count: int

    @property
    def case_count(self) -> int:
        return len(self.cases)

    @property
    def precision(self) -> float | None:
        if self.complete_case_count != self.case_count:
            return None
        if self.scored_predicted_fact_count == 0:
            return 1.0 if self.scored_matched_fact_count == 0 else 0.0
        return self.scored_matched_fact_count / self.scored_predicted_fact_count

    @property
    def recall(self) -> float:
        if self.expected_fact_count == 0:
            return 1.0
        return self.matched_fact_count / self.expected_fact_count

    @property
    def f1(self) -> float | None:
        precision = self.precision
        if precision is None:
            return None
        if precision + self.recall == 0:
            return 0.0
        return 2 * precision * self.recall / (precision + self.recall)

    @property
    def exact_case_rate(self) -> float | None:
        if self.complete_case_count != self.case_count:
            return None
        return (
            sum(case.exact is True for case in self.cases)
            / self.complete_case_count
        )

    @property
    def evidence_bbox_rate(self) -> float:
        if self.predicted_fact_count == 0:
            return 1.0
        return self.evidence_bbox_count / self.predicted_fact_count


class DrawingEvaluationRunner:
    """Runs current deterministic parsing against immutable, hash-pinned cases."""

    def __init__(self, *, parser: DrawingParser) -> None:
        self._parser = parser

    def run(
        self,
        cases: Sequence[DrawingEvaluationCase],
    ) -> DrawingEvaluationReport:
        results: list[DrawingCaseEvaluation] = []
        expected_count = 0
        predicted_count = 0
        matched_count = 0
        bbox_count = 0
        complete_case_count = 0
        scored_predicted_count = 0
        scored_matched_count = 0
        for case in cases:
            payload = _verified_payload(case)
            storage_key = f"accepted/evaluation/{case.sha256}"
            result = DrawingUnderstandingApplication(
                files=_MemoryDrawingFile(storage_key=storage_key, payload=payload),
                parser=self._parser,
                max_bytes=_MAX_CASE_BYTES,
            ).analyze(
                DrawingAnalysisRequest(
                    attachment_id=f"evaluation:{case.case_id}",
                    filename=case.path.name,
                    media_type=case.media_type,
                    size_bytes=len(payload),
                    sha256=case.sha256,
                    storage_key=storage_key,
                )
            )
            expected = {fact.key for fact in case.expected_facts}
            predicted = {
                (fact.kind.value, _normalize(fact.value)) for fact in result.facts
            }
            display_expected = tuple(sorted(_display(key) for key in expected))
            display_predicted = tuple(sorted(_display(key) for key in predicted))
            missing = expected - predicted
            complete = case.annotation_scope == "complete"
            unexpected = predicted - expected if complete else set()
            unscored = predicted - expected if not complete else set()
            matched = expected & predicted
            expected_count += len(expected)
            predicted_count += len(predicted)
            matched_count += len(matched)
            if complete:
                complete_case_count += 1
                scored_predicted_count += len(predicted)
                scored_matched_count += len(matched)
            bbox_count += sum(
                fact.evidence.normalized_bbox is not None for fact in result.facts
            )
            results.append(
                DrawingCaseEvaluation(
                    case_id=case.case_id,
                    annotation_scope=case.annotation_scope,
                    disposition=result.disposition.value,
                    expected_facts=display_expected,
                    predicted_facts=display_predicted,
                    missing_facts=tuple(sorted(_display(key) for key in missing)),
                    unexpected_facts=tuple(sorted(_display(key) for key in unexpected)),
                    unscored_predicted_facts=tuple(
                        sorted(_display(key) for key in unscored)
                    ),
                    blocker_codes=result.blocker_codes,
                    warnings=result.warnings,
                )
            )
        return DrawingEvaluationReport(
            cases=tuple(results),
            expected_fact_count=expected_count,
            predicted_fact_count=predicted_count,
            matched_fact_count=matched_count,
            evidence_bbox_count=bbox_count,
            complete_case_count=complete_case_count,
            scored_predicted_fact_count=scored_predicted_count,
            scored_matched_fact_count=scored_matched_count,
        )


def load_evaluation_cases(
    cases_path: Path,
    *,
    dataset_root: Path,
) -> tuple[DrawingEvaluationCase, ...]:
    root = dataset_root.resolve()
    resolved_cases = cases_path.resolve()
    if not resolved_cases.is_relative_to(root):
        raise ValueError("Drawing evaluation manifest must stay inside its dataset root.")
    lines = resolved_cases.read_text(encoding="utf-8").splitlines()
    if len(lines) > _MAX_CASES:
        raise ValueError("Drawing evaluation case count exceeds its limit.")
    cases: list[DrawingEvaluationCase] = []
    seen_ids: set[str] = set()
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        if len(line) > _MAX_CASE_LINE_CHARS:
            raise ValueError(f"Drawing evaluation case line {number} exceeds its limit.")
        decoded = json.loads(line)
        if not isinstance(decoded, dict):
            raise ValueError(f"Drawing evaluation case line {number} must be an object.")
        value = cast(dict[str, object], decoded)
        case_id = _required_text(value, "case_id")
        if case_id in seen_ids:
            raise ValueError("Drawing evaluation case ids must be unique.")
        seen_ids.add(case_id)
        relative = PurePosixPath(_required_text(value, "file"))
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("Drawing evaluation files must be relative and bounded.")
        path = root.joinpath(*relative.parts).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError("Drawing evaluation file is missing or outside its root.")
        raw_expected = value.get("expected_facts")
        if not isinstance(raw_expected, list):
            raise ValueError("Drawing evaluation expected_facts must be a list.")
        expected: list[ExpectedDrawingFact] = []
        for raw_fact in raw_expected:
            if not isinstance(raw_fact, dict):
                raise ValueError("Expected drawing facts must be objects.")
            fact = cast(dict[str, object], raw_fact)
            expected.append(
                ExpectedDrawingFact(
                    kind=DrawingFactKind(_required_text(fact, "kind")),
                    value=_required_text(fact, "value"),
                )
            )
        case = DrawingEvaluationCase(
            case_id=case_id,
            path=path,
            media_type=_required_text(value, "media_type"),
            sha256=_required_text(value, "sha256"),
            license_source=_required_text(value, "license_source"),
            split=_required_text(value, "split"),
            annotation_scope=_required_text(value, "annotation_scope"),
            expected_facts=tuple(expected),
        )
        _verified_payload(case)
        cases.append(case)
    return tuple(cases)


@dataclass(frozen=True, slots=True)
class _MemoryDrawingFile:
    storage_key: str
    payload: bytes

    @contextmanager
    def open_read(self, storage_key: str) -> Iterator[BinaryIO]:
        if storage_key != self.storage_key:
            raise FileNotFoundError(storage_key)
        yield BytesIO(self.payload)


def _verified_payload(case: DrawingEvaluationCase) -> bytes:
    size = case.path.stat().st_size
    if size < 1 or size > _MAX_CASE_BYTES:
        raise ValueError("Drawing evaluation file size is outside its limit.")
    payload = case.path.read_bytes()
    if sha256(payload).hexdigest() != case.sha256:
        raise ValueError(f"Drawing evaluation checksum mismatch: {case.case_id}")
    return payload


def _required_text(value: dict[str, object], key: str) -> str:
    item = value.get(key)
    if not isinstance(item, str) or not item.strip():
        raise ValueError(f"Drawing evaluation field {key} must be a non-empty string.")
    return item.strip()


def _normalize(value: str) -> str:
    return " ".join(value.casefold().split())


def _display(key: tuple[str, str]) -> str:
    return f"{key[0]}={key[1]}"
