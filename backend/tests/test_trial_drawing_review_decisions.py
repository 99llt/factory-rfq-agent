from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import count

from factory_rfq.domain.model import ArchivedAttachmentRef
from factory_rfq.trial.contracts import (
    DrawingAnalysisSnapshot,
    DrawingEvidenceSnapshot,
    DrawingReviewCandidateSnapshot,
    DrawingReviewDecision,
    DrawingReviewDecisionAction,
    DrawingReviewDecisionInput,
    DrawingReviewItemSnapshot,
    DrawingReviewType,
    ReceiveCustomerMessage,
)
from factory_rfq.trial.memory import InMemoryTrialEventStore
from factory_rfq.trial.workspace import TrialIdempotencyConflict, TrialWorkspace

NOW = datetime(2026, 7, 19, 15, 0, tzinfo=UTC)
SHA = "a" * 64


class TrialDrawingReviewDecisionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store = InMemoryTrialEventStore()
        ids = count(1)
        self.workspace = TrialWorkspace(
            event_store=self.store,
            id_factory=lambda: f"id-{next(ids):04d}",
        )
        self.attachment = ArchivedAttachmentRef(
            id="attachment-001",
            filename="drawing.pdf",
            media_type="application/pdf",
            size_bytes=100,
            sha256=SHA,
            storage_key="accepted/attachment-001",
        )
        evidence_ref = f"drawing:{SHA}:page:1:line:8"
        evidence = DrawingEvidenceSnapshot(
            attachment_id=self.attachment.id,
            attachment_sha256=SHA,
            ref=evidence_ref,
            page=1,
            line=8,
            kind="pdf_text",
            excerpt="M6x1-6H / M8x1.25-6H",
        )
        self.first_candidate = DrawingReviewCandidateSnapshot(
            id="candidate-m6",
            value="M6x1-6H",
            confidence=0.72,
            evidence=(evidence,),
        )
        self.second_candidate = DrawingReviewCandidateSnapshot(
            id="candidate-m8",
            value="M8x1.25-6H",
            confidence=0.68,
            evidence=(evidence,),
        )
        self.review = DrawingReviewItemSnapshot(
            id="review-thread-001",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_scope_uncertain",
            severity="warning",
            affected_field="thread",
            candidates=(self.first_candidate, self.second_candidate),
            evidence_refs=(evidence_ref,),
            reason_codes=("same_field_scope_not_proven",),
        )
        self.analysis = DrawingAnalysisSnapshot(
            attachment_id=self.attachment.id,
            attachment_sha256=SHA,
            disposition="review_required",
            facts=(),
            blocker_codes=("drawing_fact_scope_uncertain:thread",),
            parser_version="fixture-v3",
            review_items=(self.review,),
        )
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-001",
                customer_ref="customer-001",
                redacted_text="请按图报价",
                received_at=NOW,
                attachments=(self.attachment,),
                drawing_analyses=(self.analysis,),
            )
        )
        self.message_id = receipt.message_id

    def test_choose_candidate_is_append_only_replayable_and_idempotent(self) -> None:
        command = DrawingReviewDecisionInput(
            command_id="decision-command-001",
            message_id=self.message_id,
            review_item_id=self.review.id,
            action=DrawingReviewDecisionAction.CHOOSE,
            candidate_id=self.second_candidate.id,
            decided_by="owner-001",
            decided_at=NOW,
            note="图纸标注对应第二个孔",
        )

        first = self.workspace.decide_drawing_review(command)
        repeated = self.workspace.decide_drawing_review(
            replace(command, decided_at=NOW + timedelta(seconds=1))
        )

        self.assertEqual(first, repeated)
        self.assertEqual(first.resolved_value, self.second_candidate.value)
        self.assertEqual(first.supersedes_decision_id, None)
        self.assertEqual(
            self.workspace.drawing_analyses_for_message(self.message_id),
            (self.analysis,),
        )
        reloaded = TrialWorkspace(event_store=self.store)
        self.assertEqual(
            reloaded.drawing_review_decisions(self.review.id),
            (first,),
        )

    def test_later_decision_appends_history_and_supersedes_without_overwrite(self) -> None:
        first = self.workspace.decide_drawing_review(
            self._command(
                command_id="decision-command-001",
                action=DrawingReviewDecisionAction.UNABLE_TO_DETERMINE,
            )
        )
        second = self.workspace.decide_drawing_review(
            self._command(
                command_id="decision-command-002",
                action=DrawingReviewDecisionAction.MANUAL_VALUE,
                manual_value="M10x1.5-6H",
            )
        )

        self.assertEqual(second.supersedes_decision_id, first.id)
        self.assertEqual(second.resolved_value, "M10x1.5-6H")
        self.assertEqual(
            self.workspace.drawing_review_decisions(self.review.id),
            (first, second),
        )

    def test_assign_scope_requires_a_real_candidate_and_subject(self) -> None:
        decision = self.workspace.decide_drawing_review(
            self._command(
                command_id="decision-command-scope",
                action=DrawingReviewDecisionAction.ASSIGN_SCOPE,
                candidate_id=self.first_candidate.id,
                subject_ref="feature:outer-thread",
            )
        )

        self.assertEqual(decision.resolved_value, self.first_candidate.value)
        self.assertEqual(decision.subject_ref, "feature:outer-thread")

        with self.assertRaisesRegex(ValueError, "candidate"):
            self.workspace.decide_drawing_review(
                self._command(
                    command_id="decision-command-invalid-candidate",
                    action=DrawingReviewDecisionAction.CHOOSE,
                    candidate_id="candidate-not-present",
                )
            )

    def test_command_id_cannot_be_reused_for_different_content(self) -> None:
        self.workspace.decide_drawing_review(
            self._command(
                command_id="decision-command-reused",
                action=DrawingReviewDecisionAction.IGNORE,
            )
        )

        with self.assertRaises(TrialIdempotencyConflict):
            self.workspace.decide_drawing_review(
                self._command(
                    command_id="decision-command-reused",
                    action=DrawingReviewDecisionAction.UNABLE_TO_DETERMINE,
                )
            )

    def test_action_contract_rejects_ambiguous_payloads(self) -> None:
        with self.assertRaises(ValueError):
            self._command(
                command_id="decision-command-ambiguous",
                action=DrawingReviewDecisionAction.CHOOSE,
                candidate_id=self.first_candidate.id,
                manual_value="M12x1.75-6H",
            )
        with self.assertRaisesRegex(ValueError, "resolved value"):
            DrawingReviewDecision(
                id="invalid-decision",
                command_id="invalid-command",
                message_id=self.message_id,
                review_item_id=self.review.id,
                action=DrawingReviewDecisionAction.IGNORE,
                decided_by="owner-001",
                decided_at=NOW,
                resolved_value="must-not-be-present",
            )

    def test_identical_review_ids_on_two_messages_keep_independent_histories(self) -> None:
        second_receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-002",
                customer_ref="customer-001",
                redacted_text="重新上传同一份图纸",
                received_at=NOW,
                attachments=(self.attachment,),
                drawing_analyses=(self.analysis,),
            )
        )
        first = self.workspace.decide_drawing_review(
            self._command(
                command_id="decision-command-first-message",
                action=DrawingReviewDecisionAction.CHOOSE,
                candidate_id=self.first_candidate.id,
            )
        )

        self.assertEqual(
            self.workspace.drawing_review_decisions_for_message(self.message_id),
            (first,),
        )
        self.assertEqual(
            self.workspace.drawing_review_decisions_for_message(
                second_receipt.message_id
            ),
            (),
        )

        second = self.workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="decision-command-second-message",
                message_id=second_receipt.message_id,
                review_item_id=self.review.id,
                action=DrawingReviewDecisionAction.UNABLE_TO_DETERMINE,
                decided_by="owner-001",
                decided_at=NOW,
            )
        )
        self.assertEqual(
            self.workspace.drawing_review_decisions_for_message(
                second_receipt.message_id
            ),
            (second,),
        )

    def _command(
        self,
        *,
        command_id: str,
        action: DrawingReviewDecisionAction,
        candidate_id: str | None = None,
        manual_value: str | None = None,
        subject_ref: str | None = None,
    ) -> DrawingReviewDecisionInput:
        return DrawingReviewDecisionInput(
            command_id=command_id,
            message_id=self.message_id,
            review_item_id=self.review.id,
            action=action,
            candidate_id=candidate_id,
            manual_value=manual_value,
            subject_ref=subject_ref,
            decided_by="owner-001",
            decided_at=NOW,
        )


if __name__ == "__main__":
    unittest.main()
