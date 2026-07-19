from __future__ import annotations

import unittest
from datetime import UTC, datetime
from itertools import count

from fastapi.testclient import TestClient

from factory_rfq.adapters.memory import InMemoryInquiryRepository
from factory_rfq.api.app import create_app
from factory_rfq.application.inquiry_module import InquiryModule
from factory_rfq.domain.model import Actor, ActorRole, ArchivedAttachmentRef
from factory_rfq.domain.risk import ManualOnlyRiskPolicy
from factory_rfq.trial.contracts import (
    DrawingAnalysisSnapshot,
    DrawingEvidenceSnapshot,
    DrawingReviewCandidateSnapshot,
    DrawingReviewItemSnapshot,
    DrawingReviewType,
    ReceiveCustomerMessage,
)
from factory_rfq.trial.memory import InMemoryTrialEventStore
from factory_rfq.trial.workspace import TrialWorkspace

NOW = datetime(2026, 7, 19, 16, 0, tzinfo=UTC)
SHA = "d" * 64


class _Authenticator:
    def authenticate(self, token: str) -> Actor:
        return {
            "owner": Actor("owner-001", ActorRole.OWNER),
            "other-owner": Actor("owner-999", ActorRole.OWNER),
        }[token]


class ApiTrialDrawingReviewDecisionTests(unittest.TestCase):
    def setUp(self) -> None:
        ids = count(1)
        self.workspace = TrialWorkspace(
            event_store=InMemoryTrialEventStore(),
            id_factory=lambda: f"id-{next(ids):04d}",
        )
        attachment = ArchivedAttachmentRef(
            id="attachment-001",
            filename="drawing.pdf",
            media_type="application/pdf",
            size_bytes=100,
            sha256=SHA,
            storage_key="accepted/attachment-001",
        )
        evidence_ref = f"drawing:{SHA}:page:1:line:8"
        evidence = DrawingEvidenceSnapshot(
            attachment_id=attachment.id,
            attachment_sha256=SHA,
            ref=evidence_ref,
            page=1,
            line=8,
            kind="vision_region",
            excerpt="6061-T6 / 7075-T6",
        )
        self.candidate_6061 = DrawingReviewCandidateSnapshot(
            id="candidate-6061",
            value="6061-T6",
            confidence=0.83,
            evidence=(evidence,),
        )
        self.candidate_7075 = DrawingReviewCandidateSnapshot(
            id="candidate-7075",
            value="7075-T6",
            confidence=0.71,
            evidence=(evidence,),
        )
        self.review = DrawingReviewItemSnapshot(
            id="review-material-001",
            review_type=DrawingReviewType.CONFLICT,
            code="drawing_fact_conflict",
            severity="blocker",
            affected_field="material",
            candidates=(self.candidate_6061, self.candidate_7075),
            evidence_refs=(evidence_ref,),
            reason_codes=("document_single_value_differs",),
        )
        self.analysis = DrawingAnalysisSnapshot(
            attachment_id=attachment.id,
            attachment_sha256=SHA,
            disposition="review_required",
            facts=(),
            blocker_codes=("drawing_fact_conflict:material",),
            parser_version="fixture-v3",
            review_items=(self.review,),
        )
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-001",
                customer_ref="trial-customer",
                redacted_text="请按图报价",
                received_at=NOW,
                attachments=(attachment,),
                drawing_analyses=(self.analysis,),
            )
        )
        self.message_id = receipt.message_id
        inquiries = InquiryModule(
            repository=InMemoryInquiryRepository(),
            clock=lambda: NOW,
            id_factory=lambda: f"inquiry-{next(ids):04d}",
            owner_actor_id="owner-001",
            quote_delivery_actor_id="quote-delivery",
            risk_policy=ManualOnlyRiskPolicy(),
        )
        self.client = TestClient(
            create_app(
                module=inquiries,
                authenticator=_Authenticator(),
                trial_workspace=self.workspace,
                trial_clock=lambda: NOW,
                owner_actor_id="owner-001",
            )
        )

    def test_owner_choice_is_idempotent_visible_and_does_not_mutate_analysis(self) -> None:
        route = f"/api/v1/trial/drawing-reviews/{self.review.id}/decisions"
        payload = {
            "message_id": self.message_id,
            "action": "choose",
            "candidate_id": self.candidate_7075.id,
            "note": "已对照图纸确认",
        }
        headers = {
            "Authorization": "Bearer owner",
            "Idempotency-Key": "decision-command-001",
        }

        first = self.client.post(route, headers=headers, json=payload)
        repeated = self.client.post(route, headers=headers, json=payload)

        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(repeated.status_code, 200, repeated.text)
        self.assertEqual(repeated.json(), first.json())
        item = first.json()["inquiry"]["drawing_analyses"][0]["review_items"][0]
        self.assertEqual(item["state"], "resolved")
        self.assertEqual(item["current_decision"]["action"], "choose")
        self.assertEqual(item["current_decision"]["resolved_value"], "7075-T6")
        self.assertEqual(len(item["decision_history"]), 1)
        self.assertEqual(
            self.workspace.drawing_analyses_for_message(self.message_id),
            (self.analysis,),
        )

    def test_endpoint_rejects_foreign_candidate_and_non_configured_owner(self) -> None:
        route = f"/api/v1/trial/drawing-reviews/{self.review.id}/decisions"
        payload = {
            "message_id": self.message_id,
            "action": "choose",
            "candidate_id": "candidate-from-another-review",
        }

        invalid = self.client.post(
            route,
            headers={
                "Authorization": "Bearer owner",
                "Idempotency-Key": "decision-command-invalid",
            },
            json=payload,
        )
        forbidden = self.client.post(
            route,
            headers={
                "Authorization": "Bearer other-owner",
                "Idempotency-Key": "decision-command-forbidden",
            },
            json={**payload, "candidate_id": self.candidate_6061.id},
        )

        self.assertEqual(invalid.status_code, 422, invalid.text)
        self.assertIn("candidate", invalid.json()["detail"])
        self.assertEqual(forbidden.status_code, 403, forbidden.text)


if __name__ == "__main__":
    unittest.main()
