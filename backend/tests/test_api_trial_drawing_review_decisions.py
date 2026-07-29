from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import count

from fastapi.testclient import TestClient
from pydantic import ValidationError

from factory_rfq.adapters.memory import InMemoryInquiryRepository
from factory_rfq.api.app import TrialDrawingReviewDecisionPayload, create_app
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
from factory_rfq.manufacturing import ManufacturingAnalysisModule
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
from factory_rfq.trial.inquiry_case import build_inquiry_case_snapshot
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


class _ShadowResumer:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    def resume_shadow_owner_review(
        self,
        *,
        conversation_id: str,
        decision_reference: str,
        approved_by: str,
    ) -> None:
        self.calls.append((conversation_id, decision_reference, approved_by))


class ApiTrialDrawingReviewDecisionTests(unittest.TestCase):
    def test_api_bulk_accept_limit_matches_coordination_limit(self) -> None:
        base = {
            "message_id": "message-001",
            "expected_analysis_revision_id": "revision-001",
            "action": "accept_candidates",
        }
        accepted = TrialDrawingReviewDecisionPayload.model_validate(
            {
                **base,
                "accepted_candidates": [
                    {"candidate_id": f"candidate-{index}"} for index in range(21)
                ],
            }
        )
        self.assertEqual(len(accepted.accepted_candidates), 21)

        with self.assertRaises(ValidationError):
            TrialDrawingReviewDecisionPayload.model_validate(
                {
                    **base,
                    "accepted_candidates": [
                        {"candidate_id": f"candidate-{index}"}
                        for index in range(4_097)
                    ],
                }
            )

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
        self.shadow_resumer = _ShadowResumer()
        self.client = TestClient(
            create_app(
                module=inquiries,
                authenticator=_Authenticator(),
                trial_workspace=self.workspace,
                trial_clock=lambda: NOW,
                owner_actor_id="owner-001",
                drawing_analysis_module=self.drawing_analysis,
                drawing_evidence_image_renderer=_EvidenceImageRenderer(),
                trial_shadow_resumer=self.shadow_resumer,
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

    def test_owner_can_open_a_page_map_without_any_fact_reference(self) -> None:
        response = self.client.get(
            (
                f"/api/v1/trial/drawing-messages/{self.message_id}/revisions/"
                f"{self.analysis_revision_id}/evidence-image"
            ),
            headers={"Authorization": "Bearer owner"},
            params={
                "evidence_ref": f"drawing:{SHA}:page:1",
                "mode": "page",
            },
        )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["content-type"], "image/png")
        self.assertEqual(response.content, b"\x89PNG\r\n\x1a\nowner-evidence")

    def test_owner_can_open_a_region_tile_without_any_fact_reference(self) -> None:
        response = self.client.get(
            (
                f"/api/v1/trial/drawing-messages/{self.message_id}/revisions/"
                f"{self.analysis_revision_id}/evidence-image"
            ),
            headers={"Authorization": "Bearer owner"},
            params={
                "evidence_ref": (
                    f"drawing:{SHA}:page:1:region:0.1,0.2,0.3,0.4"
                ),
                "mode": "crop",
            },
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

    def test_owner_cannot_send_a_stale_reply_while_reanalysis_is_pending(
        self,
    ) -> None:
        conversation = self.workspace.list_conversations()[0]
        case = build_inquiry_case_snapshot(
            conversation=conversation,
            drawing_package=self.workspace.active_drawing_package_snapshot(
                conversation.id,
                include_history=True,
            ),
            model_version="deepseek-v4-pro",
            rule_version="rules-v1",
            knowledge_version="knowledge-v1",
            captured_at=NOW,
        )
        analysis = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)
        self.workspace.record_manufacturing_analysis(analysis)
        requested = self.client.post(
            f"/api/v1/trial/drawing-messages/{self.message_id}/reanalysis",
            headers={
                "Authorization": "Bearer owner",
                "Idempotency-Key": "request-reanalysis-before-owner-reply",
            },
            json={"expected_analysis_revision_id": self.analysis_revision_id},
        )
        self.assertEqual(requested.status_code, 202, requested.text)

        response = self.client.post(
            f"/api/v1/trial/conversations/{conversation.id}/owner-replies",
            headers={
                "Authorization": "Bearer owner",
                "Idempotency-Key": "owner-reply-during-reanalysis",
            },
            json={
                "manufacturing_analysis_id": analysis.id,
                "expected_case_fingerprint": analysis.case_fingerprint,
                "body": "图纸仍在复核，请稍等。",
                "owner_confirmed": True,
            },
        )

        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("drawing analysis is pending", response.json()["detail"])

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
        self.assertEqual(
            self.shadow_resumer.calls,
            [
                (
                    first.json()["inquiry"]["conversation_id"],
                    "drawing-review-command:decision-command-001",
                    "owner-001",
                ),
                (
                    first.json()["inquiry"]["conversation_id"],
                    "drawing-review-command:decision-command-001",
                    "owner-001",
                ),
            ],
        )

    def test_owner_can_accept_all_scope_candidates_with_presented_subject_metadata(
        self,
    ) -> None:
        left = replace(
            self.candidate_6061,
            id="candidate-thread-left",
            value="M6×1-6H",
            subject_ref="hint:left-hole",
            subject_label="左侧孔",
            subject_status="hint",
        )
        right = replace(
            self.candidate_7075,
            id="candidate-thread-right",
            value="M8×1.25-6H",
        )
        review = replace(
            self.review,
            id="review-thread-scope",
            review_type=DrawingReviewType.UNCERTAIN,
            code="drawing_fact_scope_uncertain",
            severity="blocker",
            affected_field="thread",
            candidates=(left, right),
            reason_codes=("same_field_scope_not_proven",),
            relation="scope_uncertain",
            resolution_mode="accept_candidates",
        )
        analysis = replace(
            self.analysis,
            blocker_codes=("drawing_fact_scope_uncertain:thread",),
            review_items=(review,),
        )
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-api-accept-candidates",
                customer_ref="trial-customer",
                redacted_text="两个螺纹分别在不同位置",
                received_at=NOW,
                attachments=(
                    ArchivedAttachmentRef(
                        id=analysis.attachment_id,
                        filename="drawing.pdf",
                        media_type="application/pdf",
                        size_bytes=100,
                        sha256=SHA,
                        storage_key="accepted/attachment-001",
                    ),
                ),
                drawing_analyses=(analysis,),
            )
        )
        revision_id = self.workspace.drawing_analysis_revisions_for_message(
            receipt.message_id
        )[0].id

        response = self.client.post(
            f"/api/v1/trial/drawing-reviews/{review.id}/decisions",
            headers={
                "Authorization": "Bearer owner",
                "Idempotency-Key": "api-accept-candidates",
            },
            json={
                "message_id": receipt.message_id,
                "expected_analysis_revision_id": revision_id,
                "action": "accept_candidates",
                "accepted_candidates": [
                    {"candidate_id": left.id, "subject_label": "左侧孔"},
                    {
                        "candidate_id": right.id,
                        "subject_ref": "feature:right-hole",
                        "subject_label": "右侧孔",
                    },
                ],
            },
        )

        self.assertEqual(response.status_code, 200, response.text)
        item = response.json()["inquiry"]["drawing_analyses"][0]["review_items"][0]
        self.assertEqual(item["relation"], "scope_uncertain")
        self.assertEqual(item["resolution_mode"], "accept_candidates")
        self.assertEqual(item["candidates"][0]["subject_status"], "hint")
        decision = item["current_decision"]
        self.assertEqual(decision["action"], "accept_candidates")
        self.assertEqual(len(decision["accepted_candidates"]), 2)
        self.assertTrue(decision["accepted_candidates"][0]["subject_ref"])
        self.assertEqual(
            {item["candidate_value"] for item in decision["accepted_candidates"]},
            {left.value, right.value},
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
