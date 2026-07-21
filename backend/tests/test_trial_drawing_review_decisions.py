from __future__ import annotations

import json
import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import count

from factory_rfq.domain.model import ArchivedAttachmentRef
from factory_rfq.trial.contracts import (
    AcceptedDrawingReviewCandidate,
    DrawingAnalysisSnapshot,
    DrawingEvidenceSnapshot,
    DrawingFactSnapshot,
    DrawingReviewCandidateSnapshot,
    DrawingReviewDecision,
    DrawingReviewDecisionAction,
    DrawingReviewDecisionInput,
    DrawingReviewItemSnapshot,
    DrawingReviewType,
    OwnerTaskKind,
    OwnerTaskStatus,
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

    def test_accept_candidates_is_append_only_replayable_and_fills_stable_subjects(
        self,
    ) -> None:
        command = self._command(
            command_id="decision-command-accept-all",
            action=DrawingReviewDecisionAction.ACCEPT_CANDIDATES,
            accepted_candidates=(
                AcceptedDrawingReviewCandidate(candidate_id=self.first_candidate.id),
                AcceptedDrawingReviewCandidate(
                    candidate_id=self.second_candidate.id,
                    subject_ref="feature:right-hole",
                    subject_label="右侧螺纹孔",
                ),
            ),
        )

        decision = self.workspace.decide_drawing_review(command)
        repeated = self.workspace.decide_drawing_review(
            replace(command, decided_at=NOW + timedelta(seconds=1))
        )

        self.assertEqual(repeated, decision)
        self.assertEqual(
            tuple(item.candidate_id for item in decision.accepted_candidates),
            (self.first_candidate.id, self.second_candidate.id),
        )
        self.assertEqual(
            tuple(item.candidate_value for item in decision.accepted_candidates),
            (self.first_candidate.value, self.second_candidate.value),
        )
        generated_subject_ref = decision.accepted_candidates[0].subject_ref
        self.assertIsNotNone(generated_subject_ref)
        self.assertTrue(
            generated_subject_ref is not None
            and generated_subject_ref.startswith("drawing-review-subject:")
        )
        self.assertEqual(
            decision.accepted_candidates[1].subject_ref,
            "feature:right-hole",
        )
        self.assertEqual(
            TrialWorkspace(event_store=self.store).drawing_review_decisions(
                self.review.id
            ),
            (decision,),
        )

        legacy_events = []
        for event in self.store.read_all():
            if event.kind != "drawing_review_decided":
                legacy_events.append(event)
                continue
            payload = json.loads(event.payload_json)
            for assignment in payload["accepted_candidates"]:
                assignment.pop("candidate_value", None)
            legacy_events.append(
                replace(
                    event,
                    payload_json=json.dumps(
                        payload,
                        ensure_ascii=False,
                        separators=(",", ":"),
                        sort_keys=True,
                    ),
                )
            )
        legacy_store = InMemoryTrialEventStore()
        legacy_store.append(tuple(legacy_events))
        legacy = TrialWorkspace(event_store=legacy_store).drawing_review_decisions(
            self.review.id
        )[0]
        self.assertEqual(
            tuple(item.candidate_value for item in legacy.accepted_candidates),
            (None, None),
        )

    def test_accept_candidates_requires_full_multi_instance_scope(self) -> None:
        with self.assertRaisesRegex(ValueError, "cover every candidate"):
            self.workspace.decide_drawing_review(
                self._command(
                    command_id="decision-command-partial-accept",
                    action=DrawingReviewDecisionAction.ACCEPT_CANDIDATES,
                    accepted_candidates=(
                        AcceptedDrawingReviewCandidate(
                            candidate_id=self.first_candidate.id
                        ),
                        AcceptedDrawingReviewCandidate(candidate_id="foreign-candidate"),
                    ),
                )
            )

        invalid_reviews = (
            replace(
                self.review,
                id="review-true-conflict",
                code="drawing_fact_conflict",
                relation="true_conflict",
                resolution_mode="choose_one",
            ),
            replace(
                self.review,
                id="review-global-material",
                affected_field="material",
                relation="scope_uncertain",
                resolution_mode="choose_one",
            ),
        )
        for index, review in enumerate(invalid_reviews, start=1):
            analysis = replace(self.analysis, review_items=(review,))
            receipt = self.workspace.receive_customer_message(
                ReceiveCustomerMessage(
                    source_message_id=f"source-invalid-accept-{index}",
                    customer_ref="customer-001",
                    redacted_text="Resolve this review.",
                    received_at=NOW,
                    attachments=(self.attachment,),
                    drawing_analyses=(analysis,),
                )
            )
            with self.assertRaisesRegex(ValueError, "multi-instance scope uncertainty"):
                self.workspace.decide_drawing_review(
                    DrawingReviewDecisionInput(
                        command_id=f"decision-command-invalid-accept-{index}",
                        message_id=receipt.message_id,
                        review_item_id=review.id,
                        action=DrawingReviewDecisionAction.ACCEPT_CANDIDATES,
                        accepted_candidates=(
                            AcceptedDrawingReviewCandidate(
                                candidate_id=self.first_candidate.id
                            ),
                            AcceptedDrawingReviewCandidate(
                                candidate_id=self.second_candidate.id
                            ),
                        ),
                        decided_by="owner-001",
                        decided_at=NOW,
                    )
                )

    def test_review_resolution_and_candidate_subject_metadata_survive_replay(self) -> None:
        candidate = replace(
            self.first_candidate,
            subject_ref="feature:left-hole",
            subject_label="左侧螺纹孔",
            subject_status="hint",
        )
        review = replace(
            self.review,
            id="review-thread-metadata",
            candidates=(candidate, self.second_candidate),
            relation="scope_uncertain",
            resolution_mode="accept_candidates",
        )
        analysis = replace(self.analysis, review_items=(review,))

        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-review-metadata",
                customer_ref="customer-001",
                redacted_text="请按图报价",
                received_at=NOW,
                attachments=(self.attachment,),
                drawing_analyses=(analysis,),
            )
        )

        replayed = TrialWorkspace(event_store=self.store).drawing_analyses_for_message(
            receipt.message_id
        )[0].review_items[0]
        self.assertEqual(replayed.relation, "scope_uncertain")
        self.assertEqual(replayed.resolution_mode, "accept_candidates")
        self.assertEqual(replayed.candidates[0].subject_ref, "feature:left-hole")
        self.assertEqual(replayed.candidates[0].subject_label, "左侧螺纹孔")
        self.assertEqual(replayed.candidates[0].subject_status, "hint")

    def test_verified_fact_subject_metadata_survives_replay(self) -> None:
        evidence = self.first_candidate.evidence[0]
        fact = DrawingFactSnapshot(
            kind="thread",
            value="M6x1-6H",
            confidence=0.98,
            evidence_ref=evidence.ref,
            requires_owner_confirmation=False,
            evidence=evidence,
            subject_ref="feature:left-hole",
            subject_label="left hole",
        )
        analysis = replace(self.analysis, facts=(fact,))
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-fact-subject-metadata",
                customer_ref="customer-001",
                redacted_text="Quote both thread occurrences.",
                received_at=NOW,
                attachments=(self.attachment,),
                drawing_analyses=(analysis,),
            )
        )

        replayed = TrialWorkspace(event_store=self.store).drawing_analyses_for_message(
            receipt.message_id
        )[0].facts[0]
        self.assertEqual(replayed.subject_ref, "feature:left-hole")
        self.assertEqual(replayed.subject_label, "left hole")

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

    def test_unable_quote_review_opens_one_idempotent_manual_quote_task(
        self,
    ) -> None:
        command = self._command(
            command_id="decision-command-unable-manual-quote",
            action=DrawingReviewDecisionAction.UNABLE_TO_DETERMINE,
        )

        decision = self.workspace.decide_drawing_review(command)
        repeated = self.workspace.decide_drawing_review(
            replace(command, decided_at=NOW + timedelta(seconds=1))
        )

        self.assertEqual(repeated, decision)
        tasks = self.workspace.list_owner_tasks()
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0].kind, OwnerTaskKind.HUMAN_HANDOFF)
        self.assertEqual(tasks[0].status, OwnerTaskStatus.OPEN)
        self.assertEqual(
            tasks[0].response_id,
            f"drawing-review-decision:{decision.id}",
        )
        self.assertEqual(
            tasks[0].reason_code,
            "drawing_review_unable_requires_manual_quote",
        )
        task_events = tuple(
            json.loads(event.payload_json)
            for event in self.store.read_all()
            if event.kind == "owner_task_opened"
        )
        self.assertEqual(len(task_events), 1)
        self.assertEqual(
            task_events[0]["reason_code"],
            "drawing_review_unable_requires_manual_quote",
        )

    def test_repeated_unable_rebinds_manual_quote_task_to_latest_decision(
        self,
    ) -> None:
        first = self.workspace.decide_drawing_review(
            self._command(
                command_id="decision-command-unable-first",
                action=DrawingReviewDecisionAction.UNABLE_TO_DETERMINE,
            )
        )

        second = self.workspace.decide_drawing_review(
            replace(
                self._command(
                    command_id="decision-command-unable-second",
                    action=DrawingReviewDecisionAction.UNABLE_TO_DETERMINE,
                ),
                decided_at=NOW + timedelta(seconds=1),
            )
        )

        tasks = self.workspace.list_owner_tasks()
        self.assertEqual(len(tasks), 2)
        latest, superseded = tasks
        self.assertEqual(latest.status, OwnerTaskStatus.OPEN)
        self.assertEqual(
            latest.response_id,
            f"drawing-review-decision:{second.id}",
        )
        self.assertEqual(superseded.status, OwnerTaskStatus.RESOLVED)
        self.assertEqual(
            superseded.response_id,
            f"drawing-review-decision:{first.id}",
        )

    def test_resolving_an_unable_review_completes_its_manual_quote_task(self) -> None:
        self.workspace.decide_drawing_review(
            self._command(
                command_id="decision-command-unable-before-manual-value",
                action=DrawingReviewDecisionAction.UNABLE_TO_DETERMINE,
            )
        )

        self.workspace.decide_drawing_review(
            self._command(
                command_id="decision-command-resolve-after-unable",
                action=DrawingReviewDecisionAction.MANUAL_VALUE,
                manual_value="M10x1.5-6H",
            )
        )

        tasks = self.workspace.list_owner_tasks()
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0].status, OwnerTaskStatus.RESOLVED)

    def test_unable_nonquote_review_does_not_open_a_manual_quote_task(self) -> None:
        note = replace(
            self.review,
            id="review-technical-note-001",
            affected_field="technical_note",
            candidates=(),
        )
        analysis = replace(
            self.analysis,
            blocker_codes=(),
            review_items=(note,),
        )
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-nonquote-unable",
                customer_ref="customer-001",
                redacted_text="The note is difficult to read.",
                received_at=NOW,
                attachments=(self.attachment,),
                drawing_analyses=(analysis,),
            )
        )

        self.workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="decision-command-nonquote-unable",
                message_id=receipt.message_id,
                review_item_id=note.id,
                action=DrawingReviewDecisionAction.UNABLE_TO_DETERMINE,
                decided_by="owner-001",
                decided_at=NOW,
            )
        )

        self.assertEqual(self.workspace.list_owner_tasks(), ())

    def test_action_contract_rejects_ambiguous_payloads(self) -> None:
        accepted_21 = tuple(
            AcceptedDrawingReviewCandidate(f"candidate-{index}")
            for index in range(21)
        )
        command = self._command(
            command_id="decision-command-21-candidates",
            action=DrawingReviewDecisionAction.ACCEPT_CANDIDATES,
            accepted_candidates=accepted_21,
        )
        self.assertEqual(len(command.accepted_candidates), 21)
        with self.assertRaisesRegex(ValueError, "exceed"):
            replace(
                command,
                accepted_candidates=tuple(
                    AcceptedDrawingReviewCandidate(f"candidate-{index}")
                    for index in range(4_097)
                ),
            )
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
        accepted_candidates: tuple[AcceptedDrawingReviewCandidate, ...] = (),
    ) -> DrawingReviewDecisionInput:
        return DrawingReviewDecisionInput(
            command_id=command_id,
            message_id=self.message_id,
            review_item_id=self.review.id,
            action=action,
            candidate_id=candidate_id,
            manual_value=manual_value,
            subject_ref=subject_ref,
            accepted_candidates=accepted_candidates,
            decided_by="owner-001",
            decided_at=NOW,
        )


if __name__ == "__main__":
    unittest.main()
