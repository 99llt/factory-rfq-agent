"""Adapter from the anonymous demo boundary into the observable trial workflow."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import BinaryIO, Literal

from factory_rfq.demo.drawing import DemoAttachment
from factory_rfq.domain.model import Actor, ActorRole, ArchivedAttachmentRef
from factory_rfq.files import ArchiveStatus, AttachmentRegistry, FileArchive
from factory_rfq.trial.contracts import (
    AgentRunStatus,
    AgentRunView,
    ConversationView,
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


class WorkspaceDemoChannel:
    """Queues demo messages without granting the public process owner authority."""

    def __init__(
        self,
        *,
        workspace: TrialWorkspace,
        clock: Callable[[], datetime],
        file_archive: FileArchive | None = None,
        attachment_registry: AttachmentRegistry | None = None,
    ) -> None:
        if (file_archive is None) is not (attachment_registry is None):
            raise ValueError("Demo channel archive and registry must be configured together.")
        self._workspace = workspace
        self._clock = clock
        self._file_archive = file_archive
        self._attachment_registry = attachment_registry

    def enqueue(
        self,
        *,
        session_id: str,
        client_message_id: str,
        redacted_text: str,
        safety: MessageSafety,
        attachments: tuple[DemoAttachment, ...] = (),
        open_attachment: Callable[[str], AbstractContextManager[BinaryIO]] | None = None,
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
