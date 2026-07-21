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
from dataclasses import dataclass, replace
from hashlib import sha256

from factory_rfq.domain.model import ArchivedAttachmentRef
from factory_rfq.drawing.analysis_module import (
    DrawingAnalysisIssue,
    DrawingAnalysisReport,
    DrawingAttachmentRole,
    DrawingIssueSeverity,
    DrawingTechnicalStatus,
    PackageDrawingFact,
)
from factory_rfq.drawing.model import DrawingEvidence

from .contracts import (
    DrawingAnalysisSnapshot,
    DrawingEvidenceSnapshot,
    DrawingFactSnapshot,
    DrawingReviewCandidateSnapshot,
    DrawingReviewItemSnapshot,
    DrawingReviewType,
)
from .drawing_review_policy import (
    drawing_field_affects_quote,
    drawing_review_resolution_mode,
)

_EVIDENCE_REF_SHA = re.compile(r"drawing:([0-9a-f]{64})\b")
_AUTO_ACCEPT_MIN_CONFIDENCE = 0.9


@dataclass(frozen=True, slots=True)
class _ReviewFact:
    fact: PackageDrawingFact
    evidence: tuple[DrawingEvidenceSnapshot, ...]


@dataclass(frozen=True, slots=True)
class _ReviewCandidateGroup:
    id: str | None
    value: str
    matched: tuple[_ReviewFact, ...]
    evidence_refs: tuple[str, ...] = ()
    subject_ref: str | None = None
    subject_label: str | None = None
    subject_status: str = "unknown"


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
    review_facts_by_attachment: dict[str, list[_ReviewFact]] = {
        item.attachment_id: [] for item in rebound.attachments
    }
    for fact in rebound.facts:
        if fact.technical_status is DrawingTechnicalStatus.VERIFIED:
            continue
        for attachment_result in rebound.attachments:
            evidence_snapshots = tuple(
                _evidence_snapshot(item)
                for item in fact.evidence
                if item.attachment_id == attachment_result.attachment_id
            )
            if evidence_snapshots:
                review_facts_by_attachment[attachment_result.attachment_id].append(
                    _ReviewFact(fact=fact, evidence=evidence_snapshots)
                )
    all_review_facts = [
        review_fact
        for attachment_result in rebound.attachments
        for review_fact in review_facts_by_attachment[attachment_result.attachment_id]
    ]
    primary_attachment = attachments_by_id[primary_id]
    package_anchor = _review_identity_anchor(
        tuple(attachments_by_id[item.attachment_id].sha256 for item in rebound.attachments)
    )
    package_review_items: list[DrawingReviewItemSnapshot] = []
    package_covered_review_facts: set[_ReviewFact] = set()
    for issue in rebound.issues:
        if issue.attachment_id is not None or not _issue_requires_owner_review(issue):
            continue
        item, covered = _review_item_from_issue(
            issue,
            all_review_facts,
            identity_anchor=package_anchor,
            snapshot_attachment_sha256=primary_attachment.sha256,
        )
        package_review_items.append(item)
        package_covered_review_facts.update(covered)
    snapshots: list[DrawingAnalysisSnapshot] = []
    for attachment_result in rebound.attachments:
        attachment = attachments_by_id[attachment_result.attachment_id]
        facts: list[DrawingFactSnapshot] = []
        review_items = list(package_review_items) if attachment.id == primary_id else []
        review_facts = review_facts_by_attachment[attachment_result.attachment_id]
        for fact in rebound.facts:
            matching_evidence = tuple(
                item
                for item in fact.evidence
                if item.attachment_id == attachment_result.attachment_id
            )
            if not matching_evidence:
                continue
            if fact.technical_status is not DrawingTechnicalStatus.VERIFIED:
                continue
            if fact.confidence < _AUTO_ACCEPT_MIN_CONFIDENCE and drawing_field_affects_quote(
                fact.kind.value
            ):
                review_items.append(
                    _review_item_from_fact(
                        fact,
                        tuple(_evidence_snapshot(item) for item in matching_evidence),
                        attachment_sha256=attachment.sha256,
                        low_confidence=True,
                    )
                )
                continue
            evidence = matching_evidence[0]
            facts.append(
                DrawingFactSnapshot(
                    kind=fact.kind.value,
                    value=fact.value,
                    confidence=fact.confidence,
                    evidence_ref=evidence.ref,
                    requires_owner_confirmation=False,
                    evidence=_evidence_snapshot(evidence),
                    subject_ref=fact.subject_ref,
                    subject_label=fact.subject_hint,
                )
            )
        attachment_issues = tuple(
            issue
            for issue in rebound.issues
            if issue.attachment_id == attachment_result.attachment_id
        )
        relevant_issues = (
            (
                *attachment_issues,
                *(issue for issue in rebound.issues if issue.attachment_id is None),
            )
            if attachment.id == primary_id
            else attachment_issues
        )
        covered_review_facts = {
            review_fact
            for review_fact in review_facts
            if review_fact in package_covered_review_facts
        }
        for issue in attachment_issues:
            if not _issue_requires_owner_review(issue):
                continue
            item, covered = _review_item_from_issue(
                issue,
                review_facts,
                identity_anchor=_review_identity_anchor((attachment.sha256,)),
                snapshot_attachment_sha256=attachment.sha256,
            )
            review_items.append(item)
            covered_review_facts.update(covered)
        review_items.extend(
            _review_item_from_fact(
                review_fact.fact,
                review_fact.evidence,
                attachment_sha256=attachment.sha256,
            )
            for review_fact in review_facts
            if review_fact not in covered_review_facts
        )
        review_items.sort(
            key=lambda item: (
                0 if item.review_type is DrawingReviewType.CONFLICT else 1,
                item.affected_field or "",
                item.code,
                item.id,
            )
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
                        f"drawing_technical_status_{attachment_result.technical_status.value}",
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
                review_items=tuple(review_items),
            )
        )
    return tuple(snapshots)


def _issue_requires_owner_review(issue: DrawingAnalysisIssue) -> bool:
    return issue.severity is DrawingIssueSeverity.BLOCKER or issue.affected_field is not None


def _review_item_from_issue(
    issue: DrawingAnalysisIssue,
    review_facts: list[_ReviewFact],
    *,
    identity_anchor: str,
    snapshot_attachment_sha256: str,
) -> tuple[DrawingReviewItemSnapshot, set[_ReviewFact]]:
    current_prefix = f"drawing:{snapshot_attachment_sha256}:"
    known_review_refs = {
        evidence.ref for review_fact in review_facts for evidence in review_fact.evidence
    }
    issue_refs = tuple(
        dict.fromkeys(
            ref
            for ref in issue.evidence_refs
            if ref in known_review_refs or ref.startswith(current_prefix)
        )
    )
    candidate_value_keys = {_canonical_review_value(value) for value in issue.candidate_values}
    matching = {
        review_fact
        for review_fact in review_facts
        if (
            issue.affected_field is not None
            and review_fact.fact.kind is issue.affected_field
            and (
                not issue.candidate_values
                or _canonical_review_value(review_fact.fact.value) in candidate_value_keys
            )
        )
        or bool(issue_refs and {item.ref for item in review_fact.evidence}.intersection(issue_refs))
    }
    candidate_values = _unique_review_values(
        issue.candidate_values
        or tuple(item.fact.value for item in review_facts if item in matching)
    )
    candidate_groups: list[_ReviewCandidateGroup] = []
    if issue.candidates:
        for candidate in issue.candidates:
            candidate_refs = set(candidate.evidence_refs)
            candidate_matches = tuple(
                review_fact
                for review_fact in review_facts
                if (
                    candidate_refs.intersection(evidence.ref for evidence in review_fact.evidence)
                    or (
                        not candidate_refs
                        and _canonical_review_value(review_fact.fact.value)
                        == _canonical_review_value(candidate.value)
                    )
                )
            )
            matching.update(candidate_matches)
            candidate_groups.append(
                _ReviewCandidateGroup(
                    id=candidate.id,
                    value=candidate.value,
                    matched=candidate_matches,
                    evidence_refs=candidate.evidence_refs,
                    subject_ref=candidate.subject_ref,
                    subject_label=candidate.subject_hint,
                    subject_status=(
                        "confirmed"
                        if candidate.subject_ref is not None
                        else "hint"
                        if candidate.subject_hint is not None
                        else "unknown"
                    ),
                )
            )
    elif issue.code == "drawing_fact_scope_uncertain" and matching:
        ordered_matches = sorted(
            matching,
            key=lambda item: (
                _canonical_review_value(item.fact.value),
                tuple(evidence.ref for evidence in item.evidence),
            ),
        )
        candidate_groups.extend(
            _ReviewCandidateGroup(
                id=None,
                value=review_fact.fact.value,
                matched=(review_fact,),
            )
            for review_fact in ordered_matches
        )
        represented_values = {_canonical_review_value(item.fact.value) for item in ordered_matches}
        candidate_groups.extend(
            _ReviewCandidateGroup(id=None, value=value, matched=())
            for value in candidate_values
            if _canonical_review_value(value) not in represented_values
        )
    else:
        candidate_groups.extend(
            _ReviewCandidateGroup(
                id=None,
                value=value,
                matched=tuple(
                    review_fact
                    for review_fact in review_facts
                    if review_fact in matching
                    and (
                        _canonical_review_value(review_fact.fact.value)
                        == _canonical_review_value(value)
                        or len(candidate_values) == 1
                    )
                ),
            )
            for value in candidate_values
        )
    candidates: list[DrawingReviewCandidateSnapshot] = []
    for group in candidate_groups:
        evidence_by_ref = {
            item.ref: item for review_fact in group.matched for item in review_fact.evidence
        }
        evidence = (
            tuple(evidence_by_ref[ref] for ref in group.evidence_refs if ref in evidence_by_ref)
            if group.evidence_refs
            else tuple(
                dict.fromkeys(
                    item for review_fact in group.matched for item in review_fact.evidence
                )
            )
        )
        refs = tuple(item.ref for item in evidence)
        candidate_id = group.id or _stable_id(
            "drawing-review-candidate",
            identity_anchor,
            (issue.affected_field.value if issue.affected_field is not None else "unknown"),
            _canonical_review_value(group.value),
            *sorted(refs),
        )
        candidates.append(
            DrawingReviewCandidateSnapshot(
                id=candidate_id,
                value=group.value,
                confidence=(
                    max(item.fact.confidence for item in group.matched) if group.matched else None
                ),
                evidence=evidence,
                subject_ref=group.subject_ref,
                subject_label=group.subject_label,
                subject_status=group.subject_status,
            )
        )
    candidate_evidence_refs = tuple(
        item.ref for candidate in candidates for item in candidate.evidence
    )
    evidence_refs = tuple(
        dict.fromkeys(
            (
                *(
                    ref
                    for ref in issue_refs
                    if ref in candidate_evidence_refs or ref.startswith(current_prefix)
                ),
                *candidate_evidence_refs,
            )
        )
    )
    affected_field = issue.affected_field.value if issue.affected_field is not None else None
    review_type = DrawingReviewType(issue.technical_status.value)
    relation = (
        "true_conflict"
        if issue.code == "drawing_fact_conflict"
        else "scope_uncertain"
        if issue.code == "drawing_fact_scope_uncertain"
        else None
    )
    item = DrawingReviewItemSnapshot(
        id=_stable_id(
            "drawing-review-item",
            identity_anchor,
            issue.code,
            review_type.value,
            affected_field or "unknown",
            *sorted(candidate.id for candidate in candidates),
            *sorted(evidence_refs),
            str(issue.page or 0),
            str(issue.occurrence_count or 0),
        ),
        review_type=review_type,
        code=issue.code,
        severity=issue.severity.value,
        affected_field=affected_field,
        candidates=tuple(candidates),
        evidence_refs=evidence_refs,
        page=issue.page,
        occurrence_count=issue.occurrence_count,
        reason_codes=issue.reason_codes,
        relation=relation,
    )
    item = replace(item, resolution_mode=drawing_review_resolution_mode(item))
    return (
        item,
        matching,
    )


def _review_item_from_fact(
    fact: PackageDrawingFact,
    evidence: tuple[DrawingEvidenceSnapshot, ...],
    *,
    attachment_sha256: str,
    low_confidence: bool = False,
) -> DrawingReviewItemSnapshot:
    review_type = (
        DrawingReviewType.UNCERTAIN
        if low_confidence
        else DrawingReviewType(fact.technical_status.value)
    )
    code = "drawing_fact_low_confidence" if low_confidence else "drawing_fact_requires_review"
    candidate_id = _stable_id(
        "drawing-review-candidate",
        attachment_sha256,
        fact.kind.value,
        _canonical_review_value(fact.value),
        *sorted(item.ref for item in evidence),
    )
    return DrawingReviewItemSnapshot(
        id=_stable_id(
            "drawing-review-item",
            attachment_sha256,
            code,
            review_type.value,
            fact.kind.value,
            candidate_id,
        ),
        review_type=review_type,
        code=code,
        severity=(
            DrawingIssueSeverity.WARNING.value
            if low_confidence
            else DrawingIssueSeverity.BLOCKER.value
            if fact.technical_status
            in {
                DrawingTechnicalStatus.CONFLICT,
                DrawingTechnicalStatus.UNSUPPORTED,
            }
            else DrawingIssueSeverity.WARNING.value
        ),
        affected_field=fact.kind.value,
        resolution_mode="confirm_candidate",
        candidates=(
            DrawingReviewCandidateSnapshot(
                id=candidate_id,
                value=fact.value,
                confidence=fact.confidence,
                evidence=evidence,
                subject_ref=fact.subject_ref,
                subject_label=fact.subject_hint,
                subject_status=(
                    "confirmed"
                    if fact.subject_ref is not None
                    else "hint"
                    if fact.subject_hint is not None
                    else "unknown"
                ),
            ),
        ),
        evidence_refs=tuple(item.ref for item in evidence),
    )


def _evidence_snapshot(evidence: DrawingEvidence) -> DrawingEvidenceSnapshot:
    return DrawingEvidenceSnapshot(
        attachment_id=evidence.attachment_id,
        attachment_sha256=evidence.attachment_sha256,
        ref=evidence.ref,
        page=evidence.page,
        line=evidence.line,
        kind=evidence.kind.value,
        excerpt=evidence.text[:500],
        normalized_bbox=evidence.normalized_bbox,
    )


def _stable_id(namespace: str, *parts: str) -> str:
    digest = sha256("\x1f".join((namespace, *parts)).encode("utf-8")).hexdigest()
    return f"{namespace}:{digest}"


def _review_identity_anchor(attachment_sha256s: tuple[str, ...]) -> str:
    return _stable_id(
        "drawing-review-source",
        *sorted(set(attachment_sha256s)),
    )


def _canonical_review_value(value: str) -> str:
    return " ".join(value.casefold().split())


def _unique_review_values(values: tuple[str, ...]) -> tuple[str, ...]:
    unique: dict[str, str] = {}
    for value in values:
        unique.setdefault(_canonical_review_value(value), value)
    return tuple(unique.values())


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
        if current is None or (sha is not None and current.sha256 != sha):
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
