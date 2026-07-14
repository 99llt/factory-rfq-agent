from __future__ import annotations

import unittest
from datetime import UTC, datetime
from itertools import count

from fastapi.testclient import TestClient

from factory_rfq.adapters.memory import InMemoryInquiryRepository
from factory_rfq.api.app import create_app
from factory_rfq.application.inquiry_module import InquiryModule
from factory_rfq.security import OwnerSessionManager


class ApiOwnerSessionTests(unittest.TestCase):
    def setUp(self) -> None:
        ids = count(1)
        module = InquiryModule(
            repository=InMemoryInquiryRepository(),
            clock=lambda: datetime(2026, 7, 14, 9, 0, tzinfo=UTC),
            id_factory=lambda: f"id-{next(ids):03d}",
            owner_actor_id="owner-001",
            quote_delivery_actor_id="quote-delivery-adapter",
        )
        sessions = OwnerSessionManager(
            owner_id="owner-001",
            password="local-owner-password",
            signing_key="a-long-local-signing-key-for-tests",
            clock=lambda: datetime(2026, 7, 14, 9, 0, tzinfo=UTC),
        )
        self.client = TestClient(
            create_app(
                module=module,
                authenticator=sessions,
                owner_sessions=sessions,
                cors_origins=("http://127.0.0.1:3000",),
            )
        )

    def test_owner_logs_in_once_and_can_use_the_returned_session(self) -> None:
        login = self.client.post(
            "/api/v1/owner-sessions",
            json={"password": "local-owner-password"},
        )

        self.assertEqual(login.status_code, 201, login.text)
        token = login.json()["access_token"]
        created = self.client.post(
            "/api/v1/inquiries",
            headers={
                "Authorization": f"Bearer {token}",
                "Idempotency-Key": "trial-message-001",
            },
            json={
                "customer_ref": "trial-customer",
                "source_ref": "trial:message-001",
                "message": "需要加工 100 个铝合金支架",
            },
        )
        self.assertEqual(created.status_code, 201, created.text)

    def test_wrong_owner_password_does_not_reveal_credential_details(self) -> None:
        response = self.client.post(
            "/api/v1/owner-sessions",
            json={"password": "wrong"},
        )

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["detail"], "Owner credentials are invalid.")

    def test_local_console_can_call_the_api_with_an_owner_session(self) -> None:
        response = self.client.options(
            "/api/v1/owner-sessions",
            headers={
                "Origin": "http://127.0.0.1:3000",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization,content-type",
            },
        )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            response.headers["access-control-allow-origin"],
            "http://127.0.0.1:3000",
        )
        self.assertIn("authorization", response.headers["access-control-allow-headers"].lower())


if __name__ == "__main__":
    unittest.main()
