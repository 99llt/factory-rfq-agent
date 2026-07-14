from __future__ import annotations

import unittest
from datetime import UTC, datetime
from itertools import count

from fastapi.testclient import TestClient

from factory_rfq.adapters.memory import InMemoryInquiryRepository
from factory_rfq.api.app import create_app
from factory_rfq.application.inquiry_module import InquiryModule
from factory_rfq.domain.model import Actor, ActorRole


class StaticActorAuthenticator:
    def __init__(self) -> None:
        self._actors = {
            "customer-one": Actor("customer-001", ActorRole.CUSTOMER),
            "customer-two": Actor("customer-002", ActorRole.CUSTOMER),
            "staff": Actor("staff-001", ActorRole.STAFF),
        }

    def authenticate(self, token: str) -> Actor:
        return self._actors[token]


class ApiSecurityTests(unittest.TestCase):
    def setUp(self) -> None:
        ids = count(1)
        module = InquiryModule(
            repository=InMemoryInquiryRepository(),
            clock=lambda: datetime(2026, 7, 13, 10, 0, tzinfo=UTC),
            id_factory=lambda: f"id-{next(ids):03d}",
            owner_actor_id="owner-001",
            quote_delivery_actor_id="quote-delivery-adapter",
        )
        self.client = TestClient(
            create_app(module=module, authenticator=StaticActorAuthenticator())
        )
        response = self.client.post(
            "/api/v1/inquiries",
            headers={
                "Authorization": "Bearer customer-one",
                "Idempotency-Key": "message-001",
            },
            json={
                "customer_ref": "customer-001",
                "source_ref": "api:message-001",
                "message": "请按图报价",
            },
        )
        self.assertEqual(response.status_code, 201, response.text)
        self.inquiry_id = response.json()["id"]

    def test_inquiry_read_requires_an_authenticated_actor(self) -> None:
        response = self.client.get(f"/api/v1/inquiries/{self.inquiry_id}")

        self.assertEqual(response.status_code, 401)

    def test_customer_cannot_read_another_customers_inquiry(self) -> None:
        response = self.client.get(
            f"/api/v1/inquiries/{self.inquiry_id}",
            headers={"Authorization": "Bearer customer-two"},
        )

        self.assertEqual(response.status_code, 403)

    def test_internal_staff_can_read_an_inquiry(self) -> None:
        response = self.client.get(
            f"/api/v1/inquiries/{self.inquiry_id}",
            headers={"Authorization": "Bearer staff"},
        )

        self.assertEqual(response.status_code, 200)

    def test_customer_cannot_create_an_inquiry_for_another_customer(self) -> None:
        response = self.client.post(
            "/api/v1/inquiries",
            headers={
                "Authorization": "Bearer customer-one",
                "Idempotency-Key": "forged-customer-message",
            },
            json={
                "customer_ref": "customer-002",
                "source_ref": "api:forged-message",
                "message": "伪造客户身份",
            },
        )

        self.assertEqual(response.status_code, 403)

    def test_customer_cannot_forge_an_archived_attachment_reference(self) -> None:
        response = self.client.post(
            "/api/v1/inquiries",
            headers={
                "Authorization": "Bearer customer-one",
                "Idempotency-Key": "forged-attachment-message",
            },
            json={
                "customer_ref": "customer-001",
                "source_ref": "api:forged-attachment",
                "message": "伪造一个未扫描的附件引用",
                "attachments": [
                    {
                        "id": "someone-elses-attachment",
                        "filename": "drawing.step",
                        "media_type": "application/step",
                        "size_bytes": 1,
                        "sha256": "0" * 64,
                        "storage_key": "accepted/someone-elses-attachment",
                    }
                ],
            },
        )

        self.assertEqual(response.status_code, 422)


if __name__ == "__main__":
    unittest.main()
