"""Kimi-backed final manufacturing analysis over an already-complete inquiry."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
from typing import Protocol, cast
from urllib.parse import urlparse

from factory_rfq.drawing.vision import (
    UrllibVisionHttpTransport,
    VisionHttpRequest,
    VisionHttpTransport,
)
from factory_rfq.trial.inquiry_case import (
    InquiryCaseSnapshot,
    InquiryFieldSource,
    InquiryFieldStatus,
)
from factory_rfq.usage import (
    ModelCallStatus,
    ModelOperation,
    ModelUsageRecorder,
    ProviderCallUsage,
    ProviderTokenUsage,
    openai_response_request_id,
    openai_token_usage,
)

from .contracts import (
    ManufacturingAnalysisSnapshot,
    ManufacturingCostDriver,
    ManufacturingProcessStep,
    ManufacturingRisk,
    QuoteAnalysisStatus,
)


class KimiManufacturingAnalysisError(RuntimeError):
    """The final manufacturing model could not produce a safe structured result."""


class ManufacturingReasoningModel(Protocol):
    @property
    def model_id(self) -> str: ...

    def analyze(self, case: InquiryCaseSnapshot) -> dict[str, object]: ...


@dataclass(frozen=True, slots=True)
class KimiManufacturingConfig:
    api_key: str = field(repr=False)
    base_url: str
    model_id: str
    timeout_seconds: float = 120.0
    max_output_tokens: int = 8_000

    def __post_init__(self) -> None:
        if not self.api_key.strip():
            raise ValueError("Kimi manufacturing API key must not be empty")
        parsed = urlparse(self.base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("Kimi manufacturing base URL must be HTTP(S)")
        if not self.model_id.strip():
            raise ValueError("Kimi manufacturing model id must not be empty")
        if self.timeout_seconds <= 0:
            raise ValueError("Kimi manufacturing timeout must be positive")
        if not 1 <= self.max_output_tokens <= 32_768:
            raise ValueError(
                "Kimi manufacturing output limit must be between 1 and 32768"
            )


class KimiManufacturingModel:
    """One text-only Kimi call; drawing images are never read a second time."""

    def __init__(
        self,
        *,
        config: KimiManufacturingConfig,
        transport: VisionHttpTransport | None = None,
        usage_recorder: ModelUsageRecorder | None = None,
    ) -> None:
        self._config = config
        self._transport = transport or UrllibVisionHttpTransport()
        self._usage_recorder = usage_recorder
        self._provider = urlparse(config.base_url).hostname or "kimi-provider"

    @property
    def model_id(self) -> str:
        return self._config.model_id

    def analyze(self, case: InquiryCaseSnapshot) -> dict[str, object]:
        payload = _request_payload(self._config, case)
        request = VisionHttpRequest(
            url=f"{self._config.base_url.rstrip('/')}/chat/completions",
            headers=(
                ("Authorization", f"Bearer {self._config.api_key}"),
                ("Content-Type", "application/json"),
            ),
            body=json.dumps(payload, ensure_ascii=False),
            timeout_seconds=self._config.timeout_seconds,
        )
        try:
            response = self._transport.post(request)
        except (OSError, TimeoutError) as error:
            self._record_usage(
                status=ModelCallStatus.FAILED,
                tokens=ProviderTokenUsage(),
                provider_request_id=None,
                correlation_ref=case.input_fingerprint,
            )
            raise KimiManufacturingAnalysisError(
                "Kimi manufacturing transport failed"
            ) from error

        envelope = _response_envelope(response.body)
        tokens = openai_token_usage(envelope)
        request_id = openai_response_request_id(envelope)
        if not 200 <= response.status_code < 300:
            self._record_usage(
                status=ModelCallStatus.FAILED,
                tokens=tokens,
                provider_request_id=request_id,
                correlation_ref=case.input_fingerprint,
            )
            raise KimiManufacturingAnalysisError(
                f"Kimi manufacturing provider returned HTTP {response.status_code}"
            )
        try:
            result = _response_content(envelope)
        except KimiManufacturingAnalysisError:
            self._record_usage(
                status=ModelCallStatus.FAILED,
                tokens=tokens,
                provider_request_id=request_id,
                correlation_ref=case.input_fingerprint,
            )
            raise
        self._record_usage(
            status=ModelCallStatus.SUCCEEDED,
            tokens=tokens,
            provider_request_id=request_id,
            correlation_ref=case.input_fingerprint,
        )
        return result

    def _record_usage(
        self,
        *,
        status: ModelCallStatus,
        tokens: ProviderTokenUsage,
        provider_request_id: str | None,
        correlation_ref: str,
    ) -> None:
        if self._usage_recorder is None:
            return
        self._usage_recorder.record(
            ProviderCallUsage.from_tokens(
                operation=ModelOperation.PROFESSIONAL_REASONING,
                provider=self._provider,
                model_id=self.model_id,
                status=status,
                tokens=tokens,
                provider_request_id=provider_request_id,
                correlation_ref=correlation_ref,
            )
        )


class KimiManufacturingAnalysisModule:
    """Maps the final Kimi conclusion into the existing persisted snapshot."""

    def __init__(
        self,
        *,
        clock: Callable[[], datetime],
        model: ManufacturingReasoningModel,
    ) -> None:
        self._clock = clock
        self._model = model
        self.module_version = (
            f"kimi-manufacturing-{_version_fragment(model.model_id)}-v1"
        )

    def analyze(self, case: InquiryCaseSnapshot) -> ManufacturingAnalysisSnapshot:
        result = self._model.analyze(case)
        _validate_final_result(result)
        evidence_refs = tuple(
            dict.fromkeys(
                ref
                for item in case.fields
                if item.value is not None
                and item.status
                in {
                    InquiryFieldStatus.OBSERVED,
                    InquiryFieldStatus.CONFIRMED,
                }
                for ref in item.evidence_refs
            )
        )
        conclusions = _texts(result, "core_conclusions", minimum=1)
        process_route = tuple(
            ManufacturingProcessStep(
                key=f"kimi-process-{index}",
                label=_row_text(row, "label"),
                basis=_row_text(row, "basis"),
                evidence_refs=evidence_refs,
            )
            for index, row in enumerate(
                _rows(result, "process_route", minimum=1),
                start=1,
            )
        )
        cost_drivers = tuple(
            ManufacturingCostDriver(
                key=f"kimi-cost-{index}",
                label=_row_text(row, "label"),
                reason=_row_text(row, "reason"),
                impact=_row_text(row, "impact"),
                evidence_refs=evidence_refs,
            )
            for index, row in enumerate(
                _rows(result, "cost_drivers", minimum=3),
                start=1,
            )
        )
        risks = tuple(
            ManufacturingRisk(
                key=f"kimi-risk-{index}",
                title=_row_text(row, "title"),
                why_important=_row_text(row, "why_important"),
                impact=_row_text(row, "impact"),
                handling=_row_text(row, "handling"),
                severity=_severity(row),
                evidence_refs=evidence_refs,
            )
            for index, row in enumerate(
                _rows(result, "risks", minimum=0),
                start=1,
            )
        )
        quote_status = _quote_status(result)
        identity = (
            f"{case.input_fingerprint}:{case.analysis_context_fingerprint or ''}:"
            f"{self.module_version}"
        )
        return ManufacturingAnalysisSnapshot(
            id="manufacturing-analysis:"
            + sha256(identity.encode("utf-8")).hexdigest(),
            conversation_id=case.conversation_id,
            inquiry_id=case.inquiry_id,
            case_fingerprint=case.input_fingerprint,
            module_version=self.module_version,
            knowledge_version=case.knowledge_version,
            created_at=self._clock(),
            core_conclusions=conclusions,
            process_route=process_route,
            cost_drivers=cost_drivers,
            risks=risks,
            missing_inputs=(),
            customer_questions=(),
            internal_reviews=_texts(result, "internal_reviews", minimum=0),
            auto_handled=("客户资料完整性已由询盘 Agent 判定",),
            quote_status=quote_status,
            recommended_reply="工艺分析已完成，已进入报价准备。",
            evidence_refs=evidence_refs,
            source_message_id=case.latest_message_id,
            source_analysis_revision_id=case.analysis_revision_id,
            source_decision_ids=case.decision_ids,
            source_inquiry_version=case.inquiry_version,
            source_inquiry_input_fingerprint=case.inquiry_input_fingerprint,
        )


def _request_payload(
    config: KimiManufacturingConfig,
    case: InquiryCaseSnapshot,
) -> dict[str, object]:
    customer_information = []
    drawing_information = []
    for item in case.fields:
        if item.value is None:
            continue
        row = {
            "field": item.field,
            "value": item.value,
            "status": item.status.value,
            "observation_kind": item.observation_kind,
            "evidence_refs": list(item.evidence_refs),
        }
        if item.source is InquiryFieldSource.DRAWING:
            drawing_information.append(row)
        elif item.source in {
            InquiryFieldSource.CUSTOMER,
            InquiryFieldSource.OWNER,
        }:
            customer_information.append(row)
    user_payload = {
        "conversation_id": case.conversation_id,
        "latest_customer_message": case.latest_message_text,
        "customer_information": customer_information,
        "drawing_information": drawing_information,
        "attachments": [
            {"filename": item.filename, "media_type": item.media_type}
            for item in case.attachments
        ],
    }
    system_prompt = (
        "你是专业的机加工工艺与报价准备工程师。询盘客服已经判断客户资料足够，"
        "现在只做独立的制造工艺分析。只能使用 customer_information、"
        "drawing_information 和附件元数据，不得编造图纸事实，不得重新向客户提问，"
        "不得生成金额。输出 JSON 对象，且只包含 core_conclusions、process_route、"
        "cost_drivers、risks、internal_reviews、quote_status。"
        "process_route 每项包含 label、basis；cost_drivers 至少三项，每项包含 "
        "label、reason、impact；risks 每项包含 title、why_important、impact、"
        "handling、severity，severity 只能是 low、medium、high。quote_status "
        "只能是 formal_ready 或 manual_required。若存在需要老板判断的技术风险，"
        "写入 internal_reviews 并使用 manual_required；否则使用 formal_ready。"
    )
    return {
        "model": config.model_id,
        "messages": [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": json.dumps(user_payload, ensure_ascii=False),
            },
        ],
        "temperature": 1,
        "max_tokens": config.max_output_tokens,
        "top_p": 0.95,
        "response_format": {"type": "json_object"},
        "stream": False,
        "tool_choice": "none",
        "thinking": {"type": "enabled"},
    }


def _response_envelope(body: str) -> Mapping[str, object]:
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError as error:
        raise KimiManufacturingAnalysisError(
            "Kimi manufacturing response was not JSON"
        ) from error
    if not isinstance(parsed, Mapping):
        raise KimiManufacturingAnalysisError(
            "Kimi manufacturing response must be an object"
        )
    return cast(Mapping[str, object], parsed)


def _response_content(envelope: Mapping[str, object]) -> dict[str, object]:
    choices = envelope.get("choices")
    if not isinstance(choices, list) or not choices:
        raise KimiManufacturingAnalysisError(
            "Kimi manufacturing response has no completion"
        )
    first = choices[0]
    if not isinstance(first, Mapping):
        raise KimiManufacturingAnalysisError(
            "Kimi manufacturing completion is invalid"
        )
    message = first.get("message")
    if not isinstance(message, Mapping):
        raise KimiManufacturingAnalysisError(
            "Kimi manufacturing completion has no message"
        )
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise KimiManufacturingAnalysisError(
            "Kimi manufacturing completion is empty"
        )
    normalized = content.strip()
    if normalized.startswith("```"):
        normalized = re.sub(r"^```(?:json)?\s*", "", normalized, flags=re.I)
        normalized = re.sub(r"\s*```$", "", normalized)
    try:
        parsed = json.loads(normalized)
    except json.JSONDecodeError as error:
        raise KimiManufacturingAnalysisError(
            "Kimi manufacturing content was not valid JSON"
        ) from error
    if not isinstance(parsed, dict):
        raise KimiManufacturingAnalysisError(
            "Kimi manufacturing content must be an object"
        )
    return cast(dict[str, object], parsed)


_CUSTOMER_REQUEST_PATTERN = re.compile(
    r"(?:请|烦请)(?:把|将)?.{0,20}(?:发来|发给|补充|提供|上传|回复|告知)"
    r"|(?:请|需|需要|建议|应当|必须)(?:再|重新)?(?:向)?"
    r"(?:客户|客人|买方).{0,12}(?:确认|提供|补充|上传|回复|告知|说明)"
    r"|(?:客户|客人|买方).{0,12}(?:需|需要|应当|必须).{0,12}"
    r"(?:确认|提供|补充|上传|回复|告知|说明)"
    r"|\b(?:please|kindly)\s+(?:(?:the|a|an)\s+)?"
    r"(?:share|provide|confirm|send|upload|clarify|reply|specify)\b"
    r"|\bask\s+(?:the\s+)?customer\s+to\b",
    flags=re.I,
)
_EXPLICIT_CUSTOMER_REQUEST_PATTERN = re.compile(
    r"(?:客户|客人|买方).{0,12}(?:需|需要|应当|必须).{0,12}"
    r"(?:确认|提供|补充|上传|回复|告知|说明)"
    r"|\bcustomer.{0,16}(?:need|must|should).{0,16}"
    r"(?:provide|confirm|send|upload|clarify|reply|specify)\b",
    flags=re.I,
)
_CURRENCY_AMOUNT_PATTERN = re.compile(
    r"(?:[¥￥$€£]\s*\d|\b(?:rmb|cny|usd|eur)\b|"
    r"(?:\d+(?:\.\d+)?|[零〇一二两三四五六七八九十百千万亿点]+)\s*"
    r"(?:元|块(?:钱)?)(?:[/／](?:件|个|套|pcs?))?|"
    r"(?:\d+(?:\.\d+)?|[零〇一二两三四五六七八九十百千万亿点]+)\s*"
    r"(?:人民币|美元|美金))",
    flags=re.I,
)
_QUOTE_AMOUNT_PATTERN = re.compile(
    r"(?:报价|单价|价格|价钱)\s*(?:为|是|约|：|:)?\s*"
    r"(?:\d+(?:\.\d+)?|[零〇一二两三四五六七八九十百千万亿点]+)"
    r"|(?:建议\s*)?每(?:件|个|套)\s*(?:为|是|约|：|:)?\s*\d+(?:\.\d+)?"
    r"|\b(?:estimated\s+)?(?:unit\s+(?:cost|price)|price|quote)\s*"
    r"(?:is|at|about|:)?\s*(?:[¥￥$€£]\s*)?\d+(?:\.\d+)?",
    flags=re.I,
)
_ALLOWED_RESULT_KEYS = frozenset(
    {
        "core_conclusions",
        "process_route",
        "cost_drivers",
        "risks",
        "internal_reviews",
        "quote_status",
    }
)


def _validate_final_result(result: Mapping[str, object]) -> None:
    unexpected_keys = frozenset(result) - _ALLOWED_RESULT_KEYS
    if unexpected_keys:
        raise KimiManufacturingAnalysisError(
            "Kimi manufacturing result contains unsupported fields: "
            + ", ".join(sorted(unexpected_keys))
        )
    for key, value in result.items():
        for text in _result_texts(value):
            if key != "internal_reviews" and (
                "?" in text
                or "？" in text
                or _CUSTOMER_REQUEST_PATTERN.search(text)
                or _EXPLICIT_CUSTOMER_REQUEST_PATTERN.search(text)
            ):
                raise KimiManufacturingAnalysisError(
                    "Kimi manufacturing result must not ask the customer questions"
                )
            if (
                key == "internal_reviews"
                and _EXPLICIT_CUSTOMER_REQUEST_PATTERN.search(text)
            ):
                raise KimiManufacturingAnalysisError(
                    "Kimi manufacturing result must not ask the customer questions"
                )
            if _CURRENCY_AMOUNT_PATTERN.search(text) or _QUOTE_AMOUNT_PATTERN.search(text):
                raise KimiManufacturingAnalysisError(
                    "Kimi manufacturing result must not invent quote amounts"
                )


def _result_texts(value: object) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value,)
    if isinstance(value, Mapping):
        return tuple(
            text
            for item in value.values()
            for text in _result_texts(item)
        )
    if isinstance(value, (list, tuple)):
        return tuple(text for item in value for text in _result_texts(item))
    return ()


def _rows(
    result: Mapping[str, object],
    key: str,
    *,
    minimum: int,
) -> tuple[Mapping[str, object], ...]:
    value = result.get(key)
    if not isinstance(value, list) or any(not isinstance(item, Mapping) for item in value):
        raise KimiManufacturingAnalysisError(f"{key} must be an object list")
    if len(value) < minimum:
        raise KimiManufacturingAnalysisError(
            f"{key} must contain at least {minimum} items"
        )
    return tuple(cast(Mapping[str, object], item) for item in value)


def _texts(
    result: Mapping[str, object],
    key: str,
    *,
    minimum: int,
) -> tuple[str, ...]:
    value = result.get(key)
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not item.strip() for item in value
    ):
        raise KimiManufacturingAnalysisError(f"{key} must be a string list")
    if len(value) < minimum:
        raise KimiManufacturingAnalysisError(
            f"{key} must contain at least {minimum} items"
        )
    return tuple(item.strip() for item in value)


def _row_text(row: Mapping[str, object], key: str) -> str:
    value = row.get(key)
    if not isinstance(value, str) or not value.strip():
        raise KimiManufacturingAnalysisError(f"{key} must be non-empty text")
    return value.strip()


def _required_text(result: Mapping[str, object], key: str) -> str:
    value = result.get(key)
    if not isinstance(value, str) or not value.strip():
        raise KimiManufacturingAnalysisError(f"{key} must be non-empty text")
    return value.strip()


def _severity(row: Mapping[str, object]) -> str:
    value = _row_text(row, "severity").casefold()
    if value not in {"low", "medium", "high"}:
        raise KimiManufacturingAnalysisError(
            "manufacturing risk severity is invalid"
        )
    return value


def _quote_status(result: Mapping[str, object]) -> QuoteAnalysisStatus:
    value = _required_text(result, "quote_status")
    if value == QuoteAnalysisStatus.FORMAL_READY.value:
        return QuoteAnalysisStatus.FORMAL_READY
    if value == QuoteAnalysisStatus.MANUAL_REQUIRED.value:
        return QuoteAnalysisStatus.MANUAL_REQUIRED
    raise KimiManufacturingAnalysisError(
        "quote_status must be formal_ready or manual_required"
    )


def _version_fragment(model_id: str) -> str:
    normalized = re.sub(r"[^a-zA-Z0-9._-]+", "-", model_id.strip())
    return normalized.strip("-") or "unknown-model"
