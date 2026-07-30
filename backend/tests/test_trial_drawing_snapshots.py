"""Regression tests for cross-upload drawing report rebinding."""

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime

from factory_rfq.domain.model import ArchivedAttachmentRef
from factory_rfq.drawing.analysis_module import (
    DrawingAnalysisCandidate,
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
    def test_local_unreadable_annotation_keeps_readable_facts_and_opens_owner_review(
        self,
    ) -> None:
        source = report("attachment-current")
        unreadable_evidence = replace(
            source.facts[0].evidence[0],
            text="Ø? +0.0?",
            line=None,
            normalized_bbox=(0.31, 0.42, 0.08, 0.03),
        )
        unreadable = PackageDrawingFact(
            kind=DrawingFactKind.UNRESOLVED_ANNOTATION,
            value="局部尺寸标注无法可靠识别，需要人工复核",
            confidence=0.42,
            technical_status=DrawingTechnicalStatus.UNCERTAIN,
            evidence=(unreadable_evidence,),
        )
        issue = DrawingAnalysisIssue(
            code="direct_visual_annotation_requires_owner_review",
            technical_status=DrawingTechnicalStatus.UNCERTAIN,
            severity=DrawingIssueSeverity.BLOCKER,
            affected_field=DrawingFactKind.UNRESOLVED_ANNOTATION,
            attachment_id="attachment-current",
            candidate_values=(unreadable.value,),
            evidence_refs=(unreadable_evidence.ref,),
            reason_codes=("local_manufacturing_annotation_unreadable",),
        )

        snapshots = drawing_analysis_snapshots(
            replace(
                source,
                technical_status=DrawingTechnicalStatus.UNCERTAIN,
                facts=(source.facts[0], unreadable),
                issues=(issue,),
                attachments=(
                    replace(
                        source.attachments[0],
                        technical_status=DrawingTechnicalStatus.UNCERTAIN,
                    ),
                ),
            ),
            (attachment("attachment-current"),),
        )

        self.assertEqual(
            tuple((fact.kind, fact.value) for fact in snapshots[0].facts),
            ((DrawingFactKind.MATERIAL.value, "6061 Alloy"),),
        )
        local_review = next(
            item
            for item in snapshots[0].review_items
            if item.code == "direct_visual_annotation_requires_owner_review"
        )
        self.assertEqual(local_review.candidates[0].value, unreadable.value)
        self.assertEqual(
            local_review.candidates[0].evidence[0].normalized_bbox,
            unreadable_evidence.normalized_bbox,
        )
        self.assertIn(
            "direct_visual_annotation_requires_owner_review",
            snapshots[0].blocker_codes,
        )

    def test_verified_facts_keep_confirmed_subjects_without_promoting_hints(
        self,
    ) -> None:
        source = report("attachment-current")
        first_evidence = replace(
            source.facts[0].evidence[0],
            text="M6x1-6H",
            line=10,
        )
        second_evidence = replace(
            first_evidence,
            line=20,
            normalized_bbox=(0.8, 0.8, 0.05, 0.02),
        )
        facts = (
            PackageDrawingFact(
                kind=DrawingFactKind.THREAD,
                value="M6x1-6H",
                confidence=0.98,
                technical_status=DrawingTechnicalStatus.VERIFIED,
                evidence=(first_evidence,),
                subject_ref="feature:left-hole",
                subject_hint="left hole",
            ),
            PackageDrawingFact(
                kind=DrawingFactKind.THREAD,
                value="M6x1-6H",
                confidence=0.97,
                technical_status=DrawingTechnicalStatus.VERIFIED,
                evidence=(second_evidence,),
                subject_hint="right hole",
            ),
        )

        snapshots = drawing_analysis_snapshots(
            replace(source, facts=facts),
            (attachment("attachment-current"),),
        )

        self.assertEqual(len(snapshots[0].facts), 2)
        left, right = snapshots[0].facts
        self.assertEqual(left.subject_ref, "feature:left-hole")
        self.assertEqual(left.subject_label, "left hole")
        self.assertIsNone(right.subject_ref)
        self.assertEqual(right.subject_label, "right hole")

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

        self.assertEqual(snapshots[0].facts, ())
        review = next(
            item
            for item in snapshots[0].review_items
            if item.code == "drawing_fact_low_confidence"
        )
        self.assertEqual(review.review_type, "uncertain")
        self.assertEqual(review.affected_field, "material")
        self.assertEqual(review.candidates[0].value, "6061 Alloy")
        self.assertEqual(review.candidates[0].confidence, 0.89)

    def test_non_verified_fact_is_preserved_as_a_review_item(self) -> None:
        source = report("attachment-current")
        uncertain = replace(
            source.facts[0],
            confidence=0.62,
            technical_status=DrawingTechnicalStatus.UNCERTAIN,
        )

        snapshots = drawing_analysis_snapshots(
            replace(source, facts=(uncertain,)),
            (attachment("attachment-current"),),
        )

        self.assertEqual(snapshots[0].facts, ())
        review = next(
            item
            for item in snapshots[0].review_items
            if item.code == "drawing_fact_requires_review"
        )
        self.assertEqual(review.review_type, "uncertain")
        self.assertEqual(review.affected_field, "material")
        self.assertEqual(review.candidates[0].value, "6061 Alloy")
        self.assertEqual(review.candidates[0].confidence, 0.62)
        self.assertEqual(review.candidates[0].evidence[0].excerpt, "6061 Alloy")
        self.assertTrue(snapshots[0].requires_owner_review)

    def test_conflict_issue_keeps_candidates_and_their_evidence(self) -> None:
        source = report("attachment-current")
        first_evidence = source.facts[0].evidence[0]
        second_evidence = replace(
            first_evidence,
            text="7075-T6",
            line=4,
            normalized_bbox=(0.8, 0.86, 0.05, 0.02),
        )
        facts = (
            replace(
                source.facts[0],
                technical_status=DrawingTechnicalStatus.CONFLICT,
            ),
            PackageDrawingFact(
                kind=DrawingFactKind.MATERIAL,
                value="7075-T6",
                confidence=0.91,
                technical_status=DrawingTechnicalStatus.CONFLICT,
                evidence=(second_evidence,),
            ),
        )
        conflict = DrawingAnalysisIssue(
            code="drawing_fact_conflict",
            technical_status=DrawingTechnicalStatus.CONFLICT,
            severity=DrawingIssueSeverity.BLOCKER,
            affected_field=DrawingFactKind.MATERIAL,
            attachment_id="attachment-current",
            candidate_values=("6061 Alloy", "7075-T6"),
            evidence_refs=(first_evidence.ref, second_evidence.ref),
            reason_codes=("document_single_value_differs",),
        )

        snapshots = drawing_analysis_snapshots(
            replace(source, facts=facts, issues=(conflict,)),
            (attachment("attachment-current"),),
        )

        self.assertEqual(snapshots[0].facts, ())
        self.assertEqual(len(snapshots[0].review_items), 1)
        review = snapshots[0].review_items[0]
        self.assertEqual(review.review_type, "conflict")
        self.assertEqual(review.code, "drawing_fact_conflict")
        self.assertEqual(review.affected_field, "material")
        self.assertEqual(
            tuple(candidate.value for candidate in review.candidates),
            ("6061 Alloy", "7075-T6"),
        )
        self.assertEqual(review.evidence_refs, (first_evidence.ref, second_evidence.ref))
        self.assertEqual(review.reason_codes, ("document_single_value_differs",))
        self.assertEqual(
            tuple(candidate.evidence[0].excerpt for candidate in review.candidates),
            ("6061 Alloy", "7075-T6"),
        )

    def test_package_conflict_keeps_all_attachment_candidates_on_primary(self) -> None:
        source = report("attachment-primary")
        primary_evidence = source.facts[0].evidence[0]
        supplementary_evidence = DrawingEvidence(
            attachment_id="attachment-supplementary",
            attachment_sha256=OTHER_SHA,
            page=2,
            text="7075-T6",
            kind=DrawingEvidenceKind.VISION_REGION,
            line=8,
            normalized_bbox=(0.7, 0.8, 0.1, 0.03),
        )
        primary_verified_evidence = replace(
            primary_evidence,
            text="Housing",
            line=5,
            normalized_bbox=(0.1, 0.1, 0.1, 0.03),
        )
        supplementary_verified_evidence = replace(
            supplementary_evidence,
            text="Revision B",
            line=9,
            normalized_bbox=(0.8, 0.1, 0.1, 0.03),
        )
        facts = (
            replace(
                source.facts[0],
                technical_status=DrawingTechnicalStatus.CONFLICT,
            ),
            PackageDrawingFact(
                kind=DrawingFactKind.MATERIAL,
                value="7075-T6",
                confidence=0.91,
                technical_status=DrawingTechnicalStatus.CONFLICT,
                evidence=(supplementary_evidence,),
            ),
            PackageDrawingFact(
                kind=DrawingFactKind.PART_NAME,
                value="Housing",
                confidence=0.99,
                technical_status=DrawingTechnicalStatus.VERIFIED,
                evidence=(primary_verified_evidence,),
            ),
            PackageDrawingFact(
                kind=DrawingFactKind.REVISION,
                value="B",
                confidence=0.99,
                technical_status=DrawingTechnicalStatus.VERIFIED,
                evidence=(supplementary_verified_evidence,),
            ),
        )
        conflict = DrawingAnalysisIssue(
            code="drawing_fact_scope_uncertain",
            technical_status=DrawingTechnicalStatus.UNCERTAIN,
            severity=DrawingIssueSeverity.BLOCKER,
            affected_field=DrawingFactKind.MATERIAL,
            attachment_id=None,
            candidate_values=("6061 Alloy", "7075-T6"),
            evidence_refs=(primary_evidence.ref, supplementary_evidence.ref),
            reason_codes=("attachment_scope_not_proven",),
        )
        attachment_results = (
            replace(
                source.attachments[0],
                technical_status=DrawingTechnicalStatus.UNCERTAIN,
            ),
            DrawingAttachmentAnalysis(
                attachment_id="attachment-supplementary",
                role=DrawingAttachmentRole.SUPPLEMENTARY_DRAWING,
                disposition=DrawingDisposition.ANALYZED,
                technical_status=DrawingTechnicalStatus.UNCERTAIN,
                parser_version="parser-v1",
                pages_processed=2,
            ),
        )

        snapshots = drawing_analysis_snapshots(
            replace(
                source,
                technical_status=DrawingTechnicalStatus.UNCERTAIN,
                facts=facts,
                issues=(conflict,),
                attachments=attachment_results,
            ),
            (
                attachment("attachment-primary"),
                attachment("attachment-supplementary", sha256=OTHER_SHA),
            ),
        )

        primary, supplementary = snapshots
        self.assertEqual(len(primary.review_items), 1)
        review = primary.review_items[0]
        self.assertEqual(
            tuple(candidate.value for candidate in review.candidates),
            ("6061 Alloy", "7075-T6"),
        )
        self.assertEqual(
            tuple(candidate.confidence for candidate in review.candidates),
            (0.98, 0.91),
        )
        self.assertEqual(
            tuple(
                evidence.attachment_id
                for candidate in review.candidates
                for evidence in candidate.evidence
            ),
            ("attachment-primary", "attachment-supplementary"),
        )
        self.assertEqual(
            review.evidence_refs,
            (primary_evidence.ref, supplementary_evidence.ref),
        )
        self.assertEqual(review.relation, "scope_uncertain")
        self.assertEqual(review.resolution_mode, "choose_one")
        self.assertEqual(supplementary.review_items, ())
        self.assertEqual(tuple(fact.kind for fact in primary.facts), ("part_name",))
        self.assertEqual(tuple(fact.kind for fact in supplementary.facts), ("revision",))

    def test_scope_uncertain_keeps_same_value_as_distinct_occurrences(self) -> None:
        source = report("attachment-current")
        first_evidence = replace(
            source.facts[0].evidence[0],
            text="M6x1-6H",
            line=10,
        )
        second_evidence = replace(
            first_evidence,
            line=20,
            normalized_bbox=(0.8, 0.8, 0.05, 0.02),
        )
        facts = (
            PackageDrawingFact(
                kind=DrawingFactKind.THREAD,
                value="M6x1-6H",
                confidence=0.92,
                technical_status=DrawingTechnicalStatus.UNCERTAIN,
                evidence=(first_evidence,),
            ),
            PackageDrawingFact(
                kind=DrawingFactKind.THREAD,
                value="M6x1-6H",
                confidence=0.90,
                technical_status=DrawingTechnicalStatus.UNCERTAIN,
                evidence=(second_evidence,),
            ),
        )
        issue = DrawingAnalysisIssue(
            code="drawing_fact_scope_uncertain",
            technical_status=DrawingTechnicalStatus.UNCERTAIN,
            severity=DrawingIssueSeverity.BLOCKER,
            affected_field=DrawingFactKind.THREAD,
            attachment_id="attachment-current",
            candidate_values=("M6x1-6H",),
            evidence_refs=(first_evidence.ref, second_evidence.ref),
            occurrence_count=2,
            reason_codes=("subject_scope_not_confirmed",),
            candidates=(
                DrawingAnalysisCandidate(
                    id="occurrence-left",
                    value="M6x1-6H",
                    observation_ids=("observation-left",),
                    evidence_refs=(first_evidence.ref,),
                    subject_hint="left hole",
                ),
                DrawingAnalysisCandidate(
                    id="occurrence-right",
                    value="M6x1-6H",
                    observation_ids=("observation-right",),
                    evidence_refs=(second_evidence.ref,),
                ),
            ),
        )

        snapshots = drawing_analysis_snapshots(
            replace(
                source,
                technical_status=DrawingTechnicalStatus.UNCERTAIN,
                facts=facts,
                issues=(issue,),
                attachments=(
                    replace(
                        source.attachments[0],
                        technical_status=DrawingTechnicalStatus.UNCERTAIN,
                    ),
                ),
            ),
            (attachment("attachment-current"),),
        )

        review = snapshots[0].review_items[0]
        self.assertEqual(len(review.candidates), 2)
        self.assertEqual(
            tuple(candidate.value for candidate in review.candidates),
            ("M6x1-6H", "M6x1-6H"),
        )
        self.assertEqual(
            tuple(candidate.id for candidate in review.candidates),
            ("occurrence-left", "occurrence-right"),
        )
        self.assertEqual(
            {candidate.evidence[0].line for candidate in review.candidates},
            {10, 20},
        )
        self.assertEqual(review.resolution_mode, "accept_candidates")
        self.assertEqual(review.candidates[0].subject_label, "left hole")
        self.assertEqual(review.candidates[0].subject_status, "hint")

    def test_scope_uncertain_merges_alias_evidence_within_one_occurrence(self) -> None:
        source = report("attachment-current")
        vision_evidence = replace(
            source.facts[0].evidence[0],
            text="M6x1-6H",
            line=10,
        )
        ocr_evidence = replace(
            vision_evidence,
            kind=DrawingEvidenceKind.OCR_TEXT,
            normalized_bbox=None,
        )
        fact = PackageDrawingFact(
            kind=DrawingFactKind.THREAD,
            value="M6x1-6H",
            confidence=0.92,
            technical_status=DrawingTechnicalStatus.UNCERTAIN,
            evidence=(vision_evidence, ocr_evidence),
        )
        issue = DrawingAnalysisIssue(
            code="drawing_fact_scope_uncertain",
            technical_status=DrawingTechnicalStatus.UNCERTAIN,
            severity=DrawingIssueSeverity.BLOCKER,
            affected_field=DrawingFactKind.THREAD,
            attachment_id="attachment-current",
            candidate_values=("M6x1-6H",),
            evidence_refs=(vision_evidence.ref, ocr_evidence.ref),
            occurrence_count=1,
            candidates=(
                DrawingAnalysisCandidate(
                    id="occurrence-thread",
                    value="M6x1-6H",
                    observation_ids=("vision-observation", "ocr-observation"),
                    evidence_refs=(vision_evidence.ref, ocr_evidence.ref),
                    subject_ref="feature:left-hole",
                    subject_hint="left hole",
                ),
            ),
        )

        snapshots = drawing_analysis_snapshots(
            replace(source, facts=(fact,), issues=(issue,)),
            (attachment("attachment-current"),),
        )

        review = snapshots[0].review_items[0]
        self.assertEqual(len(review.candidates), 1)
        self.assertEqual(len(review.candidates[0].evidence), 2)
        self.assertEqual(review.candidates[0].id, "occurrence-thread")
        self.assertEqual(review.candidates[0].subject_ref, "feature:left-hole")
        self.assertEqual(review.candidates[0].subject_status, "confirmed")

    def test_review_item_id_is_independent_of_candidate_order(self) -> None:
        source = report("attachment-current")
        first_evidence = source.facts[0].evidence[0]
        second_evidence = replace(
            first_evidence,
            text="7075-T6",
            line=4,
            normalized_bbox=(0.8, 0.86, 0.05, 0.02),
        )
        facts = (
            replace(
                source.facts[0],
                technical_status=DrawingTechnicalStatus.CONFLICT,
            ),
            PackageDrawingFact(
                kind=DrawingFactKind.MATERIAL,
                value="7075-T6",
                confidence=0.91,
                technical_status=DrawingTechnicalStatus.CONFLICT,
                evidence=(second_evidence,),
            ),
        )
        issue = DrawingAnalysisIssue(
            code="drawing_fact_conflict",
            technical_status=DrawingTechnicalStatus.CONFLICT,
            severity=DrawingIssueSeverity.BLOCKER,
            affected_field=DrawingFactKind.MATERIAL,
            attachment_id="attachment-current",
            candidate_values=("6061 Alloy", "7075-T6"),
            evidence_refs=(first_evidence.ref, second_evidence.ref),
        )

        original = drawing_analysis_snapshots(
            replace(source, facts=facts, issues=(issue,)),
            (attachment("attachment-current"),),
        )[0].review_items[0]
        reordered = drawing_analysis_snapshots(
            replace(
                source,
                facts=tuple(reversed(facts)),
                issues=(
                    replace(
                        issue,
                        candidate_values=(" 7075-t6 ", "6061   ALLOY"),
                        evidence_refs=tuple(reversed(issue.evidence_refs)),
                    ),
                ),
            ),
            (attachment("attachment-current"),),
        )[0].review_items[0]

        self.assertEqual(original.id, reordered.id)
        self.assertEqual(
            {item.id for item in original.candidates},
            {item.id for item in reordered.candidates},
        )

    def test_cross_attachment_review_ref_requires_candidate_evidence(self) -> None:
        source = report("attachment-current")
        uncertain = replace(
            source.facts[0],
            confidence=0.62,
            technical_status=DrawingTechnicalStatus.UNCERTAIN,
        )
        snapshot = drawing_analysis_snapshots(
            replace(source, facts=(uncertain,)),
            (attachment("attachment-current"),),
        )[0]
        review = snapshot.review_items[0]
        unproven_foreign_ref = f"drawing:{OTHER_SHA}:page:1:line:1"

        with self.assertRaisesRegex(
            ValueError,
            "cross-attachment drawing review refs require candidate evidence",
        ):
            replace(
                snapshot,
                review_items=(
                    replace(review, evidence_refs=(unproven_foreign_ref,)),
                ),
            )

    def test_unresolved_wrapper_does_not_duplicate_the_issue_candidate(self) -> None:
        source = report("attachment-current")
        evidence = replace(source.facts[0].evidence[0], text="H900", line=9)
        unresolved = PackageDrawingFact(
            kind=DrawingFactKind.UNRESOLVED_ANNOTATION,
            value="heat_treatment: H900",
            confidence=0.68,
            technical_status=DrawingTechnicalStatus.UNCERTAIN,
            evidence=(evidence,),
        )
        issue = DrawingAnalysisIssue(
            code="unverified_visual_candidate",
            technical_status=DrawingTechnicalStatus.UNCERTAIN,
            severity=DrawingIssueSeverity.WARNING,
            affected_field=DrawingFactKind.HEAT_TREATMENT,
            attachment_id="attachment-current",
            candidate_values=("H900",),
            evidence_refs=(evidence.ref,),
        )

        snapshots = drawing_analysis_snapshots(
            replace(source, facts=(unresolved,), issues=(issue,)),
            (attachment("attachment-current"),),
        )

        review = snapshots[0].review_items[0]
        self.assertEqual(review.affected_field, "heat_treatment")
        self.assertEqual(tuple(item.value for item in review.candidates), ("H900",))
        self.assertEqual(review.candidates[0].evidence[0].excerpt, "H900")

    def test_informational_parser_warning_stays_out_of_owner_review_items(self) -> None:
        source = report("attachment-current")
        diagnostic = DrawingAnalysisIssue(
            code="pdf_spatial_text_augmentation",
            technical_status=DrawingTechnicalStatus.UNCERTAIN,
            severity=DrawingIssueSeverity.WARNING,
            attachment_id="attachment-current",
        )

        snapshots = drawing_analysis_snapshots(
            replace(source, issues=(diagnostic,)),
            (attachment("attachment-current"),),
        )

        self.assertEqual(snapshots[0].review_items, ())
        self.assertEqual(snapshots[0].warnings, ("pdf_spatial_text_augmentation",))
        self.assertFalse(snapshots[0].requires_owner_review)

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
