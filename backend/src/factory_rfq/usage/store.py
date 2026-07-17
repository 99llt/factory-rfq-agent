"""Append-only and in-memory adapters for model usage records."""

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

from .contracts import (
    ModelCallStatus,
    ModelOperation,
    ModelUsageRecord,
    ProviderCallUsage,
)


class ModelUsageLogCorrupted(RuntimeError):
    pass


class InMemoryModelUsageStore:
    def __init__(
        self,
        *,
        clock: Callable[[], datetime],
        id_factory: Callable[[], str],
    ) -> None:
        self._clock = clock
        self._id_factory = id_factory
        self._records: list[ModelUsageRecord] = []
        self._lock = RLock()

    def record(self, call: ProviderCallUsage) -> None:
        with self._lock:
            if _already_recorded(self._records, call):
                return
            self._records.append(
                ModelUsageRecord(
                    id=self._id_factory(),
                    occurred_at=self._clock(),
                    call=call,
                )
            )

    def list_records(self, *, since: datetime) -> tuple[ModelUsageRecord, ...]:
        _aware(since)
        with self._lock:
            return tuple(record for record in self._records if record.occurred_at >= since)


class JsonlModelUsageStore:
    """Small single-machine ledger; one locked append per provider response."""

    def __init__(
        self,
        path: Path,
        *,
        clock: Callable[[], datetime],
        id_factory: Callable[[], str],
    ) -> None:
        self._path = path
        self._lock_path = path.with_name(f"{path.name}.lock")
        self._clock = clock
        self._id_factory = id_factory
        self._lock = RLock()

    @property
    def path(self) -> Path:
        return self._path

    def record(self, call: ProviderCallUsage) -> None:
        with self._lock, self._exclusive_file_lock():
            existing = self._read_unlocked()
            if _already_recorded(existing, call):
                return
            record = ModelUsageRecord(
                id=self._id_factory(),
                occurred_at=self._clock(),
                call=call,
            )
            self._append_unlocked(record)

    def list_records(self, *, since: datetime) -> tuple[ModelUsageRecord, ...]:
        _aware(since)
        with self._lock, self._exclusive_file_lock():
            return tuple(
                record for record in self._read_unlocked() if record.occurred_at >= since
            )

    def _append_unlocked(self, record: ModelUsageRecord) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_APPEND | os.O_CREAT | os.O_WRONLY
        if hasattr(os, "O_BINARY"):
            flags |= os.O_BINARY
        data = (_encode(record) + "\n").encode("utf-8")
        descriptor = os.open(self._path, flags, 0o600)
        try:
            written = os.write(descriptor, data)
            if written != len(data):
                raise OSError("incomplete append to the model usage log")
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def _read_unlocked(self) -> tuple[ModelUsageRecord, ...]:
        if not self._path.exists():
            return ()
        try:
            content = self._path.read_text(encoding="utf-8")
        except UnicodeDecodeError as error:
            raise ModelUsageLogCorrupted("model usage log is not valid UTF-8") from error
        if content and not content.endswith("\n"):
            raise ModelUsageLogCorrupted("model usage log ends with a partial record")
        records: list[ModelUsageRecord] = []
        for line_number, line in enumerate(content.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                payload = cast(dict[str, object], json.loads(line))
                records.append(_record_from_payload(payload))
            except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
                raise ModelUsageLogCorrupted(
                    f"invalid model usage record at line {line_number}"
                ) from error
        return tuple(records)

    @contextmanager
    def _exclusive_file_lock(self) -> Iterator[None]:
        self._lock_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock_path.open("a+b") as lock_file:
            _lock_file(lock_file)
            try:
                yield
            finally:
                _unlock_file(lock_file)


def _already_recorded(
    records: list[ModelUsageRecord] | tuple[ModelUsageRecord, ...],
    call: ProviderCallUsage,
) -> bool:
    if call.provider_request_id is None:
        return False
    return any(
        record.call.provider == call.provider
        and record.call.operation is call.operation
        and record.call.provider_request_id == call.provider_request_id
        for record in records
    )


def _encode(record: ModelUsageRecord) -> str:
    call = record.call
    return json.dumps(
        {
            "id": record.id,
            "occurred_at": record.occurred_at.isoformat(),
            "operation": call.operation.value,
            "provider": call.provider,
            "model_id": call.model_id,
            "status": call.status.value,
            "input_tokens": call.input_tokens,
            "output_tokens": call.output_tokens,
            "text_input_tokens": call.text_input_tokens,
            "image_tokens": call.image_tokens,
            "cached_input_tokens": call.cached_input_tokens,
            "reasoning_tokens": call.reasoning_tokens,
            "usage_reported": call.usage_reported,
            "provider_request_id": call.provider_request_id,
            "correlation_ref": call.correlation_ref,
        },
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _record_from_payload(payload: dict[str, object]) -> ModelUsageRecord:
    occurred_at = datetime.fromisoformat(_text(payload, "occurred_at"))
    _aware(occurred_at)
    usage_reported = _boolean(payload, "usage_reported")

    def token(key: str) -> int | None:
        value = _optional_integer(payload, key)
        if not usage_reported and value == 0:
            return None
        return value

    return ModelUsageRecord(
        id=_text(payload, "id"),
        occurred_at=occurred_at,
        call=ProviderCallUsage(
            operation=ModelOperation(_text(payload, "operation")),
            provider=_text(payload, "provider"),
            model_id=_text(payload, "model_id"),
            status=ModelCallStatus(_text(payload, "status")),
            input_tokens=token("input_tokens"),
            output_tokens=token("output_tokens"),
            text_input_tokens=token("text_input_tokens"),
            image_tokens=token("image_tokens"),
            cached_input_tokens=token("cached_input_tokens"),
            reasoning_tokens=token("reasoning_tokens"),
            usage_reported=usage_reported,
            provider_request_id=_optional_text(payload, "provider_request_id"),
            correlation_ref=_optional_text(payload, "correlation_ref"),
        ),
    )


def _text(payload: dict[str, object], key: str) -> str:
    value = payload[key]
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a non-empty string")
    return value


def _optional_text(payload: dict[str, object], key: str) -> str | None:
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be null or a non-empty string")
    return value


def _optional_integer(payload: dict[str, object], key: str) -> int | None:
    value = payload[key]
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"{key} must be null or a non-negative integer")
    return value


def _boolean(payload: dict[str, object], key: str) -> bool:
    value = payload[key]
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be a boolean")
    return value


def _aware(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("model usage timestamps must include a timezone")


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
