from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from factory_rfq.adapters.memory import InMemoryInquiryRepository
from factory_rfq.application.inquiry_module import InquiryModule
from factory_rfq.domain.model import ArchivedAttachmentRef
from factory_rfq.domain.risk import ManualOnlyRiskPolicy
from factory_rfq.drawing import (
    DrawingAnalysisResult,
    DrawingDisposition,
    DrawingEvidence,
    DrawingEvidenceKind,
    DrawingFact,
    DrawingFactKind,
)
from factory_rfq.trial.contracts import (
    ConversationTurn as TrialConversationTurn,
)
from factory_rfq.trial.contracts import (
    DrawingAnalysisSnapshot,
    DrawingEvidenceSnapshot,
    DrawingFactSnapshot,
    EvaluationVerdict,
    ReceiveCustomerMessage,
    ReplayInput,
    ResponseEvaluation,
)
from factory_rfq.trial.flow import (
    ConversationReplayRunner,
    TrialWorker,
    TrialWorkerVersions,
)
from factory_rfq.trial.jsonl import JsonlTrialEventStore
from factory_rfq.trial.memory import InMemoryTrialEventStore
from factory_rfq.trial.workspace import TrialIdempotencyConflict, TrialWorkspace
from tests.test_trial_flow import (
    ExplodingAgent,
    MutableClock,
    ScriptedConversationAgent,
    SequenceIds,
)


class RecordingDrawingUnderstanding:
    def __init__(self, result: DrawingAnalysisResult) -> None:
        self.result = result
        self.requests = []

    def analyze(self, request):  # type: ignore[no-untyped-def]
        self.requests.append(request)
        return self.result


class TrialDrawingFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = MutableClock()
        self.ids = SequenceIds()
        self.workspace = TrialWorkspace(
            event_store=InMemoryTrialEventStore(),
            id_factory=self.ids,
        )
        self.inquiries = InquiryModule(
            repository=InMemoryInquiryRepository(),
            clock=self.clock,
            id_factory=self.ids,
            owner_actor_id="owner-001",
            quote_delivery_actor_id="trial-quote-delivery",
            risk_policy=ManualOnlyRiskPolicy(),
        )
        self.versions = TrialWorkerVersions(
            model="deepseek-v4-pro",
            prompt="prompt-v1",
            skills=("intake-v1",),
            rules="rules-v1",
            code="test-code",
        )

    def test_snapshot_rejects_evidence_from_another_attachment_identity(self) -> None:
        digest = "a" * 64
        evidence_ref = f"drawing:{digest}:page:1:line:1"
        with self.assertRaises(ValueError):
            DrawingAnalysisSnapshot(
                attachment_id="attachment-expected",
                attachment_sha256=digest,
                disposition="analyzed",
                facts=(
                    DrawingFactSnapshot(
                        kind="material",
                        value="6061-T6",
                        confidence=0.98,
                        evidence_ref=evidence_ref,
                        evidence=DrawingEvidenceSnapshot(
                            attachment_id="attachment-other",
                            attachment_sha256=digest,
                            ref=evidence_ref,
                            page=1,
                            line=1,
                            kind="pdf_text",
                            excerpt="MATERIAL: 6061-T6",
                        ),
                    ),
                ),
                blocker_codes=(),
                parser_version="fixture-v1",
            )

    def test_customer_message_attachments_survive_memory_and_jsonl_replay(self) -> None:
        attachment = _attachment()

        memory_store = InMemoryTrialEventStore()
        memory_workspace = TrialWorkspace(event_store=memory_store, id_factory=SequenceIds())
        memory_receipt = memory_workspace.receive_customer_message(
            _receive(self.clock, attachment=attachment, source_message_id="source-memory")
        )
        memory_reloaded = TrialWorkspace(event_store=memory_store, id_factory=SequenceIds())
        memory_message = memory_reloaded.view_conversation(
            memory_receipt.conversation_id
        ).messages[0]
        self.assertEqual(memory_message.attachments, (attachment,))

        with TemporaryDirectory() as directory:
            path = Path(directory) / "trial-events.jsonl"
            jsonl_workspace = TrialWorkspace(
                event_store=JsonlTrialEventStore(path),
                id_factory=SequenceIds(),
            )
            jsonl_receipt = jsonl_workspace.receive_customer_message(
                _receive(self.clock, attachment=attachment, source_message_id="source-jsonl")
            )
            jsonl_reloaded = TrialWorkspace(
                event_store=JsonlTrialEventStore(path),
                id_factory=SequenceIds(),
            )
            jsonl_message = jsonl_reloaded.view_conversation(
                jsonl_receipt.conversation_id
            ).messages[0]
            self.assertEqual(jsonl_message.attachments, (attachment,))
            snapshot = DrawingAnalysisSnapshot(
                attachment_id=attachment.id,
                attachment_sha256=attachment.sha256,
                disposition="analyzed",
                facts=(
                    DrawingFactSnapshot(
                        kind="material",
                        value="6061-T6",
                        confidence=0.98,
                        evidence_ref=f"drawing:{attachment.sha256}:page:1:line:3",
                        evidence=DrawingEvidenceSnapshot(
                            attachment_id=attachment.id,
                            attachment_sha256=attachment.sha256,
                            ref=f"drawing:{attachment.sha256}:page:1:line:3",
                            page=1,
                            line=3,
                            kind="ocr_text",
                            excerpt="材料：6061-T6",
                            normalized_bbox=(0.1, 0.2, 0.3, 0.04),
                        ),
                    ),
                ),
                blocker_codes=(),
                parser_version="fixture-v1",
                warnings=("ocr_text_requires_owner_confirmation",),
                pages_processed=2,
            )
            jsonl_workspace.record_drawing_analysis(
                message_id=jsonl_receipt.message_id,
                analysis=snapshot,
                recorded_at=self.clock(),
            )
            reloaded_after_analysis = TrialWorkspace(
                event_store=JsonlTrialEventStore(path),
                id_factory=SequenceIds(),
            )
            self.assertEqual(
                reloaded_after_analysis.drawing_analyses_for_message(
                    jsonl_receipt.message_id
                ),
                (snapshot,),
            )

    def test_same_source_message_with_different_attachments_is_an_idempotency_conflict(
        self,
    ) -> None:
        original = _attachment(attachment_id="attachment-001", sha256_value="a" * 64)
        different = _attachment(attachment_id="attachment-002", sha256_value="b" * 64)
        command = _receive(
            self.clock,
            attachment=original,
            source_message_id="source-idempotent",
        )
        receipt = self.workspace.receive_customer_message(command)

        duplicate = self.workspace.receive_customer_message(command)
        self.assertEqual(duplicate, receipt)
        with self.assertRaises(TrialIdempotencyConflict):
            self.workspace.receive_customer_message(
                _receive(
                    self.clock,
                    attachment=different,
                    source_message_id="source-idempotent",
                )
            )

    def test_worker_analyzes_drawing_before_agent_and_preserves_evidence_in_the_run(
        self,
    ) -> None:
        attachment = _attachment()
        receipt = self.workspace.receive_customer_message(
            _receive(self.clock, attachment=attachment, source_message_id="source-drawing")
        )
        analysis = _analyzed_result(attachment)
        drawing_understanding = RecordingDrawingUnderstanding(analysis)
        agent = ScriptedConversationAgent(
            [
                {
                    "include_drawing_candidates": True,
                    "questions": ("Please confirm quantity.",),
                    "draft": "Please confirm quantity.",
                }
            ]
        )
        worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=agent,
            drawing_understanding=drawing_understanding,
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-drawing",
        )

        processed = worker.run_once()

        self.assertIsNotNone(processed)
        assert processed is not None
        self.assertEqual(processed.status, "completed")
        conversation = self.workspace.view_conversation(receipt.conversation_id)
        assert conversation.inquiry_id is not None
        inquiry = self.inquiries.get(conversation.inquiry_id)
        self.assertEqual(inquiry.attachments, (attachment,))

        self.assertEqual(len(drawing_understanding.requests), 1)
        request = drawing_understanding.requests[0]
        self.assertEqual(request.attachment_id, attachment.id)
        self.assertEqual(request.sha256, attachment.sha256)
        self.assertEqual(request.inquiry_id, inquiry.id)
        self.assertEqual(request.inquiry_version, inquiry.version)
        turn_context = agent.turns[0].drawing_analyses[0]
        self.assertEqual(turn_context.attachment_id, attachment.id)
        self.assertEqual(turn_context.attachment_sha256, attachment.sha256)
        self.assertEqual(turn_context.disposition, "analyzed")
        self.assertEqual(turn_context.facts[0].value, "6061-T6")
        self.assertEqual(turn_context.facts[0].requirement_field.value, "material")
        self.assertEqual(turn_context.facts[0].evidence_ref, analysis.facts[0].evidence.ref)

        run = self.workspace.view_run(processed.run_id)
        node_names = [node.name for node in run.nodes]
        self.assertIn("drawing_analysis_completed", node_names)
        self.assertLess(
            node_names.index("drawing_analysis_completed"),
            node_names.index("model_completed"),
        )
        drawing_node = next(
            node for node in run.nodes if node.name == "drawing_analysis_completed"
        )
        output = dict(drawing_node.output_summary)
        self.assertEqual(output["fact_count"], "1")
        self.assertEqual(output["review_item_count"], "0")
        self.assertEqual(output["blocker_count"], "0")
        self.assertNotIn("6061-T6", repr(drawing_node.output_summary))
        self.assertIn(analysis.facts[0].evidence.ref, drawing_node.evidence_refs)
        material = next(
            requirement
            for requirement in conversation.requirements
            if requirement.field == "material"
        )
        self.assertEqual(material.history[0].evidence_ref, analysis.facts[0].evidence.ref)

        snapshots = self.workspace.drawing_analyses_for_message(receipt.message_id)
        self.assertEqual(len(snapshots), 1)
        self.assertEqual(snapshots[0].warnings, analysis.warnings)
        self.assertEqual(snapshots[0].pages_processed, 2)
        self.assertEqual(
            snapshots[0].facts[0].evidence.normalized_bbox,  # type: ignore[union-attr]
            (0.1, 0.2, 0.3, 0.04),
        )
        self.assertEqual(
            snapshots[0].facts[0].evidence.excerpt,  # type: ignore[union-attr]
            "材料：6061-T6",
        )
        replay_agent = ScriptedConversationAgent(
            [
                {
                    "questions": ("Please confirm quantity.",),
                    "draft": "Please confirm quantity.",
                }
            ]
        )
        ConversationReplayRunner(agent=replay_agent, clock=self.clock).run(
            ReplayInput(
                conversation_id=receipt.conversation_id,
                target_response_id="response-target",
                turns=(
                    TrialConversationTurn(
                        customer_message_id=receipt.message_id,
                        customer_text="Please quote the attached drawing.",
                        customer_received_at=self.clock(),
                        agent_response_id=None,
                        agent_response_text=None,
                        agent_action=None,
                    ),
                ),
                requirements=(),
                reference_evaluation=ResponseEvaluation(
                    id="evaluation-target",
                    response_id="response-target",
                    verdict=EvaluationVerdict.CORRECT,
                    expected_action=None,
                    expected_fields=(),
                    expected_candidates=(),
                    issue_tags=(),
                    note="",
                    evaluated_at=self.clock(),
                ),
                drawing_analyses=snapshots,
            )
        )
        self.assertEqual(
            replay_agent.turns[0].drawing_analyses[0].attachment_sha256,
            attachment.sha256,
        )

    def test_follow_up_drawing_is_appended_to_the_authoritative_inquiry(self) -> None:
        first = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-first-text",
                customer_ref="trial-customer",
                redacted_text="Please quote a machined part.",
                received_at=self.clock(),
            )
        )
        attachment = _attachment()
        agent = ScriptedConversationAgent(
            [
                {"questions": ("Please attach a drawing.",), "draft": "Please attach it."},
                {"questions": ("Please confirm quantity.",), "draft": "Please confirm it."},
            ]
        )
        drawing_understanding = RecordingDrawingUnderstanding(_analyzed_result(attachment))
        worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=agent,
            drawing_understanding=drawing_understanding,
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-follow-up-drawing",
        )
        self.assertEqual(worker.run_once().status, "completed")  # type: ignore[union-attr]
        follow_up = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-follow-up-drawing",
                customer_ref="trial-customer",
                redacted_text="Here is the drawing.",
                received_at=self.clock(),
                attachments=(attachment,),
            )
        )
        self.assertEqual(follow_up.conversation_id, first.conversation_id)

        self.assertEqual(worker.run_once().status, "completed")  # type: ignore[union-attr]

        conversation = self.workspace.view_conversation(first.conversation_id)
        assert conversation.inquiry_id is not None
        self.assertEqual(self.inquiries.get(conversation.inquiry_id).attachments, (attachment,))

    def test_retry_after_follow_up_drawing_append_reuses_authoritative_attachment(self) -> None:
        first = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-retry-first",
                customer_ref="trial-customer",
                redacted_text="Please quote a machined part.",
                received_at=self.clock(),
            )
        )
        initial_worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=ScriptedConversationAgent(
                [{"questions": ("Please attach it.",), "draft": "Please attach it."}]
            ),
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-retry-initial",
        )
        self.assertEqual(initial_worker.run_once().status, "completed")  # type: ignore[union-attr]

        attachment = _attachment()
        follow_up = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-retry-drawing",
                customer_ref="trial-customer",
                redacted_text="Here is the drawing.",
                received_at=self.clock(),
                attachments=(attachment,),
            )
        )
        failing_worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=ExplodingAgent(),
            drawing_understanding=RecordingDrawingUnderstanding(
                _analyzed_result(attachment)
            ),
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-retry-failing",
        )
        self.assertEqual(failing_worker.run_once().status, "failed")  # type: ignore[union-attr]
        assert follow_up.work_item_id is not None
        self.workspace.retry_work(follow_up.work_item_id, requested_at=self.clock())

        retry_worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=ScriptedConversationAgent(
                [{"include_drawing_candidates": True, "questions": (), "draft": "Received."}]
            ),
            drawing_understanding=RecordingDrawingUnderstanding(
                _analyzed_result(attachment)
            ),
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-retry-success",
        )

        retried = retry_worker.run_once()

        self.assertIsNotNone(retried)
        assert retried is not None
        self.assertEqual(retried.status, "completed")
        conversation = self.workspace.view_conversation(first.conversation_id)
        assert conversation.inquiry_id is not None
        self.assertEqual(self.inquiries.get(conversation.inquiry_id).attachments, (attachment,))

    def test_unsupported_drawing_reaches_agent_as_owner_review_context_without_failing(
        self,
    ) -> None:
        attachment = _attachment(
            filename="native-part.step",
            media_type="application/step",
        )
        receipt = self.workspace.receive_customer_message(
            _receive(self.clock, attachment=attachment, source_message_id="source-step")
        )
        analysis = DrawingAnalysisResult(
            attachment_id=attachment.id,
            attachment_sha256=attachment.sha256,
            disposition=DrawingDisposition.UNSUPPORTED,
            facts=(),
            blocker_codes=("unsupported_drawing_format",),
            warnings=(),
            parser_version="archive-only-v1",
        )
        drawing_understanding = RecordingDrawingUnderstanding(analysis)
        agent = ScriptedConversationAgent(
            [
                {
                    "questions": ("Please provide a PDF drawing.",),
                    "draft": "Please provide a PDF drawing.",
                }
            ]
        )
        worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=agent,
            drawing_understanding=drawing_understanding,
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-drawing",
        )

        processed = worker.run_once()

        self.assertIsNotNone(processed)
        assert processed is not None
        self.assertEqual(processed.status, "completed")
        turn_analysis = agent.turns[0].drawing_analyses[0]
        self.assertTrue(turn_analysis.requires_owner_review)
        self.assertEqual(turn_analysis.blocker_codes, ("unsupported_drawing_format",))
        run = self.workspace.view_run(processed.run_id)
        self.assertNotIn("worker_failed", [node.name for node in run.nodes])
        drawing_node = next(
            node for node in run.nodes if node.name == "drawing_analysis_completed"
        )
        self.assertEqual(dict(drawing_node.output_summary)["blocker_count"], "1")
        self.assertEqual(
            self.workspace.view_conversation(receipt.conversation_id).messages[0].attachments,
            (attachment,),
        )


def _receive(
    clock: MutableClock,
    *,
    attachment: ArchivedAttachmentRef,
    source_message_id: str,
) -> ReceiveCustomerMessage:
    return ReceiveCustomerMessage(
        source_message_id=source_message_id,
        customer_ref="trial-customer",
        redacted_text="Please quote the attached drawing.",
        received_at=clock(),
        attachments=(attachment,),
    )


def _attachment(
    *,
    attachment_id: str = "attachment-001",
    filename: str = "BRKT-042.pdf",
    media_type: str = "application/pdf",
    sha256_value: str = "a" * 64,
) -> ArchivedAttachmentRef:
    return ArchivedAttachmentRef(
        id=attachment_id,
        filename=filename,
        media_type=media_type,
        size_bytes=1_024,
        sha256=sha256_value,
        storage_key=f"accepted/{attachment_id}",
    )


def _analyzed_result(attachment: ArchivedAttachmentRef) -> DrawingAnalysisResult:
    evidence = DrawingEvidence(
        attachment_id=attachment.id,
        attachment_sha256=attachment.sha256,
        page=1,
        text="材料：6061-T6",
        kind=DrawingEvidenceKind.PDF_TEXT,
        line=3,
        normalized_bbox=(0.1, 0.2, 0.3, 0.04),
    )
    return DrawingAnalysisResult(
        attachment_id=attachment.id,
        attachment_sha256=attachment.sha256,
        disposition=DrawingDisposition.ANALYZED,
        facts=(
            DrawingFact(
                kind=DrawingFactKind.MATERIAL,
                value="6061-T6",
                confidence=0.99,
                evidence=evidence,
                requires_owner_confirmation=False,
            ),
        ),
        blocker_codes=(),
        warnings=("graphical_geometry_not_interpreted",),
        parser_version="fixture-pdf-v1",
        pages_processed=2,
    )


if __name__ == "__main__":
    unittest.main()
