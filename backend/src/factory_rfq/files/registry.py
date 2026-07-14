from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from threading import RLock
from typing import Protocol

from factory_rfq.domain.model import Actor, ActorRole, ArchivedAttachmentRef
from factory_rfq.files.archive import ArchiveResult, ArchiveStatus


class AttachmentRegistryError(ValueError):
    code = "attachment_registry_error"


class AttachmentNotFound(AttachmentRegistryError):
    code = "attachment_not_found"


class AttachmentNotAccepted(AttachmentRegistryError):
    code = "attachment_not_accepted"


class AttachmentForbidden(AttachmentRegistryError):
    code = "attachment_forbidden"


class AttachmentRegistrationConflict(AttachmentRegistryError):
    code = "attachment_registration_conflict"


class AttachmentTargetRequired(AttachmentRegistryError):
    code = "target_customer_ref_required"


@dataclass(frozen=True, slots=True)
class RegisteredAttachment:
    id: str
    filename: str
    media_type: str
    size_bytes: int
    sha256: str
    storage_key: str
    status: ArchiveStatus
    customer_ref: str
    uploaded_by_id: str
    uploaded_by_role: ActorRole
    registered_at: datetime
    rejection_reason: str | None = None
    threat: str | None = None

    @classmethod
    def from_archive_result(
        cls,
        result: ArchiveResult,
        *,
        uploaded_by: Actor,
        customer_ref: str,
        registered_at: datetime,
    ) -> RegisteredAttachment:
        return cls(
            id=result.id,
            filename=result.filename,
            media_type=result.media_type,
            size_bytes=result.size_bytes,
            sha256=result.sha256,
            storage_key=result.storage_key,
            status=result.status,
            customer_ref=customer_ref,
            uploaded_by_id=uploaded_by.id,
            uploaded_by_role=uploaded_by.role,
            registered_at=registered_at,
            rejection_reason=result.rejection_reason,
            threat=result.threat,
        )

    def canonical_reference(self) -> ArchivedAttachmentRef:
        return ArchivedAttachmentRef(
            id=self.id,
            filename=self.filename,
            media_type=self.media_type,
            size_bytes=self.size_bytes,
            sha256=self.sha256,
            storage_key=self.storage_key,
        )


class AttachmentRegistry(Protocol):
    def register(
        self,
        result: ArchiveResult,
        *,
        uploaded_by: Actor,
        customer_ref: str | None = None,
    ) -> RegisteredAttachment: ...

    def resolve_accepted(
        self,
        attachment_ids: tuple[str, ...],
        *,
        actor: Actor,
        customer_ref: str,
    ) -> tuple[ArchivedAttachmentRef, ...]: ...


class InMemoryAttachmentRegistry:
    """Thread-safe immutable Registry for tests and local composition."""

    def __init__(self, *, clock: Callable[[], datetime]) -> None:
        self._clock = clock
        self._records: dict[str, RegisteredAttachment] = {}
        self._lock = RLock()

    def register(
        self,
        result: ArchiveResult,
        *,
        uploaded_by: Actor,
        customer_ref: str | None = None,
    ) -> RegisteredAttachment:
        target_customer_ref = resolve_upload_customer_ref(uploaded_by, customer_ref)
        record = RegisteredAttachment.from_archive_result(
            result,
            uploaded_by=uploaded_by,
            customer_ref=target_customer_ref,
            registered_at=self._clock(),
        )
        with self._lock:
            if record.id in self._records:
                raise AttachmentRegistrationConflict(
                    f"Attachment {record.id!r} is already registered."
                )
            self._records[record.id] = record
        return record

    def resolve_accepted(
        self,
        attachment_ids: tuple[str, ...],
        *,
        actor: Actor,
        customer_ref: str,
    ) -> tuple[ArchivedAttachmentRef, ...]:
        with self._lock:
            records = dict(self._records)
        return resolve_registered_attachments(
            records,
            attachment_ids=attachment_ids,
            actor=actor,
            customer_ref=customer_ref,
        )


def resolve_upload_customer_ref(uploaded_by: Actor, customer_ref: str | None) -> str:
    target = customer_ref.strip() if customer_ref is not None else ""
    if uploaded_by.role is ActorRole.CUSTOMER:
        if target and target != uploaded_by.id:
            raise AttachmentForbidden("Customer cannot upload an attachment for another customer.")
        return uploaded_by.id
    if uploaded_by.role not in {ActorRole.STAFF, ActorRole.OWNER, ActorRole.SYSTEM}:
        raise AttachmentForbidden("Actor cannot archive authoritative attachments.")
    if not target:
        raise AttachmentTargetRequired(
            "A target customer reference is required for non-customer uploads."
        )
    return target


def resolve_registered_attachments(
    records: dict[str, RegisteredAttachment],
    *,
    attachment_ids: tuple[str, ...],
    actor: Actor,
    customer_ref: str,
) -> tuple[ArchivedAttachmentRef, ...]:
    if len(set(attachment_ids)) != len(attachment_ids):
        raise AttachmentRegistrationConflict("Attachment IDs must not be duplicated.")
    if actor.role not in {
        ActorRole.CUSTOMER,
        ActorRole.STAFF,
        ActorRole.OWNER,
        ActorRole.SYSTEM,
    }:
        raise AttachmentForbidden("Actor cannot reference authoritative attachments.")
    if actor.role is ActorRole.CUSTOMER and actor.id != customer_ref:
        raise AttachmentForbidden("Customer cannot reference attachments for another customer.")

    resolved: list[ArchivedAttachmentRef] = []
    for attachment_id in attachment_ids:
        record = records.get(attachment_id)
        if record is None:
            raise AttachmentNotFound(f"Attachment {attachment_id!r} is not registered.")
        if record.status is not ArchiveStatus.ACCEPTED:
            raise AttachmentNotAccepted(f"Attachment {attachment_id!r} was not accepted.")
        if record.customer_ref != customer_ref:
            raise AttachmentForbidden(
                f"Attachment {attachment_id!r} is not bound to the target customer."
            )
        resolved.append(record.canonical_reference())
    return tuple(resolved)
