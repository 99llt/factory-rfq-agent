"""Shared constructor that freezes one drawing report into trial snapshots.

Both the demo channel (analysis already finished at send time) and the trial
Worker (analysis settled after the message was queued) must freeze identical
snapshots so replays always see the same Agent input.

Reports reused across uploads still reference the original attachment ids, so
the report is first rebound onto the current attachments: identical ids win,
then evidence SHA-256, then any remaining unused attachment (the content
fingerprint contract already guarantees the content set is identical).
"""

from __future__ import annotations

import re
from dataclasses import replace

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

_EVIDENCE_REF_SHA = re.compile(r"drawing:([0-9a-f]{64})\b")
_AUTO_ACCEPT_MIN_CONFIDENCE = 0.9


def drawing_analysis_snapshots(
    report: DrawingAnalysisReport,
    attachments: tuple[ArchivedAttachmentRef, ...],
    *,
    allow_rebind: bool = False,
) -> tuple[DrawingAnalysisSnapshot, ...]:
    rebound = _rebind_report(report, attachments, allow_rebind=allow_rebind)
    attachments_by_id = {item.id: item for item in attachments}
    primary_id = next(
        item.attachment_id
        for item in rebound.attachments
        if item.role is DrawingAttachmentRole.PRIMARY_DRAWING
    )
    snapshots: list[DrawingAnalysisSnapshot] = []
    for attachment_result in rebound.attachments:
        attachment = attachments_by_id[attachment_result.attachment_id]
        facts: list[DrawingFactSnapshot] = []
        for fact in rebound.facts:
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
                    # VERIFIED evidence may flow automatically only when it also
                    # clears the business confidence gate. Blockers and non-
                    # verified attachment statuses below remain hard review gates.
                    requires_owner_confirmation=(
                        fact.confidence < _AUTO_ACCEPT_MIN_CONFIDENCE
                    ),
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
            for issue in rebound.issues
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


def _rebind_report(
    report: DrawingAnalysisReport,
    attachments: tuple[ArchivedAttachmentRef, ...],
    *,
    allow_rebind: bool,
) -> DrawingAnalysisReport:
    by_id = {item.id: item for item in attachments}
    binding: dict[str, ArchivedAttachmentRef] = {}
    used: set[str] = set()
    unmatched = []
    for result in report.attachments:
        current = by_id.get(result.attachment_id)
        if current is not None and current.id not in used:
            binding[result.attachment_id] = current
            used.add(current.id)
        else:
            unmatched.append(result)
    if unmatched and not allow_rebind:
        raise ValueError("drawing report attachments do not match this upload.")
    if unmatched and len(report.attachments) != len(attachments):
        raise ValueError("drawing report attachments do not match this upload.")
    sha_by_report_attachment = {
        evidence.attachment_id: evidence.attachment_sha256
        for fact in report.facts
        for evidence in fact.evidence
    }
    for issue in report.issues:
        for ref in issue.evidence_refs:
            match = _EVIDENCE_REF_SHA.search(ref)
            if match is not None and issue.attachment_id is not None:
                sha_by_report_attachment.setdefault(issue.attachment_id, match.group(1))
    for result in unmatched:
        sha = sha_by_report_attachment.get(result.attachment_id)
        current = next(
            (
                item
                for item in attachments
                if item.id not in used and sha is not None and item.sha256 == sha
            ),
            None,
        )
        if current is None:
            current = next((item for item in attachments if item.id not in used), None)
        if current is None or (
            sha is not None and current.sha256 != sha
        ):
            raise ValueError("drawing report attachments do not match this upload.")
        binding[result.attachment_id] = current
        used.add(current.id)

    def bind_attachment_id(attachment_id: str) -> str:
        rebound = binding.get(attachment_id)
        if rebound is None:
            raise ValueError("drawing report evidence does not match this upload.")
        return rebound.id

    return replace(
        report,
        attachments=tuple(
            replace(item, attachment_id=binding[item.attachment_id].id)
            for item in report.attachments
        ),
        facts=tuple(
            replace(
                fact,
                evidence=tuple(
                    replace(evidence, attachment_id=bind_attachment_id(evidence.attachment_id))
                    for evidence in fact.evidence
                ),
            )
            for fact in report.facts
        ),
        issues=tuple(
            replace(
                issue,
                attachment_id=(
                    bind_attachment_id(issue.attachment_id)
                    if issue.attachment_id is not None
                    else None
                ),
            )
            for issue in report.issues
        ),
    )
