from __future__ import annotations

import json
import unittest
from dataclasses import replace
from datetime import UTC, datetime

from factory_rfq.domain.model import ArchivedAttachmentRef
from factory_rfq.trial.contracts import (
    AcceptedDrawingReviewCandidate,
    AgentRunSpec,
    CompleteAgentRun,
    DrawingAnalysisRevisionDraft,
    DrawingAnalysisRevisionVersions,
    DrawingAnalysisSnapshot,
    DrawingReviewCandidateSnapshot,
    DrawingReviewCarryForwardStatus,
    DrawingReviewDecisionAction,
    DrawingReviewDecisionInput,
    DrawingReviewItemSnapshot,
    DrawingReviewType,
    OwnerTaskStatus,
    ReceiveCustomerMessage,
    RequestDrawingReanalysis,
    SettleDrawingReanalysis,
    SettleInitialDrawingAnalysis,
    StoredTrialEvent,
    TrialAgentAction,
    WorkStatus,
    WorkTrigger,
)
from factory_rfq.trial.memory import InMemoryTrialEventStore
from factory_rfq.trial.workspace import (
    TrialDrawingAnalysisRevisionStale,
    TrialQuoteBasisStale,
    TrialWorkspace,
)

NOW = datetime(2026, 7, 19, 16, 0, tzinfo=UTC)


class SequenceIds:
    def __init__(self) -> None:
        self._next = 0

    def __call__(self) -> str:
        self._next += 1
        return f"id-{self._next:03d}"


class TrialDrawingReanalysisTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store = InMemoryTrialEventStore()
        self.workspace = TrialWorkspace(
            event_store=self.store,
            id_factory=SequenceIds(),
        )
        self.attachment = ArchivedAttachmentRef(
            id="attachment-001",
            filename="part.pdf",
            media_type="application/pdf",
            size_bytes=120,
            sha256="a" * 64,
            storage_key="accepted/attachment-001",
        )

    def test_requested_reanalysis_blocks_quote_until_the_bound_task_settles(
        self,
    ) -> None:
        first = self._snapshot(parser_version="parser-v1", warning="first-pass")
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-request-reanalysis",
                customer_ref="customer-001",
                redacted_text="Please quote this drawing.",
                received_at=NOW,
                attachments=(self.attachment,),
                drawing_analyses=(first,),
            )
        )
        self.workspace.link_inquiry(receipt.conversation_id, "inquiry-reanalysis")
        first_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[0]
        gate = self.workspace.drawing_quote_gate(receipt.conversation_id)
        basis = self.workspace.record_drawing_quote_basis(
            inquiry_id="inquiry-reanalysis",
            quote_version=1,
            gate=gate,
            command_id="record-before-reanalysis",
            recorded_at=NOW,
        )

        request = self.workspace.request_drawing_reanalysis(
            RequestDrawingReanalysis(
                command_id="request-reanalysis-v2",
                message_id=receipt.message_id,
                expected_active_revision_id=first_revision.id,
                source_task_id="drawing-task-requested-v2",
                requested_at=NOW,
            )
        )

        package = self.workspace.drawing_package_snapshot(
            receipt.message_id,
            include_history=True,
        )
        self.assertTrue(package.pending)
        self.assertEqual(package.analysis_revision_id, first_revision.id)
        self.assertEqual(package.pending_reanalysis, request)
        pending_gate = self.workspace.drawing_quote_gate(receipt.conversation_id)
        self.assertEqual(
            pending_gate.manual_blocker_ids,
            (f"drawing_analysis_pending:{receipt.message_id}",),
        )
        with self.assertRaises(TrialQuoteBasisStale):
            self.workspace.validate_drawing_quote_basis(
                conversation_id=receipt.conversation_id,
                inquiry_id=basis.inquiry_id,
                quote_version=basis.quote_version,
                command_id="validate-while-reanalysis-pending",
                validated_by="owner-001",
                validated_at=NOW,
            )

        second = self._snapshot(parser_version="parser-v2", warning="second-pass")
        with self.assertRaisesRegex(ValueError, "task"):
            self.workspace.settle_drawing_reanalysis(
                SettleDrawingReanalysis(
                    command_id="settle-wrong-reanalysis-task",
                    message_id=receipt.message_id,
                    source_task_id="drawing-task-wrong",
                    source_report_id="drawing-report-wrong",
                    expected_active_revision_id=first_revision.id,
                    analyses=(second,),
                    versions=self._versions(),
                    recorded_at=NOW,
                )
            )
        work = self.workspace.settle_drawing_reanalysis(
            SettleDrawingReanalysis(
                command_id="settle-requested-reanalysis-v2",
                message_id=receipt.message_id,
                source_task_id=request.source_task_id,
                source_report_id="drawing-report-requested-v2",
                expected_active_revision_id=first_revision.id,
                analyses=(second,),
                versions=self._versions(),
                recorded_at=NOW,
            )
        )

        settled = self.workspace.drawing_package_snapshot(receipt.message_id)
        self.assertFalse(settled.pending)
        self.assertIsNone(settled.pending_reanalysis)
        self.assertNotEqual(settled.analysis_revision_id, first_revision.id)
        self.assertEqual(work.analysis_revision_id, settled.analysis_revision_id)

    def test_reanalysis_cannot_settle_after_a_newer_drawing_message_becomes_active(
        self,
    ) -> None:
        first = self._snapshot(parser_version="parser-v1", warning="first-pass")
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-stale-drawing-reanalysis",
                customer_ref="customer-001",
                redacted_text="Please quote this drawing.",
                received_at=NOW,
                attachments=(self.attachment,),
                drawing_analyses=(first,),
            )
        )
        first_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[0]
        request = self.workspace.request_drawing_reanalysis(
            RequestDrawingReanalysis(
                command_id="request-stale-drawing-reanalysis",
                message_id=receipt.message_id,
                expected_active_revision_id=first_revision.id,
                source_task_id="drawing-task-stale-v2",
                requested_at=NOW,
            )
        )
        replacement = ArchivedAttachmentRef(
            id="attachment-002",
            filename="part-revised.pdf",
            media_type="application/pdf",
            size_bytes=140,
            sha256="b" * 64,
            storage_key="accepted/attachment-002",
        )
        newer_receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-newer-drawing",
                customer_ref="customer-001",
                redacted_text="Use this revised drawing instead.",
                received_at=NOW,
                attachments=(replacement,),
                pending_drawing_analysis_task_id="drawing-task-newer-v1",
            )
        )

        self.assertEqual(self.workspace.pending_drawing_reanalyses(), ())
        cancellation_events = tuple(
            event
            for event in self.store.read_all()
            if event.kind == "drawing_reanalysis_cancelled"
        )
        self.assertEqual(len(cancellation_events), 1)
        cancellation_payload = json.loads(cancellation_events[0].payload_json)
        self.assertEqual(cancellation_payload["request_id"], request.id)
        self.assertEqual(
            cancellation_payload["superseded_by_message_id"],
            newer_receipt.message_id,
        )
        replayed = TrialWorkspace(
            event_store=self.store,
            id_factory=SequenceIds(),
        )
        self.assertEqual(replayed.pending_drawing_reanalyses(), ())

        with self.assertRaisesRegex(
            TrialDrawingAnalysisRevisionStale,
            "active drawing message",
        ):
            self.workspace.settle_drawing_reanalysis(
                SettleDrawingReanalysis(
                    command_id="settle-stale-drawing-reanalysis",
                    message_id=receipt.message_id,
                    source_task_id=request.source_task_id,
                    source_report_id="drawing-report-stale-v2",
                    expected_active_revision_id=first_revision.id,
                    analyses=(
                        self._snapshot(
                            parser_version="parser-v2",
                            warning="stale-second-pass",
                        ),
                    ),
                    versions=self._versions(),
                    recorded_at=NOW,
                )
            )

        self.assertEqual(
            len(
                self.workspace.drawing_analysis_revisions_for_message(
                    receipt.message_id
                )
            ),
            1,
        )
        active_package = self.workspace.active_drawing_package_snapshot(
            newer_receipt.conversation_id
        )
        assert active_package is not None
        self.assertEqual(active_package.message_id, newer_receipt.message_id)

    def test_same_drawing_fingerprint_does_not_cancel_or_stale_reanalysis(
        self,
    ) -> None:
        first = self._snapshot(parser_version="parser-v1", warning="first-pass")
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-same-drawing-reanalysis",
                customer_ref="customer-001",
                redacted_text="Please quote this drawing.",
                received_at=NOW,
                attachments=(self.attachment,),
                drawing_analyses=(first,),
            )
        )
        first_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[0]
        request = self.workspace.request_drawing_reanalysis(
            RequestDrawingReanalysis(
                command_id="request-same-drawing-reanalysis",
                message_id=receipt.message_id,
                expected_active_revision_id=first_revision.id,
                source_task_id="drawing-task-same-v2",
                requested_at=NOW,
            )
        )
        repeated_attachment = replace(
            self.attachment,
            id="attachment-same-content",
            storage_key="accepted/attachment-same-content",
        )
        self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-same-drawing-followup",
                customer_ref="customer-001",
                redacted_text="The quantity is 100.",
                received_at=NOW,
                attachments=(repeated_attachment,),
                pending_drawing_analysis_task_id="drawing-task-same-followup",
            )
        )

        self.assertEqual(
            tuple(item.id for _, item in self.workspace.pending_drawing_reanalyses()),
            (request.id,),
        )
        self.assertFalse(
            any(
                event.kind == "drawing_reanalysis_cancelled"
                for event in self.store.read_all()
            )
        )
        work = self.workspace.settle_drawing_reanalysis(
            SettleDrawingReanalysis(
                command_id="settle-same-drawing-reanalysis",
                message_id=receipt.message_id,
                source_task_id=request.source_task_id,
                source_report_id="drawing-report-same-v2",
                expected_active_revision_id=first_revision.id,
                analyses=(
                    self._snapshot(
                        parser_version="parser-v2",
                        warning="same-drawing-second-pass",
                    ),
                ),
                versions=self._versions(),
                recorded_at=NOW,
            )
        )
        self.assertEqual(work.message_id, receipt.message_id)

    def test_reanalysis_appends_a_version_and_keeps_the_first_snapshot(self) -> None:
        first = self._snapshot(parser_version="parser-v1", warning="first-pass")
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-001",
                customer_ref="customer-001",
                redacted_text="Please quote this drawing.",
                received_at=NOW,
                attachments=(self.attachment,),
                drawing_analyses=(first,),
            )
        )
        first_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[0]
        second = self._snapshot(parser_version="parser-v2", warning="second-pass")

        followup = self.workspace.settle_drawing_reanalysis(
            SettleDrawingReanalysis(
                command_id="settle-reanalysis-001",
                message_id=receipt.message_id,
                source_task_id="drawing-task-v2",
                source_report_id="drawing-report-v2",
                analyses=(second,),
                versions=DrawingAnalysisRevisionVersions(
                    analyzer="analyzer-v2",
                    model="vision-v2",
                    prompt="prompt-v2",
                    verifier="verifier-v2",
                    policy="policy-v2",
                ),
                recorded_at=NOW,
                expected_active_revision_id=first_revision.id,
            )
        )

        revisions = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )
        self.assertEqual(tuple(item.version for item in revisions), (1, 2))
        self.assertEqual(revisions[0].analyses, (first,))
        self.assertEqual(revisions[1].analyses, (second,))
        self.assertEqual(revisions[1].supersedes_revision_id, revisions[0].id)
        self.assertEqual(revisions[1].source_report_id, "drawing-report-v2")
        self.assertEqual(revisions[1].versions.model, "vision-v2")
        self.assertEqual(
            self.workspace.drawing_analyses_for_message(receipt.message_id),
            (second,),
        )
        self.assertEqual(followup.trigger, WorkTrigger.DRAWING_ANALYSIS_COMPLETED)
        self.assertEqual(followup.message_id, receipt.message_id)
        self.assertEqual(followup.analysis_revision_id, revisions[1].id)

    def test_reanalysis_resolves_manual_quote_task_bound_to_superseded_revision(
        self,
    ) -> None:
        review = self._material_review(value="6061-T6")
        receipt = self._receive_with_review(
            source_message_id="source-unable-before-reanalysis",
            review=review,
        )
        first_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[0]
        self.workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="unable-before-reanalysis",
                message_id=receipt.message_id,
                review_item_id=review.id,
                action=DrawingReviewDecisionAction.UNABLE_TO_DETERMINE,
                decided_by="owner-001",
                decided_at=NOW,
                expected_analysis_revision_id=first_revision.id,
            )
        )
        task = self.workspace.list_owner_tasks()[0]
        self.assertEqual(task.status, OwnerTaskStatus.OPEN)

        self._settle(
            message_id=receipt.message_id,
            expected_revision_id=first_revision.id,
            review_items=(review,),
            command_id="settle-after-unable-v2",
        )

        settled_task = self.workspace.list_owner_tasks()[0]
        self.assertEqual(settled_task.id, task.id)
        self.assertEqual(settled_task.status, OwnerTaskStatus.RESOLVED)
        resolved_events = tuple(
            event
            for event in self.store.read_all()
            if event.kind == "owner_task_resolved"
        )
        self.assertEqual(len(resolved_events), 1)

    def test_each_followup_work_reads_its_bound_revision(self) -> None:
        first = self._snapshot(parser_version="parser-v1", warning="first-pass")
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-bound-work-001",
                customer_ref="customer-001",
                redacted_text="Please quote this drawing.",
                received_at=NOW,
                attachments=(self.attachment,),
                drawing_analyses=(first,),
            )
        )
        first_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[0]
        second = self._snapshot(parser_version="parser-v2", warning="second-pass")
        second_work = self.workspace.settle_drawing_reanalysis(
            SettleDrawingReanalysis(
                command_id="settle-bound-work-v2",
                message_id=receipt.message_id,
                source_task_id="drawing-task-bound-v2",
                source_report_id="drawing-report-bound-v2",
                expected_active_revision_id=first_revision.id,
                analyses=(second,),
                versions=self._versions(),
                recorded_at=NOW,
            )
        )
        second_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[-1]
        third = self._snapshot(parser_version="parser-v3", warning="third-pass")
        third_work = self.workspace.settle_drawing_reanalysis(
            SettleDrawingReanalysis(
                command_id="settle-bound-work-v3",
                message_id=receipt.message_id,
                source_task_id="drawing-task-bound-v3",
                source_report_id="drawing-report-bound-v3",
                expected_active_revision_id=second_revision.id,
                analyses=(third,),
                versions=self._versions(),
                recorded_at=NOW,
            )
        )
        third_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[-1]

        self.assertEqual(second_work.analysis_revision_id, second_revision.id)
        self.assertEqual(third_work.analysis_revision_id, third_revision.id)
        work_by_id = {
            item.id: item
            for item in self.workspace.work_items_for_message(receipt.message_id)
        }
        self.assertEqual(work_by_id[second_work.id].status, WorkStatus.CANCELLED)
        self.assertEqual(
            self.workspace.drawing_analyses_for_message(
                receipt.message_id,
                analysis_revision_id=second_work.analysis_revision_id,
            ),
            (second,),
        )
        self.assertEqual(
            self.workspace.drawing_analyses_for_message(
                receipt.message_id,
                analysis_revision_id=third_work.analysis_revision_id,
            ),
            (third,),
        )

    def test_original_receive_command_remains_idempotent_after_reanalysis(self) -> None:
        first = self._snapshot(parser_version="parser-v1", warning="first-pass")
        command = ReceiveCustomerMessage(
            source_message_id="source-receive-retry-after-v2",
            customer_ref="customer-001",
            redacted_text="Please quote this drawing.",
            received_at=NOW,
            attachments=(self.attachment,),
            drawing_analyses=(first,),
        )
        receipt = self.workspace.receive_customer_message(command)
        first_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[0]
        self._settle(
            message_id=receipt.message_id,
            expected_revision_id=first_revision.id,
            review_items=(),
            command_id="settle-before-receive-retry",
        )

        repeated = self.workspace.receive_customer_message(command)

        self.assertEqual(repeated, receipt)

    def test_original_pending_settle_remains_idempotent_after_reanalysis(self) -> None:
        first = self._snapshot(parser_version="parser-v1", warning="first-pass")
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-settle-retry-after-v2",
                customer_ref="customer-001",
                redacted_text="Please quote this drawing.",
                received_at=NOW,
                attachments=(self.attachment,),
                pending_drawing_analysis_task_id="drawing-task-initial-v1",
            )
        )
        settle_command = SettleInitialDrawingAnalysis(
            command_id="settle-original-pending-v1",
            message_id=receipt.message_id,
            revision=DrawingAnalysisRevisionDraft(
                analyses=(first,),
                versions=self._versions(),
                recorded_at=NOW,
                source_task_id="drawing-task-initial-v1",
                source_report_id="drawing-report-initial-v1",
            ),
        )
        initial_work = self.workspace.settle_drawing_analyses(settle_command)
        first_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[0]
        self._settle(
            message_id=receipt.message_id,
            expected_revision_id=first_revision.id,
            review_items=(),
            command_id="settle-before-initial-settle-retry",
        )
        self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-newer-before-initial-retry",
                customer_ref="customer-001",
                redacted_text="Use this newer drawing.",
                received_at=NOW,
                attachments=(
                    ArchivedAttachmentRef(
                        id="attachment-newer-before-initial-retry",
                        filename="part-newer.pdf",
                        media_type="application/pdf",
                        size_bytes=150,
                        sha256="e" * 64,
                        storage_key="accepted/attachment-newer-before-initial-retry",
                    ),
                ),
                pending_drawing_analysis_task_id="drawing-task-newer-before-initial-retry",
            )
        )

        repeated_work = self.workspace.settle_drawing_analyses(settle_command)

        self.assertEqual(repeated_work.id, initial_work.id)

    def test_initial_analysis_cannot_settle_after_a_newer_drawing_becomes_active(
        self,
    ) -> None:
        first = self._snapshot(parser_version="parser-v1", warning="first-pass")
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-stale-initial-analysis",
                customer_ref="customer-001",
                redacted_text="Please quote this drawing.",
                received_at=NOW,
                attachments=(self.attachment,),
                pending_drawing_analysis_task_id="drawing-task-stale-v1",
            )
        )
        replacement = ArchivedAttachmentRef(
            id="attachment-newer-initial",
            filename="part-revised.pdf",
            media_type="application/pdf",
            size_bytes=140,
            sha256="d" * 64,
            storage_key="accepted/attachment-newer-initial",
        )
        newer_receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-newer-before-initial-settle",
                customer_ref="customer-001",
                redacted_text="Use this revised drawing instead.",
                received_at=NOW,
                attachments=(replacement,),
                pending_drawing_analysis_task_id="drawing-task-newer-v1",
            )
        )

        pending_by_message = {
            message.id: task_id
            for message, task_id in self.workspace.pending_drawing_messages()
        }
        self.assertNotIn(receipt.message_id, pending_by_message)
        self.assertEqual(
            pending_by_message[newer_receipt.message_id],
            "drawing-task-newer-v1",
        )
        cancellation_events = tuple(
            event
            for event in self.store.read_all()
            if event.kind == "drawing_analysis_cancelled"
        )
        self.assertEqual(len(cancellation_events), 1)
        cancellation_payload = json.loads(cancellation_events[0].payload_json)
        self.assertEqual(cancellation_payload["message_id"], receipt.message_id)
        self.assertEqual(
            cancellation_payload["source_task_id"],
            "drawing-task-stale-v1",
        )
        replayed = TrialWorkspace(
            event_store=self.store,
            id_factory=SequenceIds(),
        )
        replayed_pending = {
            message.id: task_id
            for message, task_id in replayed.pending_drawing_messages()
        }
        self.assertNotIn(receipt.message_id, replayed_pending)

        with self.assertRaisesRegex(
            TrialDrawingAnalysisRevisionStale,
            "active drawing message",
        ):
            self.workspace.settle_drawing_analyses(
                SettleInitialDrawingAnalysis(
                    command_id="settle-stale-initial-analysis",
                    message_id=receipt.message_id,
                    revision=DrawingAnalysisRevisionDraft(
                        analyses=(first,),
                        versions=self._versions(),
                        recorded_at=NOW,
                        source_task_id="drawing-task-stale-v1",
                        source_report_id="drawing-report-stale-v1",
                    ),
                )
            )

        self.assertEqual(
            self.workspace.drawing_analysis_revisions_for_message(
                receipt.message_id
            ),
            (),
        )
        active_package = self.workspace.active_drawing_package_snapshot(
            newer_receipt.conversation_id
        )
        assert active_package is not None
        self.assertEqual(active_package.message_id, newer_receipt.message_id)

    def test_same_drawing_fingerprint_does_not_cancel_or_stale_initial_analysis(
        self,
    ) -> None:
        first = self._snapshot(parser_version="parser-v1", warning="first-pass")
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-same-drawing-initial",
                customer_ref="customer-001",
                redacted_text="Please quote this drawing.",
                received_at=NOW,
                attachments=(self.attachment,),
                pending_drawing_analysis_task_id="drawing-task-same-v1",
            )
        )
        repeated_attachment = replace(
            self.attachment,
            id="attachment-same-initial-content",
            storage_key="accepted/attachment-same-initial-content",
        )
        self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-same-drawing-initial-followup",
                customer_ref="customer-001",
                redacted_text="The quantity is 100.",
                received_at=NOW,
                attachments=(repeated_attachment,),
                pending_drawing_analysis_task_id="drawing-task-same-followup-v1",
            )
        )

        pending_by_message = {
            message.id: task_id
            for message, task_id in self.workspace.pending_drawing_messages()
        }
        self.assertEqual(
            pending_by_message[receipt.message_id],
            "drawing-task-same-v1",
        )
        self.assertFalse(
            any(
                event.kind == "drawing_analysis_cancelled"
                for event in self.store.read_all()
            )
        )
        work = self.workspace.settle_drawing_analyses(
            SettleInitialDrawingAnalysis(
                command_id="settle-same-drawing-initial",
                message_id=receipt.message_id,
                revision=DrawingAnalysisRevisionDraft(
                    analyses=(first,),
                    versions=self._versions(),
                    recorded_at=NOW,
                    source_task_id="drawing-task-same-v1",
                    source_report_id="drawing-report-same-v1",
                ),
            )
        )
        self.assertEqual(work.message_id, receipt.message_id)

    def test_initial_settle_records_an_explicit_v1_with_report_provenance(self) -> None:
        first = self._snapshot(parser_version="parser-v1", warning="first-pass")
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-explicit-initial-revision",
                customer_ref="customer-001",
                redacted_text="Please quote this drawing.",
                received_at=NOW,
                attachments=(self.attachment,),
                pending_drawing_analysis_task_id="drawing-task-explicit-v1",
            )
        )
        versions = DrawingAnalysisRevisionVersions(
            analyzer="drawing-analyzer-v1",
            model="vision-v1",
            prompt="drawing-prompt-v1",
            verifier="drawing-verifier-v1",
            policy="drawing-policy-v1",
        )

        self.workspace.settle_drawing_analyses(
            SettleInitialDrawingAnalysis(
                command_id="settle-explicit-initial-revision",
                message_id=receipt.message_id,
                revision=DrawingAnalysisRevisionDraft(
                    analyses=(first,),
                    versions=versions,
                    recorded_at=NOW,
                    source_task_id="drawing-task-explicit-v1",
                    source_report_id="drawing-report-explicit-v1",
                ),
            )
        )

        revisions = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )
        self.assertEqual(len(revisions), 1)
        self.assertEqual(revisions[0].version, 1)
        self.assertIsNone(revisions[0].supersedes_revision_id)
        self.assertEqual(revisions[0].source_task_id, "drawing-task-explicit-v1")
        self.assertEqual(revisions[0].source_report_id, "drawing-report-explicit-v1")
        self.assertEqual(revisions[0].versions, versions)
        self.assertEqual(revisions[0].recorded_at, NOW)
        self.assertNotEqual(revisions[0].versions.model, "legacy-unknown")
        revision_events = tuple(
            event
            for event in self.store.read_all()
            if event.kind == "drawing_analysis_revision_recorded"
        )
        self.assertEqual(len(revision_events), 1)

    def test_partial_multi_attachment_analysis_cannot_create_a_drifting_revision(self) -> None:
        second_attachment = ArchivedAttachmentRef(
            id="attachment-002",
            filename="part-2.pdf",
            media_type="application/pdf",
            size_bytes=140,
            sha256="b" * 64,
            storage_key="accepted/attachment-002",
        )
        review = self._material_review(value="6061-T6")
        first_snapshot = self._snapshot(
            parser_version="parser-v1",
            warning="first-pass",
            review_items=(review,),
        )
        second_snapshot = DrawingAnalysisSnapshot(
            attachment_id=second_attachment.id,
            attachment_sha256=second_attachment.sha256,
            disposition="analyzed",
            facts=(),
            blocker_codes=(),
            parser_version="parser-v1",
            warnings=(),
            pages_processed=1,
        )
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-partial-package-001",
                customer_ref="customer-001",
                redacted_text="Please quote both drawings.",
                received_at=NOW,
                attachments=(self.attachment, second_attachment),
            )
        )
        self.workspace.record_drawing_analysis(
            message_id=receipt.message_id,
            analysis=first_snapshot,
            versions=self._versions(),
            recorded_at=NOW,
        )

        self.assertEqual(
            self.workspace.drawing_analysis_revisions_for_message(receipt.message_id),
            (),
        )
        with self.assertRaises(ValueError):
            self.workspace.decide_drawing_review(
                DrawingReviewDecisionInput(
                    command_id="decision-on-partial-package",
                    message_id=receipt.message_id,
                    review_item_id=review.id,
                    action=DrawingReviewDecisionAction.CHOOSE,
                    candidate_id="candidate-material-6061",
                    decided_by="owner-001",
                    decided_at=NOW,
                )
            )

        self.workspace.record_drawing_analysis(
            message_id=receipt.message_id,
            analysis=second_snapshot,
            versions=self._versions(),
            recorded_at=NOW,
        )
        revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[0]
        decision = self.workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="decision-on-complete-package",
                message_id=receipt.message_id,
                review_item_id=review.id,
                action=DrawingReviewDecisionAction.CHOOSE,
                candidate_id="candidate-material-6061",
                decided_by="owner-001",
                decided_at=NOW,
                expected_analysis_revision_id=revision.id,
            )
        )
        self.assertEqual(decision.analysis_revision_id, revision.id)

    def test_claimed_old_revision_cannot_publish_after_a_new_revision_activates(self) -> None:
        first = self._snapshot(parser_version="parser-v1", warning="first-pass")
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-stale-run-publication",
                customer_ref="customer-001",
                redacted_text="Please quote this drawing.",
                received_at=NOW,
                attachments=(self.attachment,),
                drawing_analyses=(first,),
            )
        )
        initial_work = self.workspace.claim_next(worker_id="worker-initial", claimed_at=NOW)
        assert initial_work is not None
        initial_run = self.workspace.begin_agent_run(
            AgentRunSpec(
                work_item_id=initial_work.id,
                model_name="deepseek-v4-pro",
                prompt_version="prompt-v1",
                skill_versions=("intake-v1",),
                rule_version="rules-v1",
                code_version="code-v1",
                started_at=NOW,
            )
        )
        self.workspace.complete_agent_run(
            CompleteAgentRun(
                run_id=initial_run.id,
                action=TrialAgentAction.REPLY,
                redacted_response_text="Drawing received.",
                candidates=(),
                requested_fields=(),
                guided_fields=(),
                completed_at=NOW,
            )
        )
        first_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[0]
        self._settle(
            message_id=receipt.message_id,
            expected_revision_id=first_revision.id,
            review_items=(),
            command_id="settle-stale-run-v2",
        )
        second_work = self.workspace.claim_next(worker_id="worker-v2", claimed_at=NOW)
        assert second_work is not None
        second_run = self.workspace.begin_agent_run(
            AgentRunSpec(
                work_item_id=second_work.id,
                model_name="deepseek-v4-pro",
                prompt_version="prompt-v1",
                skill_versions=("intake-v1",),
                rule_version="rules-v1",
                code_version="code-v1",
                started_at=NOW,
            )
        )
        second_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[-1]
        self._settle(
            message_id=receipt.message_id,
            expected_revision_id=second_revision.id,
            review_items=(),
            command_id="settle-stale-run-v3",
        )
        responses_before = self.workspace.view_conversation(
            receipt.conversation_id
        ).responses

        with self.assertRaises(TrialDrawingAnalysisRevisionStale):
            self.workspace.complete_agent_run(
                CompleteAgentRun(
                    run_id=second_run.id,
                    action=TrialAgentAction.REPLY,
                    redacted_response_text="Stale V2 response.",
                    candidates=(),
                    requested_fields=(),
                    guided_fields=(),
                    completed_at=NOW,
                )
            )
        self.workspace.fail_agent_run(
            second_run.id,
            error_code="drawing_analysis_revision_stale",
            failed_at=NOW,
        )
        self.assertEqual(
            self.workspace.view_conversation(receipt.conversation_id).responses,
            responses_before,
        )
        work_by_id = {
            item.id: item
            for item in self.workspace.work_items_for_message(receipt.message_id)
        }
        self.assertEqual(work_by_id[second_work.id].status, WorkStatus.CANCELLED)

    def test_exact_review_and_candidate_are_carried_to_the_new_revision(self) -> None:
        review = DrawingReviewItemSnapshot(
            id="review-material-6061",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_low_confidence",
            severity="warning",
            affected_field="material",
            candidates=(
                DrawingReviewCandidateSnapshot(
                    id="candidate-material-6061",
                    value="6061-T6",
                    confidence=0.82,
                ),
            ),
        )
        first = self._snapshot(
            parser_version="parser-v1",
            warning="first-pass",
            review_items=(review,),
        )
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-carry-001",
                customer_ref="customer-001",
                redacted_text="Please quote this drawing.",
                received_at=NOW,
                attachments=(self.attachment,),
                drawing_analyses=(first,),
            )
        )
        first_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[0]
        original = self.workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="choose-material-v1",
                message_id=receipt.message_id,
                review_item_id=review.id,
                action=DrawingReviewDecisionAction.CHOOSE,
                candidate_id="candidate-material-6061",
                decided_by="owner-001",
                decided_at=NOW,
                expected_analysis_revision_id=first_revision.id,
            )
        )
        second = self._snapshot(
            parser_version="parser-v2",
            warning="second-pass",
            review_items=(review,),
        )

        self.workspace.settle_drawing_reanalysis(
            SettleDrawingReanalysis(
                command_id="settle-carry-001",
                message_id=receipt.message_id,
                source_task_id="drawing-task-carry-v2",
                source_report_id="drawing-report-carry-v2",
                analyses=(second,),
                versions=self._versions(),
                recorded_at=NOW,
                expected_active_revision_id=first_revision.id,
            )
        )

        second_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[-1]
        active_decisions = self.workspace.drawing_review_decisions_for_message(
            receipt.message_id
        )
        self.assertEqual(len(active_decisions), 1)
        inherited = active_decisions[0]
        self.assertNotEqual(inherited.id, original.id)
        self.assertEqual(inherited.analysis_revision_id, second_revision.id)
        self.assertEqual(inherited.inherited_from_decision_id, original.id)
        carry = self.workspace.drawing_review_carry_forwards_for_revision(
            second_revision.id
        )
        self.assertEqual(len(carry), 1)
        self.assertEqual(carry[0].status, DrawingReviewCarryForwardStatus.INHERITED)
        self.assertEqual(carry[0].target_decision_id, inherited.id)

    def test_exact_bulk_accept_is_carried_to_the_new_revision(self) -> None:
        review = DrawingReviewItemSnapshot(
            id="review-thread-bulk",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_scope_uncertain",
            severity="warning",
            affected_field="thread",
            candidates=(
                DrawingReviewCandidateSnapshot("candidate-m6", "M6x1-6H", 0.82),
                DrawingReviewCandidateSnapshot("candidate-m8", "M8x1.25-6H", 0.81),
            ),
            relation="scope_uncertain",
            resolution_mode="accept_candidates",
        )
        receipt = self._receive_with_review(
            source_message_id="source-bulk-carry",
            review=review,
        )
        first_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[0]
        original = self.workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="accept-bulk-v1",
                message_id=receipt.message_id,
                review_item_id=review.id,
                action=DrawingReviewDecisionAction.ACCEPT_CANDIDATES,
                accepted_candidates=(
                    AcceptedDrawingReviewCandidate("candidate-m6", "feature:left"),
                    AcceptedDrawingReviewCandidate("candidate-m8", "feature:right"),
                ),
                decided_by="owner-001",
                decided_at=NOW,
                expected_analysis_revision_id=first_revision.id,
            )
        )
        self.assertEqual(
            tuple(item.candidate_value for item in original.accepted_candidates),
            ("M6x1-6H", "M8x1.25-6H"),
        )

        self._settle(
            message_id=receipt.message_id,
            expected_revision_id=first_revision.id,
            review_items=(review,),
            command_id="settle-bulk-carry",
        )

        second_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[-1]
        inherited = self.workspace.drawing_review_decisions_for_message(
            receipt.message_id
        )
        self.assertEqual(len(inherited), 1)
        self.assertEqual(inherited[0].inherited_from_decision_id, original.id)
        carry = self.workspace.drawing_review_carry_forwards_for_revision(
            second_revision.id
        )
        self.assertEqual(carry[0].status, DrawingReviewCarryForwardStatus.INHERITED)

    def test_changed_candidate_invalidates_the_prior_decision(self) -> None:
        first_review = self._material_review(value="6061-T6")
        receipt = self._receive_with_review(
            source_message_id="source-invalidated-001",
            review=first_review,
        )
        first_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[0]
        self.workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="choose-material-before-change",
                message_id=receipt.message_id,
                review_item_id=first_review.id,
                action=DrawingReviewDecisionAction.CHOOSE,
                candidate_id="candidate-material-6061",
                decided_by="owner-001",
                decided_at=NOW,
                expected_analysis_revision_id=first_revision.id,
            )
        )
        changed_review = self._material_review(value="6063-T6")

        self._settle(
            message_id=receipt.message_id,
            expected_revision_id=first_revision.id,
            review_items=(changed_review,),
            command_id="settle-invalidated-001",
        )

        second_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[-1]
        self.assertEqual(
            self.workspace.drawing_review_decisions_for_message(receipt.message_id),
            (),
        )
        carry = self.workspace.drawing_review_carry_forwards_for_revision(
            second_revision.id
        )
        self.assertEqual(len(carry), 1)
        self.assertEqual(carry[0].status, DrawingReviewCarryForwardStatus.INVALIDATED)
        self.assertEqual(carry[0].reason_code, "candidate_changed")

    def test_manual_judgment_is_not_silently_carried_to_a_new_revision(self) -> None:
        review = self._material_review(value="6061-T6")
        receipt = self._receive_with_review(
            source_message_id="source-manual-reconfirm-001",
            review=review,
        )
        first_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[0]
        self.workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="manual-material-on-v1",
                message_id=receipt.message_id,
                review_item_id=review.id,
                action=DrawingReviewDecisionAction.MANUAL_VALUE,
                manual_value="6061-T6",
                decided_by="owner-001",
                decided_at=NOW,
                expected_analysis_revision_id=first_revision.id,
            )
        )

        self._settle(
            message_id=receipt.message_id,
            expected_revision_id=first_revision.id,
            review_items=(review,),
            command_id="settle-manual-reconfirm-v2",
        )

        second_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[-1]
        self.assertEqual(
            self.workspace.drawing_review_decisions_for_message(receipt.message_id),
            (),
        )
        carry = self.workspace.drawing_review_carry_forwards_for_revision(
            second_revision.id
        )
        self.assertEqual(len(carry), 1)
        self.assertEqual(carry[0].status, DrawingReviewCarryForwardStatus.INVALIDATED)
        self.assertEqual(carry[0].reason_code, "action_requires_reconfirmation")

    def test_owner_can_override_an_inherited_decision_without_mutating_v1(self) -> None:
        review = self._material_review(value="6061-T6")
        receipt = self._receive_with_review(
            source_message_id="source-override-inherited-001",
            review=review,
        )
        first_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[0]
        original = self.workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="choose-before-inherited-override",
                message_id=receipt.message_id,
                review_item_id=review.id,
                action=DrawingReviewDecisionAction.CHOOSE,
                candidate_id="candidate-material-6061",
                decided_by="owner-001",
                decided_at=NOW,
                expected_analysis_revision_id=first_revision.id,
            )
        )
        self._settle(
            message_id=receipt.message_id,
            expected_revision_id=first_revision.id,
            review_items=(review,),
            command_id="settle-before-inherited-override",
        )
        second_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[-1]
        inherited = self.workspace.drawing_review_decisions_for_message(
            receipt.message_id
        )[0]

        override = self.workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="ignore-inherited-on-v2",
                message_id=receipt.message_id,
                review_item_id=review.id,
                action=DrawingReviewDecisionAction.IGNORE,
                decided_by="owner-001",
                decided_at=NOW,
                note="not relevant to the quoted feature",
                expected_analysis_revision_id=second_revision.id,
            )
        )

        active_history = self.workspace.drawing_review_decisions_for_message(
            receipt.message_id
        )
        self.assertEqual(active_history, (inherited, override))
        self.assertEqual(override.supersedes_decision_id, inherited.id)
        self.assertEqual(inherited.inherited_from_decision_id, original.id)
        decision_events = tuple(
            event for event in self.store.read_all() if event.kind == "drawing_review_decided"
        )
        self.assertEqual(len(decision_events), 3)
        self.assertEqual(json.loads(decision_events[0].payload_json)["action"], "choose")

    def test_invalidated_decision_does_not_resurrect_on_a_later_revision(self) -> None:
        first_review = self._material_review(value="6061-T6")
        receipt = self._receive_with_review(
            source_message_id="source-no-resurrection-001",
            review=first_review,
        )
        first_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[0]
        self.workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="choose-material-v1-no-resurrection",
                message_id=receipt.message_id,
                review_item_id=first_review.id,
                action=DrawingReviewDecisionAction.CHOOSE,
                candidate_id="candidate-material-6061",
                decided_by="owner-001",
                decided_at=NOW,
                expected_analysis_revision_id=first_revision.id,
            )
        )
        self._settle(
            message_id=receipt.message_id,
            expected_revision_id=first_revision.id,
            review_items=(self._material_review(value="6063-T6"),),
            command_id="settle-no-resurrection-v2",
        )
        second_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[-1]

        self._settle(
            message_id=receipt.message_id,
            expected_revision_id=second_revision.id,
            review_items=(first_review,),
            command_id="settle-no-resurrection-v3",
        )

        third_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[-1]
        self.assertEqual(
            self.workspace.drawing_review_decisions_for_message(receipt.message_id),
            (),
        )
        self.assertEqual(
            self.workspace.drawing_review_carry_forwards_for_revision(
                third_revision.id
            ),
            (),
        )

    def test_stale_owner_and_worker_writes_are_rejected(self) -> None:
        review = self._material_review(value="6061-T6")
        receipt = self._receive_with_review(
            source_message_id="source-stale-001",
            review=review,
        )
        first_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[0]
        self._settle(
            message_id=receipt.message_id,
            expected_revision_id=first_revision.id,
            review_items=(review,),
            command_id="settle-stale-v2",
        )

        with self.assertRaises(TrialDrawingAnalysisRevisionStale):
            self.workspace.decide_drawing_review(
                DrawingReviewDecisionInput(
                    command_id="stale-owner-choice",
                    message_id=receipt.message_id,
                    review_item_id=review.id,
                    action=DrawingReviewDecisionAction.CHOOSE,
                    candidate_id="candidate-material-6061",
                    decided_by="owner-001",
                    decided_at=NOW,
                    expected_analysis_revision_id=first_revision.id,
                )
            )
        with self.assertRaises(TrialDrawingAnalysisRevisionStale):
            self._settle(
                message_id=receipt.message_id,
                expected_revision_id=first_revision.id,
                review_items=(review,),
                command_id="stale-worker-result",
            )

    def test_reanalysis_retry_ignores_a_new_command_timestamp(self) -> None:
        review = self._material_review(value="6061-T6")
        receipt = self._receive_with_review(
            source_message_id="source-idempotent-001",
            review=review,
        )
        first_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[0]
        command = SettleDrawingReanalysis(
            command_id="settle-idempotent-001",
            message_id=receipt.message_id,
            source_task_id="drawing-task-settle-idempotent-001",
            source_report_id="drawing-report-settle-idempotent-001",
            expected_active_revision_id=first_revision.id,
            analyses=(
                self._snapshot(
                    parser_version="parser-v2",
                    warning="second-pass",
                    review_items=(review,),
                ),
            ),
            versions=self._versions(),
            recorded_at=NOW,
        )

        first_work = self.workspace.settle_drawing_reanalysis(command)
        self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-newer-before-reanalysis-retry",
                customer_ref="customer-001",
                redacted_text="Use this newer drawing.",
                received_at=NOW,
                attachments=(
                    ArchivedAttachmentRef(
                        id="attachment-newer-before-reanalysis-retry",
                        filename="part-newer.pdf",
                        media_type="application/pdf",
                        size_bytes=150,
                        sha256="f" * 64,
                        storage_key="accepted/attachment-newer-before-reanalysis-retry",
                    ),
                ),
                pending_drawing_analysis_task_id=(
                    "drawing-task-newer-before-reanalysis-retry"
                ),
            )
        )
        retry_work = self.workspace.settle_drawing_reanalysis(
            replace(command, recorded_at=NOW.replace(minute=1))
        )

        self.assertEqual(retry_work.id, first_work.id)
        self.assertEqual(
            len(
                self.workspace.drawing_analysis_revisions_for_message(
                    receipt.message_id
                )
            ),
            2,
        )

    def test_external_command_id_cannot_collide_with_the_synthetic_v1_id(self) -> None:
        first = self._snapshot(parser_version="parser-v1", warning="first-pass")
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-synthetic-command-collision",
                customer_ref="customer-001",
                redacted_text="Please quote this drawing.",
                received_at=NOW,
                attachments=(self.attachment,),
                drawing_analyses=(first,),
            )
        )
        first_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[0]
        collision_command_id = f"legacy-drawing-analysis:{receipt.message_id}"

        self.workspace.settle_drawing_reanalysis(
            SettleDrawingReanalysis(
                command_id=collision_command_id,
                message_id=receipt.message_id,
                source_task_id="drawing-task-command-collision",
                source_report_id="drawing-report-command-collision",
                expected_active_revision_id=first_revision.id,
                analyses=(
                    self._snapshot(
                        parser_version="parser-v2",
                        warning="second-pass",
                    ),
                ),
                versions=self._versions(),
                recorded_at=NOW,
            )
        )

        replayed = TrialWorkspace(
            event_store=self.store,
            id_factory=SequenceIds(),
        )
        revisions = replayed.drawing_analysis_revisions_for_message(receipt.message_id)
        self.assertEqual(tuple(item.version for item in revisions), (1, 2))

    def test_event_replay_preserves_versions_and_carry_forward_audit(self) -> None:
        review = self._material_review(value="6061-T6")
        receipt = self._receive_with_review(
            source_message_id="source-replay-carry-001",
            review=review,
        )
        first_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[0]
        self.workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="choose-material-before-replay",
                message_id=receipt.message_id,
                review_item_id=review.id,
                action=DrawingReviewDecisionAction.CHOOSE,
                candidate_id="candidate-material-6061",
                decided_by="owner-001",
                decided_at=NOW,
                expected_analysis_revision_id=first_revision.id,
            )
        )
        self._settle(
            message_id=receipt.message_id,
            expected_revision_id=first_revision.id,
            review_items=(review,),
            command_id="settle-replay-carry-v2",
        )
        replayed = TrialWorkspace(
            event_store=self.store,
            id_factory=SequenceIds(),
        )

        revisions = replayed.drawing_analysis_revisions_for_message(
            receipt.message_id
        )
        carry = replayed.drawing_review_carry_forwards_for_revision(revisions[-1].id)
        decisions = replayed.drawing_review_decisions_for_message(receipt.message_id)
        self.assertEqual(tuple(item.version for item in revisions), (1, 2))
        self.assertEqual(len(carry), 1)
        self.assertEqual(carry[0].status, DrawingReviewCarryForwardStatus.INHERITED)
        self.assertEqual(decisions[0].inherited_from_decision_id, carry[0].source_decision_id)

    def test_legacy_decision_event_is_bound_to_the_synthetic_v1_revision(self) -> None:
        review = self._material_review(value="6061-T6")
        receipt = self._receive_with_review(
            source_message_id="source-legacy-decision-revision",
            review=review,
        )
        first_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[0]
        self.workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id="legacy-decision-without-revision",
                message_id=receipt.message_id,
                review_item_id=review.id,
                action=DrawingReviewDecisionAction.CHOOSE,
                candidate_id="candidate-material-6061",
                decided_by="owner-001",
                decided_at=NOW,
            )
        )
        legacy_events: list[StoredTrialEvent] = []
        for event in self.store.read_all():
            if event.kind != "drawing_review_decided":
                legacy_events.append(event)
                continue
            payload = json.loads(event.payload_json)
            payload.pop("analysis_revision_id", None)
            payload.pop("inherited_from_decision_id", None)
            legacy_events.append(
                StoredTrialEvent(
                    kind=event.kind,
                    occurred_at=event.occurred_at,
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

        restored = TrialWorkspace(
            event_store=legacy_store,
            id_factory=SequenceIds(),
        )
        restored_decision = restored.drawing_review_decisions_for_message(
            receipt.message_id
        )[0]
        self.assertEqual(restored_decision.analysis_revision_id, first_revision.id)

    def test_new_analysis_revision_invalidates_an_identical_quote_basis(self) -> None:
        first = self._snapshot(parser_version="parser-v1", warning="first-pass")
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-quote-revision-001",
                customer_ref="customer-001",
                redacted_text="Please quote this drawing.",
                received_at=NOW,
                attachments=(self.attachment,),
                drawing_analyses=(first,),
            )
        )
        self.workspace.link_inquiry(receipt.conversation_id, "inquiry-revision-001")
        first_revision = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[0]
        basis = self.workspace.record_drawing_quote_basis(
            inquiry_id="inquiry-revision-001",
            quote_version=1,
            gate=self.workspace.drawing_quote_gate(receipt.conversation_id),
            command_id="record-revision-basis-001",
            recorded_at=NOW,
        )
        self.workspace.settle_drawing_reanalysis(
            SettleDrawingReanalysis(
                command_id="settle-identical-quote-revision",
                message_id=receipt.message_id,
                source_task_id="drawing-task-identical-quote-revision",
                source_report_id="drawing-report-identical-quote-revision",
                expected_active_revision_id=first_revision.id,
                analyses=(first,),
                versions=self._versions(),
                recorded_at=NOW,
            )
        )

        with self.assertRaises(TrialQuoteBasisStale):
            self.workspace.validate_drawing_quote_basis(
                conversation_id=receipt.conversation_id,
                inquiry_id=basis.inquiry_id,
                quote_version=basis.quote_version,
                command_id="validate-stale-revision-basis",
                validated_by="owner-001",
                validated_at=NOW,
            )

    def _snapshot(
        self,
        *,
        parser_version: str,
        warning: str,
        review_items: tuple[DrawingReviewItemSnapshot, ...] = (),
    ) -> DrawingAnalysisSnapshot:
        return DrawingAnalysisSnapshot(
            attachment_id=self.attachment.id,
            attachment_sha256=self.attachment.sha256,
            disposition="analyzed",
            facts=(),
            blocker_codes=(),
            parser_version=parser_version,
            warnings=(warning,),
            pages_processed=1,
            review_items=review_items,
        )

    @staticmethod
    def _material_review(*, value: str) -> DrawingReviewItemSnapshot:
        return DrawingReviewItemSnapshot(
            id="review-material-6061",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_low_confidence",
            severity="warning",
            affected_field="material",
            candidates=(
                DrawingReviewCandidateSnapshot(
                    id="candidate-material-6061",
                    value=value,
                    confidence=0.82,
                ),
            ),
        )

    def _receive_with_review(
        self,
        *,
        source_message_id: str,
        review: DrawingReviewItemSnapshot,
    ):
        return self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id=source_message_id,
                customer_ref="customer-001",
                redacted_text="Please quote this drawing.",
                received_at=NOW,
                attachments=(self.attachment,),
                drawing_analyses=(
                    self._snapshot(
                        parser_version="parser-v1",
                        warning="first-pass",
                        review_items=(review,),
                    ),
                ),
            )
        )

    def _settle(
        self,
        *,
        message_id: str,
        expected_revision_id: str,
        review_items: tuple[DrawingReviewItemSnapshot, ...],
        command_id: str,
    ):
        return self.workspace.settle_drawing_reanalysis(
            SettleDrawingReanalysis(
                command_id=command_id,
                message_id=message_id,
                source_task_id=f"drawing-task-{command_id}",
                source_report_id=f"drawing-report-{command_id}",
                expected_active_revision_id=expected_revision_id,
                analyses=(
                    self._snapshot(
                        parser_version="parser-v2",
                        warning="reanalysis",
                        review_items=review_items,
                    ),
                ),
                versions=self._versions(),
                recorded_at=NOW,
            )
        )

    @staticmethod
    def _versions() -> DrawingAnalysisRevisionVersions:
        return DrawingAnalysisRevisionVersions(
            analyzer="analyzer-v2",
            model="vision-v2",
            prompt="prompt-v2",
            verifier="verifier-v2",
            policy="policy-v2",
        )


if __name__ == "__main__":
    unittest.main()
