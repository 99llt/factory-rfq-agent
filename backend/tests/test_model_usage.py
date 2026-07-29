from __future__ import annotations

import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from itertools import count
from pathlib import Path

from fastapi.testclient import TestClient

from factory_rfq.adapters.memory import InMemoryInquiryRepository
from factory_rfq.api.app import create_app
from factory_rfq.application.inquiry_module import InquiryModule
from factory_rfq.drawing.vision import (
    DrawingVisionConfig,
    DrawingVisionProviderError,
    OpenAICompatibleDrawingVisionModel,
    RenderedDrawingPage,
    VisionHttpRequest,
    VisionHttpResponse,
)
from factory_rfq.security import OwnerSessionManager
from factory_rfq.trial.contracts import (
    AgentNode,
    AgentRun,
    AgentRunStatus,
    AgentRunView,
    NodeStatus,
)
from factory_rfq.usage import (
    InMemoryModelUsageStore,
    JsonlModelUsageStore,
    ModelCallStatus,
    ModelOperation,
    ProviderCallUsage,
    TokenUsageModule,
    TrialWorkspaceUsageSource,
    openai_token_usage,
)


class _VisionTransport:
    def __init__(self, body: dict[str, object], *, status_code: int = 200) -> None:
        self._body = body
        self._status_code = status_code

    def post(self, request: VisionHttpRequest) -> VisionHttpResponse:
        del request
        return VisionHttpResponse(
            status_code=self._status_code,
            body=json.dumps(self._body),
        )


class _RunWorkspace:
    def __init__(self, views: tuple[AgentRunView, ...]) -> None:
        self._views = views

    def list_run_views(self) -> tuple[AgentRunView, ...]:
        return self._views


class _FailingUsageRecorder:
    def record(self, call: ProviderCallUsage) -> None:
        del call
        raise OSError("usage disk unavailable")


def _node(
    *,
    sequence: int,
    observed_at: datetime,
    input_tokens: int,
    output_tokens: int,
    status: NodeStatus = NodeStatus.SUCCEEDED,
) -> AgentNode:
    return AgentNode(
        sequence=sequence,
        name="model_completed",
        status=status,
        duration_ms=20,
        input_summary=(),
        output_summary=(),
        evidence_refs=(),
        observed_at=observed_at,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        estimated_cost_micros=0,
        error_code="model_failed" if status is NodeStatus.FAILED else None,
    )


def _run_view(
    *,
    run_id: str,
    model_name: str,
    observed_at: datetime,
    input_tokens: int,
    output_tokens: int,
) -> AgentRunView:
    node = _node(
        sequence=1,
        observed_at=observed_at,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
    )
    run = AgentRun(
        id=run_id,
        work_item_id=f"work-{run_id}",
        conversation_id="conversation-001",
        message_id=f"message-{run_id}",
        model_name=model_name,
        prompt_version="prompt-v1",
        skill_versions=("skill-v1",),
        rule_version="rule-v1",
        code_version="code-v1",
        status=AgentRunStatus.COMPLETED,
        started_at=observed_at,
        completed_at=observed_at,
    )
    return AgentRunView(
        run=run,
        nodes=(node,),
        total_input_tokens=input_tokens,
        total_output_tokens=output_tokens,
        estimated_cost_micros=0,
    )


class ModelUsageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 7, 17, 12, 0, tzinfo=UTC)

    def test_openai_usage_parser_keeps_image_and_reasoning_as_breakdowns(self) -> None:
        usage = openai_token_usage(
            {
                "id": "request-001",
                "usage": {
                    "prompt_tokens": 2_800,
                    "completion_tokens": 900,
                    "prompt_tokens_details": {
                        "image_tokens": 2_500,
                        "text_tokens": 300,
                        "cached_tokens": 120,
                    },
                    "completion_tokens_details": {"reasoning_tokens": 200},
                },
            }
        )

        self.assertTrue(usage.reported)
        self.assertEqual(usage.input_tokens, 2_800)
        self.assertEqual(usage.output_tokens, 900)
        self.assertEqual(usage.image_tokens, 2_500)
        self.assertEqual(usage.text_input_tokens, 300)
        self.assertEqual(usage.cached_input_tokens, 120)
        self.assertEqual(usage.reasoning_tokens, 200)
        self.assertEqual(usage.total_tokens, 3_700)

    def test_openai_usage_parser_reads_kimi_top_level_cached_tokens(self) -> None:
        usage = openai_token_usage(
            {
                "usage": {
                    "prompt_tokens": 4_500,
                    "completion_tokens": 1_200,
                    "cached_tokens": 3_800,
                }
            }
        )

        self.assertEqual(usage.cached_input_tokens, 3_800)

    def test_empty_supplier_usage_is_unknown_instead_of_zero(self) -> None:
        self.assertFalse(openai_token_usage({"usage": {}}).reported)
        self.assertFalse(openai_token_usage({}).reported)
        partial = openai_token_usage(
            {"usage": {"prompt_tokens": 100, "completion_tokens": 20}}
        )
        self.assertTrue(partial.reported)
        self.assertIsNone(partial.image_tokens)
        self.assertIsNone(partial.reasoning_tokens)

    def test_jsonl_store_is_append_only_and_readable_after_restart(self) -> None:
        ids = count(1)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "model-usage.jsonl"
            store = JsonlModelUsageStore(
                path,
                clock=lambda: self.now,
                id_factory=lambda: f"usage-{next(ids):03d}",
            )
            store.record(
                ProviderCallUsage(
                    operation=ModelOperation.DRAWING_VISION,
                    model_id="qwen3-vl-plus",
                    status=ModelCallStatus.SUCCEEDED,
                    input_tokens=2_800,
                    output_tokens=900,
                    image_tokens=2_500,
                    text_input_tokens=300,
                    reasoning_tokens=200,
                    provider_request_id="request-001",
                    correlation_ref="drawing:task-001:page:1",
                )
            )

            records = JsonlModelUsageStore(
                path,
                clock=lambda: self.now,
                id_factory=lambda: "unused",
            ).list_records(since=self.now - timedelta(days=1))

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].id, "usage-001")
        self.assertEqual(records[0].call.image_tokens, 2_500)
        self.assertEqual(records[0].call.correlation_ref, "drawing:task-001:page:1")

    def test_jsonl_store_keeps_legacy_model_operations_readable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "model-usage.jsonl"
            path.write_text(
                "\n".join(
                    json.dumps(
                        {
                            "id": f"usage-legacy-{operation}",
                            "occurred_at": self.now.isoformat(),
                            "operation": operation,
                            "provider": "api.deepseek.com",
                            "model_id": "deepseek-v4-pro",
                            "status": "succeeded",
                            "input_tokens": 100,
                            "output_tokens": 20,
                            "text_input_tokens": None,
                            "image_tokens": None,
                            "cached_input_tokens": 0,
                            "reasoning_tokens": 10,
                            "usage_reported": True,
                            "provider_request_id": f"{operation}-request-001",
                            "correlation_ref": None,
                        },
                        separators=(",", ":"),
                    )
                    for operation in ("part_summary", "professional_reasoning")
                )
                + "\n",
                encoding="utf-8",
            )

            records = JsonlModelUsageStore(
                path,
                clock=lambda: self.now,
                id_factory=lambda: "unused",
            ).list_records(since=self.now - timedelta(days=1))

        self.assertEqual(len(records), 2)
        self.assertIs(records[0].call.operation, ModelOperation.PART_SUMMARY)
        self.assertIs(
            records[1].call.operation,
            ModelOperation.PROFESSIONAL_REASONING,
        )

    def test_summary_combines_text_and_visual_without_double_counting(self) -> None:
        text_source = TrialWorkspaceUsageSource(
            _RunWorkspace(
                (
                    _run_view(
                        run_id="run-001",
                        model_name="deepseek-v4-pro",
                        observed_at=self.now - timedelta(hours=1),
                        input_tokens=100,
                        output_tokens=50,
                    ),
                    _run_view(
                        run_id="run-local",
                        model_name="local-rule-fallback",
                        observed_at=self.now - timedelta(hours=1),
                        input_tokens=0,
                        output_tokens=0,
                    ),
                )
            )
        )
        visual_store = InMemoryModelUsageStore(
            clock=lambda: self.now,
            id_factory=lambda: "usage-vision",
        )
        visual_store.record(
            ProviderCallUsage(
                operation=ModelOperation.DRAWING_VISION,
                model_id="qwen3-vl-plus",
                status=ModelCallStatus.SUCCEEDED,
                input_tokens=2_500,
                output_tokens=500,
                image_tokens=2_300,
                text_input_tokens=200,
                correlation_ref="drawing:task-001:page:1",
            )
        )
        summary = TokenUsageModule(
            sources=(text_source, visual_store),
            clock=lambda: self.now,
        ).summary(days=7)

        self.assertEqual(summary.totals.call_count, 2)
        self.assertEqual(summary.totals.input_tokens, 2_600)
        self.assertEqual(summary.totals.output_tokens, 550)
        self.assertEqual(summary.totals.image_tokens, 2_300)
        self.assertEqual(summary.totals.total_tokens, 3_150)
        self.assertEqual(summary.totals.unknown_usage_calls, 0)
        self.assertEqual(
            {item.operation for item in summary.by_operation},
            {ModelOperation.INQUIRY_TEXT, ModelOperation.DRAWING_VISION},
        )

    def test_summary_tracks_input_and_output_uncertainty_separately(self) -> None:
        store = InMemoryModelUsageStore(
            clock=lambda: self.now,
            id_factory=lambda: "partial-usage",
        )
        store.record(
            ProviderCallUsage(
                operation=ModelOperation.DRAWING_VISION,
                model_id="qwen3-vl-plus",
                status=ModelCallStatus.FAILED,
                input_tokens=100,
                output_tokens=None,
                text_input_tokens=20,
                image_tokens=80,
            )
        )

        totals = TokenUsageModule(
            sources=(store,),
            clock=lambda: self.now,
        ).summary(days=1).totals

        self.assertEqual(totals.input_tokens, 100)
        self.assertEqual(totals.unknown_input_calls, 0)
        self.assertEqual(totals.unknown_output_calls, 1)
        self.assertEqual(totals.unknown_usage_calls, 1)

    def test_visual_adapter_records_supplier_usage_for_success_and_invalid_output(self) -> None:
        store = InMemoryModelUsageStore(
            clock=lambda: self.now,
            id_factory=iter(("success", "failed")).__next__,
        )
        valid = {
            "id": "vision-request-001",
            "model": "qwen3-vl-plus",
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {"candidates": [], "instruction_regions": []}
                        )
                    }
                }
            ],
            "usage": {
                "prompt_tokens": 2_700,
                "completion_tokens": 100,
                "prompt_tokens_details": {
                    "image_tokens": 2_500,
                    "text_tokens": 200,
                },
            },
        }
        page = RenderedDrawingPage(
            attachment_id="attachment-001",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=b"png",
            width=1_488,
            height=2_105,
        )
        model = OpenAICompatibleDrawingVisionModel(
            config=DrawingVisionConfig(
                api_key="test-key",
                base_url="https://vision.invalid/v1",
                model_id="qwen3-vl-plus",
            ),
            transport=_VisionTransport(valid),
            usage_recorder=store,
        )

        completion = model.analyze(page)
        self.assertEqual(completion.token_usage.image_tokens, 2_500)
        saved = store.list_records(since=self.now - timedelta(days=1))[0]
        self.assertEqual(saved.call.status, ModelCallStatus.SUCCEEDED)

        invalid = {**valid, "id": "vision-request-002", "choices": []}
        failing_model = OpenAICompatibleDrawingVisionModel(
            config=DrawingVisionConfig(
                api_key="test-key",
                base_url="https://vision.invalid/v1",
                model_id="qwen3-vl-plus",
            ),
            transport=_VisionTransport(invalid),
            usage_recorder=store,
        )
        with self.assertRaises(DrawingVisionProviderError):
            failing_model.analyze(page)

        records = store.list_records(since=self.now - timedelta(days=1))
        self.assertEqual(len(records), 2)
        self.assertEqual(records[1].call.status, ModelCallStatus.FAILED)
        self.assertEqual(records[1].call.input_tokens, 2_700)

    def test_usage_write_failure_does_not_retry_a_successful_vision_call(self) -> None:
        body = {
            "id": "vision-request-001",
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {"candidates": [], "instruction_regions": []}
                        )
                    }
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        }
        model = OpenAICompatibleDrawingVisionModel(
            config=DrawingVisionConfig(
                api_key="test-key",
                base_url="https://vision.invalid/v1",
                model_id="qwen3-vl-plus",
            ),
            transport=_VisionTransport(body),
            usage_recorder=_FailingUsageRecorder(),
        )
        page = RenderedDrawingPage(
            attachment_id="attachment-001",
            attachment_sha256="a" * 64,
            page=1,
            png_bytes=b"png",
            width=1_488,
            height=2_105,
        )

        with self.assertLogs("factory_rfq.drawing.vision", level="ERROR"):
            completion = model.analyze(page)

        self.assertEqual(completion.provider_request_id, "vision-request-001")

    def test_owner_usage_endpoint_is_owner_only_and_safe(self) -> None:
        ids = count(1)
        inquiries = InquiryModule(
            repository=InMemoryInquiryRepository(),
            clock=lambda: self.now,
            id_factory=lambda: f"id-{next(ids):03d}",
            owner_actor_id="owner-001",
            quote_delivery_actor_id="quote-delivery-adapter",
        )
        sessions = OwnerSessionManager(
            owner_id="owner-001",
            password="local-owner-password",
            signing_key="a-long-local-signing-key-for-tests",
            clock=lambda: self.now,
        )
        store = InMemoryModelUsageStore(
            clock=lambda: self.now,
            id_factory=lambda: "usage-001",
        )
        store.record(
            ProviderCallUsage(
                operation=ModelOperation.DRAWING_VISION,
                model_id="qwen3-vl-plus",
                status=ModelCallStatus.SUCCEEDED,
                input_tokens=2_700,
                output_tokens=100,
                image_tokens=2_500,
                correlation_ref="drawing:task-001:page:1",
            )
        )
        usage = TokenUsageModule(sources=(store,), clock=lambda: self.now)
        client = TestClient(
            create_app(
                module=inquiries,
                authenticator=sessions,
                owner_sessions=sessions,
                owner_actor_id="owner-001",
                model_usage=usage,
            )
        )

        self.assertEqual(client.get("/api/v1/owner/model-usage").status_code, 401)
        token = client.post(
            "/api/v1/owner-sessions",
            json={"password": "local-owner-password"},
        ).json()["access_token"]
        response = client.get(
            "/api/v1/owner/model-usage?days=7",
            headers={"Authorization": f"Bearer {token}"},
        )

        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["totals"]["image_tokens"], 2_500)
        self.assertEqual(payload["recent_calls"][0]["correlation_ref"], "drawing:task-001:page:1")
        serialized = json.dumps(payload)
        self.assertNotIn("api_key", serialized)
        self.assertNotIn("prompt", serialized)
        self.assertNotIn("reasoning_content", serialized)


if __name__ == "__main__":
    unittest.main()
