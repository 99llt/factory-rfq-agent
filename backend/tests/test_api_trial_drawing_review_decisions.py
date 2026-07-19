from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta
from itertools import count

from fastapi.testclient import TestClient

from factory_rfq.adapters.memory import InMemoryInquiryRepository
from factory_rfq.api.app import create_app
from factory_rfq.application.inquiry_module import InquiryModule
from factory_rfq.domain.model import Actor, ActorRole, ArchivedAttachmentRef
from factory_rfq.domain.risk import ManualOnlyRiskPolicy
from factory_rfq.drawing.analysis_module import (
    DrawingAnalysisModule,
    InMemoryDrawingAnalysisRepository,
)
from factory_rfq.drawing.evidence_images import (
    DrawingEvidenceImageMode,
    DrawingEvidenceImageRegion,
)
from factory_rfq.trial.contracts import (
    DrawingAnalysisRevisionVersions,
    DrawingAnalysisSnapshot,
    DrawingEvidenceSnapshot,
    DrawingReviewCandidateSnapshot,
    DrawingReviewItemSnapshot,
    DrawingReviewType,
    ReceiveCustomerMessage,
    SettleDrawingReanalysis,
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


class _EvidenceImageRenderer:
    def render(
        self,
        attachment: ArchivedAttachmentRef,
        evidence: DrawingEvidenceImageRegion,
        *,
        mode: DrawingEvidenceImageMode,
    ) -> bytes:
        del attachment, evidence, mode
        return b"\x89PNG\r\n\x1a\nowner-evidence"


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
        self.evidence_ref = evidence_ref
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
        self.analysis_revision_id = (
            self.workspace.drawing_analysis_revisions_for_message(self.message_id)[0].id
        )
        inquiries = InquiryModule(
            repository=InMemoryInquiryRepository(),
            clock=lambda: NOW,
            id_factory=lambda: f"inquiry-{next(ids):04d}",
            owner_actor_id="owner-001",
            quote_delivery_actor_id="quote-delivery",
            risk_policy=ManualOnlyRiskPolicy(),
        )
        self.drawing_analysis = DrawingAnalysisModule(
            repository=InMemoryDrawingAnalysisRepository(),
            clock=lambda: NOW,
            id_factory=lambda: "drawing-task-reanalysis-api",
            analyzer_version="analyzer-api-v2",
            model_version="model-api-v2",
            prompt_version="prompt-api-v2",
            verifier_version="verifier-api-v2",
            policy_version="policy-api-v2",
        )
        self.client = TestClient(
            create_app(
                module=inquiries,
                authenticator=_Authenticator(),
                trial_workspace=self.workspace,
                trial_clock=lambda: NOW,
                owner_actor_id="owner-001",
                drawing_analysis_module=self.drawing_analysis,
                drawing_evidence_image_renderer=_EvidenceImageRenderer(),
            )
        )

    def test_owner_can_read_a_revision_bound_evidence_png(self) -> None:
        response = self.client.get(
            (
                f"/api/v1/trial/drawing-messages/{self.message_id}/revisions/"
                f"{self.analysis_revision_id}/evidence-image"
            ),
            headers={"Authorization": "Bearer owner"},
            params={"evidence_ref": self.evidence_ref, "mode": "crop"},
        )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["content-type"], "image/png")
        self.assertEqual(response.content, b"\x89PNG\r\n\x1a\nowner-evidence")

    def test_evidence_image_rejects_a_reference_not_in_the_revision(self) -> None:
        response = self.client.get(
            (
                f"/api/v1/trial/drawing-messages/{self.message_id}/revisions/"
                f"{self.analysis_revision_id}/evidence-image"
            ),
            headers={"Authorization": "Bearer owner"},
            params={"evidence_ref": f"drawing:{SHA}:page:1:forged", "mode": "page"},
        )

        self.assertEqual(response.status_code, 404, response.text)

    def test_drawing_revision_reads_require_the_fixed_owner(self) -> None:
        route = (
            f"/api/v1/trial/drawing-messages/{self.message_id}/revisions/"
            f"{self.analysis_revision_id}"
        )

        missing = self.client.get(route)
        other_owner = self.client.get(
            route,
            headers={"Authorization": "Bearer other-owner"},
        )

        self.assertEqual(missing.status_code, 401, missing.text)
        self.assertEqual(other_owner.status_code, 403, other_owner.text)

    def test_owner_can_replay_the_complete_version_one_after_version_two_is_active(
        self,
    ) -> None:
        v2_evidence_ref = f"drawing:{SHA}:page:1:vision:v2"
        v2_evidence = DrawingEvidenceSnapshot(
            attachment_id=self.analysis.attachment_id,
            attachment_sha256=SHA,
            ref=v2_evidence_ref,
            page=1,
            kind="vision_region",
            excerpt="7075-T6",
            normalized_bbox=(0.3, 0.4, 0.2, 0.1),
        )
        v2_candidate = DrawingReviewCandidateSnapshot(
            id="candidate-v2-7075",
            value="7075-T6",
            confidence=0.88,
            evidence=(v2_evidence,),
        )
        v2_review = DrawingReviewItemSnapshot(
            id="review-material-v2",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_requires_review",
            severity="warning",
            affected_field="material",
            candidates=(v2_candidate,),
            evidence_refs=(v2_evidence_ref,),
        )
        self.workspace.settle_drawing_reanalysis(
            SettleDrawingReanalysis(
                command_id="settle-api-history-v2",
                message_id=self.message_id,
                source_task_id="task-api-history-v2",
                source_report_id="report-api-history-v2",
                expected_active_revision_id=self.analysis_revision_id,
                analyses=(
                    DrawingAnalysisSnapshot(
                        attachment_id=self.analysis.attachment_id,
                        attachment_sha256=SHA,
                        disposition="review_required",
                        facts=(),
                        blocker_codes=(),
                        parser_version="fixture-v3-v2",
                        review_items=(v2_review,),
                    ),
                ),
                versions=DrawingAnalysisRevisionVersions(
                    analyzer="analyzer-history-v2",
                    model="vision-history-v2",
                    prompt="prompt-history-v2",
                    verifier="verifier-history-v2",
                    policy="policy-history-v2",
                ),
                recorded_at=NOW + timedelta(minutes=1),
            )
        )

        response = self.client.get(
            (
                f"/api/v1/trial/drawing-messages/{self.message_id}/revisions/"
                f"{self.analysis_revision_id}"
            ),
            headers={"Authorization": "Bearer owner"},
        )

        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["revision"]["id"], self.analysis_revision_id)
        self.assertFalse(payload["revision"]["is_active"])
        self.assertEqual(
            payload["analyses"][0]["review_items"][0]["candidates"][0]["value"],
            "6061-T6",
        )
        self.assertEqual(payload["decisions"], [])
        self.assertEqual(payload["carry_forwards"], [])

    def test_owner_can_request_idempotent_reanalysis_and_the_ui_shows_pending(
        self,
    ) -> None:
        route = f"/api/v1/trial/drawing-messages/{self.message_id}/reanalysis"
        headers = {
            "Authorization": "Bearer owner",
            "Idempotency-Key": "request-reanalysis-api-v2",
        }
        payload = {"expected_analysis_revision_id": self.analysis_revision_id}

        first = self.client.post(route, headers=headers, json=payload)
        repeated = self.client.post(route, headers=headers, json=payload)

        self.assertEqual(first.status_code, 202, first.text)
        self.assertEqual(repeated.status_code, 202, repeated.text)
        self.assertEqual(repeated.json(), first.json())
        active = first.json()["inquiry"]["active_drawing_analysis_revision"]
        self.assertTrue(active["reanalysis_pending"])
        package = self.workspace.drawing_package_snapshot(self.message_id)
        self.assertTrue(package.pending)
        assert package.pending_reanalysis is not None
        self.assertEqual(
            package.pending_reanalysis.source_task_id,
            "drawing-task-reanalysis-api",
        )
        self.assertEqual(
            self.workspace.drawing_quote_gate(
                first.json()["inquiry"]["conversation_id"]
            ).manual_blocker_ids,
            (f"drawing_analysis_pending:{self.message_id}",),
        )

    def test_owner_cannot_decide_the_old_revision_while_reanalysis_is_pending(
        self,
    ) -> None:
        requested = self.client.post(
            f"/api/v1/trial/drawing-messages/{self.message_id}/reanalysis",
            headers={
                "Authorization": "Bearer owner",
                "Idempotency-Key": "request-before-old-decision",
            },
            json={"expected_analysis_revision_id": self.analysis_revision_id},
        )
        self.assertEqual(requested.status_code, 202, requested.text)

        decision = self.client.post(
            f"/api/v1/trial/drawing-reviews/{self.review.id}/decisions",
            headers={
                "Authorization": "Bearer owner",
                "Idempotency-Key": "old-decision-during-reanalysis",
            },
            json={
                "message_id": self.message_id,
                "expected_analysis_revision_id": self.analysis_revision_id,
                "action": "choose",
                "candidate_id": self.candidate_6061.id,
            },
        )

        self.assertEqual(decision.status_code, 409, decision.text)
        self.assertEqual(
            self.workspace.drawing_review_decisions_for_message(self.message_id),
            (),
        )

    def test_owner_choice_is_idempotent_visible_and_does_not_mutate_analysis(self) -> None:
        route = f"/api/v1/trial/drawing-reviews/{self.review.id}/decisions"
        payload = {
            "message_id": self.message_id,
            "expected_analysis_revision_id": self.analysis_revision_id,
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
        self.assertEqual(
            item["current_decision"]["analysis_revision_id"],
            self.analysis_revision_id,
        )
        self.assertEqual(len(item["decision_history"]), 1)
        self.assertEqual(
            self.workspace.drawing_analyses_for_message(self.message_id),
            (self.analysis,),
        )

    def test_endpoint_rejects_foreign_candidate_and_non_configured_owner(self) -> None:
        route = f"/api/v1/trial/drawing-reviews/{self.review.id}/decisions"
        payload = {
            "message_id": self.message_id,
            "expected_analysis_revision_id": self.analysis_revision_id,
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

    def test_endpoint_rejects_a_decision_from_a_stale_owner_view(self) -> None:
        response = self.client.post(
            f"/api/v1/trial/drawing-reviews/{self.review.id}/decisions",
            headers={
                "Authorization": "Bearer owner",
                "Idempotency-Key": "decision-command-stale",
            },
            json={
                "message_id": self.message_id,
                "expected_analysis_revision_id": "inactive-analysis-revision",
                "action": "choose",
                "candidate_id": self.candidate_6061.id,
            },
        )

        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(
            response.json()["detail"],
            "图纸分析结果已更新，请刷新页面后重新确认。",
        )
        self.assertEqual(
            self.workspace.drawing_review_decisions_for_message(self.message_id),
            (),
        )


if __name__ == "__main__":
    unittest.main()
