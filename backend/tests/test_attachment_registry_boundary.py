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
    AttachmentNotFound,
    FileArchive,
    InMemoryAttachmentRegistry,
    ScannerUnavailable,
    ScanResult,
    ScanVerdict,
)


class BoundaryAuthenticator:
    def __init__(self) -> None:
        self._actors = {
            "customer-one": Actor("customer-001", ActorRole.CUSTOMER),
            "customer-two": Actor("customer-002", ActorRole.CUSTOMER),
            "staff": Actor("staff-001", ActorRole.STAFF),
        }

    def authenticate(self, token: str) -> Actor:
        return self._actors[token]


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


class InfectedScanner:
    def scan(self, stream: BinaryIO) -> ScanResult:
        stream.read()
        return ScanResult(ScanVerdict.INFECTED, threat="Eicar-Test-Signature")


class UnavailableScanner:
    def scan(self, stream: BinaryIO) -> ScanResult:
        raise ScannerUnavailable("scanner offline")


class AttachmentRegistryBoundaryTests(unittest.TestCase):
    def setUp(self) -> None:
        ids = count(1)
        module = InquiryModule(
            repository=InMemoryInquiryRepository(),
            clock=lambda: datetime(2026, 7, 13, 10, 0, tzinfo=UTC),
            id_factory=lambda: f"id-{next(ids):03d}",
            owner_actor_id="owner-001",
            quote_delivery_actor_id="quote-delivery-adapter",
        )
        self.registry = InMemoryAttachmentRegistry(
            clock=lambda: datetime(2026, 7, 13, 10, 0, tzinfo=UTC)
        )
        self.archive = FileArchive(
            object_store=MemoryObjectStore(),
            scanner=CleanScanner(),
            id_factory=lambda: "attachment-001",
        )
        self.client = TestClient(
            create_app(
                module=module,
                authenticator=BoundaryAuthenticator(),
                file_archive=self.archive,
                attachment_registry=self.registry,
            )
        )

    def _upload(
        self,
        token: str = "customer-one",
        *,
        customer_ref: str | None = None,
    ) -> dict[str, object]:
        headers = {
            "Authorization": f"Bearer {token}",
            "X-Content-SHA256": (
                "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"
            ),
        }
        if customer_ref is not None:
            headers["X-Customer-Ref"] = customer_ref
        response = self.client.post(
            "/api/v1/attachments",
            headers=headers,
            files={"file": ("drawing.vendor-cad", b"hello", "application/x-vendor-cad")},
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def _receive(self, *, token: str, source_ref: str, attachment_ids: list[str]):
        return self.client.post(
            "/api/v1/inquiries",
            headers={
                "Authorization": f"Bearer {token}",
                "Idempotency-Key": source_ref,
            },
            json={
                "customer_ref": "customer-001",
                "source_ref": source_ref,
                "message": "please quote",
                "attachment_ids": attachment_ids,
            },
        )

    def test_attachment_id_resolves_to_canonical_metadata(self) -> None:
        uploaded = self._upload()

        response = self._receive(
            token="customer-one",
            source_ref="api:message-accepted",
            attachment_ids=[str(uploaded["id"])],
        )

        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(
            response.json()["attachments"],
            [
                {
                    "id": "attachment-001",
                    "filename": "drawing.vendor-cad",
                    "media_type": "application/x-vendor-cad",
                    "size_bytes": 5,
                    "sha256": ("2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"),
                    "storage_key": "accepted/attachment-001",
                }
            ],
        )

    def test_unknown_attachment_id_cannot_enter_an_inquiry(self) -> None:
        response = self._receive(
            token="customer-one",
            source_ref="api:message-unknown",
            attachment_ids=["unknown-attachment"],
        )

        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(response.json()["detail"]["code"], "attachment_not_found")

    def test_customer_cannot_reference_another_customers_attachment(self) -> None:
        uploaded = self._upload(token="customer-two")

        response = self._receive(
            token="customer-one",
            source_ref="api:message-cross-customer",
            attachment_ids=[str(uploaded["id"])],
        )

        self.assertEqual(response.status_code, 403, response.text)
        self.assertEqual(response.json()["detail"]["code"], "attachment_forbidden")

    def test_staff_cannot_reference_an_attachment_bound_to_another_customer(self) -> None:
        uploaded = self._upload(token="staff", customer_ref="customer-002")

        response = self._receive(
            token="staff",
            source_ref="api:staff-cross-customer",
            attachment_ids=[str(uploaded["id"])],
        )

        self.assertEqual(response.status_code, 403, response.text)
        self.assertEqual(response.json()["detail"]["code"], "attachment_forbidden")

    def test_customer_cannot_spoof_the_attachment_target_customer(self) -> None:
        response = self.client.post(
            "/api/v1/attachments",
            headers={
                "Authorization": "Bearer customer-one",
                "X-Customer-Ref": "customer-002",
                "X-Content-SHA256": (
                    "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"
                ),
            },
            files={"file": ("drawing.step", b"hello", "application/step")},
        )

        self.assertEqual(response.status_code, 403, response.text)
        self.assertEqual(response.json()["detail"]["code"], "attachment_forbidden")

    def test_staff_upload_requires_an_explicit_target_customer(self) -> None:
        response = self.client.post(
            "/api/v1/attachments",
            headers={
                "Authorization": "Bearer staff",
                "X-Content-SHA256": (
                    "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"
                ),
            },
            files={"file": ("drawing.step", b"hello", "application/step")},
        )

        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(response.json()["detail"]["code"], "target_customer_ref_required")

    def test_rejected_upload_is_registered_but_cannot_enter_an_inquiry(self) -> None:
        rejected_archive = FileArchive(
            object_store=MemoryObjectStore(),
            scanner=InfectedScanner(),
            id_factory=lambda: "attachment-rejected",
        )
        client = TestClient(
            create_app(
                module=self._new_module(),
                authenticator=BoundaryAuthenticator(),
                file_archive=rejected_archive,
                attachment_registry=self.registry,
            )
        )
        upload = client.post(
            "/api/v1/attachments",
            headers={
                "Authorization": "Bearer customer-one",
                "X-Content-SHA256": (
                    "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"
                ),
            },
            files={"file": ("infected.step", b"hello", "application/step")},
        )
        self.assertEqual(upload.status_code, 422, upload.text)

        response = client.post(
            "/api/v1/inquiries",
            headers={
                "Authorization": "Bearer customer-one",
                "Idempotency-Key": "api:message-rejected",
            },
            json={
                "customer_ref": "customer-001",
                "source_ref": "api:message-rejected",
                "attachment_ids": ["attachment-rejected"],
            },
        )

        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(response.json()["detail"]["code"], "attachment_not_accepted")

    def test_client_supplied_attachment_metadata_is_rejected(self) -> None:
        response = self.client.post(
            "/api/v1/inquiries",
            headers={
                "Authorization": "Bearer staff",
                "Idempotency-Key": "api:forged-metadata",
            },
            json={
                "customer_ref": "customer-001",
                "source_ref": "api:forged-metadata",
                "attachments": [
                    {
                        "id": "attachment-001",
                        "filename": "forged.step",
                        "media_type": "application/step",
                        "size_bytes": 1,
                        "sha256": "0" * 64,
                        "storage_key": "accepted/attachment-001",
                    }
                ],
            },
        )

        self.assertEqual(response.status_code, 422, response.text)

    def test_scanner_outage_leaves_no_referenceable_registry_receipt(self) -> None:
        store = MemoryObjectStore()
        client = TestClient(
            create_app(
                module=self._new_module(),
                authenticator=BoundaryAuthenticator(),
                file_archive=FileArchive(
                    object_store=store,
                    scanner=UnavailableScanner(),
                    id_factory=lambda: "attachment-quarantined",
                ),
                attachment_registry=self.registry,
            )
        )

        upload = client.post(
            "/api/v1/attachments",
            headers={
                "Authorization": "Bearer customer-one",
                "X-Content-SHA256": (
                    "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"
                ),
            },
            files={"file": ("drawing.step", b"hello", "application/step")},
        )

        self.assertEqual(upload.status_code, 503, upload.text)
        self.assertEqual(store.objects, {"quarantine/attachment-quarantined": b"hello"})
        with self.assertRaises(AttachmentNotFound):
            self.registry.resolve_accepted(
                ("attachment-quarantined",),
                actor=Actor("customer-001", ActorRole.CUSTOMER),
                customer_ref="customer-001",
            )

    @staticmethod
    def _new_module() -> InquiryModule:
        ids = count(100)
        return InquiryModule(
            repository=InMemoryInquiryRepository(),
            clock=lambda: datetime(2026, 7, 13, 10, 0, tzinfo=UTC),
            id_factory=lambda: f"id-{next(ids):03d}",
            owner_actor_id="owner-001",
            quote_delivery_actor_id="quote-delivery-adapter",
        )


if __name__ == "__main__":
    unittest.main()
