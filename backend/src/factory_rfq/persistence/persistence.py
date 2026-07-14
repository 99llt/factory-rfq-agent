from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from factory_rfq.domain.model import ActorRole, Inquiry

from .process_records import ProcessSnapshot, SqlAlchemyProcessRepository
from .repositories import (
    CommandClaim,
    OutboxMessage,
    SqlAlchemyAuditRepository,
    SqlAlchemyCommandInboxRepository,
    SqlAlchemyInquiryRepository,
    SqlAlchemyOutboxRepository,
)


@dataclass(slots=True)
class _TransactionState:
    session: Session
    inquiries: SqlAlchemyInquiryRepository
    audit: SqlAlchemyAuditRepository
    commands: SqlAlchemyCommandInboxRepository
    outbox: SqlAlchemyOutboxRepository
    processes: SqlAlchemyProcessRepository


class SqlAlchemyPersistence:
    """Transactional persistence façade and InquiryRepository Adapter.

    All methods require an active ``transaction()``. A command caller should
    claim/replay first, invoke InquiryModule with this object as its repository,
    then record the result and enqueue outbox messages before leaving the same
    transaction.
    """

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory
        self._state: ContextVar[_TransactionState | None] = ContextVar(
            f"factory_rfq_persistence_{id(self)}", default=None
        )

    @contextmanager
    def transaction(self) -> Iterator[SqlAlchemyPersistence]:
        if self._state.get() is not None:
            raise RuntimeError("Nested persistence transactions are not supported.")
        session = self._session_factory()
        connection = session.connection()
        if connection.dialect.name == "sqlite":
            driver_connection = connection.connection.driver_connection
            if driver_connection is not None and not driver_connection.in_transaction:
                connection.exec_driver_sql("BEGIN")
        audit = SqlAlchemyAuditRepository(session)
        state = _TransactionState(
            session=session,
            inquiries=SqlAlchemyInquiryRepository(session, audit),
            audit=audit,
            commands=SqlAlchemyCommandInboxRepository(session),
            outbox=SqlAlchemyOutboxRepository(session),
            processes=SqlAlchemyProcessRepository(session),
        )
        token = self._state.set(state)
        try:
            yield self
            session.commit()
        except BaseException:
            session.rollback()
            raise
        finally:
            session.close()
            self._state.reset(token)

    # InquiryRepository Interface
    def add(self, inquiry: Inquiry) -> None:
        self._current().inquiries.add(inquiry)

    def get(self, inquiry_id: str) -> Inquiry | None:
        return self._current().inquiries.get(inquiry_id)

    def find_by_source_ref(self, source_ref: str) -> Inquiry | None:
        return self._current().inquiries.find_by_source_ref(source_ref)

    def save(self, inquiry: Inquiry, *, expected_version: int) -> None:
        self._current().inquiries.save(inquiry, expected_version=expected_version)

    # Persistent command inbox Interface
    def get_command_result(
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
        """Atomically claim a new command or return its persisted replay result."""

        return self._current().commands.claim(
            command_id=command_id,
            command_name=command_name,
            request_payload=request_payload,
            actor_id=actor_id,
            actor_role=actor_role,
            expected_version=expected_version,
            received_at=received_at,
        )

    def record_command_result(
        self,
        command_id: str,
        *,
        result_kind: str,
        result_payload: dict[str, Any],
        completed_at: datetime,
    ) -> CommandClaim:
        commands = self._current().commands
        commands.complete(
            command_id,
            result_kind=result_kind,
            result_payload=result_payload,
            completed_at=completed_at,
        )
        result = commands.get(command_id)
        if result is None:
            raise AssertionError("Completed command disappeared from the active transaction.")
        return result

    # Transactional outbox Interface
    def enqueue_outbox(
        self,
        *,
        message_id: str,
        topic: str,
        payload: dict[str, Any],
        occurred_at: datetime,
    ) -> OutboxMessage:
        return self._current().outbox.enqueue(
            message_id=message_id,
            topic=topic,
            payload=payload,
            occurred_at=occurred_at,
        )

    def pending_outbox(self, *, limit: int = 100) -> tuple[OutboxMessage, ...]:
        return self._current().outbox.pending(limit=limit)

    def mark_outbox_published(self, message_id: str, *, published_at: datetime) -> None:
        self._current().outbox.mark_published(message_id, published_at=published_at)

    # Versioned process records and append-only transition history
    def record_process(self, process: object, *, expected_version: int | None) -> ProcessSnapshot:
        return self._current().processes.record(process, expected_version=expected_version)

    def get_process(self, process_id: str) -> ProcessSnapshot | None:
        return self._current().processes.get(process_id)

    def process_history(self, process_id: str) -> tuple[ProcessSnapshot, ...]:
        return self._current().processes.history(process_id)

    def _current(self) -> _TransactionState:
        state = self._state.get()
        if state is None:
            raise RuntimeError("Persistence operation requires an active transaction().")
        return state
