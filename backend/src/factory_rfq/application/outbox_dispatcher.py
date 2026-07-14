from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, Self


class PendingOutboxMessage(Protocol):
    message_id: str
    topic: str
    payload: dict[str, Any]


class TransactionalOutbox(Protocol):
    def transaction(self) -> AbstractContextManager[Self]: ...

    def pending_outbox(self, *, limit: int = 100) -> tuple[PendingOutboxMessage, ...]: ...

    def mark_outbox_published(self, message_id: str, *, published_at: datetime) -> None: ...


class EventPublisher(Protocol):
    def publish(self, *, message_id: str, topic: str, payload: dict[str, Any]) -> None: ...


@dataclass(frozen=True, slots=True)
class DispatchReport:
    published: int


class OutboxDispatcher:
    """Publishes committed outbox records with at-least-once delivery."""

    def __init__(
        self,
        *,
        persistence: TransactionalOutbox,
        publisher: EventPublisher,
        clock: Callable[[], datetime],
    ) -> None:
        self._persistence = persistence
        self._publisher = publisher
        self._clock = clock

    def dispatch_batch(self, *, limit: int = 100) -> DispatchReport:
        published = 0
        with self._persistence.transaction():
            messages = self._persistence.pending_outbox(limit=limit)
            for message in messages:
                self._publisher.publish(
                    message_id=message.message_id,
                    topic=message.topic,
                    payload=message.payload,
                )
                self._persistence.mark_outbox_published(
                    message.message_id,
                    published_at=self._clock(),
                )
                published += 1
        return DispatchReport(published=published)
