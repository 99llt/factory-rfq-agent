from __future__ import annotations

import tempfile
import threading
import time
import unittest
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from factory_rfq.agent.contracts import (
    AgentNodeName,
    AgentNodeStatus,
    AgentTraceEvent,
    CandidateRequirement,
    ConversationAction,
    ConversationModelCompletion,
    ConversationModelRequest,
    ConversationOutcome,
    CustomerIntent,
    ModelMode,
    ModelOutputTruncatedError,
    ModelTokenUsage,
    RequirementField,
    SendPolicyDisposition,
)
from factory_rfq.agent.main import ConversationAgent
from factory_rfq.agent.skills.conversation_intake import ConversationIntakeSkill
from factory_rfq.demo.api import create_demo_app
from factory_rfq.demo.service import (
    DemoDrawingAnalysis,
    DemoDrawingFact,
    DemoLimits,
    SqliteDailyBudget,
)
from factory_rfq.demo.trial_channel import WorkspaceDemoChannel
from factory_rfq.files import ScannerUnavailable, ScanResult, ScanVerdict
from factory_rfq.trial.memory import InMemoryTrialEventStore
from factory_rfq.trial.workspace import TrialWorkspace


class _CleanScanner:
    def scan(self, stream):  # type: ignore[no-untyped-def]
        stream.read()
        return ScanResult(ScanVerdict.CLEAN)


class _InfectedScanner:
    def scan(self, stream):  # type: ignore[no-untyped-def]
        stream.read()
        return ScanResult(ScanVerdict.INFECTED, threat="test-threat")


class _UnavailableScanner:
    def scan(self, stream):  # type: ignore[no-untyped-def]
        stream.read()
        raise ScannerUnavailable("scanner offline")


class _RecordingAgent:
    def __init__(self) -> None:
        self.turns = []

    def handle(self, turn, *, observer=None):  # type: ignore[no-untyped-def]
        del observer
        self.turns.append(turn)
        return ConversationOutcome(
            run_id=turn.run_id,
            inquiry_id=turn.inquiry_id,
            message_id=turn.message_id,
            action=ConversationAction.ASK_INFORMATION,
            customer_intent=CustomerIntent.INQUIRY_INFORMATION,
            candidate_requirements=(
                CandidateRequirement(
                    field=RequirementField.MATERIAL,
                    value="6061-T6",
                    source_message_id=turn.message_id,
                ),
            ),
            conflicts=(),
            negotiation_details=turn.negotiation_details,
            questions=("请补充数量。",),
            draft_response="已识别材料为 6061-T6，请补充数量。",
            reason_codes=("guided_clarification:quantity",),
            send_policy=SendPolicyDisposition.AUTO_SEND,
            model_id="recording-agent",
            model_mode=ModelMode.STANDARD,
            token_usage=ModelTokenUsage(input_tokens=12, output_tokens=8),
            prompt_version="prompt-test",
            skill_version="skill-test",
            policy_version="policy-test",
            model_call_count=1,
        )


class _FormatThenTruncatedModel:
    model_id = "deepseek-v4-pro"

    def __init__(self) -> None:
        self.calls = 0

    def complete(self, request: ConversationModelRequest) -> ConversationModelCompletion:
        self.calls += 1
        if self.calls == 1:
            return ConversationModelCompletion(
                model_id=self.model_id,
                content="not-json",
                token_usage=ModelTokenUsage(input_tokens=480, output_tokens=360),
            )
        raise ModelOutputTruncatedError("hidden reasoning and upstream detail")


class _FailedStepAgent(_RecordingAgent):
    def handle(self, turn, *, observer=None):  # type: ignore[no-untyped-def]
        if observer is not None:
            observer.record(
                AgentTraceEvent(
                    trigger_id=turn.run_id,
                    inquiry_id=turn.inquiry_id,
                    sequence=1,
                    node=AgentNodeName.SKILL_STEP_EXECUTED,
                    status=AgentNodeStatus.FAILED,
                    duration_ms=12,
                    error_code="synthetic_private_failure_detail",
                )
            )
        return super().handle(turn)


class _DrawingAnalyzer:
    def analyze(self, attachment):  # type: ignore[no-untyped-def]
        return DemoDrawingAnalysis(
            disposition="review_required",
            facts=(
                DemoDrawingFact(
                    kind="material",
                    value="6061-T6",
                    requirement_field="material",
                    confidence=0.98,
                    evidence_ref=f"drawing:{attachment.sha256}:page:1:line:2",
                ),
            ),
            blocker_codes=("drawing_requires_owner_review",),
            warnings=(),
            parser_version="drawing-test-v1",
            pages_processed=1,
        )


class _ThrowingDrawingAnalyzer:
    def analyze(self, attachment):  # type: ignore[no-untyped-def]
        del attachment
        raise RuntimeError("synthetic parser failure")


class _BlockingAgent(_RecordingAgent):
    def __init__(self) -> None:
        super().__init__()
        self.first_entered = threading.Event()
        self.release_first = threading.Event()
        self.entered_count = 0
        self._guard = threading.Lock()

    def handle(self, turn, *, observer=None):  # type: ignore[no-untyped-def]
        with self._guard:
            self.entered_count += 1
            is_first = self.entered_count == 1
        if is_first:
            self.first_entered.set()
            self.release_first.wait(timeout=2)
        return super().handle(turn, observer=observer)


class _MutableClock:
    def __init__(self, value: datetime) -> None:
        self.value = value

    def __call__(self) -> datetime:
        return self.value


class DemoApiTest(unittest.TestCase):
    def test_daily_budget_atomically_reserves_multi_call_worst_cases(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "vision-budget.sqlite3"
            budget = SqliteDailyBudget(path)

            self.assertTrue(budget.reserve(day="2026-07-17", limit=8, units=4))
            self.assertTrue(budget.reserve(day="2026-07-17", limit=8, units=4))
            self.assertFalse(budget.reserve(day="2026-07-17", limit=8, units=4))
            self.assertFalse(
                SqliteDailyBudget(path).reserve(
                    day="2026-07-17",
                    limit=8,
                    units=4,
                )
            )

    def test_default_demo_composition_requires_the_external_vision_api(self) -> None:
        runtime = SimpleNamespace(
            settings=SimpleNamespace(
                drawing_vision_api_key="",
                drawing_vision_model="",
            ),
            close=Mock(),
        )
        with (
            patch("factory_rfq.demo.api.build_runtime", return_value=runtime),
            self.assertRaisesRegex(ValueError, "external drawing vision API"),
        ):
            create_demo_app(scanner=_CleanScanner())
        runtime.close.assert_called_once_with()

    def test_demo_refuses_to_underreserve_the_runtime_visual_call_cap(self) -> None:
        runtime = SimpleNamespace(
            settings=SimpleNamespace(
                drawing_vision_api_key="secret",
                drawing_vision_model="vision-model",
                drawing_vision_max_provider_calls_per_task=16,
            ),
            close=Mock(),
        )
        with (
            patch("factory_rfq.demo.api.build_runtime", return_value=runtime),
            self.assertRaisesRegex(ValueError, "cost reservation"),
        ):
            create_demo_app(
                scanner=_CleanScanner(),
                limits=DemoLimits(
                    max_drawing_vision_provider_calls_per_task=8,
                    max_drawing_vision_provider_calls_per_day=1_000,
                ),
            )
        runtime.close.assert_called_once_with()

    def test_analyzed_drawing_fact_still_requires_owner_confirmation(self) -> None:
        analysis = DemoDrawingAnalysis(
            disposition="analyzed",
            facts=(
                DemoDrawingFact(
                    kind="material",
                    value="6061-T6",
                    requirement_field="material",
                    confidence=0.98,
                    evidence_ref=f"drawing:{'a' * 64}:page:1:line:2",
                    requires_owner_confirmation=True,
                ),
            ),
            blocker_codes=(),
            warnings=(),
            parser_version="drawing-test-v1",
            pages_processed=1,
        )

        self.assertTrue(analysis.requires_owner_review)

    def test_linked_demo_message_retry_is_idempotent_and_sessions_stay_isolated(
        self,
    ) -> None:
        clock = _MutableClock(datetime(2026, 7, 16, 8, 0, tzinfo=UTC))
        workspace = TrialWorkspace(event_store=InMemoryTrialEventStore())
        with tempfile.TemporaryDirectory() as directory:
            app = create_demo_app(
                trial_channel=WorkspaceDemoChannel(workspace=workspace, clock=clock),
                data_dir=Path(directory),
                scanner=_CleanScanner(),
                clock=clock,
                limits=DemoLimits(max_messages=1),
            )
            client = TestClient(app)
            first_token = client.post("/api/v1/demo/sessions").json()["session_token"]
            second_token = client.post("/api/v1/demo/sessions").json()["session_token"]
            payload = {
                "client_message_id": "stable-client-message",
                "body": "需要加工100件6061铝合金定位块。",
            }

            first = client.post(
                "/api/v1/demo/messages",
                headers={"Authorization": f"Bearer {first_token}"},
                json=payload,
            )
            retry = client.post(
                "/api/v1/demo/messages",
                headers={"Authorization": f"Bearer {first_token}"},
                json=payload,
            )
            conflict = client.post(
                "/api/v1/demo/messages",
                headers={"Authorization": f"Bearer {first_token}"},
                json={**payload, "body": "改成200件。"},
            )
            other_session = client.post(
                "/api/v1/demo/messages",
                headers={"Authorization": f"Bearer {second_token}"},
                json=payload,
            )

        self.assertEqual(first.status_code, 202, first.text)
        self.assertEqual(retry.status_code, 202, retry.text)
        self.assertEqual(conflict.status_code, 409, conflict.text)
        self.assertEqual(other_session.status_code, 202, other_session.text)
        self.assertEqual(first.json()["linked_message_id"], retry.json()["linked_message_id"])
        self.assertEqual(
            first.json()["linked_conversation_id"],
            retry.json()["linked_conversation_id"],
        )
        self.assertNotEqual(
            first.json()["linked_conversation_id"],
            other_session.json()["linked_conversation_id"],
        )
    def test_demo_marks_a_failed_agent_step_as_degraded_without_leaking_error_detail(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            app = create_demo_app(
                agent=_FailedStepAgent(),
                data_dir=Path(directory),
                scanner=_CleanScanner(),
            )
            client = TestClient(app)
            created = client.post("/api/v1/demo/sessions").json()
            response = client.post(
                "/api/v1/demo/messages",
                headers={"Authorization": f"Bearer {created['session_token']}"},
                json={"body": "请评估这条询盘。"},
            )

        self.assertEqual(response.status_code, 200, response.text)
        diagnostics = response.json()["messages"][-1]["diagnostics"]
        self.assertEqual(diagnostics["status"], "degraded")
        self.assertEqual(diagnostics["failure_stage"], "agent_step")
        failed_step = next(
            step for step in diagnostics["steps"] if step["status"] == "failed"
        )
        self.assertEqual(failed_step["error_code"], "agent_step_failed")
        self.assertNotIn("synthetic_private_failure_detail", response.text)

    def test_demo_exposes_safe_diagnostics_when_model_repair_is_truncated(self) -> None:
        agent = ConversationAgent(
            model=_FormatThenTruncatedModel(),
            skill=ConversationIntakeSkill(),
        )
        with tempfile.TemporaryDirectory() as directory:
            app = create_demo_app(
                agent=agent,
                data_dir=Path(directory),
                scanner=_CleanScanner(),
                clock=lambda: datetime(2026, 7, 16, 8, 0, tzinfo=UTC),
            )
            client = TestClient(app)
            created = client.post("/api/v1/demo/sessions").json()
            response = client.post(
                "/api/v1/demo/messages",
                headers={"Authorization": f"Bearer {created['session_token']}"},
                json={
                    "body": (
                        "想询价：6061-T6 铝合金定位块，100 件，CNC 铣削，"
                        "关键尺寸公差 ±0.05 mm，阳极氧化，希望 15 天内交付。"
                    )
                },
            )

        self.assertEqual(response.status_code, 200, response.text)
        message = response.json()["messages"][-1]
        diagnostics = message["diagnostics"]
        self.assertEqual(diagnostics["status"], "fallback")
        self.assertEqual(diagnostics["failure_stage"], "model_call")
        self.assertEqual(diagnostics["model_call_count"], 2)
        self.assertTrue(diagnostics["format_retry_used"])
        self.assertFalse(diagnostics["thinking_review_used"])
        self.assertEqual(diagnostics["fallback_code"], "model_output_truncated")
        self.assertIn("model_completed", {step["node"] for step in diagnostics["steps"]})
        self.assertNotIn("hidden reasoning", response.text)
        self.assertNotIn("upstream detail", response.text)

    def test_anonymous_visitors_get_isolated_agent_conversations(self) -> None:
        agent = _RecordingAgent()
        with tempfile.TemporaryDirectory() as directory:
            app = create_demo_app(
                agent=agent,
                data_dir=Path(directory),
                scanner=_CleanScanner(),
                clock=lambda: datetime(2026, 7, 16, 8, 0, tzinfo=UTC),
            )
            client = TestClient(app)

            first = client.post("/api/v1/demo/sessions")
            second = client.post("/api/v1/demo/sessions")

            self.assertEqual(first.status_code, 201)
            self.assertEqual(second.status_code, 201)
            first_token = first.json()["session_token"]
            second_token = second.json()["session_token"]
            self.assertNotEqual(first_token, second_token)

            sent = client.post(
                "/api/v1/demo/messages",
                headers={"Authorization": f"Bearer {first_token}"},
                json={"body": "想做一批 6061-T6 铝合金零件", "attachment_ids": []},
            )

            self.assertEqual(sent.status_code, 200)
            messages = sent.json()["messages"]
            self.assertEqual([item["sender"] for item in messages], ["customer", "agent"])
            self.assertEqual(messages[-1]["body"], "已识别材料为 6061-T6，请补充数量。")
            self.assertEqual(messages[-1]["summary"]["recognized"][0]["field"], "material")
            self.assertIn("quantity", messages[-1]["summary"]["missing_customer_fields"])

            untouched = client.get(
                "/api/v1/demo/session",
                headers={"Authorization": f"Bearer {second_token}"},
            )
            self.assertEqual(untouched.status_code, 200)
            self.assertEqual(untouched.json()["messages"], [])
            self.assertEqual(len(agent.turns), 1)

    def test_uploaded_drawing_is_scoped_analyzed_and_removed_with_session(self) -> None:
        agent = _RecordingAgent()
        drawing = b"%PDF-1.4\nsynthetic demo drawing"
        digest = sha256(drawing).hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app = create_demo_app(
                agent=agent,
                data_dir=root,
                scanner=_CleanScanner(),
                drawing_analyzer=_DrawingAnalyzer(),
                clock=lambda: datetime(2026, 7, 16, 8, 0, tzinfo=UTC),
            )
            client = TestClient(app)
            token = client.post("/api/v1/demo/sessions").json()["session_token"]

            uploaded = client.post(
                "/api/v1/demo/attachments",
                headers={
                    "Authorization": f"Bearer {token}",
                    "X-Content-SHA256": digest,
                },
                files={"file": ("定位块.pdf", drawing, "application/pdf")},
            )

            self.assertEqual(uploaded.status_code, 201)
            attachment = uploaded.json()
            self.assertEqual(attachment["analysis"]["facts"][0]["value"], "6061-T6")
            self.assertNotIn(digest, uploaded.text)
            self.assertNotIn("sha256", attachment)
            stored_files = list((root / "uploads").rglob("*.bin"))
            self.assertEqual(len(stored_files), 1)

            sent = client.post(
                "/api/v1/demo/messages",
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "body": "请根据图纸评估这批零件",
                    "attachment_ids": [attachment["id"]],
                },
            )

            self.assertEqual(sent.status_code, 200)
            self.assertEqual(agent.turns[-1].drawing_analyses[0].facts[0].value, "6061-T6")
            customer = sent.json()["messages"][-2]
            self.assertEqual(customer["attachments"][0]["id"], attachment["id"])

            extra = client.post(
                "/api/v1/demo/attachments",
                headers={
                    "Authorization": f"Bearer {token}",
                    "X-Content-SHA256": digest,
                },
                files={"file": ("retry.pdf", drawing, "application/pdf")},
            )
            removed = client.delete(
                f"/api/v1/demo/attachments/{extra.json()['id']}",
                headers={"Authorization": f"Bearer {token}"},
            )
            self.assertEqual(removed.status_code, 204)
            self.assertEqual(len(list((root / "uploads").rglob("*.bin"))), 1)

            cleared = client.delete(
                "/api/v1/demo/session",
                headers={"Authorization": f"Bearer {token}"},
            )
            self.assertEqual(cleared.status_code, 204)
            self.assertEqual(list((root / "uploads").rglob("*.bin")), [])

    def test_visitor_can_evaluate_an_agent_reply_in_their_session(self) -> None:
        agent = _RecordingAgent()
        with tempfile.TemporaryDirectory() as directory:
            app = create_demo_app(
                agent=agent,
                data_dir=Path(directory),
                scanner=_CleanScanner(),
                clock=lambda: datetime(2026, 7, 16, 8, 0, tzinfo=UTC),
            )
            client = TestClient(app)
            token = client.post("/api/v1/demo/sessions").json()["session_token"]
            snapshot = client.post(
                "/api/v1/demo/messages",
                headers={"Authorization": f"Bearer {token}"},
                json={"body": "材料是 6061-T6", "attachment_ids": []},
            ).json()
            run_id = snapshot["messages"][-1]["run_id"]

            evaluated = client.post(
                "/api/v1/demo/feedback",
                headers={"Authorization": f"Bearer {token}"},
                json={
                    "run_id": run_id,
                    "verdict": "partial",
                    "note": "还应该追问关键尺寸公差",
                },
            )

            self.assertEqual(evaluated.status_code, 200)
            feedback = evaluated.json()["messages"][-1]["feedback"]
            self.assertEqual(feedback["verdict"], "partial")
            self.assertEqual(feedback["note"], "还应该追问关键尺寸公差")

    def test_expired_session_rejects_access_and_removes_uploaded_files(self) -> None:
        clock = _MutableClock(datetime(2026, 7, 16, 8, 0, tzinfo=UTC))
        drawing = b"%PDF-1.4\nexpiring drawing"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app = create_demo_app(
                agent=_RecordingAgent(),
                data_dir=root,
                scanner=_CleanScanner(),
                drawing_analyzer=_DrawingAnalyzer(),
                clock=clock,
            )
            client = TestClient(app)
            token = client.post("/api/v1/demo/sessions").json()["session_token"]
            uploaded = client.post(
                "/api/v1/demo/attachments",
                headers={
                    "Authorization": f"Bearer {token}",
                    "X-Content-SHA256": sha256(drawing).hexdigest(),
                },
                files={"file": ("drawing.pdf", drawing, "application/pdf")},
            )
            self.assertEqual(uploaded.status_code, 201)
            self.assertEqual(len(list((root / "uploads").rglob("*.bin"))), 1)

            clock.value = datetime(2026, 7, 17, 8, 0, 1, tzinfo=UTC)
            expired = client.get(
                "/api/v1/demo/session",
                headers={"Authorization": f"Bearer {token}"},
            )

            self.assertEqual(expired.status_code, 401)
            self.assertEqual(list((root / "uploads").rglob("*.bin")), [])

    def test_agent_calls_stop_at_session_rate_and_global_daily_budgets(self) -> None:
        clock = _MutableClock(datetime(2026, 7, 16, 8, 0, tzinfo=UTC))
        agent = _RecordingAgent()
        with tempfile.TemporaryDirectory() as directory:
            app = create_demo_app(
                agent=agent,
                data_dir=Path(directory),
                scanner=_CleanScanner(),
                clock=clock,
                limits=DemoLimits(
                    max_agent_runs_per_minute=1,
                    max_agent_runs_per_day=2,
                ),
            )
            client = TestClient(app)
            first = client.post("/api/v1/demo/sessions").json()["session_token"]
            second = client.post("/api/v1/demo/sessions").json()["session_token"]

            accepted = client.post(
                "/api/v1/demo/messages",
                headers={"Authorization": f"Bearer {first}"},
                json={"body": "第一条询盘", "attachment_ids": []},
            )
            rate_limited = client.post(
                "/api/v1/demo/messages",
                headers={"Authorization": f"Bearer {first}"},
                json={"body": "过快的第二条", "attachment_ids": []},
            )
            clock.value = datetime(2026, 7, 16, 8, 1, 1, tzinfo=UTC)
            second_accepted = client.post(
                "/api/v1/demo/messages",
                headers={"Authorization": f"Bearer {second}"},
                json={"body": "另一个访客的询盘", "attachment_ids": []},
            )
            global_limited = client.post(
                "/api/v1/demo/messages",
                headers={"Authorization": f"Bearer {first}"},
                json={"body": "达到当天预算后的询盘", "attachment_ids": []},
            )

            self.assertEqual(accepted.status_code, 200)
            self.assertEqual(rate_limited.status_code, 429)
            self.assertEqual(second_accepted.status_code, 200)
            self.assertEqual(global_limited.status_code, 429)
            self.assertEqual(len(agent.turns), 2)

    def test_uploads_fail_closed_for_malware_scanner_and_mismatched_file_signatures(self) -> None:
        drawing = b"%PDF-1.4\nsynthetic drawing"
        with tempfile.TemporaryDirectory() as directory:
            app = create_demo_app(
                agent=_RecordingAgent(),
                data_dir=Path(directory),
                scanner=_InfectedScanner(),
            )
            client = TestClient(app)
            token = client.post("/api/v1/demo/sessions").json()["session_token"]
            infected = client.post(
                "/api/v1/demo/attachments",
                headers={
                    "Authorization": f"Bearer {token}",
                    "X-Content-SHA256": sha256(drawing).hexdigest(),
                },
                files={"file": ("drawing.pdf", drawing, "application/pdf")},
            )
            self.assertEqual(infected.status_code, 422)
            self.assertEqual(list((Path(directory) / "uploads").rglob("*.bin")), [])

        with tempfile.TemporaryDirectory() as directory:
            app = create_demo_app(
                agent=_RecordingAgent(),
                data_dir=Path(directory),
                scanner=_CleanScanner(),
            )
            client = TestClient(app)
            token = client.post("/api/v1/demo/sessions").json()["session_token"]
            disguised = b"not actually a pdf"
            rejected = client.post(
                "/api/v1/demo/attachments",
                headers={
                    "Authorization": f"Bearer {token}",
                    "X-Content-SHA256": sha256(disguised).hexdigest(),
                },
                files={"file": ("drawing.pdf", disguised, "application/pdf")},
            )
            self.assertEqual(rejected.status_code, 422)

        with tempfile.TemporaryDirectory() as directory:
            app = create_demo_app(
                agent=_RecordingAgent(),
                data_dir=Path(directory),
                scanner=_UnavailableScanner(),
            )
            client = TestClient(app)
            token = client.post("/api/v1/demo/sessions").json()["session_token"]
            unavailable = client.post(
                "/api/v1/demo/attachments",
                headers={
                    "Authorization": f"Bearer {token}",
                    "X-Content-SHA256": sha256(drawing).hexdigest(),
                },
                files={"file": ("drawing.pdf", drawing, "application/pdf")},
            )
            self.assertEqual(unavailable.status_code, 422)

    def test_analyzer_exception_does_not_leave_an_orphaned_upload(self) -> None:
        drawing = b"%PDF-1.4\nparser failure"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app = create_demo_app(
                agent=_RecordingAgent(),
                data_dir=root,
                scanner=_CleanScanner(),
                drawing_analyzer=_ThrowingDrawingAnalyzer(),
            )
            client = TestClient(app, raise_server_exceptions=False)
            token = client.post("/api/v1/demo/sessions").json()["session_token"]
            failed = client.post(
                "/api/v1/demo/attachments",
                headers={
                    "Authorization": f"Bearer {token}",
                    "X-Content-SHA256": sha256(drawing).hexdigest(),
                },
                files={"file": ("drawing.pdf", drawing, "application/pdf")},
            )
            self.assertEqual(failed.status_code, 500)
            self.assertEqual(list((root / "uploads").rglob("*.bin")), [])

    def test_restart_removes_orphaned_uploads_and_keeps_daily_budget(self) -> None:
        clock = _MutableClock(datetime(2026, 7, 16, 8, 0, tzinfo=UTC))
        drawing = b"%PDF-1.4\nrestart cleanup"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first_app = create_demo_app(
                agent=_RecordingAgent(),
                data_dir=root,
                scanner=_CleanScanner(),
                drawing_analyzer=_DrawingAnalyzer(),
                clock=clock,
                limits=DemoLimits(max_agent_runs_per_day=1),
            )
            first = TestClient(first_app)
            token = first.post("/api/v1/demo/sessions").json()["session_token"]
            uploaded = first.post(
                "/api/v1/demo/attachments",
                headers={
                    "Authorization": f"Bearer {token}",
                    "X-Content-SHA256": sha256(drawing).hexdigest(),
                },
                files={"file": ("drawing.pdf", drawing, "application/pdf")},
            )
            self.assertEqual(uploaded.status_code, 201)
            accepted = first.post(
                "/api/v1/demo/messages",
                headers={"Authorization": f"Bearer {token}"},
                json={"body": "第一条询盘", "attachment_ids": []},
            )
            self.assertEqual(accepted.status_code, 200)
            self.assertEqual(len(list((root / "uploads").rglob("*.bin"))), 1)

            second_app = create_demo_app(
                agent=_RecordingAgent(),
                data_dir=root,
                scanner=_CleanScanner(),
                clock=clock,
                limits=DemoLimits(max_agent_runs_per_day=1),
            )
            self.assertEqual(list((root / "uploads").rglob("*.bin")), [])
            second = TestClient(second_app)
            second_token = second.post("/api/v1/demo/sessions").json()["session_token"]
            limited = second.post(
                "/api/v1/demo/messages",
                headers={"Authorization": f"Bearer {second_token}"},
                json={"body": "重启后的询盘", "attachment_ids": []},
            )
            self.assertEqual(limited.status_code, 429)

    def test_new_session_tokens_do_not_bypass_source_rate_limit(self) -> None:
        clock = _MutableClock(datetime(2026, 7, 16, 8, 0, tzinfo=UTC))
        with tempfile.TemporaryDirectory() as directory:
            app = create_demo_app(
                agent=_RecordingAgent(),
                data_dir=Path(directory),
                scanner=_CleanScanner(),
                clock=clock,
                limits=DemoLimits(max_agent_runs_per_source_per_minute=1),
            )
            client = TestClient(app)
            first = client.post("/api/v1/demo/sessions").json()["session_token"]
            second = client.post("/api/v1/demo/sessions").json()["session_token"]
            one = client.post(
                "/api/v1/demo/messages",
                headers={"Authorization": f"Bearer {first}"},
                json={"body": "第一条", "attachment_ids": []},
            )
            bypass = client.post(
                "/api/v1/demo/messages",
                headers={"Authorization": f"Bearer {second}"},
                json={"body": "换 token", "attachment_ids": []},
            )
            self.assertEqual(one.status_code, 200)
            self.assertEqual(bypass.status_code, 429)

    def test_same_session_agent_calls_are_serialized(self) -> None:
        agent = _BlockingAgent()
        with tempfile.TemporaryDirectory() as directory:
            app = create_demo_app(
                agent=agent,
                data_dir=Path(directory),
                scanner=_CleanScanner(),
            )
            client = TestClient(app)
            token = client.post("/api/v1/demo/sessions").json()["session_token"]
            statuses: list[int] = []

            def send(body: str) -> None:
                response = client.post(
                    "/api/v1/demo/messages",
                    headers={"Authorization": f"Bearer {token}"},
                    json={"body": body, "attachment_ids": []},
                )
                statuses.append(response.status_code)

            first = threading.Thread(target=send, args=("第一条",))
            second = threading.Thread(target=send, args=("第二条",))
            first.start()
            self.assertTrue(agent.first_entered.wait(timeout=1))
            second.start()
            time.sleep(0.05)
            self.assertEqual(agent.entered_count, 1)
            agent.release_first.set()
            first.join(timeout=2)
            second.join(timeout=2)

            self.assertEqual(sorted(statuses), [200, 200])
            snapshot = client.get(
                "/api/v1/demo/session",
                headers={"Authorization": f"Bearer {token}"},
            ).json()
            self.assertEqual(len(snapshot["messages"]), 4)
            self.assertEqual(len(agent.turns), 2)

    def test_slow_session_does_not_block_another_visitor(self) -> None:
        agent = _BlockingAgent()
        with tempfile.TemporaryDirectory() as directory:
            app = create_demo_app(
                agent=agent,
                data_dir=Path(directory),
                scanner=_CleanScanner(),
            )
            client = TestClient(app)
            slow_token = client.post("/api/v1/demo/sessions").json()["session_token"]
            other_token = client.post("/api/v1/demo/sessions").json()["session_token"]

            slow = threading.Thread(
                target=lambda: client.post(
                    "/api/v1/demo/messages",
                    headers={"Authorization": f"Bearer {slow_token}"},
                    json={"body": "慢会话", "attachment_ids": []},
                )
            )
            slow.start()
            self.assertTrue(agent.first_entered.wait(timeout=1))
            other = client.post(
                "/api/v1/demo/messages",
                headers={"Authorization": f"Bearer {other_token}"},
                json={"body": "另一个访客", "attachment_ids": []},
            )
            self.assertEqual(other.status_code, 200)
            self.assertEqual(agent.entered_count, 2)
            agent.release_first.set()
            slow.join(timeout=2)
            self.assertFalse(slow.is_alive())


if __name__ == "__main__":
    unittest.main()
