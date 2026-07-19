from __future__ import annotations

import unittest
from datetime import UTC, datetime

from factory_rfq.api.trial_presenter import TrialPresenter
from factory_rfq.domain.model import ArchivedAttachmentRef
from factory_rfq.trial.contracts import (
    DrawingAnalysisSnapshot,
    DrawingEvidenceSnapshot,
    DrawingReviewCandidateSnapshot,
    DrawingReviewDecisionAction,
    DrawingReviewDecisionInput,
    DrawingReviewItemSnapshot,
    DrawingReviewType,
    ReceiveCustomerMessage,
)
from factory_rfq.trial.memory import InMemoryTrialEventStore
from factory_rfq.trial.workspace import TrialWorkspace

NOW = datetime(2026, 7, 19, 12, 0, tzinfo=UTC)
SHA = "c" * 64


class NoInquiries:
    def get(self, inquiry_id: str):  # type: ignore[no-untyped-def]
        raise AssertionError(f"unexpected inquiry lookup: {inquiry_id}")


class TrialPresenterDrawingReviewTests(unittest.TestCase):
    def test_owner_snapshot_exposes_review_candidates_and_bounded_evidence(self) -> None:
        workspace = TrialWorkspace(
            event_store=InMemoryTrialEventStore(),
            id_factory=lambda: "generated-id",
        )
        attachment = ArchivedAttachmentRef(
            id="attachment-001",
            filename="drawing.pdf",
            media_type="application/pdf",
            size_bytes=100,
            sha256=SHA,
            storage_key="accepted/attachment-001",
        )
        evidence_ref = f"drawing:{SHA}:page:1:line:8"
        evidence = DrawingEvidenceSnapshot(
            attachment_id=attachment.id,
            attachment_sha256=attachment.sha256,
            ref=evidence_ref,
            page=1,
            line=8,
            kind="vision_region",
            excerpt="M42×4-6g",
            normalized_bbox=(0.7, 0.4, 0.1, 0.03),
        )
        review = DrawingReviewItemSnapshot(
            id="drawing-review-item:thread-scope",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_requires_review",
            severity="warning",
            affected_field="thread",
            candidates=(
                DrawingReviewCandidateSnapshot(
                    id="drawing-review-candidate:thread-m42",
                    value="M42×4-6g",
                    confidence=0.74,
                    evidence=(evidence,),
                ),
            ),
            evidence_refs=(evidence_ref,),
            reason_codes=("same_field_scope_not_proven",),
        )
        analysis = DrawingAnalysisSnapshot(
            attachment_id=attachment.id,
            attachment_sha256=attachment.sha256,
            disposition="review_required",
            facts=(),
            blocker_codes=(),
            parser_version="fixture-v2",
            review_items=(review,),
        )
        workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-001",
                customer_ref="customer-001",
                redacted_text="请按图报价",
                received_at=NOW,
                attachments=(attachment,),
                drawing_analyses=(analysis,),
            )
        )

        payload = TrialPresenter(
            workspace=workspace,
            inquiries=NoInquiries(),
            clock=lambda: NOW,
        ).snapshot()

        inquiry = payload["inquiry"]
        assert isinstance(inquiry, dict)
        stored = inquiry["drawing_analyses"][0]
        self.assertEqual(stored["schema_version"], 3)
        self.assertEqual(stored["review_items"][0]["id"], review.id)
        self.assertEqual(
            stored["review_items"][0]["candidates"][0]["value"],
            "M42×4-6g",
        )
        self.assertEqual(
            stored["review_items"][0]["candidates"][0]["evidence"][0]["excerpt"],
            "M42×4-6g",
        )
        self.assertEqual(
            stored["review_items"][0]["reason_codes"],
            ["same_field_scope_not_proven"],
        )
        self.assertTrue(stored["review_items"][0]["affects_quote"])
        self.assertTrue(stored["review_items"][0]["blocks_quote"])
        self.assertTrue(payload["inquiries"][0]["has_drawing_review"])

        workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="decision-command-001",
                message_id=payload["inquiry"]["messages"][0]["id"],
                review_item_id=review.id,
                action=DrawingReviewDecisionAction.CHOOSE,
                candidate_id="drawing-review-candidate:thread-m42",
                decided_by="owner-001",
                decided_at=NOW,
                note="已对照图纸确认",
            )
        )

        decided_payload = TrialPresenter(
            workspace=workspace,
            inquiries=NoInquiries(),
            clock=lambda: NOW,
        ).snapshot()
        decided_inquiry = decided_payload["inquiry"]
        assert isinstance(decided_inquiry, dict)
        decided_item = decided_inquiry["drawing_analyses"][0]["review_items"][0]
        self.assertEqual(decided_item["state"], "resolved")
        self.assertFalse(decided_item["blocks_quote"])
        self.assertEqual(decided_item["current_decision"]["action"], "choose")
        self.assertEqual(
            decided_item["current_decision"]["resolved_value"],
            "M42×4-6g",
        )
        self.assertEqual(len(decided_item["decision_history"]), 1)
        self.assertFalse(
            decided_inquiry["drawing_analyses"][0]["requires_owner_review"]
        )
        self.assertFalse(decided_payload["inquiries"][0]["has_drawing_review"])


if __name__ == "__main__":
    unittest.main()
