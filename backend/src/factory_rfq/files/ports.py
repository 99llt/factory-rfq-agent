from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from enum import StrEnum
from typing import BinaryIO, Protocol


class ScannerUnavailable(RuntimeError):
    """The scanner could not return a trustworthy verdict."""


class ScanVerdict(StrEnum):
    CLEAN = "clean"
    INFECTED = "infected"


@dataclass(frozen=True, slots=True)
class ScanResult:
    verdict: ScanVerdict
    threat: str | None = None


class ReadableStream(Protocol):
    def read(self, size: int = -1) -> bytes: ...


class ObjectStore(Protocol):
    def put_stream(self, key: str, stream: ReadableStream, *, media_type: str) -> None: ...

    def open_read(self, key: str) -> AbstractContextManager[BinaryIO]: ...

    def move(self, source_key: str, destination_key: str) -> None: ...


class Scanner(Protocol):
    def scan(self, stream: BinaryIO) -> ScanResult: ...
