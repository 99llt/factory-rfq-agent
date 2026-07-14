from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from sqlalchemy import select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from factory_rfq.application.ports import CommandIdConflict, RepositoryVersionConflict
from factory_rfq.domain.model import ActorRole, AuditEvent, Inquiry

from .codec import audit_from_record, inquiry_from_snapshot, inquiry_to_snapshot
from .models import AuditEventRecord, CommandInboxRecord, InquiryRecord, OutboxRecord


class AppendOnlyAuditViolation(RuntimeError):
    pass


class OutboxMessageConflict(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class CommandClaim:
    command_id: str
    is_new: bool
    status: str
    result_kind: str | None = None
    result_payload: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class OutboxMessage:
    message_id: str
    topic: str
    payload: dict[str, Any]
    occurred_at: datetime
    published_at: datetime | None


def _command_fingerprint(
    *,
    command_name: str,
    request_payload: dict[str, Any],
    actor_id: str,
    actor_role: ActorRole,
    expected_version: int | None,
) -> str:
    canonical = json.dumps(
        {
            "command_name": command_name,
            "request_payload": request_payload,
            "actor_id": actor_id,
            "actor_role": actor_role.value,
            "expected_version": expected_version,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class SqlAlchemyCommandInboxRepository:
    """Persistent idempotency inbox; claim before changing an Inquiry."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def claim(
        self,
        *,
        command_id: str,
        command_name: str,
        request_payload: dict[str, Any],
        actor_id: str,
        actor_role: ActorRole,
        expected_version: int | None,
        received_at: datetime,
    ) -> CommandClaim:
        fingerprint = _command_fingerprint(
            command_name=command_name,
            request_payload=request_payload,
            actor_id=actor_id,
            actor_role=actor_role,
            expected_version=expected_version,
        )
        existing = self._session.get(CommandInboxRecord, command_id)
        if existing is not None:
            return self._existing_claim(existing, fingerprint)

        record = CommandInboxRecord(
            command_id=command_id,
            fingerprint=fingerprint,
            command_name=command_name,
            request_payload=request_payload,
            actor_id=actor_id,
            actor_role=actor_role.value,
            expected_version=expected_version,
            status="pending",
            result_kind=None,
            result_payload=None,
            received_at=received_at,
            completed_at=None,
        )
        try:
            # The claim is expected to be the first write in the UoW. The savepoint
            # turns a cross-process unique-key race into a replay instead of aborting
            # the outer business transaction.
            with self._session.begin_nested():
                self._session.add(record)
                self._session.flush()
        except IntegrityError:
            existing = self._session.get(CommandInboxRecord, command_id)
            if existing is None:
                raise
            return self._existing_claim(existing, fingerprint)
        return CommandClaim(command_id=command_id, is_new=True, status="pending")

    def get(self, command_id: str) -> CommandClaim | None:
        record = self._session.get(CommandInboxRecord, command_id)
        if record is None:
            return None
        return CommandClaim(
            command_id=record.command_id,
            is_new=False,
            status=record.status,
            result_kind=record.result_kind,
            result_payload=record.result_payload,
        )

    def complete(
        self,
        command_id: str,
        *,
        result_kind: str,
        result_payload: dict[str, Any],
        completed_at: datetime,
    ) -> None:
        record = self._session.get(CommandInboxRecord, command_id)
        if record is None:
            raise LookupError(f"Command {command_id} has not been claimed.")
        if record.status == "completed":
            if record.result_kind != result_kind or record.result_payload != result_payload:
                raise CommandIdConflict(
                    f"Command {command_id} already has a different completed result."
                )
            return
        record.status = "completed"
        record.result_kind = result_kind
        record.result_payload = result_payload
        record.completed_at = completed_at

    @staticmethod
    def _existing_claim(record: CommandInboxRecord, fingerprint: str) -> CommandClaim:
        if record.fingerprint != fingerprint:
            raise CommandIdConflict(
                f"Command id {record.command_id} was already used with different content."
            )
        return CommandClaim(
            command_id=record.command_id,
            is_new=False,
            status=record.status,
            result_kind=record.result_kind,
            result_payload=record.result_payload,
        )


class SqlAlchemyOutboxRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def enqueue(
        self,
        *,
        message_id: str,
        topic: str,
        payload: dict[str, Any],
        occurred_at: datetime,
    ) -> OutboxMessage:
        existing = self._session.get(OutboxRecord, message_id)
        if existing is not None:
            if (
                existing.topic != topic
                or existing.payload != payload
                or existing.occurred_at != occurred_at
            ):
                raise OutboxMessageConflict(
                    f"Outbox id {message_id} was already used with different content."
                )
            return self._to_message(existing)
        record = OutboxRecord(
            message_id=message_id,
            topic=topic,
            payload=payload,
            occurred_at=occurred_at,
            published_at=None,
        )
        self._session.add(record)
        return self._to_message(record)

    def pending(self, *, limit: int = 100) -> tuple[OutboxMessage, ...]:
        if limit <= 0:
            return ()
        records = self._session.scalars(
            select(OutboxRecord)
            .where(OutboxRecord.published_at.is_(None))
            .order_by(OutboxRecord.occurred_at, OutboxRecord.message_id)
            .limit(limit)
        ).all()
        return tuple(self._to_message(record) for record in records)

    def mark_published(self, message_id: str, *, published_at: datetime) -> None:
        record = self._session.get(OutboxRecord, message_id)
        if record is None:
            raise LookupError(f"Outbox message {message_id} does not exist.")
        if record.published_at is None:
            record.published_at = published_at

    @staticmethod
    def _to_message(record: OutboxRecord) -> OutboxMessage:
        return OutboxMessage(
            message_id=record.message_id,
            topic=record.topic,
            payload=record.payload,
            occurred_at=record.occurred_at,
            published_at=record.published_at,
        )


class SqlAlchemyAuditRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def list_for_inquiry(self, inquiry_id: str) -> tuple[AuditEvent, ...]:
        records = self._session.scalars(
            select(AuditEventRecord)
            .where(AuditEventRecord.inquiry_id == inquiry_id)
            .order_by(AuditEventRecord.position)
        ).all()
        return tuple(audit_from_record(record) for record in records)

    def append_new(self, inquiry_id: str, events: list[AuditEvent]) -> None:
        persisted_count = self.validate_unchanged_prefix(inquiry_id, events)
        self.append_from(inquiry_id, events, persisted_count)

    def validate_unchanged_prefix(self, inquiry_id: str, events: list[AuditEvent]) -> int:
        persisted = self.list_for_inquiry(inquiry_id)
        if len(events) < len(persisted) or tuple(events[: len(persisted)]) != persisted:
            raise AppendOnlyAuditViolation(
                "Persisted audit history may only be extended, never changed or removed."
            )
        return len(persisted)

    def append_from(self, inquiry_id: str, events: list[AuditEvent], persisted_count: int) -> None:
        for position, event in enumerate(events[persisted_count:], start=persisted_count):
            self._session.add(
                AuditEventRecord(
                    event_id=event.id,
                    inquiry_id=inquiry_id,
                    position=position,
                    action=event.action,
                    actor_id=event.actor_id,
                    actor_role=event.actor_role.value,
                    occurred_at=event.occurred_at,
                    inquiry_version=event.inquiry_version,
                    outcome=event.outcome,
                    error_code=event.error_code,
                )
            )


class SqlAlchemyInquiryRepository:
    def __init__(self, session: Session, audit: SqlAlchemyAuditRepository) -> None:
        self._session = session
        self._audit = audit

    def add(self, inquiry: Inquiry) -> None:
        try:
            with self._session.begin_nested():
                self._session.add(
                    InquiryRecord(
                        id=inquiry.id,
                        source_ref=inquiry.source_ref,
                        customer_ref=inquiry.customer_ref,
                        status=inquiry.status.value,
                        version=inquiry.version,
                        created_at=inquiry.created_at,
                        updated_at=inquiry.updated_at,
                        snapshot=inquiry_to_snapshot(inquiry),
                    )
                )
                self._session.flush()
                self._audit.append_new(inquiry.id, inquiry.audit_events)
                self._session.flush()
        except IntegrityError as error:
            raise RepositoryVersionConflict(
                f"Inquiry {inquiry.id} or source {inquiry.source_ref} already exists."
            ) from error

    def get(self, inquiry_id: str) -> Inquiry | None:
        record = self._session.get(InquiryRecord, inquiry_id)
        if record is None:
            return None
        return inquiry_from_snapshot(record.snapshot, self._audit.list_for_inquiry(inquiry_id))

    def find_by_source_ref(self, source_ref: str) -> Inquiry | None:
        record = self._session.scalar(
            select(InquiryRecord).where(InquiryRecord.source_ref == source_ref)
        )
        if record is None:
            return None
        return inquiry_from_snapshot(record.snapshot, self._audit.list_for_inquiry(record.id))

    def save(self, inquiry: Inquiry, *, expected_version: int) -> None:
        try:
            with self._session.begin_nested():
                result = cast(
                    CursorResult[Any],
                    self._session.execute(
                        update(InquiryRecord)
                        .where(
                            InquiryRecord.id == inquiry.id,
                            InquiryRecord.version == expected_version,
                        )
                        .values(
                            source_ref=inquiry.source_ref,
                            customer_ref=inquiry.customer_ref,
                            status=inquiry.status.value,
                            version=inquiry.version,
                            updated_at=inquiry.updated_at,
                            snapshot=inquiry_to_snapshot(inquiry),
                        )
                    ),
                )
                if result.rowcount != 1:
                    raise RepositoryVersionConflict(
                        f"Inquiry {inquiry.id} is no longer at version {expected_version}."
                    )
                persisted_audit_count = self._audit.validate_unchanged_prefix(
                    inquiry.id, inquiry.audit_events
                )
                self._audit.append_from(inquiry.id, inquiry.audit_events, persisted_audit_count)
                self._session.flush()
        except IntegrityError as error:
            raise RepositoryVersionConflict(
                f"Inquiry {inquiry.id} changed concurrently while audit was appended."
            ) from error
