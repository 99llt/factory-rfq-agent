"""Regression tests for cross-upload drawing report rebinding."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime

from factory_rfq.domain.model import ArchivedAttachmentRef
from factory_rfq.drawing.analysis_module import (
    DrawingAnalysisIssue,
    DrawingAnalysisReport,
    DrawingAnalysisVersions,
    DrawingAttachmentAnalysis,
    DrawingAttachmentRole,
    DrawingIssueSeverity,
    DrawingTechnicalStatus,
    PackageDrawingFact,
)
from factory_rfq.drawing.model import (
    DrawingDisposition,
    DrawingEvidence,
    DrawingEvidenceKind,
    DrawingFactKind,
)
from factory_rfq.trial.drawing_snapshots import drawing_analysis_snapshots

NOW = datetime(2026, 7, 18, 10, 0, tzinfo=UTC)
SHA = "a" * 64
OTHER_SHA = "b" * 64
VERSIONS = DrawingAnalysisVersions(
    analyzer="analyzer-v1",
    model="model-v1",
    prompt="prompt-v1",
    verifier="verifier-v1",
    policy="policy-v1",
)


def attachment(attachment_id: str, sha256: str = SHA) -> ArchivedAttachmentRef:
    return ArchivedAttachmentRef(
        id=attachment_id,
        filename="drawing.pdf",
        media_type="application/pdf",
        size_bytes=100,
        sha256=sha256,
        storage_key=f"accepted/{attachment_id}",
    )


def report(attachment_id: str, *, confidence: float = 0.98) -> DrawingAnalysisReport:
    evidence = DrawingEvidence(
        attachment_id=attachment_id,
        attachment_sha256=SHA,
        page=1,
        text="6061 Alloy",
        kind=DrawingEvidenceKind.VISION_REGION,
        line=3,
        normalized_bbox=(0.8, 0.9, 0.05, 0.02),
    )
    return DrawingAnalysisReport(
        report_id="report-001",
        task_id="task-001",
        package_id="package-001",
        package_version=1,
        fingerprint="fingerprint-001",
        technical_status=DrawingTechnicalStatus.VERIFIED,
        facts=(
            PackageDrawingFact(
                kind=DrawingFactKind.MATERIAL,
                value="6061 Alloy",
                confidence=confidence,
                technical_status=DrawingTechnicalStatus.VERIFIED,
                evidence=(evidence,),
            ),
        ),
        issues=(
            DrawingAnalysisIssue(
                code="drawing_unit_not_declared",
                technical_status=DrawingTechnicalStatus.UNCERTAIN,
                severity=DrawingIssueSeverity.BLOCKER,
                attachment_id=attachment_id,
                evidence_refs=(f"drawing:{SHA}:page:1:line:3",),
            ),
        ),
        attachments=(
            DrawingAttachmentAnalysis(
                attachment_id=attachment_id,
                role=DrawingAttachmentRole.PRIMARY_DRAWING,
                disposition=DrawingDisposition.ANALYZED,
                technical_status=DrawingTechnicalStatus.VERIFIED,
                parser_version="parser-v1",
                pages_processed=1,
            ),
        ),
        versions=VERSIONS,
        completed_at=NOW,
    )


class DrawingSnapshotRebindingTests(unittest.TestCase):
    def test_identical_upload_keeps_attachment_ids(self) -> None:
        snapshots = drawing_analysis_snapshots(
            report("attachment-current"),
            (attachment("attachment-current"),),
        )

        self.assertEqual(snapshots[0].attachment_id, "attachment-current")
        self.assertEqual(snapshots[0].facts[0].evidence.attachment_id, "attachment-current")
        self.assertFalse(snapshots[0].facts[0].requires_owner_confirmation)
        self.assertTrue(snapshots[0].requires_owner_review)

    def test_verified_but_low_confidence_fact_still_requires_owner(self) -> None:
        snapshots = drawing_analysis_snapshots(
            report("attachment-current", confidence=0.89),
            (attachment("attachment-current"),),
        )

        self.assertTrue(snapshots[0].facts[0].requires_owner_confirmation)

    def test_reused_report_rebinds_to_current_upload_by_sha(self) -> None:
        snapshots = drawing_analysis_snapshots(
            report("attachment-old"),
            (attachment("attachment-new"),),
            allow_rebind=True,
        )

        self.assertEqual(snapshots[0].attachment_id, "attachment-new")
        self.assertEqual(snapshots[0].attachment_sha256, SHA)
        self.assertEqual(snapshots[0].facts[0].kind, "material")
        self.assertEqual(snapshots[0].facts[0].evidence.attachment_id, "attachment-new")
        self.assertEqual(snapshots[0].blocker_codes, ("drawing_unit_not_declared",))

    def test_different_attachment_ids_require_rebind_consent(self) -> None:
        with self.assertRaises(ValueError):
            drawing_analysis_snapshots(
                report("attachment-old"),
                (attachment("attachment-new"),),
            )

    def test_rebind_rejects_a_different_drawing_even_with_consent(self) -> None:
        with self.assertRaises(ValueError):
            drawing_analysis_snapshots(
                report("attachment-old"),
                (attachment("attachment-new", sha256=OTHER_SHA),),
                allow_rebind=True,
            )

    def test_rebind_rejects_count_mismatch(self) -> None:
        with self.assertRaises(ValueError):
            drawing_analysis_snapshots(
                report("attachment-old"),
                (attachment("attachment-new"), attachment("attachment-extra", sha256=OTHER_SHA)),
                allow_rebind=True,
            )


if __name__ == "__main__":
    unittest.main()
