from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
from hmac import compare_digest
from re import fullmatch
from typing import BinaryIO

from factory_rfq.files.ports import ObjectStore, Scanner, ScannerUnavailable, ScanVerdict


class ArchiveStatus(StrEnum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"


class InvalidArchiveRequest(ValueError):
    """Archive metadata is invalid, so no object was written."""


class ArchiveSizeLimitExceeded(InvalidArchiveRequest):
    """The upload exceeded the configured limit while streaming to quarantine."""


@dataclass(frozen=True, slots=True)
class ArchiveResult:
    id: str
    filename: str
    media_type: str
    size_bytes: int
    sha256: str
    storage_key: str
    status: ArchiveStatus
    rejection_reason: str | None = None
    threat: str | None = None


class FileArchive:
    def __init__(
        self,
        *,
        object_store: ObjectStore,
        scanner: Scanner,
        id_factory: Callable[[], str],
        max_size_bytes: int = 100 * 1024 * 1024,
    ) -> None:
        if max_size_bytes < 1:
            raise ValueError("max_size_bytes must be positive")
        self._object_store = object_store
        self._scanner = scanner
        self._id_factory = id_factory
        self._max_size_bytes = max_size_bytes

    def open_read(self, storage_key: str) -> AbstractContextManager[BinaryIO]:
        return self._object_store.open_read(storage_key)

    def archive(
        self,
        stream: BinaryIO,
        declared_sha256: str,
        filename: str,
        media_type: str,
    ) -> ArchiveResult:
        if fullmatch(r"[0-9a-fA-F]{64}", declared_sha256) is None:
            raise InvalidArchiveRequest("declared_sha256 must be exactly 64 hexadecimal characters")
        normalized_declared_sha256 = declared_sha256.lower()
        attachment_id = self._id_factory()
        quarantine_key = f"quarantine/{attachment_id}"
        digesting_stream = _DigestingReader(stream, max_size_bytes=self._max_size_bytes)
        self._object_store.put_stream(
            quarantine_key,
            digesting_stream,
            media_type=media_type,
        )
        digest = digesting_stream.hexdigest
        if not compare_digest(digest, normalized_declared_sha256):
            rejected_key = f"rejected/{attachment_id}"
            self._object_store.move(quarantine_key, rejected_key)
            return ArchiveResult(
                id=attachment_id,
                filename=filename,
                media_type=media_type,
                size_bytes=digesting_stream.size_bytes,
                sha256=digest,
                storage_key=rejected_key,
                status=ArchiveStatus.REJECTED,
                rejection_reason="sha256_mismatch",
            )

        with self._object_store.open_read(quarantine_key) as quarantined:
            scan_result = self._scanner.scan(quarantined)
        if scan_result.verdict is ScanVerdict.INFECTED:
            rejected_key = f"rejected/{attachment_id}"
            self._object_store.move(quarantine_key, rejected_key)
            return ArchiveResult(
                id=attachment_id,
                filename=filename,
                media_type=media_type,
                size_bytes=digesting_stream.size_bytes,
                sha256=digest,
                storage_key=rejected_key,
                status=ArchiveStatus.REJECTED,
                rejection_reason="malware_detected",
                threat=scan_result.threat,
            )
        if scan_result.verdict is not ScanVerdict.CLEAN:
            raise ScannerUnavailable("Scanner returned an unknown verdict")

        accepted_key = f"accepted/{attachment_id}"
        self._object_store.move(quarantine_key, accepted_key)
        return ArchiveResult(
            id=attachment_id,
            filename=filename,
            media_type=media_type,
            size_bytes=digesting_stream.size_bytes,
            sha256=digest,
            storage_key=accepted_key,
            status=ArchiveStatus.ACCEPTED,
        )


class _DigestingReader:
    def __init__(self, stream: BinaryIO, *, max_size_bytes: int) -> None:
        self._stream = stream
        self._digest = sha256()
        self._max_size_bytes = max_size_bytes
        self.size_bytes = 0

    @property
    def hexdigest(self) -> str:
        return self._digest.hexdigest()

    def read(self, size: int = -1) -> bytes:
        remaining = self._max_size_bytes - self.size_bytes
        bounded_size = remaining + 1 if size < 0 or size > remaining + 1 else size
        chunk = self._stream.read(bounded_size)
        if len(chunk) > remaining:
            raise ArchiveSizeLimitExceeded(
                f"Upload exceeds the {self._max_size_bytes}-byte archive limit."
            )
        self._digest.update(chunk)
        self.size_bytes += len(chunk)
        return chunk
