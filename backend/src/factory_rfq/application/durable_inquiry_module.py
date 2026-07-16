from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import datetime
from typing import Any, Protocol, Self

from factory_rfq.application.inquiry_module import InquiryModule
from factory_rfq.application.ports import CommandIdConflict
from factory_rfq.application.result_codec import decode_result, encode_command, encode_result
from factory_rfq.domain.commands import InquiryCommand
from factory_rfq.domain.model import (
    Actor,
    ActorRole,
    Applied,
    CommandError,
    InquiryView,
    OperatingMode,
    Rejected,
)


class PersistedCommandClaim(Protocol):
    @property
    def is_new(self) -> bool: ...

    @property
    def status(self) -> str: ...

    @property
    def result_payload(self) -> dict[str, Any] | None: ...


class TransactionalInquiryPersistence(Protocol):
    def transaction(self) -> AbstractContextManager[Self]: ...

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
    ) -> PersistedCommandClaim: ...

    def record_command_result(
        self,
        command_id: str,
        *,
        result_kind: str,
        result_payload: dict[str, Any],
        completed_at: datetime,
    ) -> PersistedCommandClaim: ...

    def enqueue_outbox(
        self,
        *,
        message_id: str,
        topic: str,
        payload: dict[str, Any],
        occurred_at: datetime,
    ) -> object: ...


class CommandStillInProgress(RuntimeError):
    pass


class DurableInquiryModule:
    """Adds a persistent inbox and transactional outbox to InquiryModule."""

    def __init__(
        self,
        *,
        core: InquiryModule,
        persistence: TransactionalInquiryPersistence,
        clock: Callable[[], datetime],
        event_id_factory: Callable[[], str],
    ) -> None:
        self._core = core
        self._persistence = persistence
        self._clock = clock
        self._event_id_factory = event_id_factory

    def execute(
        self,
        command: InquiryCommand,
        *,
        actor: Actor,
        command_id: str,
        expected_version: int | None = None,
    ) -> Applied | Rejected:
        now = self._clock()
        request_payload = encode_command(command)
        with self._persistence.transaction():
            try:
                claim = self._persistence.get_command_result(
                    command_id=command_id,
                    command_name=type(command).__name__,
                    request_payload=request_payload,
                    actor_id=actor.id,
                    actor_role=actor.role,
                    expected_version=expected_version,
                    received_at=now,
                )
            except CommandIdConflict:
                return Rejected(
                    CommandError(
                        "command_id_conflict",
                        "The command id was already used with different content.",
                    ),
                    None,
                )
            if not claim.is_new:
                if claim.status != "completed" or claim.result_payload is None:
                    raise CommandStillInProgress(command_id)
                return decode_result(claim.result_payload)

            result = self._core.execute(
                command,
                actor=actor,
                command_id=command_id,
                expected_version=expected_version,
            )
            result_payload = encode_result(result)
            result_kind = "applied" if isinstance(result, Applied) else "rejected"
            self._persistence.record_command_result(
                command_id,
                result_kind=result_kind,
                result_payload=result_payload,
                completed_at=now,
            )
            inquiry = result.inquiry
            operating_mode = (
                inquiry.operating_mode
                if inquiry is not None
                else getattr(command, "operating_mode", OperatingMode.LIVE)
            )
            topic = (
                f"inquiry.simulation.command.{result_kind}"
                if operating_mode is OperatingMode.SIMULATION
                else f"inquiry.command.{result_kind}"
            )
            self._persistence.enqueue_outbox(
                message_id=self._event_id_factory(),
                topic=topic,
                payload={
                    "command_id": command_id,
                    "command_name": type(command).__name__,
                    "inquiry_id": None if inquiry is None else inquiry.id,
                    "inquiry_version": None if inquiry is None else inquiry.version,
                    "operating_mode": operating_mode.value,
                },
                occurred_at=now,
            )
            return result

    def get(self, inquiry_id: str) -> InquiryView:
        with self._persistence.transaction():
            return self._core.get(inquiry_id)
