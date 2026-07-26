"""Append-only JSONL adapter for the single-machine Demo worker kernel.

Each domain event is emitted with one ``os.write`` call in append mode.  This is a
deliberately small local adapter, not a replacement for a production message broker
or database transaction log.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from threading import RLock
from typing import BinaryIO, cast

from factory_rfq.trial.contracts import StoredTrialEvent


class TrialEventLogCorrupted(RuntimeError):
    """Raised when a JSONL line cannot be decoded into a trial event."""


class JsonlTrialEventStore:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock_path = path.with_name(f"{path.name}.lock")
        self._lock = RLock()
        self._read_marker: tuple[int, int] | None = None
        self._read_cache: tuple[StoredTrialEvent, ...] = ()
        self._parsed_events: tuple[StoredTrialEvent, ...] = ()
        self._parsed_line_count = 0

    @property
    def path(self) -> Path:
        return self._path

    def append(self, events: tuple[StoredTrialEvent, ...]) -> None:
        if not events:
            return
        with self._lock, self._exclusive_file_lock():
            self._append_unlocked(events)

    def read_all(self) -> tuple[StoredTrialEvent, ...]:
        with self._lock, self._exclusive_file_lock():
            marker = self._stat_marker()
            if marker is not None and marker == self._read_marker:
                return self._read_cache
            events = self._read_unlocked()
            self._read_marker = marker
            self._read_cache = events
            return events

    def _stat_marker(self) -> tuple[int, int] | None:
        try:
            stat = self._path.stat()
        except FileNotFoundError:
            return None
        return (stat.st_size, stat.st_mtime_ns)

    def append_if_revision(
        self,
        events: tuple[StoredTrialEvent, ...],
        *,
        expected_revision: int,
    ) -> bool:
        with self._lock, self._exclusive_file_lock():
            existing = self._read_unlocked()
            if len(existing) != expected_revision:
                return False
            self._append_unlocked(events)
            return True

    def append_and_execute_if_revision(
        self,
        events: tuple[StoredTrialEvent, ...],
        *,
        expected_revision: int,
        operation: Callable[[], None],
    ) -> bool:
        """Serialize one local side effect with the event revision it consumes.

        The permit event is durable before the operation runs.  If the operation
        fails, the unused permit remains auditable and a retry must revalidate the
        then-current revision.
        """

        with self._lock, self._exclusive_file_lock():
            existing = self._read_unlocked()
            if len(existing) != expected_revision:
                return False
            self._append_unlocked(events)
            operation()
            return True

    def validate_and_append_if_revision(
        self,
        events: tuple[StoredTrialEvent, ...],
        *,
        expected_revision: int,
        validation: Callable[[], None],
    ) -> bool:
        """Validate external read state immediately before the durable append."""

        with self._lock, self._exclusive_file_lock():
            existing = self._read_unlocked()
            if len(existing) != expected_revision:
                return False
            validation()
            self._append_unlocked(events)
            return True

    def _append_unlocked(self, events: tuple[StoredTrialEvent, ...]) -> None:
        if not events:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_APPEND | os.O_CREAT | os.O_WRONLY
        if hasattr(os, "O_BINARY"):
            flags |= os.O_BINARY
        buffer = b"".join(self._encode(event) for event in events)
        descriptor = os.open(self._path, flags, 0o600)
        try:
            written = os.write(descriptor, buffer)
            if written != len(buffer):
                raise OSError("incomplete append to the trial JSONL event log")
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def _read_unlocked(self) -> tuple[StoredTrialEvent, ...]:
        if not self._path.exists():
            if self._parsed_line_count:
                self._parsed_events = ()
                self._parsed_line_count = 0
            return ()
        try:
            content = self._path.read_text(encoding="utf-8")
        except UnicodeDecodeError as error:
            raise TrialEventLogCorrupted("Trial event log is not valid UTF-8.") from error
        if content and not content.endswith("\n"):
            raise TrialEventLogCorrupted("Trial event log ends with a partial record.")
        lines = content.splitlines()
        if len(lines) < self._parsed_line_count:
            # The log is append-only through this adapter; a shorter file means
            # an external rewrite, so the cached prefix can no longer be trusted.
            self._parsed_events = ()
            self._parsed_line_count = 0
        events = list(self._parsed_events)
        for line_number, line in enumerate(
            lines[self._parsed_line_count :],
            start=self._parsed_line_count + 1,
        ):
            if not line.strip():
                continue
            events.append(self._decode_event(line, line_number))
        self._parsed_events = tuple(events)
        self._parsed_line_count = len(lines)
        return self._parsed_events

    @staticmethod
    def _decode_event(line: str, line_number: int) -> StoredTrialEvent:
        try:
            decoded = cast(dict[str, object], json.loads(line))
            kind = decoded["kind"]
            occurred_at = decoded["occurred_at"]
            payload = decoded["payload"]
            if not isinstance(kind, str) or not isinstance(occurred_at, str):
                raise TypeError("event kind and timestamp must be strings")
            return StoredTrialEvent(
                kind=kind,
                occurred_at=_parse_datetime(occurred_at),
                payload_json=json.dumps(
                    payload,
                    ensure_ascii=False,
                    separators=(",", ":"),
                    sort_keys=True,
                ),
            )
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise TrialEventLogCorrupted(
                f"Invalid trial event at JSONL line {line_number}."
            ) from error

    @staticmethod
    def _encode(event: StoredTrialEvent) -> bytes:
        envelope = {
            "kind": event.kind,
            "occurred_at": event.occurred_at.isoformat(),
            "payload": json.loads(event.payload_json),
        }
        return (
            json.dumps(
                envelope,
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            )
            + "\n"
        ).encode("utf-8")

    @contextmanager
    def _exclusive_file_lock(self) -> Iterator[None]:
        self._lock_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock_path.open("a+b") as lock_file:
            _lock_file(lock_file)
            try:
                yield
            finally:
                _unlock_file(lock_file)


def _parse_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("event timestamp must include a timezone")
    return parsed


def _lock_file(file: BinaryIO) -> None:
    file.seek(0, os.SEEK_END)
    if file.tell() == 0:
        file.write(b"\0")
        file.flush()
    file.seek(0)
    if sys.platform == "win32":
        import msvcrt

        msvcrt.locking(file.fileno(), msvcrt.LK_LOCK, 1)
    else:
        import fcntl

        fcntl.flock(file.fileno(), fcntl.LOCK_EX)


def _unlock_file(file: BinaryIO) -> None:
    file.seek(0)
    if sys.platform == "win32":
        import msvcrt

        msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(file.fileno(), fcntl.LOCK_UN)
