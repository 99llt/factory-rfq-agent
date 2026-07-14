from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from factory_rfq.domain.model import Actor, ActorRole, ArchivedAttachmentRef
from factory_rfq.files import (
    ArchiveResult,
    ArchiveStatus,
    AttachmentRegistrationConflict,
    RegisteredAttachment,
)
from factory_rfq.files.registry import (
    resolve_registered_attachments,
    resolve_upload_customer_ref,
)

from .models import ArchivedAttachmentRecord


class SqlAlchemyAttachmentRegistry:
    """Immutable Registry for authoritative archive receipts."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        clock: Callable[[], datetime],
    ) -> None:
        self._session_factory = session_factory
        self._clock = clock

    def register(
        self,
        result: ArchiveResult,
        *,
        uploaded_by: Actor,
        customer_ref: str | None = None,
    ) -> RegisteredAttachment:
        target_customer_ref = resolve_upload_customer_ref(uploaded_by, customer_ref)
        attachment = RegisteredAttachment.from_archive_result(
            result,
            uploaded_by=uploaded_by,
            customer_ref=target_customer_ref,
            registered_at=self._clock(),
        )
        session = self._session_factory()
        try:
            with session.begin():
                session.add(_to_record(attachment))
        except IntegrityError as error:
            raise AttachmentRegistrationConflict(
                f"Attachment {attachment.id!r} is already registered."
            ) from error
        finally:
            session.close()
        return attachment

    def resolve_accepted(
        self,
        attachment_ids: tuple[str, ...],
        *,
        actor: Actor,
        customer_ref: str,
    ) -> tuple[ArchivedAttachmentRef, ...]:
        if not attachment_ids:
            return ()
        session = self._session_factory()
        try:
            rows = session.scalars(
                select(ArchivedAttachmentRecord).where(
                    ArchivedAttachmentRecord.id.in_(attachment_ids)
                )
            )
            records = {row.id: _from_record(row) for row in rows}
        finally:
            session.close()
        return resolve_registered_attachments(
            records,
            attachment_ids=attachment_ids,
            actor=actor,
            customer_ref=customer_ref,
        )


def _to_record(attachment: RegisteredAttachment) -> ArchivedAttachmentRecord:
    return ArchivedAttachmentRecord(
        id=attachment.id,
        filename=attachment.filename,
        media_type=attachment.media_type,
        size_bytes=attachment.size_bytes,
        sha256=attachment.sha256,
        storage_key=attachment.storage_key,
        status=attachment.status.value,
        rejection_reason=attachment.rejection_reason,
        threat=attachment.threat,
        customer_ref=attachment.customer_ref,
        uploaded_by_id=attachment.uploaded_by_id,
        uploaded_by_role=attachment.uploaded_by_role.value,
        registered_at=attachment.registered_at,
    )


def _from_record(record: ArchivedAttachmentRecord) -> RegisteredAttachment:
    return RegisteredAttachment(
        id=record.id,
        filename=record.filename,
        media_type=record.media_type,
        size_bytes=record.size_bytes,
        sha256=record.sha256,
        storage_key=record.storage_key,
        status=ArchiveStatus(record.status),
        rejection_reason=record.rejection_reason,
        threat=record.threat,
        customer_ref=record.customer_ref,
        uploaded_by_id=record.uploaded_by_id,
        uploaded_by_role=ActorRole(record.uploaded_by_role),
        registered_at=record.registered_at,
    )
