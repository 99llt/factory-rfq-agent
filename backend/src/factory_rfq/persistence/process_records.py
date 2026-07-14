from __future__ import annotations

from dataclasses import dataclass, fields, is_dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any, cast

from sqlalchemy import select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from .models import ProcessEventRecord, ProcessInstanceRecord


class ProcessVersionConflict(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class ProcessSnapshot:
    id: str
    inquiry_id: str
    kind: str
    status: str
    version: int
    occurred_at: datetime
    payload: dict[str, Any]


class SqlAlchemyProcessRepository:
    """Stores current process state plus an immutable snapshot for every transition."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def record(self, process: object, *, expected_version: int | None) -> ProcessSnapshot:
        snapshot = _snapshot(process)
        with self._session.begin_nested():
            current = self._session.get(ProcessInstanceRecord, snapshot.id)
            if current is None:
                if expected_version is not None or snapshot.version != 1:
                    raise ProcessVersionConflict("A new process must start at version 1.")
                self._session.add(
                    ProcessInstanceRecord(
                        id=snapshot.id,
                        inquiry_id=snapshot.inquiry_id,
                        kind=snapshot.kind,
                        status=snapshot.status,
                        version=snapshot.version,
                        created_at=snapshot.occurred_at,
                        updated_at=snapshot.occurred_at,
                        payload=snapshot.payload,
                    )
                )
            else:
                if expected_version is None or snapshot.version != expected_version + 1:
                    raise ProcessVersionConflict("Process transition version is not sequential.")
                result = cast(
                    CursorResult[Any],
                    self._session.execute(
                        update(ProcessInstanceRecord)
                        .where(
                            ProcessInstanceRecord.id == snapshot.id,
                            ProcessInstanceRecord.version == expected_version,
                        )
                        .values(
                            status=snapshot.status,
                            version=snapshot.version,
                            updated_at=snapshot.occurred_at,
                            payload=snapshot.payload,
                        )
                    ),
                )
                if result.rowcount != 1:
                    raise ProcessVersionConflict("Process changed during this transition.")
            self._session.add(
                ProcessEventRecord(
                    event_id=f"{snapshot.id}:{snapshot.version}",
                    process_id=snapshot.id,
                    inquiry_id=snapshot.inquiry_id,
                    kind=snapshot.kind,
                    status=snapshot.status,
                    version=snapshot.version,
                    occurred_at=snapshot.occurred_at,
                    payload=snapshot.payload,
                )
            )
            self._session.flush()
        return snapshot

    def get(self, process_id: str) -> ProcessSnapshot | None:
        record = self._session.get(ProcessInstanceRecord, process_id)
        if record is None:
            return None
        return ProcessSnapshot(
            id=record.id,
            inquiry_id=record.inquiry_id,
            kind=record.kind,
            status=record.status,
            version=record.version,
            occurred_at=record.updated_at,
            payload=record.payload,
        )

    def history(self, process_id: str) -> tuple[ProcessSnapshot, ...]:
        records = self._session.scalars(
            select(ProcessEventRecord)
            .where(ProcessEventRecord.process_id == process_id)
            .order_by(ProcessEventRecord.version)
        ).all()
        return tuple(
            ProcessSnapshot(
                id=record.process_id,
                inquiry_id=record.inquiry_id,
                kind=record.kind,
                status=record.status,
                version=record.version,
                occurred_at=record.occurred_at,
                payload=record.payload,
            )
            for record in records
        )


def _snapshot(process: object) -> ProcessSnapshot:
    if not is_dataclass(process) or isinstance(process, type):
        raise TypeError("Process records must be dataclass instances.")
    process_id = _required_text(process, "id")
    inquiry_id = _required_text(process, "inquiry_id")
    version = int(getattr(process, "version", 1))
    status_value = getattr(process, "status", None)
    status = (
        status_value.value
        if isinstance(status_value, Enum)
        else str(status_value or type(process).__name__).lower()
    )
    occurred_at = _process_time(process)
    payload = _json_value(process)
    if not isinstance(payload, dict):
        raise TypeError("Process payload must encode to an object.")
    return ProcessSnapshot(
        id=process_id,
        inquiry_id=inquiry_id,
        kind=type(process).__name__,
        status=status,
        version=version,
        occurred_at=occurred_at,
        payload=payload,
    )


def _required_text(process: object, name: str) -> str:
    value = getattr(process, name, None)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Process {name} must not be empty.")
    return value


def _process_time(process: object) -> datetime:
    for name in ("updated_at", "recorded_at", "revoked_at", "created_at", "calculated_at"):
        value = getattr(process, name, None)
        if isinstance(value, datetime):
            return value
    raise ValueError("Process record requires an occurrence time.")


def _json_value(value: object) -> Any:
    if value is None:
        return None
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, str | int | float | bool):
        return value
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: _json_value(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, tuple | list | set | frozenset):
        return [_json_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    raise TypeError(f"Unsupported process value: {type(value).__name__}")
