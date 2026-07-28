"""Package-level, asynchronous drawing analysis seam.

The inquiry agent submits one immutable part package and consumes a compact
summary. Parsing, OCR, vision, CAD and verification remain implementation
details behind this module.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from hashlib import sha256
from pathlib import PurePath
from re import fullmatch
from typing import Protocol
from uuid import uuid4

from .fact_coordination import (
    FactAnchor,
    FactDisposition,
    FactObservation,
    FactRelation,
    coordinate_facts,
    stable_observation_id,
)
from .ir import DrawingIR
from .model import (
    DrawingAnalysisRequest,
    DrawingAnalysisResult,
    DrawingDisposition,
    DrawingEvidence,
    DrawingFactKind,
)


class DrawingAttachmentRole(StrEnum):
    PRIMARY_DRAWING = "primary_drawing"
    SUPPLEMENTARY_DRAWING = "supplementary_drawing"
    COMPANION_MODEL = "companion_model"


def validate_drawing_attachment_roles(
    attachments: tuple[tuple[DrawingAttachmentRole, str], ...],
) -> None:
    """Reject role declarations that contradict the attachment filename."""

    primary_count = sum(
        role is DrawingAttachmentRole.PRIMARY_DRAWING for role, _ in attachments
    )
    if primary_count != 1:
        raise ValueError("Drawing packages require exactly one primary drawing.")
    for role, filename in attachments:
        is_step = PurePath(filename).suffix.casefold() in {".step", ".stp"}
        if is_step and role is not DrawingAttachmentRole.COMPANION_MODEL:
            raise ValueError("STEP/STP files must use the companion_model role.")
        if role is DrawingAttachmentRole.COMPANION_MODEL and not is_step:
            raise ValueError("Only STEP/STP files can use the companion_model role.")


class DrawingTaskStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class DrawingTechnicalStatus(StrEnum):
    VERIFIED = "verified"
    UNCERTAIN = "uncertain"
    CONFLICT = "conflict"
    UNSUPPORTED = "unsupported"


class DrawingIssueSeverity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    BLOCKER = "blocker"


DEFAULT_DRAWING_TASK_MAX_ATTEMPTS = 3


@dataclass(frozen=True, slots=True)
class DrawingTaskLeasePolicy:
    timeout: timedelta = timedelta(hours=2)
    max_attempts: int = DEFAULT_DRAWING_TASK_MAX_ATTEMPTS

    def __post_init__(self) -> None:
        if self.timeout <= timedelta(0) or self.max_attempts < 1:
            raise ValueError("Drawing task lease policy must be positive.")


class DrawingAnalysisTaskNotFound(LookupError):
    pass


class DrawingAnalysisNotReady(LookupError):
    pass


class DrawingAnalysisReportNotFound(LookupError):
    pass


@dataclass(frozen=True, slots=True)
class DrawingPackageAttachment:
    attachment_id: str
    role: DrawingAttachmentRole
    filename: str
    media_type: str
    size_bytes: int
    sha256: str
    storage_key: str

    def __post_init__(self) -> None:
        if not self.attachment_id.strip() or not self.filename.strip():
            raise ValueError("Drawing package attachments require identity and filename.")
        if self.size_bytes < 1:
            raise ValueError("Drawing package attachments must not be empty.")
        if fullmatch(r"[0-9a-f]{64}", self.sha256) is None:
            raise ValueError("Drawing package attachment sha256 must be lowercase hexadecimal.")
        if not self.storage_key.startswith("accepted/"):
            raise ValueError("Drawing analysis can only read accepted attachments.")


@dataclass(frozen=True, slots=True)
class DrawingPackage:
    package_id: str
    package_version: int
    customer_ref: str
    inquiry_id: str
    inquiry_version: int
    attachments: tuple[DrawingPackageAttachment, ...]
    declared_part_ref: str | None = None
    declared_revision: str | None = None
    cloud_processing_allowed: bool = True

    def __post_init__(self) -> None:
        if (
            not self.package_id.strip()
            or not self.customer_ref.strip()
            or not self.inquiry_id.strip()
        ):
            raise ValueError("Drawing packages require package, customer and inquiry identity.")
        if self.package_version < 1 or self.inquiry_version < 1:
            raise ValueError("Drawing package and inquiry versions must be positive.")
        if not self.attachments:
            raise ValueError("Drawing packages require at least one attachment.")
        ids = tuple(item.attachment_id for item in self.attachments)
        if len(set(ids)) != len(ids):
            raise ValueError("Drawing package attachment ids must be unique.")
        validate_drawing_attachment_roles(
            tuple((item.role, item.filename) for item in self.attachments)
        )


@dataclass(frozen=True, slots=True)
class DrawingAnalysisVersions:
    analyzer: str
    model: str
    prompt: str
    verifier: str
    policy: str

    def __post_init__(self) -> None:
        if any(
            not value.strip()
            for value in (self.analyzer, self.model, self.prompt, self.verifier, self.policy)
        ):
            raise ValueError("Drawing analysis versions must not be empty.")


@dataclass(frozen=True, slots=True)
class DrawingAnalysisTask:
    task_id: str
    package: DrawingPackage
    fingerprint: str
    versions: DrawingAnalysisVersions
    status: DrawingTaskStatus
    created_at: datetime
    attempt_count: int = 0
    lease_token: str | None = None
    lease_expires_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error_code: str | None = None
    report_id: str | None = None
    content_fingerprint: str = ""


@dataclass(frozen=True, slots=True)
class DrawingAnalysisReceipt:
    task_id: str
    package_id: str
    package_version: int
    status: DrawingTaskStatus
    report_id: str | None = None
    error_code: str | None = None
    reused: bool = False


@dataclass(frozen=True, slots=True)
class PackageDrawingFact:
    kind: DrawingFactKind
    value: str
    confidence: float
    technical_status: DrawingTechnicalStatus
    evidence: tuple[DrawingEvidence, ...]
    subject_ref: str | None = None
    subject_hint: str | None = None

    def __post_init__(self) -> None:
        if not self.value.strip() or not self.evidence:
            raise ValueError("Package drawing facts require value and evidence.")
        if not 0 <= self.confidence <= 1:
            raise ValueError("Package drawing fact confidence must be between zero and one.")
        if self.subject_ref is not None and not self.subject_ref.strip():
            raise ValueError("Package drawing fact subject refs cannot be empty.")
        if self.subject_hint is not None and not self.subject_hint.strip():
            raise ValueError("Package drawing fact subject hints cannot be empty.")


@dataclass(frozen=True, slots=True)
class DrawingAnalysisCandidate:
    """One reviewable physical occurrence and the observations supporting it."""

    id: str
    value: str
    observation_ids: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    subject_ref: str | None = None
    subject_hint: str | None = None

    def __post_init__(self) -> None:
        if not self.id.strip() or not self.value.strip():
            raise ValueError("Drawing analysis candidates require id and value.")
        if not self.observation_ids or any(
            not item.strip() for item in self.observation_ids
        ):
            raise ValueError(
                "Drawing analysis candidates require observation identities."
            )
        if len(set(self.observation_ids)) != len(self.observation_ids):
            raise ValueError("Drawing analysis observation identities must be unique.")
        if any(not item.strip() for item in self.evidence_refs):
            raise ValueError("Drawing analysis evidence refs must not be empty.")
        if len(set(self.evidence_refs)) != len(self.evidence_refs):
            raise ValueError("Drawing analysis evidence refs must be unique.")
        if self.subject_ref is not None and not self.subject_ref.strip():
            raise ValueError("Drawing analysis candidate subject refs cannot be empty.")
        if self.subject_hint is not None and not self.subject_hint.strip():
            raise ValueError("Drawing analysis candidate subject hints cannot be empty.")


@dataclass(frozen=True, slots=True)
class DrawingAnalysisIssue:
    code: str
    technical_status: DrawingTechnicalStatus
    severity: DrawingIssueSeverity
    affected_field: DrawingFactKind | None = None
    attachment_id: str | None = None
    candidate_values: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    page: int | None = None
    occurrence_count: int | None = None
    reason_codes: tuple[str, ...] = ()
    candidates: tuple[DrawingAnalysisCandidate, ...] = ()

    def __post_init__(self) -> None:
        if not self.code.strip():
            raise ValueError("Drawing analysis issue codes must not be empty.")
        if self.page is not None and self.page < 1:
            raise ValueError("Drawing analysis issue pages must be positive.")
        if self.occurrence_count is not None and self.occurrence_count < 1:
            raise ValueError("Drawing analysis issue occurrence counts must be positive.")
        if any(not item.strip() for item in self.reason_codes):
            raise ValueError("Drawing analysis issue reason codes must not be empty.")
        if len(set(self.reason_codes)) != len(self.reason_codes):
            raise ValueError("Drawing analysis issue reason codes must be unique.")
        candidate_ids = tuple(item.id for item in self.candidates)
        if len(set(candidate_ids)) != len(candidate_ids):
            raise ValueError("Drawing analysis issue candidate ids must be unique.")


@dataclass(frozen=True, slots=True)
class DrawingAttachmentAnalysis:
    attachment_id: str
    role: DrawingAttachmentRole
    disposition: DrawingDisposition
    technical_status: DrawingTechnicalStatus
    parser_version: str
    pages_processed: int
    issue_codes: tuple[str, ...] = ()
    generated_views: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class DrawingAnalysisReport:
    report_id: str
    task_id: str
    package_id: str
    package_version: int
    fingerprint: str
    technical_status: DrawingTechnicalStatus
    facts: tuple[PackageDrawingFact, ...]
    issues: tuple[DrawingAnalysisIssue, ...]
    attachments: tuple[DrawingAttachmentAnalysis, ...]
    versions: DrawingAnalysisVersions
    completed_at: datetime
    content_fingerprint: str = ""
    drawing_ir: DrawingIR | None = None


@dataclass(frozen=True, slots=True)
class DrawingEvidenceRef:
    attachment_id: str
    page: int
    ref: str
    normalized_bbox: tuple[float, float, float, float] | None = None


@dataclass(frozen=True, slots=True)
class DrawingSummaryFact:
    kind: DrawingFactKind
    value: str
    confidence: float
    technical_status: DrawingTechnicalStatus
    evidence_refs: tuple[DrawingEvidenceRef, ...]


@dataclass(frozen=True, slots=True)
class DrawingAnalysisSummary:
    report_id: str
    task_id: str
    package_id: str
    package_version: int
    technical_status: DrawingTechnicalStatus
    facts: tuple[DrawingSummaryFact, ...]
    issues: tuple[DrawingAnalysisIssue, ...]


class DrawingAnalysisRepository(Protocol):
    def find_succeeded(self, fingerprint: str) -> DrawingAnalysisReport | None: ...

    def find_succeeded_by_content(
        self, content_fingerprint: str
    ) -> DrawingAnalysisReport | None: ...

    def add_task(self, task: DrawingAnalysisTask) -> DrawingAnalysisTask: ...

    def claim_next(self, *, at: datetime) -> DrawingAnalysisTask | None: ...

    def complete(self, report: DrawingAnalysisReport, *, lease_token: str) -> None: ...

    def renew(
        self,
        *,
        task_id: str,
        lease_token: str,
        at: datetime,
    ) -> None: ...

    def fail(
        self,
        *,
        task_id: str,
        lease_token: str,
        error_code: str,
        at: datetime,
    ) -> None: ...

    def report_for_task(self, task_id: str) -> DrawingAnalysisReport | None: ...

    def task_for_id(self, task_id: str) -> DrawingAnalysisTask | None: ...

    def report_by_id(self, report_id: str) -> DrawingAnalysisReport | None: ...


class DrawingPackageProcessor(Protocol):
    def process(
        self,
        task: DrawingAnalysisTask,
        *,
        report_id: str,
        completed_at: datetime,
        heartbeat: Callable[[], None] | None = None,
    ) -> DrawingAnalysisReport: ...


class LegacyAttachmentAnalyzer(Protocol):
    def analyze(self, request: DrawingAnalysisRequest) -> DrawingAnalysisResult: ...


class InMemoryDrawingAnalysisRepository:
    def __init__(
        self,
        *,
        lease_policy: DrawingTaskLeasePolicy | None = None,
        lease_token_factory: Callable[[], str] | None = None,
    ) -> None:
        self._tasks: dict[str, DrawingAnalysisTask] = {}
        self._reports: dict[str, DrawingAnalysisReport] = {}
        self._report_by_task: dict[str, str] = {}
        self._lease_policy = lease_policy or DrawingTaskLeasePolicy()
        self._lease_token_factory = lease_token_factory or (lambda: uuid4().hex)

    def find_succeeded(self, fingerprint: str) -> DrawingAnalysisReport | None:
        return next(
            (report for report in self._reports.values() if report.fingerprint == fingerprint),
            None,
        )

    def find_succeeded_by_content(
        self, content_fingerprint: str
    ) -> DrawingAnalysisReport | None:
        if not content_fingerprint:
            return None
        return next(
            (
                report
                for report in self._reports.values()
                if report.content_fingerprint == content_fingerprint
            ),
            None,
        )

    def add_task(self, task: DrawingAnalysisTask) -> DrawingAnalysisTask:
        existing = next(
            (item for item in self._tasks.values() if item.fingerprint == task.fingerprint),
            None,
        )
        if existing is not None:
            if existing.status is DrawingTaskStatus.FAILED:
                existing = replace(
                    existing,
                    status=DrawingTaskStatus.QUEUED,
                    attempt_count=0,
                    lease_token=None,
                    lease_expires_at=None,
                    started_at=None,
                    finished_at=None,
                    error_code=None,
                )
                self._tasks[existing.task_id] = existing
            return existing
        if task.task_id in self._tasks:
            raise ValueError("Drawing analysis task already exists.")
        self._tasks[task.task_id] = task
        return task

    def claim_next(self, *, at: datetime) -> DrawingAnalysisTask | None:
        task = None
        for candidate in sorted(
            self._tasks.values(),
            key=lambda item: (item.created_at, item.task_id),
        ):
            stale = (
                candidate.status is DrawingTaskStatus.RUNNING
                and candidate.lease_expires_at is not None
                and candidate.lease_expires_at <= at
            )
            if stale and candidate.attempt_count >= self._lease_policy.max_attempts:
                self._tasks[candidate.task_id] = replace(
                    candidate,
                    status=DrawingTaskStatus.FAILED,
                    lease_token=None,
                    lease_expires_at=None,
                    finished_at=at,
                    error_code="drawing_task_retry_exhausted",
                )
                continue
            if candidate.status is DrawingTaskStatus.QUEUED or stale:
                task = candidate
                break
        if task is None:
            return None
        lease_token = self._lease_token_factory()
        if not lease_token.strip():
            raise ValueError("Drawing task lease token must not be empty.")
        claimed = replace(
            task,
            status=DrawingTaskStatus.RUNNING,
            attempt_count=task.attempt_count + 1,
            lease_token=lease_token,
            lease_expires_at=at + self._lease_policy.timeout,
            started_at=at,
            error_code=None,
        )
        self._tasks[task.task_id] = claimed
        return claimed

    def complete(self, report: DrawingAnalysisReport, *, lease_token: str) -> None:
        task = self._tasks[report.task_id]
        _require_current_lease(task, lease_token)
        self._reports[report.report_id] = report
        self._report_by_task[report.task_id] = report.report_id
        self._tasks[report.task_id] = replace(
            task,
            status=DrawingTaskStatus.SUCCEEDED,
            lease_token=None,
            lease_expires_at=None,
            finished_at=report.completed_at,
            report_id=report.report_id,
        )

    def fail(
        self,
        *,
        task_id: str,
        lease_token: str,
        error_code: str,
        at: datetime,
    ) -> None:
        task = self._tasks[task_id]
        _require_current_lease(task, lease_token)
        self._tasks[task_id] = replace(
            task,
            status=DrawingTaskStatus.FAILED,
            lease_token=None,
            lease_expires_at=None,
            finished_at=at,
            error_code=error_code,
        )

    def renew(
        self,
        *,
        task_id: str,
        lease_token: str,
        at: datetime,
    ) -> None:
        task = self._tasks[task_id]
        _require_current_lease(task, lease_token)
        self._tasks[task_id] = replace(
            task,
            lease_expires_at=at + self._lease_policy.timeout,
        )

    def report_for_task(self, task_id: str) -> DrawingAnalysisReport | None:
        report_id = self._report_by_task.get(task_id)
        return self._reports.get(report_id) if report_id is not None else None

    def task_for_id(self, task_id: str) -> DrawingAnalysisTask | None:
        return self._tasks.get(task_id)

    def report_by_id(self, report_id: str) -> DrawingAnalysisReport | None:
        return self._reports.get(report_id)


class DrawingAnalysisModule:
    def __init__(
        self,
        *,
        repository: DrawingAnalysisRepository,
        clock: Callable[[], datetime],
        id_factory: Callable[[], str],
        analyzer_version: str,
        model_version: str,
        prompt_version: str,
        verifier_version: str,
        policy_version: str,
    ) -> None:
        self._repository = repository
        self._clock = clock
        self._id_factory = id_factory
        self._versions = DrawingAnalysisVersions(
            analyzer=analyzer_version,
            model=model_version,
            prompt=prompt_version,
            verifier=verifier_version,
            policy=policy_version,
        )

    def submit(self, package: DrawingPackage) -> DrawingAnalysisReceipt:
        fingerprint = _fingerprint(package, self._versions)
        reusable = self._repository.find_succeeded(fingerprint)
        if reusable is None:
            reusable = self._repository.find_succeeded_by_content(
                _content_fingerprint(package, self._versions)
            )
        if reusable is not None:
            return DrawingAnalysisReceipt(
                task_id=reusable.task_id,
                package_id=reusable.package_id,
                package_version=reusable.package_version,
                status=DrawingTaskStatus.SUCCEEDED,
                report_id=reusable.report_id,
                error_code=None,
                reused=True,
            )
        task = DrawingAnalysisTask(
            task_id=self._id_factory(),
            package=package,
            fingerprint=fingerprint,
            versions=self._versions,
            status=DrawingTaskStatus.QUEUED,
            created_at=self._clock(),
            content_fingerprint=_content_fingerprint(package, self._versions),
        )
        stored_task = self._repository.add_task(task)
        reused = stored_task.task_id != task.task_id
        return DrawingAnalysisReceipt(
            task_id=stored_task.task_id,
            package_id=package.package_id,
            package_version=package.package_version,
            status=stored_task.status,
            report_id=stored_task.report_id,
            error_code=stored_task.error_code,
            reused=reused,
        )

    def get_report(self, task_id: str) -> DrawingAnalysisReport:
        if self._repository.task_for_id(task_id) is None:
            raise DrawingAnalysisTaskNotFound("Drawing analysis task does not exist.")
        report = self._repository.report_for_task(task_id)
        if report is None:
            raise DrawingAnalysisNotReady("Drawing analysis report is not ready.")
        return report

    def get_receipt(self, task_id: str) -> DrawingAnalysisReceipt:
        task = self._repository.task_for_id(task_id)
        if task is None:
            raise DrawingAnalysisTaskNotFound("Drawing analysis task does not exist.")
        return DrawingAnalysisReceipt(
            task_id=task.task_id,
            package_id=task.package.package_id,
            package_version=task.package.package_version,
            status=task.status,
            report_id=task.report_id,
            error_code=task.error_code,
        )

    def get_report_by_id(self, report_id: str) -> DrawingAnalysisReport:
        report = self._repository.report_by_id(report_id)
        if report is None:
            raise DrawingAnalysisReportNotFound("Drawing analysis report does not exist.")
        return report

    def get_summary(self, task_id: str) -> DrawingAnalysisSummary:
        report = self.get_report(task_id)
        return _summary(report)


class DrawingAnalysisWorker:
    def __init__(
        self,
        *,
        repository: DrawingAnalysisRepository,
        processor: DrawingPackageProcessor,
        clock: Callable[[], datetime],
        id_factory: Callable[[], str],
    ) -> None:
        self._repository = repository
        self._processor = processor
        self._clock = clock
        self._id_factory = id_factory

    def run_once(self) -> DrawingAnalysisReport | None:
        task = self._repository.claim_next(at=self._clock())
        if task is None:
            return None
        if task.lease_token is None:
            raise RuntimeError("Claimed drawing task has no lease token.")
        try:
            report = self._processor.process(
                task,
                report_id=self._id_factory(),
                completed_at=self._clock(),
                heartbeat=lambda: self._repository.renew(
                    task_id=task.task_id,
                    lease_token=task.lease_token or "",
                    at=self._clock(),
                ),
            )
            self._repository.complete(report, lease_token=task.lease_token)
        except Exception as error:
            with suppress(ValueError):
                self._repository.fail(
                    task_id=task.task_id,
                    lease_token=task.lease_token,
                    error_code=type(error).__name__,
                    at=self._clock(),
                )
            raise
        return report


class LegacyDrawingPackageProcessor:
    """Lift the existing evidence-backed attachment analyzer into the package seam."""

    def __init__(self, analyzer: LegacyAttachmentAnalyzer) -> None:
        self._analyzer = analyzer

    def process(
        self,
        task: DrawingAnalysisTask,
        *,
        report_id: str,
        completed_at: datetime,
        heartbeat: Callable[[], None] | None = None,
    ) -> DrawingAnalysisReport:
        raw_facts: list[PackageDrawingFact] = []
        issues: list[DrawingAnalysisIssue] = []
        attachments: list[DrawingAttachmentAnalysis] = []
        analyzed: list[
            tuple[DrawingPackageAttachment, DrawingAnalysisResult]
        ] = []
        for attachment in task.package.attachments:
            if heartbeat is not None:
                heartbeat()
            if attachment.role is DrawingAttachmentRole.COMPANION_MODEL:
                code = "native_cad_adapter_unavailable"
                issues.append(
                    DrawingAnalysisIssue(
                        code=code,
                        technical_status=DrawingTechnicalStatus.UNSUPPORTED,
                        severity=DrawingIssueSeverity.WARNING,
                        attachment_id=attachment.attachment_id,
                    )
                )
                attachments.append(
                    DrawingAttachmentAnalysis(
                        attachment_id=attachment.attachment_id,
                        role=attachment.role,
                        disposition=DrawingDisposition.UNSUPPORTED,
                        technical_status=DrawingTechnicalStatus.UNSUPPORTED,
                        parser_version="none",
                        pages_processed=0,
                        issue_codes=(code,),
                    )
                )
                continue
            result = self._analyzer.analyze(
                DrawingAnalysisRequest(
                    attachment_id=attachment.attachment_id,
                    filename=attachment.filename,
                    media_type=attachment.media_type,
                    size_bytes=attachment.size_bytes,
                    sha256=attachment.sha256,
                    storage_key=attachment.storage_key,
                    inquiry_id=task.package.inquiry_id,
                    inquiry_version=task.package.inquiry_version,
                    cloud_processing_allowed=task.package.cloud_processing_allowed,
                )
            )
            lifted_facts = tuple(
                PackageDrawingFact(
                    kind=fact.kind,
                    value=fact.value,
                    confidence=fact.confidence,
                    technical_status=(
                        DrawingTechnicalStatus.UNCERTAIN
                        if fact.requires_owner_confirmation
                        else DrawingTechnicalStatus.VERIFIED
                    ),
                    evidence=(fact.evidence,),
                    subject_ref=fact.subject_ref,
                    subject_hint=fact.subject_hint,
                )
                for fact in result.facts
            )
            raw_facts.extend(lifted_facts)
            analyzed.append((attachment, result))
            attachments.append(
                DrawingAttachmentAnalysis(
                    attachment_id=attachment.attachment_id,
                    role=attachment.role,
                    disposition=result.disposition,
                    technical_status=_technical_status(result),
                    parser_version=result.parser_version,
                    pages_processed=result.pages_processed,
                    issue_codes=(*result.blocker_codes, *result.warnings),
                )
            )
        coordinated_facts, coordination_issues, replaced_codes = (
            coordinate_package_facts(tuple(raw_facts))
        )
        facts = list(coordinated_facts)
        issues.extend(coordination_issues)
        for attachment, result in analyzed:
            for code in result.blocker_codes:
                if code in replaced_codes:
                    continue
                issues.append(
                    DrawingAnalysisIssue(
                        code=code,
                        technical_status=DrawingTechnicalStatus.UNCERTAIN,
                        severity=DrawingIssueSeverity.BLOCKER,
                        attachment_id=attachment.attachment_id,
                    )
                )
            for code in result.warnings:
                issues.append(
                    DrawingAnalysisIssue(
                        code=code,
                        technical_status=DrawingTechnicalStatus.UNCERTAIN,
                        severity=DrawingIssueSeverity.WARNING,
                        attachment_id=attachment.attachment_id,
                    )
                )
        attachments = [
            replace(
                attachment,
                technical_status=_attachment_coordination_status(
                    attachment.attachment_id,
                    original=attachment.technical_status,
                    facts=coordinated_facts,
                    issues=coordination_issues,
                ),
            )
            for attachment in attachments
        ]
        technical_status = drawing_report_status(
            tuple(facts),
            tuple(issues),
            tuple(attachments),
        )
        return DrawingAnalysisReport(
            report_id=report_id,
            task_id=task.task_id,
            package_id=task.package.package_id,
            package_version=task.package.package_version,
            fingerprint=task.fingerprint,
            technical_status=technical_status,
            facts=tuple(facts),
            issues=tuple(issues),
            attachments=tuple(attachments),
            versions=task.versions,
            completed_at=completed_at,
            content_fingerprint=task.content_fingerprint,
        )


def coordinate_package_facts(
    facts: tuple[PackageDrawingFact, ...],
) -> tuple[
    tuple[PackageDrawingFact, ...],
    tuple[DrawingAnalysisIssue, ...],
    frozenset[str],
]:
    """Coordinate one complete package fact set into replayable review issues."""

    if not facts:
        return facts, (), frozenset()
    observation_by_id: dict[str, FactObservation] = {}
    fact_observation_ids: list[str] = []
    for fact in facts:
        anchors = tuple(
            FactAnchor(
                attachment_id=evidence.attachment_id,
                page=evidence.page,
                reference=evidence.ref,
                line=evidence.line,
                normalized_bbox=evidence.normalized_bbox,
            )
            for evidence in _unique_evidence(fact.evidence)
        )
        observation_id = stable_observation_id(
            kind=fact.kind,
            value=fact.value,
            anchors=anchors,
            subject_ref=fact.subject_ref,
            source_ref="legacy-package",
        )
        fact_observation_ids.append(observation_id)
        observation_by_id.setdefault(
            observation_id,
            FactObservation(
                id=observation_id,
                kind=fact.kind,
                value=fact.value,
                confidence=fact.confidence,
                anchors=anchors,
                subject_ref=fact.subject_ref,
                subject_hint=fact.subject_hint,
            ),
        )
    observations = tuple(observation_by_id.values())
    coordination = coordinate_facts(observations)
    coordinated = tuple(
        replace(fact, technical_status=DrawingTechnicalStatus.CONFLICT)
        if coordination.outcome_for(observation_id).disposition
        is FactDisposition.CONFLICT
        else (
            replace(fact, technical_status=DrawingTechnicalStatus.UNCERTAIN)
            if coordination.outcome_for(observation_id).disposition
            is FactDisposition.SCOPE_UNCERTAIN
            else fact
        )
        for observation_id, fact in zip(fact_observation_ids, facts, strict=True)
    )
    structured_issues = tuple(
        DrawingAnalysisIssue(
            code=issue.code,
            technical_status=(
                DrawingTechnicalStatus.CONFLICT
                if issue.relation is FactRelation.TRUE_CONFLICT
                else DrawingTechnicalStatus.UNCERTAIN
            ),
            severity=(
                DrawingIssueSeverity.BLOCKER
                if issue.relation is FactRelation.TRUE_CONFLICT
                else DrawingIssueSeverity.WARNING
            ),
            affected_field=issue.affected_field,
            attachment_id=_single_attachment_id(issue.evidence_refs, facts),
            candidate_values=issue.candidate_values,
            evidence_refs=issue.evidence_refs,
            occurrence_count=len(issue.observation_ids),
            reason_codes=(issue.reason_code,),
            candidates=tuple(
                DrawingAnalysisCandidate(
                    id=candidate.id,
                    value=candidate.value,
                    observation_ids=candidate.observation_ids,
                    evidence_refs=candidate.evidence_refs,
                    subject_ref=candidate.subject_ref,
                    subject_hint=candidate.subject_hint,
                )
                for candidate in issue.candidates
            ),
        )
        for issue in coordination.issues
    )
    replaced_codes = frozenset(
        f"{issue.code}:{issue.affected_field.value}"
        for issue in coordination.issues
    )
    return coordinated, structured_issues, replaced_codes


def _unique_evidence(
    evidence: tuple[DrawingEvidence, ...],
) -> tuple[DrawingEvidence, ...]:
    return tuple({item.ref: item for item in evidence}.values())


def _single_attachment_id(
    evidence_refs: tuple[str, ...],
    facts: tuple[PackageDrawingFact, ...],
) -> str | None:
    attachment_ids = {
        evidence.attachment_id
        for fact in facts
        for evidence in fact.evidence
        if evidence.ref in evidence_refs
    }
    return next(iter(attachment_ids)) if len(attachment_ids) == 1 else None


def _attachment_coordination_status(
    attachment_id: str,
    *,
    original: DrawingTechnicalStatus,
    facts: tuple[PackageDrawingFact, ...],
    issues: tuple[DrawingAnalysisIssue, ...],
) -> DrawingTechnicalStatus:
    attachment_facts = tuple(
        fact
        for fact in facts
        if any(item.attachment_id == attachment_id for item in fact.evidence)
    )
    if any(
        fact.technical_status is DrawingTechnicalStatus.CONFLICT
        for fact in attachment_facts
    ):
        return DrawingTechnicalStatus.CONFLICT
    attachment_refs = {
        evidence.ref for fact in attachment_facts for evidence in fact.evidence
    }
    if any(
        fact.technical_status is DrawingTechnicalStatus.UNCERTAIN
        for fact in attachment_facts
    ) or any(
        issue.attachment_id == attachment_id
        or bool(attachment_refs.intersection(issue.evidence_refs))
        for issue in issues
    ):
        return DrawingTechnicalStatus.UNCERTAIN
    return original


def _require_current_lease(task: DrawingAnalysisTask, lease_token: str) -> None:
    if (
        task.status is not DrawingTaskStatus.RUNNING
        or task.lease_token is None
        or task.lease_token != lease_token
    ):
        raise ValueError("Drawing task lease is no longer current.")


def _fingerprint(package: DrawingPackage, versions: DrawingAnalysisVersions) -> str:
    payload = {
        "package_id": package.package_id,
        "package_version": package.package_version,
        "customer_ref": package.customer_ref,
        "inquiry_id": package.inquiry_id,
        "inquiry_version": package.inquiry_version,
        "declared_part_ref": package.declared_part_ref,
        "declared_revision": package.declared_revision,
        "cloud_processing_allowed": package.cloud_processing_allowed,
        "attachments": [
            {
                "id": item.attachment_id,
                "role": item.role.value,
                "sha256": item.sha256,
            }
            for item in package.attachments
        ],
        "versions": {
            "analyzer": versions.analyzer,
            "model": versions.model,
            "prompt": versions.prompt,
            "verifier": versions.verifier,
            "policy": versions.policy,
        },
    }
    return sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _content_fingerprint(package: DrawingPackage, versions: DrawingAnalysisVersions) -> str:
    """Reuse key over drawing content and analysis versions only.

    Package, inquiry and attachment identities change on every upload, so they must
    not take part in cross-upload analysis reuse.
    """
    payload = {
        "cloud_processing_allowed": package.cloud_processing_allowed,
        "attachments": sorted(
            (
                {"role": item.role.value, "sha256": item.sha256}
                for item in package.attachments
            ),
            key=lambda item: (item["sha256"], item["role"]),
        ),
        "versions": {
            "analyzer": versions.analyzer,
            "model": versions.model,
            "prompt": versions.prompt,
            "verifier": versions.verifier,
            "policy": versions.policy,
        },
    }
    return sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _technical_status(result: DrawingAnalysisResult) -> DrawingTechnicalStatus:
    if result.disposition in {DrawingDisposition.FAILED, DrawingDisposition.UNSUPPORTED}:
        return DrawingTechnicalStatus.UNSUPPORTED
    if result.disposition is not DrawingDisposition.ANALYZED or result.requires_owner_review:
        return DrawingTechnicalStatus.UNCERTAIN
    return DrawingTechnicalStatus.VERIFIED


def drawing_report_status(
    facts: tuple[PackageDrawingFact, ...],
    issues: tuple[DrawingAnalysisIssue, ...],
    attachments: tuple[DrawingAttachmentAnalysis, ...],
) -> DrawingTechnicalStatus:
    if any(issue.technical_status is DrawingTechnicalStatus.CONFLICT for issue in issues):
        return DrawingTechnicalStatus.CONFLICT
    if attachments and all(
        item.technical_status is DrawingTechnicalStatus.UNSUPPORTED for item in attachments
    ):
        return DrawingTechnicalStatus.UNSUPPORTED
    if issues or any(
        fact.technical_status is not DrawingTechnicalStatus.VERIFIED for fact in facts
    ):
        return DrawingTechnicalStatus.UNCERTAIN
    return DrawingTechnicalStatus.VERIFIED


def _summary(report: DrawingAnalysisReport) -> DrawingAnalysisSummary:
    return DrawingAnalysisSummary(
        report_id=report.report_id,
        task_id=report.task_id,
        package_id=report.package_id,
        package_version=report.package_version,
        technical_status=report.technical_status,
        facts=tuple(
            DrawingSummaryFact(
                kind=fact.kind,
                value=fact.value,
                confidence=fact.confidence,
                technical_status=fact.technical_status,
                evidence_refs=tuple(
                    DrawingEvidenceRef(
                        attachment_id=evidence.attachment_id,
                        page=evidence.page,
                        ref=evidence.ref,
                        normalized_bbox=evidence.normalized_bbox,
                    )
                    for evidence in fact.evidence
                ),
            )
            for fact in report.facts
            if fact.kind is not DrawingFactKind.UNRESOLVED_ANNOTATION
        ),
        issues=tuple(_summary_issue(issue) for issue in report.issues),
    )


def _summary_issue(issue: DrawingAnalysisIssue) -> DrawingAnalysisIssue:
    if issue.code in {"unverified_visual_candidate", "visual_cohort_not_promoted"}:
        return replace(issue, candidate_values=())
    return issue
