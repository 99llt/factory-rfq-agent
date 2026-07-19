from __future__ import annotations

import unittest
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory

from factory_rfq.adapters.memory import InMemoryInquiryRepository
from factory_rfq.application.inquiry_module import InquiryModule
from factory_rfq.domain.model import Actor, ActorRole, ArchivedAttachmentRef
from factory_rfq.domain.risk import ManualOnlyRiskPolicy
from factory_rfq.drawing import (
    DrawingAnalysisResult,
    DrawingDisposition,
    DrawingEvidence,
    DrawingEvidenceKind,
    DrawingFact,
    DrawingFactKind,
)
from factory_rfq.drawing.analysis_module import (
    DrawingAnalysisModule,
    DrawingAnalysisWorker,
    DrawingAttachmentRole,
    DrawingPackage,
    DrawingPackageAttachment,
    DrawingTaskStatus,
    InMemoryDrawingAnalysisRepository,
    LegacyDrawingPackageProcessor,
)
from factory_rfq.files import ArchiveResult, ArchiveStatus, InMemoryAttachmentRegistry
from factory_rfq.trial.application import TrialCommandService
from factory_rfq.trial.contracts import (
    ConversationTurn as TrialConversationTurn,
)
from factory_rfq.trial.contracts import (
    DrawingAnalysisRevisionVersions,
    DrawingAnalysisSnapshot,
    DrawingEvidenceSnapshot,
    DrawingFactSnapshot,
    EvaluationVerdict,
    ReceiveCustomerMessage,
    ReplayInput,
    ResponseEvaluation,
    SettleDrawingReanalysis,
)
from factory_rfq.trial.flow import (
    ConversationReplayRunner,
    InboundMessagePolicy,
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


class ReanalysisAfterInitialDrawingStore(InMemoryTrialEventStore):
    """Inject a real V2 commit immediately after the initial analysis commit."""

    def __init__(self) -> None:
        super().__init__()
        self.after_initial_analysis: Callable[[], None] | None = None

    def append_if_revision(self, events, *, expected_revision):  # type: ignore[no-untyped-def]
        committed = super().append_if_revision(
            events,
            expected_revision=expected_revision,
        )
        callback = self.after_initial_analysis
        if (
            committed
            and callback is not None
            and any(
                event.kind
                in {
                    "drawing_analysis_recorded",
                    "drawing_analysis_revision_recorded",
                }
                for event in events
            )
        ):
            self.after_initial_analysis = None
            callback()
        return committed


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

    def test_owner_attachment_message_uses_a_report_backed_package_v1(self) -> None:
        attachment = _attachment(
            attachment_id="attachment-owner-package",
            sha256_value="e" * 64,
        )
        registry = InMemoryAttachmentRegistry(clock=self.clock)
        registry.register(
            ArchiveResult(
                id=attachment.id,
                filename=attachment.filename,
                media_type=attachment.media_type,
                size_bytes=attachment.size_bytes,
                sha256=attachment.sha256,
                storage_key=attachment.storage_key,
                status=ArchiveStatus.ACCEPTED,
            ),
            uploaded_by=Actor("owner-001", ActorRole.OWNER),
            customer_ref="trial-customer",
        )
        drawing_repository = InMemoryDrawingAnalysisRepository()
        drawing_analysis = DrawingAnalysisModule(
            repository=drawing_repository,
            clock=self.clock,
            id_factory=lambda: "drawing-task-owner-v1",
            analyzer_version="package-analysis-owner-v1",
            model_version="vision-model-owner-v1",
            prompt_version="drawing-prompt-owner-v1",
            verifier_version="drawing-verifier-owner-v1",
            policy_version="drawing-policy-owner-v1",
        )
        commands = TrialCommandService(
            workspace=self.workspace,
            inbound_policy=InboundMessagePolicy(),
            clock=self.clock,
            attachment_registry=registry,
            drawing_analysis=drawing_analysis,
        )

        conversation_id = commands.receive_message(
            command_id="owner-package-message-v1",
            actor=Actor("owner-001", ActorRole.OWNER),
            conversation_id=None,
            body="请按图报价。",
            attachment_ids=(attachment.id,),
        )

        conversation = self.workspace.view_conversation(conversation_id)
        message = conversation.messages[0]
        self.assertIsNotNone(message.pending_drawing_analysis_task_id)
        task_id = message.pending_drawing_analysis_task_id
        assert task_id is not None
        self.assertEqual(
            drawing_analysis.get_receipt(task_id).status,
            DrawingTaskStatus.QUEUED,
        )

        package_analyzer = RecordingDrawingUnderstanding(_analyzed_result(attachment))
        agent = ScriptedConversationAgent(
            [
                {"draft": "图纸正在分析中，请稍等。"},
                {"draft": "图纸分析完成。", "include_drawing_candidates": True},
            ]
        )
        trial_worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=agent,
            drawing_understanding=package_analyzer,
            drawing_analysis=drawing_analysis,
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-owner-package",
        )

        first = trial_worker.run_once()

        self.assertIsNotNone(first)
        assert first is not None
        self.assertEqual(first.status, "completed")
        self.assertTrue(agent.turns[0].drawing_processing)
        self.assertEqual(agent.turns[0].drawing_analyses, ())
        self.assertEqual(package_analyzer.requests, [])

        drawing_worker = DrawingAnalysisWorker(
            repository=drawing_repository,
            processor=LegacyDrawingPackageProcessor(package_analyzer),
            clock=self.clock,
            id_factory=lambda: "drawing-report-owner-v1",
        )
        report = drawing_worker.run_once()
        self.assertIsNotNone(report)
        assert report is not None
        self.assertEqual(len(package_analyzer.requests), 1)

        follow_up = trial_worker.run_once()

        self.assertIsNotNone(follow_up)
        assert follow_up is not None
        self.assertEqual(follow_up.status, "completed")
        self.assertEqual(len(package_analyzer.requests), 1)
        revisions = self.workspace.drawing_analysis_revisions_for_message(message.id)
        self.assertEqual(len(revisions), 1)
        revision = revisions[0]
        self.assertEqual(revision.version, 1)
        self.assertEqual(revision.source_task_id, report.task_id)
        self.assertEqual(revision.source_report_id, report.report_id)
        self.assertEqual(revision.versions.analyzer, "package-analysis-owner-v1")
        self.assertEqual(revision.versions.model, "vision-model-owner-v1")
        self.assertEqual(revision.versions.prompt, "drawing-prompt-owner-v1")
        self.assertEqual(revision.versions.verifier, "drawing-verifier-owner-v1")
        self.assertEqual(revision.versions.policy, "drawing-policy-owner-v1")
        self.assertEqual(agent.turns[1].drawing_analyses[0].facts[0].value, "6061-T6")

    def test_owner_attachment_keeps_inline_fallback_without_package_module(self) -> None:
        attachment = _attachment(
            attachment_id="attachment-owner-inline-fallback",
            sha256_value="f" * 64,
        )
        registry = InMemoryAttachmentRegistry(clock=self.clock)
        registry.register(
            ArchiveResult(
                id=attachment.id,
                filename=attachment.filename,
                media_type=attachment.media_type,
                size_bytes=attachment.size_bytes,
                sha256=attachment.sha256,
                storage_key=attachment.storage_key,
                status=ArchiveStatus.ACCEPTED,
            ),
            uploaded_by=Actor("owner-001", ActorRole.OWNER),
            customer_ref="trial-customer",
        )
        commands = TrialCommandService(
            workspace=self.workspace,
            inbound_policy=InboundMessagePolicy(),
            clock=self.clock,
            attachment_registry=registry,
        )
        conversation_id = commands.receive_message(
            command_id="owner-inline-fallback-message",
            actor=Actor("owner-001", ActorRole.OWNER),
            conversation_id=None,
            body="请按图报价。",
            attachment_ids=(attachment.id,),
        )
        message = self.workspace.view_conversation(conversation_id).messages[0]
        self.assertIsNone(message.pending_drawing_analysis_task_id)
        inline_analyzer = RecordingDrawingUnderstanding(_analyzed_result(attachment))
        worker = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=ScriptedConversationAgent(
                [{"draft": "已读取图纸。", "include_drawing_candidates": True}]
            ),
            drawing_understanding=inline_analyzer,
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-owner-inline-fallback",
        )

        processed = worker.run_once()

        self.assertIsNotNone(processed)
        self.assertEqual(len(inline_analyzer.requests), 1)
        revision = self.workspace.drawing_analysis_revisions_for_message(message.id)[0]
        self.assertEqual(revision.versions.model, "deterministic-no-model")
        self.assertIsNone(revision.source_task_id)
        self.assertIsNone(revision.source_report_id)

    def test_owner_reuploaded_drawing_freezes_a_reused_report_without_inline(self) -> None:
        original = _attachment(
            attachment_id="attachment-owner-original",
            sha256_value="9" * 64,
        )
        reuploaded = _attachment(
            attachment_id="attachment-owner-reuploaded",
            sha256_value=original.sha256,
        )
        drawing_repository = InMemoryDrawingAnalysisRepository()
        drawing_analysis = DrawingAnalysisModule(
            repository=drawing_repository,
            clock=self.clock,
            id_factory=lambda: "drawing-task-reused-owner-v1",
            analyzer_version="package-analysis-reuse-v1",
            model_version="vision-model-reuse-v1",
            prompt_version="drawing-prompt-reuse-v1",
            verifier_version="drawing-verifier-reuse-v1",
            policy_version="drawing-policy-reuse-v1",
        )
        drawing_analysis.submit(
            DrawingPackage(
                package_id="seed-reusable-owner-drawing",
                package_version=1,
                customer_ref="seed-customer",
                inquiry_id="seed-inquiry",
                inquiry_version=1,
                attachments=(
                    DrawingPackageAttachment(
                        attachment_id=original.id,
                        role=DrawingAttachmentRole.PRIMARY_DRAWING,
                        filename=original.filename,
                        media_type=original.media_type,
                        size_bytes=original.size_bytes,
                        sha256=original.sha256,
                        storage_key=original.storage_key,
                    ),
                ),
            )
        )
        package_analyzer = RecordingDrawingUnderstanding(_analyzed_result(original))
        report = DrawingAnalysisWorker(
            repository=drawing_repository,
            processor=LegacyDrawingPackageProcessor(package_analyzer),
            clock=self.clock,
            id_factory=lambda: "drawing-report-reused-owner-v1",
        ).run_once()
        self.assertIsNotNone(report)
        assert report is not None
        registry = InMemoryAttachmentRegistry(clock=self.clock)
        registry.register(
            ArchiveResult(
                id=reuploaded.id,
                filename=reuploaded.filename,
                media_type=reuploaded.media_type,
                size_bytes=reuploaded.size_bytes,
                sha256=reuploaded.sha256,
                storage_key=reuploaded.storage_key,
                status=ArchiveStatus.ACCEPTED,
            ),
            uploaded_by=Actor("owner-001", ActorRole.OWNER),
            customer_ref="trial-customer",
        )
        commands = TrialCommandService(
            workspace=self.workspace,
            inbound_policy=InboundMessagePolicy(),
            clock=self.clock,
            attachment_registry=registry,
            drawing_analysis=drawing_analysis,
        )

        conversation_id = commands.receive_message(
            command_id="owner-reuploaded-message",
            actor=Actor("owner-001", ActorRole.OWNER),
            conversation_id=None,
            body="这是同一份图纸，请继续报价。",
            attachment_ids=(reuploaded.id,),
        )

        message = self.workspace.view_conversation(conversation_id).messages[0]
        self.assertIsNone(message.pending_drawing_analysis_task_id)
        revisions = self.workspace.drawing_analysis_revisions_for_message(message.id)
        self.assertEqual(len(revisions), 1)
        self.assertEqual(revisions[0].source_task_id, report.task_id)
        self.assertEqual(revisions[0].source_report_id, report.report_id)
        self.assertEqual(revisions[0].analyses[0].attachment_id, reuploaded.id)
        self.assertEqual(
            revisions[0].versions,
            DrawingAnalysisRevisionVersions(
                analyzer="package-analysis-reuse-v1",
                model="vision-model-reuse-v1",
                prompt="drawing-prompt-reuse-v1",
                verifier="drawing-verifier-reuse-v1",
                policy="drawing-policy-reuse-v1",
            ),
        )
        inline_analyzer = RecordingDrawingUnderstanding(_analyzed_result(reuploaded))
        processed = TrialWorker(
            workspace=self.workspace,
            inquiries=self.inquiries,
            agent=ScriptedConversationAgent(
                [{"draft": "已复用图纸分析。", "include_drawing_candidates": True}]
            ),
            drawing_understanding=inline_analyzer,
            drawing_analysis=drawing_analysis,
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-owner-reused-report",
        ).run_once()
        self.assertIsNotNone(processed)
        self.assertEqual(inline_analyzer.requests, [])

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
                versions=DrawingAnalysisRevisionVersions(
                    analyzer="fixture-inline-v1",
                    model="deterministic-no-model",
                    prompt="not-applicable-inline-analysis",
                    verifier="fixture-verifier-v1",
                    policy="fixture-policy-v1",
                ),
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
        revisions = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )
        self.assertEqual(len(revisions), 1)
        self.assertEqual(revisions[0].version, 1)
        self.assertIsNone(revisions[0].supersedes_revision_id)
        self.assertEqual(
            revisions[0].versions.analyzer,
            "inline-drawing-understanding-v1",
        )
        self.assertEqual(revisions[0].versions.model, "deterministic-no-model")
        self.assertEqual(
            revisions[0].versions.prompt,
            "not-applicable-inline-analysis",
        )
        self.assertEqual(
            revisions[0].versions.verifier,
            "drawing-snapshot-contract-v3",
        )
        self.assertIsNone(revisions[0].source_task_id)
        self.assertIsNone(revisions[0].source_report_id)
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

    def test_agent_context_and_frozen_revision_come_from_one_atomic_package(self) -> None:
        store = ReanalysisAfterInitialDrawingStore()
        workspace = TrialWorkspace(event_store=store, id_factory=self.ids)
        attachment = _attachment()
        receipt = workspace.receive_customer_message(
            _receive(
                self.clock,
                attachment=attachment,
                source_message_id="source-atomic-drawing-package",
            )
        )
        second = DrawingAnalysisSnapshot(
            attachment_id=attachment.id,
            attachment_sha256=attachment.sha256,
            disposition="analyzed",
            facts=(
                DrawingFactSnapshot(
                    kind="material",
                    value="7075-T6",
                    confidence=0.99,
                    evidence_ref=f"drawing:{attachment.sha256}:page:1:line:9",
                    requires_owner_confirmation=False,
                ),
            ),
            blocker_codes=(),
            parser_version="fixture-v2",
        )

        def activate_second_revision() -> None:
            first_revision = workspace.drawing_analysis_revisions_for_message(
                receipt.message_id
            )[-1]
            workspace.settle_drawing_reanalysis(
                SettleDrawingReanalysis(
                    command_id="settle-atomic-drawing-v2",
                    message_id=receipt.message_id,
                    source_task_id="drawing-task-atomic-v2",
                    source_report_id="drawing-report-atomic-v2",
                    expected_active_revision_id=first_revision.id,
                    analyses=(second,),
                    versions=DrawingAnalysisRevisionVersions(
                        analyzer="analyzer-v2",
                        model="vision-v2",
                        prompt="prompt-v2",
                        verifier="verifier-v2",
                        policy="policy-v2",
                    ),
                    recorded_at=self.clock(),
                )
            )

        store.after_initial_analysis = activate_second_revision
        agent = ScriptedConversationAgent(
            [{"questions": (), "draft": "Drawing checked."}]
        )
        worker = TrialWorker(
            workspace=workspace,
            inquiries=self.inquiries,
            agent=agent,
            drawing_understanding=RecordingDrawingUnderstanding(
                _analyzed_result(attachment)
            ),
            clock=self.clock,
            versions=self.versions,
            worker_id="worker-atomic-drawing-package",
        )

        processed = worker.run_once()

        self.assertIsNotNone(processed)
        assert processed is not None
        active_revision = workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[-1]
        frozen = workspace.frozen_drawing_input_for_run(processed.run_id)
        self.assertIsNotNone(frozen)
        assert frozen is not None
        self.assertEqual(active_revision.version, 2)
        self.assertEqual(frozen.analysis_revision_id, active_revision.id)
        self.assertEqual(
            tuple(
                fact.value
                for drawing in agent.turns[0].drawing_analyses
                for fact in drawing.facts
            ),
            ("7075-T6",),
        )
        completed_nodes = tuple(
            node
            for node in workspace.view_run(processed.run_id).nodes
            if node.name == "drawing_analysis_completed"
        )
        self.assertEqual(len(completed_nodes), 1)
        self.assertIn(
            f"drawing:{attachment.sha256}:page:1:line:9",
            completed_nodes[0].evidence_refs,
        )
        self.assertNotIn(
            _analyzed_result(attachment).facts[0].evidence.ref,
            completed_nodes[0].evidence_refs,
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
