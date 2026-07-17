from __future__ import annotations

import unittest
from datetime import UTC, datetime
from itertools import count

from fastapi.testclient import TestClient

from factory_rfq.adapters.memory import InMemoryInquiryRepository
from factory_rfq.api.app import create_app
from factory_rfq.application.inquiry_module import InquiryModule
from factory_rfq.domain.model import Actor, ActorRole
from factory_rfq.drawing import (
    DrawingAnalysisRequest,
    DrawingAnalysisResult,
    DrawingDisposition,
    DrawingEvidence,
    DrawingEvidenceKind,
    DrawingFact,
    DrawingFactKind,
)
from factory_rfq.drawing.analysis_module import (
    DrawingAnalysisModule,
    InMemoryDrawingAnalysisRepository,
)
from factory_rfq.files import (
    ArchiveResult,
    ArchiveStatus,
    InMemoryAttachmentRegistry,
)
from factory_rfq.trial.memory import InMemoryTrialEventStore
from factory_rfq.trial.workspace import TrialWorkspace


class DrawingAuthenticator:
    def authenticate(self, token: str) -> Actor:
        actors = {
            "owner": Actor("owner-001", ActorRole.OWNER),
            "staff": Actor("staff-001", ActorRole.STAFF),
        }
        return actors[token]


class RecordingDrawingUnderstanding:
    def __init__(self) -> None:
        self.requests: list[DrawingAnalysisRequest] = []
        self.return_mismatched_identity = False

    def analyze(self, request: DrawingAnalysisRequest) -> DrawingAnalysisResult:
        self.requests.append(request)
        attachment_id = (
            "attachment-other"
            if self.return_mismatched_identity
            else request.attachment_id
        )
        attachment_sha256 = "b" * 64 if self.return_mismatched_identity else request.sha256
        evidence = DrawingEvidence(
            attachment_id=attachment_id,
            attachment_sha256=attachment_sha256,
            page=1,
            line=2,
            text="材料：6061-T6",
            kind=DrawingEvidenceKind.PDF_TEXT,
        )
        return DrawingAnalysisResult(
            attachment_id=attachment_id,
            attachment_sha256=attachment_sha256,
            disposition=DrawingDisposition.ANALYZED,
            facts=(DrawingFact(DrawingFactKind.MATERIAL, "6061-T6", 0.98, evidence),),
            blocker_codes=(),
            warnings=(),
            parser_version="fixture-v1",
            pages_processed=1,
        )


class ApiDrawingAnalysisTests(unittest.TestCase):
    def setUp(self) -> None:
        ids = count(1)
        module = InquiryModule(
            repository=InMemoryInquiryRepository(),
            clock=lambda: datetime(2026, 7, 15, 10, 0, tzinfo=UTC),
            id_factory=lambda: f"id-{next(ids):03d}",
            owner_actor_id="owner-001",
            quote_delivery_actor_id="quote-delivery-adapter",
        )
        self.registry = InMemoryAttachmentRegistry(
            clock=lambda: datetime(2026, 7, 15, 10, 0, tzinfo=UTC)
        )
        self.registry.register(
            ArchiveResult(
                id="attachment-001",
                filename="part.pdf",
                media_type="application/pdf",
                size_bytes=20,
                sha256="a" * 64,
                storage_key="accepted/attachment-001",
                status=ArchiveStatus.ACCEPTED,
            ),
            uploaded_by=Actor("owner-001", ActorRole.OWNER),
            customer_ref="trial-customer",
        )
        self.drawing = RecordingDrawingUnderstanding()
        self.package_repository = InMemoryDrawingAnalysisRepository()
        self.package_analysis = DrawingAnalysisModule(
            repository=self.package_repository,
            clock=lambda: datetime(2026, 7, 15, 10, 0, tzinfo=UTC),
            id_factory=lambda: f"drawing-task-{next(ids):03d}",
            analyzer_version="package-analysis-v2",
            model_version="qwen-vision-test-snapshot",
            prompt_version="drawing-vision-v1",
            verifier_version="drawing-verifier-v2",
            policy_version="drawing-review-policy-v1",
        )
        self.trial_workspace = TrialWorkspace(
            event_store=InMemoryTrialEventStore(),
            id_factory=lambda: f"trial-{next(ids):03d}",
        )
        self.client = TestClient(
            create_app(
                module=module,
                authenticator=DrawingAuthenticator(),
                attachment_registry=self.registry,
                drawing_understanding=self.drawing,
                drawing_analysis_module=self.package_analysis,
                trial_workspace=self.trial_workspace,
                trial_owner_actor_id="owner-001",
            )
        )

    def test_fixed_owner_can_analyze_an_accepted_customer_attachment(self) -> None:
        response = self.client.post(
            "/api/v1/drawing-analyses",
            headers={"Authorization": "Bearer owner", "Idempotency-Key": "drawing-001"},
            json={
                "attachment_id": "attachment-001",
                "customer_ref": "trial-customer",
                "inquiry_id": "inquiry-001",
                "inquiry_version": 3,
            },
        )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["facts"][0]["kind"], "material")
        self.assertEqual(response.json()["facts"][0]["evidence"]["page"], 1)
        request = self.drawing.requests[0]
        self.assertEqual(request.attachment_id, "attachment-001")
        self.assertEqual(request.inquiry_id, "inquiry-001")
        self.assertEqual(request.inquiry_version, 3)

    def test_non_owner_cannot_run_drawing_analysis(self) -> None:
        response = self.client.post(
            "/api/v1/drawing-analyses",
            headers={"Authorization": "Bearer staff", "Idempotency-Key": "drawing-002"},
            json={"attachment_id": "attachment-001", "customer_ref": "trial-customer"},
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.drawing.requests, [])

    def test_owner_can_queue_an_explicit_part_package_and_poll_its_status(self) -> None:
        response = self.client.post(
            "/api/v1/drawing-analysis-tasks",
            headers={"Authorization": "Bearer owner", "Idempotency-Key": "package-001"},
            json={
                "package_id": "part-package-001",
                "package_version": 1,
                "customer_ref": "trial-customer",
                "inquiry_id": "inquiry-001",
                "inquiry_version": 3,
                "declared_part_ref": "PART-001",
                "declared_revision": "D",
                "attachments": [
                    {
                        "attachment_id": "attachment-001",
                        "role": "primary_drawing",
                    }
                ],
            },
        )

        self.assertEqual(response.status_code, 202, response.text)
        receipt = response.json()
        self.assertEqual(receipt["status"], "queued")
        self.assertFalse(receipt["reused"])

        status_response = self.client.get(
            f"/api/v1/drawing-analysis-tasks/{receipt['task_id']}",
            headers={"Authorization": "Bearer owner"},
        )
        self.assertEqual(status_response.status_code, 200, status_response.text)
        self.assertEqual(status_response.json()["status"], "queued")

        summary_response = self.client.get(
            f"/api/v1/drawing-analysis-tasks/{receipt['task_id']}/summary",
            headers={"Authorization": "Bearer owner"},
        )
        self.assertEqual(summary_response.status_code, 409, summary_response.text)

    def test_package_manifest_requires_exactly_one_primary_drawing(self) -> None:
        response = self.client.post(
            "/api/v1/drawing-analysis-tasks",
            headers={"Authorization": "Bearer owner", "Idempotency-Key": "package-002"},
            json={
                "package_id": "part-package-invalid",
                "package_version": 1,
                "customer_ref": "trial-customer",
                "inquiry_id": "inquiry-001",
                "inquiry_version": 3,
                "attachments": [
                    {
                        "attachment_id": "attachment-001",
                        "role": "supplementary_drawing",
                    }
                ],
            },
        )

        self.assertEqual(response.status_code, 422, response.text)

    def test_analyzer_identity_mismatch_is_not_exposed_as_the_requested_drawing(self) -> None:
        self.drawing.return_mismatched_identity = True

        response = self.client.post(
            "/api/v1/drawing-analyses",
            headers={"Authorization": "Bearer owner", "Idempotency-Key": "drawing-mismatch"},
            json={"attachment_id": "attachment-001", "customer_ref": "trial-customer"},
        )

        self.assertEqual(response.status_code, 502)
        self.assertNotIn("6061-T6", response.text)

    def test_unknown_or_cross_customer_attachment_never_reaches_analyzer(self) -> None:
        response = self.client.post(
            "/api/v1/drawing-analyses",
            headers={"Authorization": "Bearer owner", "Idempotency-Key": "drawing-003"},
            json={"attachment_id": "attachment-001", "customer_ref": "other-customer"},
        )

        self.assertEqual(response.status_code, 403, response.text)
        self.assertEqual(self.drawing.requests, [])

    def test_trial_message_resolves_attachment_ids_to_canonical_references(self) -> None:
        response = self.client.post(
            "/api/v1/trial/messages",
            headers={"Authorization": "Bearer owner", "Idempotency-Key": "trial-drawing-001"},
            json={"body": "请按图报价", "attachment_ids": ["attachment-001"]},
        )

        self.assertEqual(response.status_code, 202, response.text)
        conversation_id = response.json()["inquiry"]["conversation_id"]
        message = self.trial_workspace.view_conversation(conversation_id).messages[0]
        self.assertEqual(tuple(item.id for item in message.attachments), ("attachment-001",))
        self.assertEqual(message.attachments[0].sha256, "a" * 64)


if __name__ == "__main__":
    unittest.main()
