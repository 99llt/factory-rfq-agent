from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta
from itertools import count

from factory_rfq.domain.model import ArchivedAttachmentRef
from factory_rfq.trial.contracts import (
    DrawingAnalysisRevisionVersions,
    DrawingAnalysisSnapshot,
    DrawingEvidenceSnapshot,
    DrawingReviewCandidateSnapshot,
    DrawingReviewItemSnapshot,
    DrawingReviewType,
    ReceiveCustomerMessage,
    SettleDrawingReanalysis,
)
from factory_rfq.trial.memory import InMemoryTrialEventStore
from factory_rfq.trial.workspace import TrialWorkspace

NOW = datetime(2026, 7, 19, 18, 0, tzinfo=UTC)
SHA = "e" * 64


def _analysis(*, value: str, evidence_ref: str) -> DrawingAnalysisSnapshot:
    evidence = DrawingEvidenceSnapshot(
        attachment_id="attachment-evidence-history",
        attachment_sha256=SHA,
        ref=evidence_ref,
        page=1,
        kind="vision_region",
        excerpt=value,
        normalized_bbox=(0.2, 0.3, 0.2, 0.1),
    )
    return DrawingAnalysisSnapshot(
        attachment_id=evidence.attachment_id,
        attachment_sha256=SHA,
        disposition="review_required",
        facts=(),
        blocker_codes=(),
        parser_version="fixture-v3",
        pages_processed=1,
        review_items=(
            DrawingReviewItemSnapshot(
                id=f"review:{value}",
                review_type=DrawingReviewType.UNCERTAIN,
                code="drawing_fact_requires_review",
                severity="warning",
                affected_field="material",
                candidates=(
                    DrawingReviewCandidateSnapshot(
                        id=f"candidate:{value}",
                        value=value,
                        confidence=0.7,
                        evidence=(evidence,),
                    ),
                ),
                evidence_refs=(evidence_ref,),
            ),
        ),
    )


class TrialDrawingEvidenceSourceTests(unittest.TestCase):
    def setUp(self) -> None:
        ids = count(1)
        self.workspace = TrialWorkspace(
            event_store=InMemoryTrialEventStore(),
            id_factory=lambda: f"id-{next(ids):04d}",
        )
        self.attachment = ArchivedAttachmentRef(
            id="attachment-evidence-history",
            filename="drawing.png",
            media_type="image/png",
            size_bytes=123,
            sha256=SHA,
            storage_key="accepted/attachment-evidence-history",
        )
        self.v1_ref = f"drawing:{SHA}:page:1:vision:v1"
        self.v2_ref = f"drawing:{SHA}:page:1:vision:v2"
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-evidence-history",
                customer_ref="trial-customer",
                redacted_text="请按图报价",
                received_at=NOW,
                attachments=(self.attachment,),
                drawing_analyses=(_analysis(value="6061-T6", evidence_ref=self.v1_ref),),
            )
        )
        self.message_id = receipt.message_id
        self.v1 = self.workspace.drawing_analysis_revisions_for_message(
            self.message_id
        )[0]
        self.workspace.settle_drawing_reanalysis(
            SettleDrawingReanalysis(
                command_id="settle-evidence-v2",
                message_id=self.message_id,
                source_task_id="drawing-task-evidence-v2",
                source_report_id="drawing-report-evidence-v2",
                expected_active_revision_id=self.v1.id,
                analyses=(_analysis(value="7075-T6", evidence_ref=self.v2_ref),),
                versions=DrawingAnalysisRevisionVersions(
                    analyzer="analyzer-v2",
                    model="vision-v2",
                    prompt="prompt-v2",
                    verifier="verifier-v2",
                    policy="policy-v2",
                ),
                recorded_at=NOW + timedelta(minutes=1),
            )
        )

    def test_old_revision_evidence_remains_bound_after_version_two_is_active(self) -> None:
        source = self.workspace.drawing_evidence_source(
            self.message_id,
            self.v1.id,
            self.v1_ref,
        )

        self.assertEqual(source.analysis_revision_id, self.v1.id)
        self.assertEqual(source.attachment, self.attachment)
        self.assertEqual(source.evidence.excerpt, "6061-T6")

    def test_page_map_reference_opens_even_when_no_fact_owns_that_reference(
        self,
    ) -> None:
        page_ref = f"drawing:{SHA}:page:1"

        source = self.workspace.drawing_evidence_source(
            self.message_id,
            self.v1.id,
            page_ref,
        )

        self.assertEqual(source.analysis_revision_id, self.v1.id)
        self.assertEqual(source.attachment, self.attachment)
        self.assertEqual(source.evidence.ref, page_ref)
        self.assertEqual(source.evidence.page, 1)
        self.assertIsNone(source.evidence.normalized_bbox)

    def test_page_map_reference_cannot_escape_the_revision_page_count(self) -> None:
        with self.assertRaises(KeyError):
            self.workspace.drawing_evidence_source(
                self.message_id,
                self.v1.id,
                f"drawing:{SHA}:page:2",
            )

    def test_region_crop_reference_opens_without_a_fact_owning_the_tile(
        self,
    ) -> None:
        crop_ref = f"drawing:{SHA}:page:1:region:0.1,0.2,0.3,0.4"

        source = self.workspace.drawing_evidence_source(
            self.message_id,
            self.v1.id,
            crop_ref,
        )

        self.assertEqual(source.evidence.ref, crop_ref)
        self.assertEqual(source.evidence.kind, "vision_region")
        self.assertEqual(
            source.evidence.normalized_bbox,
            (0.1, 0.2, 0.3, 0.4),
        )

    def test_region_crop_reference_rejects_coordinates_outside_the_page(
        self,
    ) -> None:
        with self.assertRaises(KeyError):
            self.workspace.drawing_evidence_source(
                self.message_id,
                self.v1.id,
                f"drawing:{SHA}:page:1:region:0.9,0.9,0.3,0.3",
            )


if __name__ == "__main__":
    unittest.main()
