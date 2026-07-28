"""SQLAlchemy Adapter for durable drawing analysis tasks and immutable reports."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any, cast
from uuid import uuid4

from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from factory_rfq.drawing.analysis_module import (
    DrawingAnalysisCandidate,
    DrawingAnalysisIssue,
    DrawingAnalysisReport,
    DrawingAnalysisTask,
    DrawingAnalysisVersions,
    DrawingAttachmentAnalysis,
    DrawingAttachmentRole,
    DrawingIssueSeverity,
    DrawingPackage,
    DrawingPackageAttachment,
    DrawingTaskLeasePolicy,
    DrawingTaskStatus,
    DrawingTechnicalStatus,
    PackageDrawingFact,
)
from factory_rfq.drawing.ir import drawing_ir_from_payload, drawing_ir_payload
from factory_rfq.drawing.model import (
    DrawingDisposition,
    DrawingEvidence,
    DrawingEvidenceKind,
    DrawingFactKind,
)

from .models import DrawingAnalysisReportRecord, DrawingAnalysisTaskRecord


class SqlAlchemyDrawingAnalysisRepository:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        lease_policy: DrawingTaskLeasePolicy | None = None,
        lease_token_factory: Callable[[], str] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._lease_policy = lease_policy or DrawingTaskLeasePolicy()
        self._lease_token_factory = lease_token_factory or (lambda: uuid4().hex)

    def find_succeeded(self, fingerprint: str) -> DrawingAnalysisReport | None:
        session = self._session_factory()
        try:
            record = session.scalar(
                select(DrawingAnalysisReportRecord).where(
                    DrawingAnalysisReportRecord.fingerprint == fingerprint
                )
            )
            return _report(record) if record is not None else None
        finally:
            session.close()

    def find_succeeded_by_content(
        self, content_fingerprint: str
    ) -> DrawingAnalysisReport | None:
        if not content_fingerprint:
            return None
        session = self._session_factory()
        try:
            record = session.scalar(
                select(DrawingAnalysisReportRecord)
                .where(
                    DrawingAnalysisReportRecord.content_fingerprint == content_fingerprint
                )
                .order_by(DrawingAnalysisReportRecord.created_at.desc())
                .limit(1)
            )
            return _report(record) if record is not None else None
        finally:
            session.close()

    def add_task(self, task: DrawingAnalysisTask) -> DrawingAnalysisTask:
        session = self._session_factory()
        try:
            try:
                with session.begin():
                    session.add(
                        DrawingAnalysisTaskRecord(
                            id=task.task_id,
                            package_id=task.package.package_id,
                            package_version=task.package.package_version,
                            inquiry_id=task.package.inquiry_id,
                            inquiry_version=task.package.inquiry_version,
                            customer_ref=task.package.customer_ref,
                            fingerprint=task.fingerprint,
                            package_payload=_package_payload(task.package),
                            versions_payload=_versions_payload(task.versions),
                            status=task.status.value,
                            attempt_count=0,
                            lease_token=None,
                            lease_expires_at=None,
                            report_id=None,
                            error_code=None,
                            created_at=task.created_at,
                            started_at=None,
                            finished_at=None,
                        )
                    )
                    session.flush()
                return task
            except IntegrityError as error:
                session.rollback()
                with session.begin():
                    existing = session.scalar(
                        select(DrawingAnalysisTaskRecord)
                        .where(DrawingAnalysisTaskRecord.fingerprint == task.fingerprint)
                        .with_for_update()
                    )
                    if existing is None:
                        raise error
                    if existing.status == DrawingTaskStatus.FAILED.value:
                        existing.status = DrawingTaskStatus.QUEUED.value
                        existing.attempt_count = 0
                        existing.lease_token = None
                        existing.lease_expires_at = None
                        existing.started_at = None
                        existing.finished_at = None
                        existing.error_code = None
                    session.flush()
                    return _task(existing)
        finally:
            session.close()

    def claim_next(self, *, at: datetime) -> DrawingAnalysisTask | None:
        session = self._session_factory()
        try:
            with session.begin():
                exhausted = session.scalars(
                    select(DrawingAnalysisTaskRecord)
                    .where(
                        DrawingAnalysisTaskRecord.status
                        == DrawingTaskStatus.RUNNING.value,
                        DrawingAnalysisTaskRecord.lease_expires_at <= at,
                        DrawingAnalysisTaskRecord.attempt_count
                        >= self._lease_policy.max_attempts,
                    )
                    .with_for_update(skip_locked=True)
                )
                for stale in exhausted:
                    stale.status = DrawingTaskStatus.FAILED.value
                    stale.lease_token = None
                    stale.lease_expires_at = None
                    stale.finished_at = at
                    stale.error_code = "drawing_task_retry_exhausted"
                record = session.scalar(
                    select(DrawingAnalysisTaskRecord)
                    .where(
                        or_(
                            DrawingAnalysisTaskRecord.status
                            == DrawingTaskStatus.QUEUED.value,
                            and_(
                                DrawingAnalysisTaskRecord.status
                                == DrawingTaskStatus.RUNNING.value,
                                DrawingAnalysisTaskRecord.lease_expires_at <= at,
                                DrawingAnalysisTaskRecord.attempt_count
                                < self._lease_policy.max_attempts,
                            ),
                        )
                    )
                    .order_by(DrawingAnalysisTaskRecord.created_at, DrawingAnalysisTaskRecord.id)
                    .with_for_update(skip_locked=True)
                    .limit(1)
                )
                if record is None:
                    return None
                lease_token = self._lease_token_factory()
                if not lease_token.strip():
                    raise ValueError("Drawing task lease token must not be empty.")
                record.status = DrawingTaskStatus.RUNNING.value
                record.started_at = at
                record.attempt_count += 1
                record.lease_token = lease_token
                record.lease_expires_at = at + self._lease_policy.timeout
                record.error_code = None
                session.flush()
                return _task(record)
        finally:
            session.close()

    def complete(self, report: DrawingAnalysisReport, *, lease_token: str) -> None:
        session = self._session_factory()
        try:
            with session.begin():
                task = session.scalar(
                    select(DrawingAnalysisTaskRecord)
                    .where(DrawingAnalysisTaskRecord.id == report.task_id)
                    .with_for_update()
                )
                if task is None:
                    raise LookupError("Drawing analysis task does not exist.")
                _require_current_lease(task, lease_token)
                session.add(
                    DrawingAnalysisReportRecord(
                        id=report.report_id,
                        task_id=report.task_id,
                        package_id=report.package_id,
                        package_version=report.package_version,
                        fingerprint=report.fingerprint,
                        technical_status=report.technical_status.value,
                        report_payload=_report_payload(report),
                        created_at=report.completed_at,
                        content_fingerprint=report.content_fingerprint,
                    )
                )
                task.status = DrawingTaskStatus.SUCCEEDED.value
                task.report_id = report.report_id
                task.lease_token = None
                task.lease_expires_at = None
                task.finished_at = report.completed_at
                task.error_code = None
        finally:
            session.close()

    def renew(
        self,
        *,
        task_id: str,
        lease_token: str,
        at: datetime,
    ) -> None:
        session = self._session_factory()
        try:
            with session.begin():
                task = session.scalar(
                    select(DrawingAnalysisTaskRecord)
                    .where(DrawingAnalysisTaskRecord.id == task_id)
                    .with_for_update()
                )
                if task is None:
                    raise LookupError("Drawing analysis task does not exist.")
                _require_current_lease(task, lease_token)
                task.lease_expires_at = at + self._lease_policy.timeout
        finally:
            session.close()

    def fail(
        self,
        *,
        task_id: str,
        lease_token: str,
        error_code: str,
        at: datetime,
    ) -> None:
        session = self._session_factory()
        try:
            with session.begin():
                task = session.scalar(
                    select(DrawingAnalysisTaskRecord)
                    .where(DrawingAnalysisTaskRecord.id == task_id)
                    .with_for_update()
                )
                if task is None:
                    raise LookupError("Drawing analysis task does not exist.")
                _require_current_lease(task, lease_token)
                task.status = DrawingTaskStatus.FAILED.value
                task.lease_token = None
                task.lease_expires_at = None
                task.finished_at = at
                task.error_code = error_code
        finally:
            session.close()

    def report_for_task(self, task_id: str) -> DrawingAnalysisReport | None:
        session = self._session_factory()
        try:
            record = session.scalar(
                select(DrawingAnalysisReportRecord).where(
                    DrawingAnalysisReportRecord.task_id == task_id
                )
            )
            return _report(record) if record is not None else None
        finally:
            session.close()

    def task_for_id(self, task_id: str) -> DrawingAnalysisTask | None:
        session = self._session_factory()
        try:
            record = session.get(DrawingAnalysisTaskRecord, task_id)
            return _task(record) if record is not None else None
        finally:
            session.close()

    def report_by_id(self, report_id: str) -> DrawingAnalysisReport | None:
        session = self._session_factory()
        try:
            record = session.get(DrawingAnalysisReportRecord, report_id)
            return _report(record) if record is not None else None
        finally:
            session.close()


def _package_payload(package: DrawingPackage) -> dict[str, Any]:
    return {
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
                "attachment_id": item.attachment_id,
                "role": item.role.value,
                "filename": item.filename,
                "media_type": item.media_type,
                "size_bytes": item.size_bytes,
                "sha256": item.sha256,
                "storage_key": item.storage_key,
            }
            for item in package.attachments
        ],
    }


def _package(value: dict[str, Any]) -> DrawingPackage:
    return DrawingPackage(
        package_id=str(value["package_id"]),
        package_version=int(value["package_version"]),
        customer_ref=str(value["customer_ref"]),
        inquiry_id=str(value["inquiry_id"]),
        inquiry_version=int(value["inquiry_version"]),
        declared_part_ref=_optional_text(value.get("declared_part_ref")),
        declared_revision=_optional_text(value.get("declared_revision")),
        cloud_processing_allowed=bool(value.get("cloud_processing_allowed", True)),
        attachments=tuple(
            DrawingPackageAttachment(
                attachment_id=str(item["attachment_id"]),
                role=DrawingAttachmentRole(str(item["role"])),
                filename=str(item["filename"]),
                media_type=str(item["media_type"]),
                size_bytes=int(item["size_bytes"]),
                sha256=str(item["sha256"]),
                storage_key=str(item["storage_key"]),
            )
            for item in value["attachments"]
        ),
    )


def _versions_payload(versions: DrawingAnalysisVersions) -> dict[str, str]:
    return {
        "analyzer": versions.analyzer,
        "model": versions.model,
        "prompt": versions.prompt,
        "verifier": versions.verifier,
        "policy": versions.policy,
    }


def _versions(value: dict[str, Any]) -> DrawingAnalysisVersions:
    return DrawingAnalysisVersions(
        analyzer=str(value["analyzer"]),
        model=str(value["model"]),
        prompt=str(value["prompt"]),
        verifier=str(value["verifier"]),
        policy=str(value["policy"]),
    )


def _task(record: DrawingAnalysisTaskRecord) -> DrawingAnalysisTask:
    return DrawingAnalysisTask(
        task_id=record.id,
        package=_package(record.package_payload),
        fingerprint=record.fingerprint,
        versions=_versions(record.versions_payload),
        status=DrawingTaskStatus(record.status),
        created_at=record.created_at,
        attempt_count=record.attempt_count,
        lease_token=record.lease_token,
        lease_expires_at=record.lease_expires_at,
        started_at=record.started_at,
        finished_at=record.finished_at,
        error_code=record.error_code,
        report_id=record.report_id,
        content_fingerprint=record.content_fingerprint,
    )


def _require_current_lease(
    task: DrawingAnalysisTaskRecord,
    lease_token: str,
) -> None:
    if (
        task.status != DrawingTaskStatus.RUNNING.value
        or task.lease_token is None
        or task.lease_token != lease_token
    ):
        raise ValueError("Drawing task lease is no longer current.")


def _report_payload(report: DrawingAnalysisReport) -> dict[str, Any]:
    return {
        "facts": [
            {
                "kind": fact.kind.value,
                "value": fact.value,
                "confidence": fact.confidence,
                "technical_status": fact.technical_status.value,
                "evidence": [_evidence_payload(item) for item in fact.evidence],
                "subject_ref": fact.subject_ref,
                "subject_hint": fact.subject_hint,
            }
            for fact in report.facts
        ],
        "issues": [
            {
                "code": issue.code,
                "technical_status": issue.technical_status.value,
                "severity": issue.severity.value,
                "affected_field": (
                    issue.affected_field.value if issue.affected_field is not None else None
                ),
                "attachment_id": issue.attachment_id,
                "candidate_values": list(issue.candidate_values),
                "evidence_refs": list(issue.evidence_refs),
                "page": issue.page,
                "occurrence_count": issue.occurrence_count,
                "reason_codes": list(issue.reason_codes),
                "candidates": [
                    {
                        "id": candidate.id,
                        "value": candidate.value,
                        "observation_ids": list(candidate.observation_ids),
                        "evidence_refs": list(candidate.evidence_refs),
                        "subject_ref": candidate.subject_ref,
                        "subject_hint": candidate.subject_hint,
                    }
                    for candidate in issue.candidates
                ],
            }
            for issue in report.issues
        ],
        "attachments": [
            {
                "attachment_id": item.attachment_id,
                "role": item.role.value,
                "disposition": item.disposition.value,
                "technical_status": item.technical_status.value,
                "parser_version": item.parser_version,
                "pages_processed": item.pages_processed,
                "issue_codes": list(item.issue_codes),
                "generated_views": list(item.generated_views),
            }
            for item in report.attachments
        ],
        "versions": _versions_payload(report.versions),
        "drawing_ir": (
            drawing_ir_payload(report.drawing_ir)
            if report.drawing_ir is not None
            else None
        ),
    }


def _report(record: DrawingAnalysisReportRecord) -> DrawingAnalysisReport:
    value = record.report_payload
    return DrawingAnalysisReport(
        report_id=record.id,
        task_id=record.task_id,
        package_id=record.package_id,
        package_version=record.package_version,
        fingerprint=record.fingerprint,
        technical_status=DrawingTechnicalStatus(record.technical_status),
        facts=tuple(
            PackageDrawingFact(
                kind=DrawingFactKind(str(item["kind"])),
                value=str(item["value"]),
                confidence=float(item["confidence"]),
                technical_status=DrawingTechnicalStatus(str(item["technical_status"])),
                evidence=tuple(_evidence(evidence) for evidence in item["evidence"]),
                subject_ref=_optional_text(item.get("subject_ref")),
                subject_hint=_optional_text(item.get("subject_hint")),
            )
            for item in value["facts"]
        ),
        issues=tuple(
            DrawingAnalysisIssue(
                code=str(item["code"]),
                technical_status=DrawingTechnicalStatus(str(item["technical_status"])),
                severity=DrawingIssueSeverity(str(item["severity"])),
                affected_field=(
                    DrawingFactKind(str(item["affected_field"]))
                    if item.get("affected_field") is not None
                    else None
                ),
                attachment_id=_optional_text(item.get("attachment_id")),
                candidate_values=tuple(str(candidate) for candidate in item["candidate_values"]),
                evidence_refs=tuple(str(ref) for ref in item["evidence_refs"]),
                page=(int(item["page"]) if item.get("page") is not None else None),
                occurrence_count=(
                    int(item["occurrence_count"])
                    if item.get("occurrence_count") is not None
                    else None
                ),
                reason_codes=tuple(
                    str(reason_code)
                    for reason_code in item.get("reason_codes", [])
                ),
                candidates=tuple(
                    DrawingAnalysisCandidate(
                        id=str(candidate["id"]),
                        value=str(candidate["value"]),
                        observation_ids=tuple(
                            str(observation_id)
                            for observation_id in candidate.get(
                                "observation_ids", []
                            )
                        ),
                        evidence_refs=tuple(
                            str(ref) for ref in candidate.get("evidence_refs", [])
                        ),
                        subject_ref=_optional_text(candidate.get("subject_ref")),
                        subject_hint=_optional_text(candidate.get("subject_hint")),
                    )
                    for candidate in item.get("candidates", [])
                ),
            )
            for item in value["issues"]
        ),
        attachments=tuple(
            DrawingAttachmentAnalysis(
                attachment_id=str(item["attachment_id"]),
                role=DrawingAttachmentRole(str(item["role"])),
                disposition=DrawingDisposition(str(item["disposition"])),
                technical_status=DrawingTechnicalStatus(str(item["technical_status"])),
                parser_version=str(item["parser_version"]),
                pages_processed=int(item["pages_processed"]),
                issue_codes=tuple(str(code) for code in item["issue_codes"]),
                generated_views=tuple(
                    str(view) for view in item.get("generated_views", [])
                ),
            )
            for item in value["attachments"]
        ),
        versions=_versions(value["versions"]),
        completed_at=record.created_at,
        content_fingerprint=record.content_fingerprint,
        drawing_ir=(
            drawing_ir_from_payload(cast(dict[str, Any], value["drawing_ir"]))
            if value.get("drawing_ir") is not None
            else None
        ),
    )


def _evidence_payload(evidence: DrawingEvidence) -> dict[str, Any]:
    return {
        "attachment_id": evidence.attachment_id,
        "attachment_sha256": evidence.attachment_sha256,
        "page": evidence.page,
        "text": evidence.text,
        "kind": evidence.kind.value,
        "line": evidence.line,
        "normalized_bbox": (
            list(evidence.normalized_bbox) if evidence.normalized_bbox is not None else None
        ),
    }


def _evidence(value: dict[str, Any]) -> DrawingEvidence:
    bbox = value.get("normalized_bbox")
    normalized_bbox: tuple[float, float, float, float] | None = None
    if bbox is not None:
        values = tuple(float(item) for item in cast(list[Any], bbox))
        if len(values) != 4:
            raise ValueError("Stored drawing evidence bbox must contain four values.")
        normalized_bbox = (values[0], values[1], values[2], values[3])
    return DrawingEvidence(
        attachment_id=str(value["attachment_id"]),
        attachment_sha256=str(value["attachment_sha256"]),
        page=int(value["page"]),
        text=str(value["text"]),
        kind=DrawingEvidenceKind(str(value["kind"])),
        line=int(value["line"]) if value.get("line") is not None else None,
        normalized_bbox=normalized_bbox,
    )


def _optional_text(value: Any) -> str | None:
    return str(value) if value is not None else None
