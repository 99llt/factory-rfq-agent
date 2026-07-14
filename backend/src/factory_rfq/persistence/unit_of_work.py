from __future__ import annotations

from types import TracebackType

from sqlalchemy.orm import Session, sessionmaker

from .process_records import SqlAlchemyProcessRepository
from .repositories import (
    SqlAlchemyAuditRepository,
    SqlAlchemyCommandInboxRepository,
    SqlAlchemyInquiryRepository,
    SqlAlchemyOutboxRepository,
)


class SqlAlchemyUnitOfWork:
    """One atomic persistence transaction for an authoritative inquiry command."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory
        self.session: Session | None = None

    def __enter__(self) -> SqlAlchemyUnitOfWork:
        self.session = self._session_factory()
        connection = self.session.connection()
        if connection.dialect.name == "sqlite":
            driver_connection = connection.connection.driver_connection
            if driver_connection is not None and not driver_connection.in_transaction:
                # Python 3.11's sqlite3 legacy mode does not start a transaction
                # for SELECT/SAVEPOINT. An explicit BEGIN keeps an inbox claim in
                # the same rollback domain as the aggregate and outbox writes.
                connection.exec_driver_sql("BEGIN")
        self.audit = SqlAlchemyAuditRepository(self.session)
        self.inquiries = SqlAlchemyInquiryRepository(self.session, self.audit)
        self.commands = SqlAlchemyCommandInboxRepository(self.session)
        self.outbox = SqlAlchemyOutboxRepository(self.session)
        self.processes = SqlAlchemyProcessRepository(self.session)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self.session is None:
            return
        if exc_type is not None:
            self.session.rollback()
        else:
            # Explicit commit is required; an uncommitted context is rolled back.
            self.session.rollback()
        self.session.close()
        self.session = None

    def commit(self) -> None:
        if self.session is None:
            raise RuntimeError("UnitOfWork must be entered before commit().")
        self.session.commit()

    def rollback(self) -> None:
        if self.session is None:
            raise RuntimeError("UnitOfWork must be entered before rollback().")
        self.session.rollback()
