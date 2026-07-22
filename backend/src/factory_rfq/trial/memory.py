"""Thread-safe in-memory event store for tests and disposable trials."""

from __future__ import annotations

from collections.abc import Callable
from threading import RLock

from factory_rfq.trial.contracts import StoredTrialEvent


class InMemoryTrialEventStore:
    def __init__(self) -> None:
        self._events: list[StoredTrialEvent] = []
        self._lock = RLock()

    def append(self, events: tuple[StoredTrialEvent, ...]) -> None:
        with self._lock:
            self._events.extend(events)

    def read_all(self) -> tuple[StoredTrialEvent, ...]:
        with self._lock:
            return tuple(self._events)

    def append_if_revision(
        self,
        events: tuple[StoredTrialEvent, ...],
        *,
        expected_revision: int,
    ) -> bool:
        with self._lock:
            if len(self._events) != expected_revision:
                return False
            self._events.extend(events)
            return True

    def append_and_execute_if_revision(
        self,
        events: tuple[StoredTrialEvent, ...],
        *,
        expected_revision: int,
        operation: Callable[[], None],
    ) -> bool:
        with self._lock:
            if len(self._events) != expected_revision:
                return False
            self._events.extend(events)
            operation()
            return True

    def validate_and_append_if_revision(
        self,
        events: tuple[StoredTrialEvent, ...],
        *,
        expected_revision: int,
        validation: Callable[[], None],
    ) -> bool:
        with self._lock:
            if len(self._events) != expected_revision:
                return False
            validation()
            self._events.extend(events)
            return True
