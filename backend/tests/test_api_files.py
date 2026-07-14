from __future__ import annotations

import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from io import BytesIO
from itertools import count
from typing import BinaryIO

from fastapi.testclient import TestClient

from factory_rfq.adapters.memory import InMemoryInquiryRepository
from factory_rfq.api.app import create_app
from factory_rfq.application.inquiry_module import InquiryModule
from factory_rfq.domain.model import Actor, ActorRole
from factory_rfq.files import (
    FileArchive,
    InMemoryAttachmentRegistry,
    ScanResult,
    ScanVerdict,
)


class StaffAuthenticator:
    def authenticate(self, token: str) -> Actor:
        if token != "staff-token":
            raise ValueError("invalid token")
        return Actor("staff-001", ActorRole.STAFF)


class MemoryObjectStore:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.media_types: dict[str, str] = {}

    def put_stream(self, key: str, stream, *, media_type: str) -> None:
        self.objects[key] = stream.read()
        self.media_types[key] = media_type

    @contextmanager
    def open_read(self, key: str) -> Iterator[BinaryIO]:
        yield BytesIO(self.objects[key])

    def move(self, source_key: str, destination_key: str) -> None:
        self.objects[destination_key] = self.objects.pop(source_key)
        self.media_types[destination_key] = self.media_types.pop(source_key)


class CleanScanner:
    def scan(self, stream: BinaryIO) -> ScanResult:
        stream.read()
        return ScanResult(ScanVerdict.CLEAN)


class ApiFileTests(unittest.TestCase):
    def setUp(self) -> None:
        ids = count(1)
        module = InquiryModule(
            repository=InMemoryInquiryRepository(),
            clock=lambda: datetime(2026, 7, 13, 10, 0, tzinfo=UTC),
            id_factory=lambda: f"id-{next(ids):03d}",
            owner_actor_id="owner-001",
            quote_delivery_actor_id="quote-delivery-adapter",
        )
        archive = FileArchive(
            object_store=MemoryObjectStore(),
            scanner=CleanScanner(),
            id_factory=lambda: "attachment-001",
        )
        self.client = TestClient(
            create_app(
                module=module,
                authenticator=StaffAuthenticator(),
                file_archive=archive,
                attachment_registry=InMemoryAttachmentRegistry(
                    clock=lambda: datetime(2026, 7, 13, 10, 0, tzinfo=UTC)
                ),
            )
        )

    def test_authenticated_staff_can_archive_an_arbitrary_drawing_format(self) -> None:
        response = self.client.post(
            "/api/v1/attachments",
            headers={
                "Authorization": "Bearer staff-token",
                "X-Content-SHA256": (
                    "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"
                ),
                "X-Customer-Ref": "customer-001",
            },
            files={"file": ("drawing.vendor-cad", b"hello", "application/octet-stream")},
        )

        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.json()["status"], "accepted")
        self.assertEqual(response.json()["filename"], "drawing.vendor-cad")
        self.assertEqual(response.json()["storage_key"], "accepted/attachment-001")

    def test_attachment_upload_requires_authentication(self) -> None:
        response = self.client.post(
            "/api/v1/attachments",
            headers={"X-Content-SHA256": "0" * 64},
            files={"file": ("drawing.step", b"hello", "application/step")},
        )

        self.assertEqual(response.status_code, 401)

    def test_attachment_upload_fails_closed_without_a_registry(self) -> None:
        ids = count(100)
        module = InquiryModule(
            repository=InMemoryInquiryRepository(),
            clock=lambda: datetime(2026, 7, 13, 10, 0, tzinfo=UTC),
            id_factory=lambda: f"id-{next(ids):03d}",
            owner_actor_id="owner-001",
            quote_delivery_actor_id="quote-delivery-adapter",
        )
        archive = FileArchive(
            object_store=MemoryObjectStore(),
            scanner=CleanScanner(),
            id_factory=lambda: "attachment-unregistered",
        )
        client = TestClient(
            create_app(
                module=module,
                authenticator=StaffAuthenticator(),
                file_archive=archive,
            )
        )

        response = client.post(
            "/api/v1/attachments",
            headers={
                "Authorization": "Bearer staff-token",
                "X-Content-SHA256": (
                    "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"
                ),
                "X-Customer-Ref": "customer-001",
            },
            files={"file": ("drawing.step", b"hello", "application/step")},
        )

        self.assertEqual(response.status_code, 503, response.text)


if __name__ == "__main__":
    unittest.main()
