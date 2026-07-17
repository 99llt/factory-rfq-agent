"""Adapter from the anonymous demo boundary into the observable trial workflow."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import BinaryIO, Literal

from factory_rfq.demo.drawing import DemoAttachment
from factory_rfq.domain.model import Actor, ActorRole, ArchivedAttachmentRef
from factory_rfq.drawing.analysis_module import (
    DrawingAnalysisModule,
    DrawingAnalysisReceipt,
    DrawingAnalysisReport,
    DrawingAnalysisSummary,
    DrawingAttachmentRole,
    DrawingIssueSeverity,
    DrawingPackage,
    DrawingPackageAttachment,
    DrawingTaskStatus,
    DrawingTechnicalStatus,
)
from factory_rfq.files import ArchiveStatus, AttachmentRegistry, FileArchive
from factory_rfq.trial.contracts import (
    AgentRunStatus,
    AgentRunView,
    ConversationView,
    DrawingAnalysisSnapshot,
    DrawingEvidenceSnapshot,
    DrawingFactSnapshot,
    EvaluationVerdict,
    InboundChannel,
    MessageReceipt,
    MessageSafety,
    ReceiveCustomerMessage,
    ResponseEvaluationInput,
)
from factory_rfq.trial.workspace import TrialIdempotencyConflict, TrialWorkspace


class DemoChannelError(RuntimeError):
    """Safe failure at the public demo-to-trial boundary."""


class DemoChannelConflict(DemoChannelError):
    """One client message id was reused with different content."""


@dataclass(frozen=True, slots=True)
class DemoChannelView:
    conversation: ConversationView
    runs: tuple[AgentRunView, ...]
    latest_message_id: str
    processing_status: Literal["pending", "running", "completed", "failed"]


@dataclass(frozen=True, slots=True)
class DemoDrawingTaskView:
    receipt: DrawingAnalysisReceipt
    summary: DrawingAnalysisSummary | None = None
    report: DrawingAnalysisReport | None = None


class WorkspaceDemoChannel:
    """Queues demo messages without granting the public process owner authority."""

    def __init__(
        self,
        *,
        workspace: TrialWorkspace,
        clock: Callable[[], datetime],
        file_archive: FileArchive | None = None,
        attachment_registry: AttachmentRegistry | None = None,
        drawing_analysis: DrawingAnalysisModule | None = None,
    ) -> None:
        if (file_archive is None) is not (attachment_registry is None):
            raise ValueError("Demo channel archive and registry must be configured together.")
        self._workspace = workspace
        self._clock = clock
        self._file_archive = file_archive
        self._attachment_registry = attachment_registry
        self._drawing_analysis = drawing_analysis

    def submit_drawing_analysis(
        self,
        *,
        session_id: str,
        client_analysis_id: str,
        attachments: tuple[tuple[DemoAttachment, DrawingAttachmentRole], ...],
        open_attachment: Callable[[str], AbstractContextManager[BinaryIO]],
    ) -> DemoDrawingTaskView:
        if self._drawing_analysis is None:
            raise DemoChannelError("图纸视觉分析服务暂不可用，请稍后重试。")
        normalized_client_id = client_analysis_id.strip()
        if not normalized_client_id or len(normalized_client_id) > 200:
            raise DemoChannelError("client_analysis_id must contain 1 to 200 characters.")
        if not attachments:
            raise DemoChannelError("请至少上传一份主图。")
        demo_attachments = tuple(item for item, _ in attachments)
        archived = self._archive_attachments(
            demo_attachments,
            customer_ref=self.customer_ref(session_id),
            open_attachment=open_attachment,
        )
        try:
            package = DrawingPackage(
                package_id=f"web-demo:{session_id}:{normalized_client_id}",
                package_version=1,
                customer_ref=self.customer_ref(session_id),
                inquiry_id=f"web-demo:{session_id}",
                inquiry_version=1,
                attachments=tuple(
                    DrawingPackageAttachment(
                        attachment_id=reference.id,
                        role=role,
                        filename=reference.filename,
                        media_type=reference.media_type,
                        size_bytes=reference.size_bytes,
                        sha256=reference.sha256,
                        storage_key=reference.storage_key,
                    )
                    for reference, (_, role) in zip(
                        archived,
                        attachments,
                        strict=True,
                    )
                ),
                cloud_processing_allowed=True,
            )
        except ValueError as error:
            raise DemoChannelError(str(error)) from error
        return self._drawing_task_view(self._drawing_analysis.submit(package))

    def view_drawing_analysis(self, task_id: str) -> DemoDrawingTaskView:
        if self._drawing_analysis is None:
            raise DemoChannelError("图纸视觉分析服务暂不可用，请稍后重试。")
        return self._drawing_task_view(self._drawing_analysis.get_receipt(task_id))

    def enqueue(
        self,
        *,
        session_id: str,
        client_message_id: str,
        redacted_text: str,
        safety: MessageSafety,
        attachments: tuple[DemoAttachment, ...] = (),
        open_attachment: Callable[[str], AbstractContextManager[BinaryIO]] | None = None,
        drawing_analysis_task_id: str | None = None,
    ) -> MessageReceipt:
        normalized_client_id = client_message_id.strip()
        if not normalized_client_id or len(normalized_client_id) > 200:
            raise DemoChannelError("client_message_id must contain 1 to 200 characters.")
        customer_ref = self.customer_ref(session_id)
        archived = self._archive_attachments(
            attachments,
            customer_ref=customer_ref,
            open_attachment=open_attachment,
        )
        drawing_analyses: tuple[DrawingAnalysisSnapshot, ...] = ()
        if archived:
            if drawing_analysis_task_id is None:
                raise DemoChannelError("请先完成图纸视觉分析。")
            task = self.view_drawing_analysis(drawing_analysis_task_id)
            if task.receipt.status is not DrawingTaskStatus.SUCCEEDED or task.report is None:
                raise DemoChannelError("图纸视觉分析尚未完成。")
            report_ids = tuple(item.attachment_id for item in task.report.attachments)
            archived_ids = tuple(item.id for item in archived)
            if set(report_ids) != set(archived_ids):
                raise DemoChannelError("图纸分析结果与本次附件不匹配。")
            drawing_analyses = _drawing_snapshots(task.report, archived)
        elif drawing_analysis_task_id is not None:
            raise DemoChannelError("无附件消息不能绑定图纸分析结果。")
        try:
            return self._workspace.receive_customer_message(
                ReceiveCustomerMessage(
                    source_message_id=(
                        f"web-demo:{session_id}:{normalized_client_id}"
                    ),
                    customer_ref=customer_ref,
                    redacted_text=redacted_text,
                    received_at=self._clock(),
                    safety=safety,
                    attachments=archived,
                    drawing_analyses=drawing_analyses,
                    channel=InboundChannel.CUSTOMER_DEMO,
                )
            )
        except TrialIdempotencyConflict as error:
            raise DemoChannelConflict(
                "同一个客户消息编号不能用于不同内容，请刷新后重试。"
            ) from error

    def view(self, *, conversation_id: str, latest_message_id: str) -> DemoChannelView:
        conversation = self._workspace.view_conversation(conversation_id)
        if conversation.channel is not InboundChannel.CUSTOMER_DEMO:
            raise DemoChannelError("The linked conversation is not a customer demo.")
        message = next(
            (item for item in conversation.messages if item.id == latest_message_id),
            None,
        )
        if message is None:
            raise DemoChannelError("The linked demo message no longer exists.")
        runs = tuple(
            self._workspace.view_run(run.id)
            for run in self._workspace.list_runs()
            if run.conversation_id == conversation.id
        )
        response = next(
            (item for item in conversation.responses if item.message_id == message.id),
            None,
        )
        run = next((item for item in runs if item.run.message_id == message.id), None)
        if response is not None or not message.accepted_for_processing:
            processing_status: Literal["pending", "running", "completed", "failed"] = (
                "completed"
            )
        elif run is None:
            processing_status = "pending"
        elif run.run.status is AgentRunStatus.FAILED:
            processing_status = "failed"
        else:
            processing_status = "running"
        return DemoChannelView(
            conversation=conversation,
            runs=runs,
            latest_message_id=message.id,
            processing_status=processing_status,
        )

    def evaluate(
        self,
        *,
        conversation_id: str,
        run_id: str,
        verdict: str,
        note: str,
    ) -> None:
        conversation = self._workspace.view_conversation(conversation_id)
        response = next(
            (item for item in conversation.responses if item.run_id == run_id),
            None,
        )
        if response is None:
            raise DemoChannelError("Agent reply was not found in this demo session.")
        self._workspace.evaluate_response(
            ResponseEvaluationInput(
                command_id=f"web-demo-feedback:{conversation_id}:{run_id}:{verdict}",
                response_id=response.id,
                verdict=EvaluationVerdict(verdict),
                expected_action=None,
                expected_fields=(),
                expected_candidates=(),
                issue_tags=("demo_tester_feedback",),
                note=note.strip(),
                evaluated_at=self._clock(),
            ),
        )

    @staticmethod
    def customer_ref(session_id: str) -> str:
        return f"demo-test:{session_id}"

    def _archive_attachments(
        self,
        attachments: tuple[DemoAttachment, ...],
        *,
        customer_ref: str,
        open_attachment: Callable[[str], AbstractContextManager[BinaryIO]] | None,
    ) -> tuple[ArchivedAttachmentRef, ...]:
        if not attachments:
            return ()
        if (
            self._file_archive is None
            or self._attachment_registry is None
            or open_attachment is None
        ):
            raise DemoChannelError("正式附件归档暂不可用，请移除图纸后重试。")
        actor = Actor(id=customer_ref, role=ActorRole.CUSTOMER)
        resolved: list[ArchivedAttachmentRef] = []
        for attachment in attachments:
            if attachment.authoritative_ref is None:
                with open_attachment(attachment.storage_key) as stream:
                    archived = self._file_archive.archive(
                        stream,
                        declared_sha256=attachment.sha256,
                        filename=attachment.filename,
                        media_type=attachment.media_type,
                    )
                registered = self._attachment_registry.register(
                    archived,
                    uploaded_by=actor,
                    customer_ref=customer_ref,
                )
                if registered.status is not ArchiveStatus.ACCEPTED:
                    raise DemoChannelError("图纸未通过正式归档检查，无法进入询单。")
                attachment.authoritative_ref = registered.canonical_reference()
            resolved.append(attachment.authoritative_ref)
        return tuple(resolved)

    def _drawing_task_view(
        self,
        receipt: DrawingAnalysisReceipt,
    ) -> DemoDrawingTaskView:
        if self._drawing_analysis is None:
            raise DemoChannelError("图纸视觉分析服务暂不可用，请稍后重试。")
        if receipt.status is not DrawingTaskStatus.SUCCEEDED:
            return DemoDrawingTaskView(receipt=receipt)
        return DemoDrawingTaskView(
            receipt=receipt,
            summary=self._drawing_analysis.get_summary(receipt.task_id),
            report=self._drawing_analysis.get_report(receipt.task_id),
        )


def _drawing_snapshots(
    report: DrawingAnalysisReport,
    attachments: tuple[ArchivedAttachmentRef, ...],
) -> tuple[DrawingAnalysisSnapshot, ...]:
    attachments_by_id = {item.id: item for item in attachments}
    primary_id = next(
        item.attachment_id
        for item in report.attachments
        if item.role is DrawingAttachmentRole.PRIMARY_DRAWING
    )
    snapshots: list[DrawingAnalysisSnapshot] = []
    for attachment_result in report.attachments:
        attachment = attachments_by_id[attachment_result.attachment_id]
        facts: list[DrawingFactSnapshot] = []
        for fact in report.facts:
            if fact.technical_status is not DrawingTechnicalStatus.VERIFIED:
                continue
            evidence = next(
                (
                    item
                    for item in fact.evidence
                    if item.attachment_id == attachment_result.attachment_id
                ),
                None,
            )
            if evidence is None:
                continue
            facts.append(
                DrawingFactSnapshot(
                    kind=fact.kind.value,
                    value=fact.value,
                    confidence=fact.confidence,
                    evidence_ref=evidence.ref,
                    requires_owner_confirmation=True,
                    evidence=DrawingEvidenceSnapshot(
                        attachment_id=evidence.attachment_id,
                        attachment_sha256=evidence.attachment_sha256,
                        ref=evidence.ref,
                        page=evidence.page,
                        line=evidence.line,
                        kind=evidence.kind.value,
                        excerpt=evidence.text[:500],
                        normalized_bbox=evidence.normalized_bbox,
                    ),
                )
            )
        relevant_issues = tuple(
            issue
            for issue in report.issues
            if issue.attachment_id == attachment_result.attachment_id
            or (issue.attachment_id is None and attachment.id == primary_id)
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
                        "drawing_technical_status_"
                        f"{attachment_result.technical_status.value}",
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
            )
        )
    return tuple(snapshots)
