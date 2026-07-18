"""Shared constructor that freezes one drawing report into trial snapshots.

Both the demo channel (analysis already finished at send time) and the trial
Worker (analysis settled after the message was queued) must freeze identical
snapshots so replays always see the same Agent input.
"""

from __future__ import annotations

from factory_rfq.domain.model import ArchivedAttachmentRef
from factory_rfq.drawing.analysis_module import (
    DrawingAnalysisReport,
    DrawingAttachmentRole,
    DrawingIssueSeverity,
    DrawingTechnicalStatus,
)

from .contracts import (
    DrawingAnalysisSnapshot,
    DrawingEvidenceSnapshot,
    DrawingFactSnapshot,
)


def drawing_analysis_snapshots(
    report: DrawingAnalysisReport,
    attachments: tuple[ArchivedAttachmentRef, ...],
) -> tuple[DrawingAnalysisSnapshot, ...]:
    attachments_by_id = {item.id: item for item in attachments}
    primary_id = next(
        item.attachment_id
        for item in report.attachments
        if item.role is DrawingAttachmentRole.PRIMARY_DRAWING
    )
    snapshots: list[DrawingAnalysisSnapshot] = []
    for attachment_result in report.attachments:
        attachment = attachments_by_id[attachment_result.attachment_id]
        facts: list[DrawingFactSnapshot] = []
        for fact in report.facts:
            if fact.technical_status is not DrawingTechnicalStatus.VERIFIED:
                continue
            evidence = next(
                (
                    item
                    for item in fact.evidence
                    if item.attachment_id == attachment_result.attachment_id
                ),
                None,
            )
            if evidence is None:
                continue
            facts.append(
                DrawingFactSnapshot(
                    kind=fact.kind.value,
                    value=fact.value,
                    confidence=fact.confidence,
                    evidence_ref=evidence.ref,
                    requires_owner_confirmation=True,
                    evidence=DrawingEvidenceSnapshot(
                        attachment_id=evidence.attachment_id,
                        attachment_sha256=evidence.attachment_sha256,
                        ref=evidence.ref,
                        page=evidence.page,
                        line=evidence.line,
                        kind=evidence.kind.value,
                        excerpt=evidence.text[:500],
                        normalized_bbox=evidence.normalized_bbox,
                    ),
                )
            )
        relevant_issues = tuple(
            issue
            for issue in report.issues
            if issue.attachment_id == attachment_result.attachment_id
            or (issue.attachment_id is None and attachment.id == primary_id)
        )
        blocker_codes = tuple(
            dict.fromkeys(
                issue.code
                for issue in relevant_issues
                if issue.severity is DrawingIssueSeverity.BLOCKER
            )
        )
        if attachment_result.technical_status is not DrawingTechnicalStatus.VERIFIED:
            blocker_codes = tuple(
                dict.fromkeys(
                    (
                        *blocker_codes,
                        "drawing_technical_status_"
                        f"{attachment_result.technical_status.value}",
                    )
                )
            )
        warning_codes = tuple(
            dict.fromkeys(
                issue.code
                for issue in relevant_issues
                if issue.severity is not DrawingIssueSeverity.BLOCKER
            )
        )
        snapshots.append(
            DrawingAnalysisSnapshot(
                attachment_id=attachment.id,
                attachment_sha256=attachment.sha256,
                disposition=attachment_result.disposition.value,
                facts=tuple(facts),
                blocker_codes=blocker_codes,
                parser_version=attachment_result.parser_version,
                warnings=warning_codes,
                pages_processed=attachment_result.pages_processed,
            )
        )
    return tuple(snapshots)
