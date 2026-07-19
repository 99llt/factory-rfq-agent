from __future__ import annotations

import json
import tempfile
import unittest
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from fastapi.testclient import TestClient

from factory_rfq.demo.api import create_demo_app
from factory_rfq.demo.service import DemoLimits
from factory_rfq.demo.trial_channel import WorkspaceDemoChannel
from factory_rfq.drawing.analysis_module import (
    DrawingAnalysisModule,
    DrawingAnalysisWorker,
    InMemoryDrawingAnalysisRepository,
    LegacyDrawingPackageProcessor,
)
from factory_rfq.drawing.model import (
    DrawingAnalysisResult,
    DrawingDisposition,
    DrawingEvidence,
    DrawingEvidenceKind,
    DrawingFact,
    DrawingFactKind,
)
from factory_rfq.files import (
    FileArchive,
    InMemoryAttachmentRegistry,
    LocalObjectStore,
    ScanResult,
    ScanVerdict,
)
from factory_rfq.trial.memory import InMemoryTrialEventStore
from factory_rfq.trial.workspace import TrialWorkspace


class _CleanScanner:
    def scan(self, stream):  # type: ignore[no-untyped-def]
        stream.read()
        return ScanResult(ScanVerdict.CLEAN)


class _MaterialDrawingAnalyzer:
    def analyze(self, request):  # type: ignore[no-untyped-def]
        evidence = DrawingEvidence(
            attachment_id=request.attachment_id,
            attachment_sha256=request.sha256,
            page=1,
            text="材料：6061-T6",
            kind=DrawingEvidenceKind.PDF_TEXT,
            line=3,
            normalized_bbox=(0.1, 0.2, 0.3, 0.04),
        )
        return DrawingAnalysisResult(
            attachment_id=request.attachment_id,
            attachment_sha256=request.sha256,
            disposition=DrawingDisposition.ANALYZED,
            facts=(
                DrawingFact(
                    kind=DrawingFactKind.MATERIAL,
                    value="6061-T6",
                    confidence=0.99,
                    evidence=evidence,
                    requires_owner_confirmation=False,
                ),
                DrawingFact(
                    kind=DrawingFactKind.PART_NAME,
                    value="定位块（待复核）",
                    confidence=0.8,
                    evidence=evidence,
                    requires_owner_confirmation=True,
                ),
            ),
            blocker_codes=(),
            warnings=(),
            parser_version="fixture-pdf-v1",
            pages_processed=1,
        )


class _FailOnceDrawingAnalyzer:
    def __init__(self) -> None:
        self.attempts = 0

    def analyze(self, request):  # type: ignore[no-untyped-def]
        self.attempts += 1
        if self.attempts == 1:
            raise RuntimeError("transient model failure")
        return _MaterialDrawingAnalyzer().analyze(request)


class DemoDrawingVisionIntegrationTests(unittest.TestCase):
    def test_resubmitting_a_failed_public_analysis_requeues_the_same_task(self) -> None:
        now = datetime(2026, 7, 17, 8, 0, tzinfo=UTC)

        def clock() -> datetime:
            return now

        repository = InMemoryDrawingAnalysisRepository()
        analysis_module = DrawingAnalysisModule(
            repository=repository,
            clock=clock,
            id_factory=iter(("drawing-task-retry", "unused-proposed-task")).__next__,
            analyzer_version="package-analysis-test",
            model_version="vision-model-test",
            prompt_version="vision-prompt-test",
            verifier_version="vision-verifier-test",
            policy_version="vision-policy-test",
        )
        drawing_worker = DrawingAnalysisWorker(
            repository=repository,
            processor=LegacyDrawingPackageProcessor(_FailOnceDrawingAnalyzer()),
            clock=clock,
            id_factory=iter(("failed-report", "successful-report")).__next__,
        )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            channel = WorkspaceDemoChannel(
                workspace=TrialWorkspace(event_store=InMemoryTrialEventStore()),
                clock=clock,
                file_archive=FileArchive(
                    object_store=LocalObjectStore(root / "archive"),
                    scanner=_CleanScanner(),
                    id_factory=iter(("formal-pdf",)).__next__,
                ),
                attachment_registry=InMemoryAttachmentRegistry(clock=clock),
                drawing_analysis=analysis_module,
            )
            client = TestClient(
                create_demo_app(
                    trial_channel=channel,
                    data_dir=root / "demo",
                    scanner=_CleanScanner(),
                    clock=clock,
                    limits=DemoLimits(
                        max_drawing_vision_provider_calls_per_task=4,
                        max_drawing_vision_provider_calls_per_day=8,
                    ),
                )
            )
            token = client.post("/api/v1/demo/sessions").json()["session_token"]
            headers = {"Authorization": f"Bearer {token}"}
            content = b"%PDF-1.4\nretry fixture"
            uploaded = client.post(
                "/api/v1/demo/attachments",
                headers={
                    **headers,
                    "X-Content-SHA256": sha256(content).hexdigest(),
                },
                files={"file": ("retry.pdf", content, "application/pdf")},
            ).json()
            command = {
                "client_analysis_id": "retry-command",
                "attachments": [
                    {
                        "attachment_id": uploaded["id"],
                        "role": "primary_drawing",
                    }
                ],
            }

            first = client.post(
                "/api/v1/demo/drawing-analyses",
                headers=headers,
                json=command,
            )
            self.assertEqual(first.status_code, 202, first.text)
            idempotent = client.post(
                "/api/v1/demo/drawing-analyses",
                headers=headers,
                json=command,
            )
            self.assertEqual(idempotent.status_code, 202, idempotent.text)
            self.assertEqual(idempotent.json()["id"], first.json()["id"])
            with self.assertRaisesRegex(RuntimeError, "transient model failure"):
                drawing_worker.run_once()
            failed = client.get(
                f"/api/v1/demo/drawing-analyses/{first.json()['id']}",
                headers=headers,
            )
            self.assertEqual(failed.json()["status"], "failed")

            retried = client.post(
                "/api/v1/demo/drawing-analyses",
                headers=headers,
                json=command,
            )
            self.assertEqual(retried.status_code, 202, retried.text)
            self.assertEqual(retried.json()["id"], first.json()["id"])
            self.assertEqual(retried.json()["status"], "queued")
            drawing_worker.run_once()
            completed = client.get(
                f"/api/v1/demo/drawing-analyses/{first.json()['id']}",
                headers=headers,
            )
            self.assertEqual(completed.json()["status"], "succeeded")
            exhausted = client.post(
                "/api/v1/demo/drawing-analyses",
                headers=headers,
                json={**command, "client_analysis_id": "new-command-after-retry"},
            )
            self.assertEqual(exhausted.status_code, 429, exhausted.text)

    def test_demo_processes_customer_text_while_package_analysis_runs(self) -> None:
        now = datetime(2026, 7, 17, 8, 0, tzinfo=UTC)

        def clock() -> datetime:
            return now
        repository = InMemoryDrawingAnalysisRepository()
        analysis_module = DrawingAnalysisModule(
            repository=repository,
            clock=clock,
            id_factory=iter(("drawing-task-001", "drawing-task-unbounded")).__next__,
            analyzer_version="package-analysis-test",
            model_version="vision-model-test",
            prompt_version="vision-prompt-test",
            verifier_version="vision-verifier-test",
            policy_version="vision-policy-test",
        )
        drawing_worker = DrawingAnalysisWorker(
            repository=repository,
            processor=LegacyDrawingPackageProcessor(_MaterialDrawingAnalyzer()),
            clock=clock,
            id_factory=iter(("drawing-report-001",)).__next__,
        )
        workspace = TrialWorkspace(event_store=InMemoryTrialEventStore())

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = FileArchive(
                object_store=LocalObjectStore(root / "archive"),
                scanner=_CleanScanner(),
                id_factory=iter(("formal-pdf", "formal-step")).__next__,
            )
            channel = WorkspaceDemoChannel(
                workspace=workspace,
                clock=clock,
                file_archive=archive,
                attachment_registry=InMemoryAttachmentRegistry(clock=clock),
                drawing_analysis=analysis_module,
            )
            client = TestClient(
                create_demo_app(
                    trial_channel=channel,
                    data_dir=root / "demo",
                    scanner=_CleanScanner(),
                    clock=clock,
                    limits=DemoLimits(
                        max_agent_runs_per_minute=3,
                        max_agent_runs_per_source_per_minute=3,
                    ),
                )
            )
            token = client.post("/api/v1/demo/sessions").json()["session_token"]
            headers = {"Authorization": f"Bearer {token}"}
            pdf = b"%PDF-1.4\nfixture drawing"
            step = b"ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;"

            uploaded_pdf = client.post(
                "/api/v1/demo/attachments",
                headers={**headers, "X-Content-SHA256": sha256(pdf).hexdigest()},
                files={"file": ("定位块.pdf", pdf, "application/pdf")},
            ).json()
            uploaded_step = client.post(
                "/api/v1/demo/attachments",
                headers={**headers, "X-Content-SHA256": sha256(step).hexdigest()},
                files={"file": ("定位块.step", step, "application/step")},
            ).json()
            self.assertNotIn("sha256", uploaded_pdf)
            self.assertNotIn("sha256", uploaded_step)

            invalid_roles = client.post(
                "/api/v1/demo/drawing-analyses",
                headers=headers,
                json={
                    "client_analysis_id": "invalid-role-command",
                    "attachments": [
                        {
                            "attachment_id": uploaded_step["id"],
                            "role": "primary_drawing",
                        },
                        {
                            "attachment_id": uploaded_pdf["id"],
                            "role": "companion_model",
                        },
                    ],
                },
            )
            self.assertEqual(invalid_roles.status_code, 400, invalid_roles.text)

            missing_primary = client.post(
                "/api/v1/demo/drawing-analyses",
                headers=headers,
                json={
                    "client_analysis_id": "invalid-analysis-command",
                    "attachments": [
                        {
                            "attachment_id": uploaded_pdf["id"],
                            "role": "companion_model",
                        }
                    ],
                },
            )
            self.assertEqual(missing_primary.status_code, 400, missing_primary.text)

            queued = client.post(
                "/api/v1/demo/drawing-analyses",
                headers=headers,
                json={
                    "client_analysis_id": "analysis-command-001",
                    "attachments": [
                        {
                            "attachment_id": uploaded_pdf["id"],
                            "role": "primary_drawing",
                        },
                        {
                            "attachment_id": uploaded_step["id"],
                            "role": "companion_model",
                        },
                    ],
                },
            )

            self.assertEqual(queued.status_code, 202, queued.text)
            self.assertEqual(queued.json()["status"], "queued")
            public_analysis_id = queued.json()["id"]
            self.assertNotEqual(public_analysis_id, "drawing-task-001")
            self.assertNotIn("task_id", queued.text)

            premature_message = client.post(
                "/api/v1/demo/messages",
                headers=headers,
                json={
                    "client_message_id": "premature-message",
                    "body": "请按图评估。",
                    "attachment_ids": [uploaded_pdf["id"], uploaded_step["id"]],
                    "drawing_analysis_id": public_analysis_id,
                },
            )
            self.assertEqual(premature_message.status_code, 202, premature_message.text)
            premature_body = premature_message.json()
            self.assertEqual(premature_body["processing_status"], "pending")
            premature_drawing = premature_body["messages"][-1]["drawing_analysis"]
            self.assertEqual(premature_drawing["status"], "queued")
            premature_message_id = premature_body["linked_message_id"]
            text_work = workspace.claim_next(worker_id="worker-it", claimed_at=now)
            self.assertIsNotNone(text_work)
            assert text_work is not None
            self.assertEqual(text_work.message_id, premature_message_id)
            self.assertEqual(text_work.trigger.value, "customer_message")

            drawing_worker.run_once()
            completed = client.get(
                f"/api/v1/demo/drawing-analyses/{public_analysis_id}",
                headers=headers,
            )

            self.assertEqual(completed.status_code, 200, completed.text)
            result = completed.json()
            self.assertEqual(result["status"], "succeeded")
            self.assertEqual(result["attachments"][0]["filename"], "定位块.pdf")
            self.assertEqual(result["summary"]["facts"][0]["value"], "6061-T6")
            self.assertEqual(
                result["summary"]["facts"][0]["evidence_refs"][0]["attachment_id"],
                uploaded_pdf["id"],
            )
            self.assertNotIn("report_id", completed.text)
            self.assertNotIn("fingerprint", completed.text)
            self.assertNotIn(sha256(pdf).hexdigest(), completed.text)
            self.assertNotIn(sha256(step).hexdigest(), completed.text)
            self.assertNotIn("review_items", json.dumps(result))

            other_token = client.post("/api/v1/demo/sessions").json()["session_token"]
            cross_session = client.get(
                f"/api/v1/demo/drawing-analyses/{public_analysis_id}",
                headers={"Authorization": f"Bearer {other_token}"},
            )
            self.assertEqual(cross_session.status_code, 422, cross_session.text)

            queued_inquiry = client.post(
                "/api/v1/demo/messages",
                headers=headers,
                json={
                    "client_message_id": "message-command-001",
                    "body": "请按图评估 100 件。",
                    "attachment_ids": [uploaded_pdf["id"], uploaded_step["id"]],
                    "drawing_analysis_id": public_analysis_id,
                },
            )
            drawing_budget_exhausted = client.post(
                "/api/v1/demo/drawing-analyses",
                headers=headers,
                json={
                    "client_analysis_id": "analysis-command-unbounded",
                    "attachments": [
                        {
                            "attachment_id": uploaded_pdf["id"],
                            "role": "primary_drawing",
                        },
                        {
                            "attachment_id": uploaded_step["id"],
                            "role": "companion_model",
                        },
                    ],
                },
            )

        self.assertEqual(queued_inquiry.status_code, 202, queued_inquiry.text)
        self.assertEqual(
            drawing_budget_exhausted.status_code,
            429,
            drawing_budget_exhausted.text,
        )
        message_id = queued_inquiry.json()["linked_message_id"]
        frozen = workspace.drawing_analyses_for_message(message_id)
        self.assertEqual(len(frozen), 2)
        revisions = workspace.drawing_analysis_revisions_for_message(message_id)
        self.assertEqual(len(revisions), 1)
        self.assertEqual(revisions[0].version, 1)
        self.assertEqual(revisions[0].source_task_id, "drawing-task-001")
        self.assertEqual(revisions[0].source_report_id, "drawing-report-001")
        self.assertEqual(revisions[0].versions.analyzer, "package-analysis-test")
        self.assertEqual(revisions[0].versions.model, "vision-model-test")
        self.assertEqual(revisions[0].versions.prompt, "vision-prompt-test")
        self.assertEqual(revisions[0].versions.verifier, "vision-verifier-test")
        self.assertEqual(revisions[0].versions.policy, "vision-policy-test")
        pdf_analysis = next(item for item in frozen if item.attachment_id == "formal-pdf")
        self.assertEqual(pdf_analysis.facts[0].value, "6061-T6")
        self.assertEqual(len(pdf_analysis.facts), 1)
        self.assertEqual(
            pdf_analysis.blocker_codes,
            ("drawing_technical_status_uncertain",),
        )
        self.assertEqual(pdf_analysis.parser_version, "fixture-pdf-v1")
        self.assertIsNotNone(pdf_analysis.facts[0].evidence)
        assert pdf_analysis.facts[0].evidence is not None
        self.assertEqual(pdf_analysis.facts[0].evidence.page, 1)
        self.assertEqual(
            pdf_analysis.facts[0].evidence.normalized_bbox,
            (0.1, 0.2, 0.3, 0.04),
        )
        self.assertEqual(pdf_analysis.facts[0].evidence.excerpt, "材料：6061-T6")
        step_analysis = next(item for item in frozen if item.attachment_id == "formal-step")
        self.assertEqual(
            step_analysis.blocker_codes,
            ("drawing_technical_status_unsupported",),
        )
        self.assertEqual(
            step_analysis.warnings,
            ("native_cad_adapter_unavailable",),
        )
        gated = workspace.pending_drawing_messages()
        self.assertEqual(
            tuple(message.id for message, _ in gated),
            (premature_message_id,),
        )
        work = workspace.claim_next(worker_id="worker-it", claimed_at=now)
        self.assertIsNotNone(work)
        assert work is not None
        self.assertEqual(work.message_id, message_id)

    def test_message_bound_to_a_failed_analysis_is_rejected(self) -> None:
        now = datetime(2026, 7, 17, 8, 0, tzinfo=UTC)

        def clock() -> datetime:
            return now
        repository = InMemoryDrawingAnalysisRepository()
        analysis_module = DrawingAnalysisModule(
            repository=repository,
            clock=clock,
            id_factory=iter(("drawing-task-failed",)).__next__,
            analyzer_version="package-analysis-test",
            model_version="vision-model-test",
            prompt_version="vision-prompt-test",
            verifier_version="vision-verifier-test",
            policy_version="vision-policy-test",
        )
        drawing_worker = DrawingAnalysisWorker(
            repository=repository,
            processor=LegacyDrawingPackageProcessor(_AlwaysFailDrawingAnalyzer()),
            clock=clock,
            id_factory=iter(("unused-report",)).__next__,
        )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            channel = WorkspaceDemoChannel(
                workspace=TrialWorkspace(event_store=InMemoryTrialEventStore()),
                clock=clock,
                file_archive=FileArchive(
                    object_store=LocalObjectStore(root / "archive"),
                    scanner=_CleanScanner(),
                    id_factory=iter(("formal-pdf",)).__next__,
                ),
                attachment_registry=InMemoryAttachmentRegistry(clock=clock),
                drawing_analysis=analysis_module,
            )
            client = TestClient(
                create_demo_app(
                    trial_channel=channel,
                    data_dir=root / "demo",
                    scanner=_CleanScanner(),
                    clock=clock,
                )
            )
            token = client.post("/api/v1/demo/sessions").json()["session_token"]
            headers = {"Authorization": f"Bearer {token}"}
            content = b"%PDF-1.4\nfailed fixture"
            uploaded = client.post(
                "/api/v1/demo/attachments",
                headers={**headers, "X-Content-SHA256": sha256(content).hexdigest()},
                files={"file": ("failed.pdf", content, "application/pdf")},
            ).json()
            analysis = client.post(
                "/api/v1/demo/drawing-analyses",
                headers=headers,
                json={
                    "client_analysis_id": "failed-analysis-command",
                    "attachments": [
                        {"attachment_id": uploaded["id"], "role": "primary_drawing"}
                    ],
                },
            )
            self.assertEqual(analysis.status_code, 202, analysis.text)
            with self.assertRaisesRegex(RuntimeError, "permanent model failure"):
                drawing_worker.run_once()
            failed = client.get(
                f"/api/v1/demo/drawing-analyses/{analysis.json()['id']}",
                headers=headers,
            )
            self.assertEqual(failed.json()["status"], "failed")

            rejected = client.post(
                "/api/v1/demo/messages",
                headers=headers,
                json={
                    "client_message_id": "failed-analysis-message",
                    "body": "请按图评估。",
                    "attachment_ids": [uploaded["id"]],
                    "drawing_analysis_id": analysis.json()["id"],
                },
            )

            self.assertEqual(rejected.status_code, 409, rejected.text)
            self.assertIn("图纸视觉分析失败，请重新上传。", rejected.text)


class _AlwaysFailDrawingAnalyzer:
    def analyze(self, request):  # type: ignore[no-untyped-def]
        raise RuntimeError("permanent model failure")


if __name__ == "__main__":
    unittest.main()
