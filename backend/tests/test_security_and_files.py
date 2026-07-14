from __future__ import annotations

import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from io import BytesIO
from typing import Any, BinaryIO, cast

from factory_rfq.domain.model import Actor, ActorRole
from factory_rfq.files import (
    ArchiveSizeLimitExceeded,
    ArchiveStatus,
    FileArchive,
    InvalidArchiveRequest,
    ScannerUnavailable,
    ScanResult,
    ScanVerdict,
)
from factory_rfq.security import AuthenticationError, JwtActorAuthenticator


class FakeJwtDecoder:
    def __init__(self, claims: dict[str, Any]) -> None:
        self.claims = claims

    def decode(
        self,
        token: str,
        *,
        key: str,
        algorithms: tuple[str, ...],
        audience: str,
        issuer: str,
    ) -> dict[str, Any]:
        return self.claims


class InMemoryObjectStore:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.media_types: dict[str, str] = {}

    def put_stream(self, key: str, stream: BinaryIO, *, media_type: str) -> None:
        chunks: list[bytes] = []
        while chunk := stream.read(3):
            chunks.append(chunk)
        self.objects[key] = b"".join(chunks)
        self.media_types[key] = media_type

    @contextmanager
    def open_read(self, key: str) -> Iterator[BinaryIO]:
        yield BytesIO(self.objects[key])

    def move(self, source_key: str, destination_key: str) -> None:
        self.objects[destination_key] = self.objects.pop(source_key)
        self.media_types[destination_key] = self.media_types.pop(source_key)


class FakeScanner:
    def __init__(self, result: ScanResult) -> None:
        self.result = result
        self.scanned_payloads: list[bytes] = []

    def scan(self, stream: BinaryIO) -> ScanResult:
        self.scanned_payloads.append(stream.read())
        return self.result


class UnavailableScanner:
    def scan(self, stream: BinaryIO) -> ScanResult:
        raise ScannerUnavailable("scanner offline")


class InvalidVerdictScanner:
    def scan(self, stream: BinaryIO) -> ScanResult:
        return ScanResult(cast(ScanVerdict, "unknown"))


class SecurityTests(unittest.TestCase):
    def _authenticator(self, claims: dict[str, Any]) -> JwtActorAuthenticator:
        return JwtActorAuthenticator(
            key="public-key",
            algorithms=("RS256",),
            issuer="https://identity.factory.example",
            audience="factory-rfq",
            owner_subject="owner-001",
            decoder=FakeJwtDecoder(claims),
            clock=lambda: datetime(2026, 7, 13, 10, 0, tzinfo=UTC),
        )

    def test_valid_jwt_claims_authenticate_an_actor(self) -> None:
        authenticator = JwtActorAuthenticator(
            key="public-key",
            algorithms=("RS256",),
            issuer="https://identity.factory.example",
            audience="factory-rfq",
            owner_subject="owner-001",
            decoder=FakeJwtDecoder(
                {
                    "sub": "staff-001",
                    "role": "staff",
                    "iss": "https://identity.factory.example",
                    "aud": "factory-rfq",
                    "exp": 1_800_000_000,
                }
            ),
            clock=lambda: datetime(2026, 7, 13, 10, 0, tzinfo=UTC),
        )

        actor = authenticator.authenticate("signed.jwt.token")

        self.assertEqual(actor, Actor("staff-001", ActorRole.STAFF))

    def test_token_from_another_issuer_is_rejected(self) -> None:
        authenticator = self._authenticator(
            {
                "sub": "staff-001",
                "role": "staff",
                "iss": "https://attacker.example",
                "aud": "factory-rfq",
                "exp": 1_800_000_000,
            }
        )

        with self.assertRaises(AuthenticationError):
            authenticator.authenticate("signed.jwt.token")

    def test_token_for_another_audience_is_rejected(self) -> None:
        authenticator = self._authenticator(
            {
                "sub": "staff-001",
                "role": "staff",
                "iss": "https://identity.factory.example",
                "aud": ["another-service"],
                "exp": 1_800_000_000,
            }
        )

        with self.assertRaises(AuthenticationError):
            authenticator.authenticate("signed.jwt.token")

    def test_expired_token_is_rejected(self) -> None:
        authenticator = self._authenticator(
            {
                "sub": "staff-001",
                "role": "staff",
                "iss": "https://identity.factory.example",
                "aud": "factory-rfq",
                "exp": 1_700_000_000,
            }
        )

        with self.assertRaises(AuthenticationError):
            authenticator.authenticate("signed.jwt.token")

    def test_owner_role_is_bound_to_the_configured_owner_subject(self) -> None:
        authenticator = self._authenticator(
            {
                "sub": "forged-owner",
                "role": "owner",
                "iss": "https://identity.factory.example",
                "aud": "factory-rfq",
                "exp": 1_800_000_000,
            }
        )

        with self.assertRaises(AuthenticationError):
            authenticator.authenticate("signed.jwt.token")

    def test_missing_subject_is_rejected_as_an_authentication_error(self) -> None:
        authenticator = self._authenticator(
            {
                "role": "staff",
                "iss": "https://identity.factory.example",
                "aud": "factory-rfq",
                "exp": 1_800_000_000,
            }
        )

        with self.assertRaises(AuthenticationError):
            authenticator.authenticate("signed.jwt.token")


class FileArchiveTests(unittest.TestCase):
    def test_oversized_file_is_stopped_before_it_can_leave_quarantine(self) -> None:
        store = InMemoryObjectStore()
        scanner = FakeScanner(ScanResult(ScanVerdict.CLEAN))
        archive = FileArchive(
            object_store=store,
            scanner=scanner,
            id_factory=lambda: "attachment-too-large",
            max_size_bytes=4,
        )

        with self.assertRaises(ArchiveSizeLimitExceeded):
            archive.archive(
                BytesIO(b"hello"),
                declared_sha256=(
                    "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"
                ),
                filename="large.step",
                media_type="application/step",
            )

        self.assertEqual(store.objects, {})
        self.assertEqual(scanner.scanned_payloads, [])

    def test_clean_file_is_streamed_through_quarantine_and_accepted(self) -> None:
        store = InMemoryObjectStore()
        scanner = FakeScanner(ScanResult(ScanVerdict.CLEAN))
        archive = FileArchive(
            object_store=store,
            scanner=scanner,
            id_factory=lambda: "attachment-001",
        )

        result = archive.archive(
            BytesIO(b"hello"),
            declared_sha256="2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824",
            filename="drawing.step",
            media_type="application/step",
        )

        self.assertEqual(result.status, ArchiveStatus.ACCEPTED)
        self.assertEqual(result.storage_key, "accepted/attachment-001")
        self.assertEqual(result.size_bytes, 5)
        self.assertEqual(
            result.sha256,
            "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824",
        )
        self.assertEqual(scanner.scanned_payloads, [b"hello"])
        self.assertEqual(store.objects, {"accepted/attachment-001": b"hello"})

    def test_sha256_mismatch_is_rejected_without_scanning(self) -> None:
        store = InMemoryObjectStore()
        scanner = FakeScanner(ScanResult(ScanVerdict.CLEAN))
        archive = FileArchive(
            object_store=store,
            scanner=scanner,
            id_factory=lambda: "attachment-002",
        )

        result = archive.archive(
            BytesIO(b"hello"),
            declared_sha256="e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
            filename="drawing.step",
            media_type="application/step",
        )

        self.assertEqual(result.status, ArchiveStatus.REJECTED)
        self.assertEqual(result.storage_key, "rejected/attachment-002")
        self.assertEqual(result.rejection_reason, "sha256_mismatch")
        self.assertEqual(scanner.scanned_payloads, [])
        self.assertEqual(store.objects, {"rejected/attachment-002": b"hello"})

    def test_infected_file_is_moved_from_quarantine_to_rejected(self) -> None:
        store = InMemoryObjectStore()
        scanner = FakeScanner(ScanResult(ScanVerdict.INFECTED, threat="Eicar-Test-Signature"))
        archive = FileArchive(
            object_store=store,
            scanner=scanner,
            id_factory=lambda: "attachment-003",
        )

        result = archive.archive(
            BytesIO(b"hello"),
            declared_sha256="2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824",
            filename="suspicious.step",
            media_type="application/step",
        )

        self.assertEqual(result.status, ArchiveStatus.REJECTED)
        self.assertEqual(result.storage_key, "rejected/attachment-003")
        self.assertEqual(result.rejection_reason, "malware_detected")
        self.assertEqual(result.threat, "Eicar-Test-Signature")
        self.assertEqual(scanner.scanned_payloads, [b"hello"])
        self.assertEqual(store.objects, {"rejected/attachment-003": b"hello"})

    def test_scanner_outage_leaves_the_file_in_quarantine(self) -> None:
        store = InMemoryObjectStore()
        archive = FileArchive(
            object_store=store,
            scanner=UnavailableScanner(),
            id_factory=lambda: "attachment-004",
        )

        with self.assertRaises(ScannerUnavailable):
            archive.archive(
                BytesIO(b"hello"),
                declared_sha256=(
                    "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"
                ),
                filename="drawing.step",
                media_type="application/step",
            )

        self.assertEqual(store.objects, {"quarantine/attachment-004": b"hello"})

    def test_malformed_declared_sha256_is_rejected_before_upload(self) -> None:
        store = InMemoryObjectStore()
        archive = FileArchive(
            object_store=store,
            scanner=FakeScanner(ScanResult(ScanVerdict.CLEAN)),
            id_factory=lambda: "attachment-005",
        )

        with self.assertRaises(InvalidArchiveRequest):
            archive.archive(
                BytesIO(b"hello"),
                declared_sha256="not-a-sha256",
                filename="drawing.step",
                media_type="application/step",
            )

        self.assertEqual(store.objects, {})

    def test_unknown_scanner_verdict_cannot_accept_a_file(self) -> None:
        store = InMemoryObjectStore()
        archive = FileArchive(
            object_store=store,
            scanner=InvalidVerdictScanner(),
            id_factory=lambda: "attachment-006",
        )

        with self.assertRaises(ScannerUnavailable):
            archive.archive(
                BytesIO(b"hello"),
                declared_sha256=(
                    "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"
                ),
                filename="drawing.step",
                media_type="application/step",
            )

        self.assertEqual(store.objects, {"quarantine/attachment-006": b"hello"})


if __name__ == "__main__":
    unittest.main()
