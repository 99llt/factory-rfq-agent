from __future__ import annotations

import unittest
from datetime import UTC, datetime
from itertools import count

from fastapi.testclient import TestClient

from factory_rfq.adapters.memory import InMemoryInquiryRepository
from factory_rfq.api.app import create_app
from factory_rfq.application.inquiry_module import InquiryModule
from factory_rfq.domain.model import Actor, ActorRole


class WorkflowActorAuthenticator:
    def __init__(self) -> None:
        self._actors = {
            "customer": Actor("customer-001", ActorRole.CUSTOMER),
            "staff": Actor("staff-001", ActorRole.STAFF),
            "owner": Actor("owner-001", ActorRole.OWNER),
            "risk-system": Actor("risk-v1", ActorRole.SYSTEM),
            "pricing-system": Actor("pricing-v1", ActorRole.SYSTEM),
            "channel-system": Actor("quote-delivery-adapter", ActorRole.SYSTEM),
        }

    def authenticate(self, token: str) -> Actor:
        return self._actors[token]


class ApiWorkflowTests(unittest.TestCase):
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
            create_app(module=module, authenticator=WorkflowActorAuthenticator())
        )

    def _post(
        self,
        path: str,
        *,
        token: str,
        command_id: str,
        expected_version: int | None = None,
        json: dict[str, object] | None = None,
    ):
        headers = {
            "Authorization": f"Bearer {token}",
            "Idempotency-Key": command_id,
        }
        if expected_version is not None:
            headers["If-Match"] = str(expected_version)
        return self.client.post(path, headers=headers, json=json or {})

    def test_low_risk_inquiry_reaches_production_release_through_http_commands(self) -> None:
        created = self._post(
            "/api/v1/inquiries",
            token="customer",
            command_id="message-001",
            json={
                "customer_ref": "customer-001",
                "source_ref": "api:message-001",
                "message": "6061 铝件 100 件，请按图报价",
            },
        )
        self.assertEqual(created.status_code, 201, created.text)
        inquiry = created.json()
        inquiry_id = inquiry["id"]

        requirements = self._post(
            f"/api/v1/inquiries/{inquiry_id}/requirements",
            token="staff",
            command_id="requirements-001",
            expected_version=inquiry["version"],
            json={
                "requirements": {
                    "material": "6061-T6",
                    "quantity": 100,
                    "process": "3-axis-milling",
                    "tolerance": "±0.05mm",
                    "requested_delivery_date": "2026-08-01",
                },
                "missing_fields": [],
            },
        )
        self.assertEqual(requirements.status_code, 200, requirements.text)
        inquiry = requirements.json()
        self.assertEqual(inquiry["status"], "ready_for_assessment")

        assessed = self._post(
            f"/api/v1/inquiries/{inquiry_id}/risk-assessments",
            token="risk-system",
            command_id="risk-001",
            expected_version=inquiry["version"],
        )
        self.assertEqual(assessed.status_code, 200, assessed.text)
        inquiry = assessed.json()
        self.assertEqual(inquiry["status"], "auto_quote_candidate")

        drafted = self._post(
            f"/api/v1/inquiries/{inquiry_id}/quote-drafts",
            token="pricing-system",
            command_id="pricing-001",
            expected_version=inquiry["version"],
            json={
                "total_minor": 125_000,
                "currency": "CNY",
                "mode": "automatic",
                "pricing_rule_version": "pricing-v1",
            },
        )
        self.assertEqual(drafted.status_code, 200, drafted.text)
        inquiry = drafted.json()
        quote_version = inquiry["quote_draft"]["version"]

        submitted = self._post(
            f"/api/v1/inquiries/{inquiry_id}/quote-submissions",
            token="staff",
            command_id="submit-001",
            expected_version=inquiry["version"],
            json={"quote_version": quote_version},
        )
        self.assertEqual(submitted.status_code, 200, submitted.text)
        inquiry = submitted.json()

        approved = self._post(
            f"/api/v1/inquiries/{inquiry_id}/quote-reviews",
            token="owner",
            command_id="quote-review-001",
            expected_version=inquiry["version"],
            json={"quote_version": quote_version, "decision": "approved", "note": "同意"},
        )
        self.assertEqual(approved.status_code, 200, approved.text)
        inquiry = approved.json()

        forged_delivery = self._post(
            f"/api/v1/inquiries/{inquiry_id}/quote-deliveries",
            token="risk-system",
            command_id="forged-delivery-001",
            expected_version=inquiry["version"],
            json={"quote_version": quote_version, "delivery_ref": "forged:receipt-001"},
        )
        self.assertEqual(forged_delivery.status_code, 403, forged_delivery.text)
        self.assertEqual(forged_delivery.json()["detail"]["code"], "actor_forbidden")

        sent = self._post(
            f"/api/v1/inquiries/{inquiry_id}/quote-deliveries",
            token="channel-system",
            command_id="delivery-001",
            expected_version=inquiry["version"],
            json={"quote_version": quote_version, "delivery_ref": "wecom:outbound-001"},
        )
        self.assertEqual(sent.status_code, 200, sent.text)
        inquiry = sent.json()

        accepted = self._post(
            f"/api/v1/inquiries/{inquiry_id}/customer-acceptances",
            token="customer",
            command_id="acceptance-001",
            expected_version=inquiry["version"],
            json={"quote_version": quote_version, "evidence_ref": "wecom:message-accepted"},
        )
        self.assertEqual(accepted.status_code, 200, accepted.text)
        inquiry = accepted.json()
        self.assertEqual(inquiry["status"], "production_review_pending")

        released = self._post(
            f"/api/v1/inquiries/{inquiry_id}/production-reviews",
            token="owner",
            command_id="production-review-001",
            expected_version=inquiry["version"],
            json={"quote_version": quote_version, "decision": "approved", "note": "允许生产"},
        )
        self.assertEqual(released.status_code, 200, released.text)
        inquiry = released.json()
        self.assertEqual(inquiry["status"], "production_released")

        revoked = self._post(
            f"/api/v1/inquiries/{inquiry_id}/production-release-revocations",
            token="owner",
            command_id="release-revocation-001",
            expected_version=inquiry["version"],
            json={
                "reason_code": "customer_cancelled",
                "evidence_ref": "wecom:message-cancelled",
            },
        )
        self.assertEqual(revoked.status_code, 200, revoked.text)
        self.assertEqual(revoked.json()["status"], "production_release_revoked")


if __name__ == "__main__":
    unittest.main()
