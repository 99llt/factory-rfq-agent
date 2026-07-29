"""Stable contracts for provider-call Token accounting."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol


class ModelOperation(StrEnum):
    INQUIRY_TEXT = "inquiry_text"
    DRAWING_VISION = "drawing_vision"
    PART_SUMMARY = "part_summary"
    PROFESSIONAL_REASONING = "professional_reasoning"


class ModelCallStatus(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class ProviderTokenUsage:
    """Supplier-reported counts; component counts are already part of input/output."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    text_input_tokens: int | None = None
    image_tokens: int | None = None
    cached_input_tokens: int | None = None
    reasoning_tokens: int | None = None
    reported: bool = False

    def __post_init__(self) -> None:
        for name, value in (
            ("input_tokens", self.input_tokens),
            ("output_tokens", self.output_tokens),
            ("text_input_tokens", self.text_input_tokens),
            ("image_tokens", self.image_tokens),
            ("cached_input_tokens", self.cached_input_tokens),
            ("reasoning_tokens", self.reasoning_tokens),
        ):
            if value is not None and value < 0:
                raise ValueError(f"{name} must not be negative")
        if not self.reported and any(
            value is not None
            for value in (
                self.input_tokens,
                self.output_tokens,
                self.text_input_tokens,
                self.image_tokens,
                self.cached_input_tokens,
                self.reasoning_tokens,
            )
        ):
            raise ValueError("unreported provider usage cannot contain Token counts")

    @property
    def total_tokens(self) -> int | None:
        if self.input_tokens is None or self.output_tokens is None:
            return None
        return self.input_tokens + self.output_tokens


@dataclass(frozen=True, slots=True)
class ProviderCallUsage:
    """One real provider attempt, without prompts, images, answers, or credentials."""

    operation: ModelOperation
    model_id: str
    status: ModelCallStatus
    provider: str = "unknown"
    input_tokens: int | None = None
    output_tokens: int | None = None
    text_input_tokens: int | None = None
    image_tokens: int | None = None
    cached_input_tokens: int | None = None
    reasoning_tokens: int | None = None
    usage_reported: bool = True
    provider_request_id: str | None = None
    correlation_ref: str | None = None

    def __post_init__(self) -> None:
        if not self.provider.strip() or not self.model_id.strip():
            raise ValueError("provider usage requires provider and model identity")
        ProviderTokenUsage(
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
            text_input_tokens=self.text_input_tokens,
            image_tokens=self.image_tokens,
            cached_input_tokens=self.cached_input_tokens,
            reasoning_tokens=self.reasoning_tokens,
            reported=self.usage_reported,
        )
        for optional in (self.provider_request_id, self.correlation_ref):
            if optional is not None and not optional.strip():
                raise ValueError("provider usage references must not be blank")

    @classmethod
    def from_tokens(
        cls,
        *,
        operation: ModelOperation,
        provider: str,
        model_id: str,
        status: ModelCallStatus,
        tokens: ProviderTokenUsage,
        provider_request_id: str | None = None,
        correlation_ref: str | None = None,
    ) -> ProviderCallUsage:
        return cls(
            operation=operation,
            provider=provider,
            model_id=model_id,
            status=status,
            input_tokens=tokens.input_tokens,
            output_tokens=tokens.output_tokens,
            text_input_tokens=tokens.text_input_tokens,
            image_tokens=tokens.image_tokens,
            cached_input_tokens=tokens.cached_input_tokens,
            reasoning_tokens=tokens.reasoning_tokens,
            usage_reported=tokens.reported,
            provider_request_id=provider_request_id,
            correlation_ref=correlation_ref,
        )

    @property
    def total_tokens(self) -> int | None:
        if self.input_tokens is None or self.output_tokens is None:
            return None
        return self.input_tokens + self.output_tokens


@dataclass(frozen=True, slots=True)
class ModelUsageRecord:
    id: str
    occurred_at: datetime
    call: ProviderCallUsage

    def __post_init__(self) -> None:
        if not self.id.strip():
            raise ValueError("model usage record id must not be empty")
        if self.occurred_at.tzinfo is None or self.occurred_at.utcoffset() is None:
            raise ValueError("model usage timestamp must include a timezone")

class ModelUsageRecorder(Protocol):
    def record(self, call: ProviderCallUsage) -> None: ...


class ModelUsageSource(Protocol):
    def list_records(self, *, since: datetime) -> tuple[ModelUsageRecord, ...]: ...


def openai_token_usage(envelope: Mapping[str, object]) -> ProviderTokenUsage:
    """Normalize OpenAI-compatible usage variants without trusting response content."""

    raw_usage = envelope.get("usage")
    if not isinstance(raw_usage, Mapping):
        return ProviderTokenUsage()
    usage = raw_usage
    input_details = _first_mapping(
        usage.get("input_tokens_details"),
        usage.get("prompt_tokens_details"),
    )
    output_details = _first_mapping(
        usage.get("output_tokens_details"),
        usage.get("completion_tokens_details"),
    )
    raw_input = (usage.get("input_tokens"), usage.get("prompt_tokens"))
    raw_output = (usage.get("output_tokens"), usage.get("completion_tokens"))
    return ProviderTokenUsage(
        input_tokens=_count(*raw_input),
        output_tokens=_count(*raw_output),
        text_input_tokens=_count(input_details.get("text_tokens")),
        image_tokens=_count(usage.get("image_tokens"), input_details.get("image_tokens")),
        cached_input_tokens=_count(
            input_details.get("cached_tokens"),
            usage.get("prompt_cache_hit_tokens"),
            usage.get("cached_tokens"),
        ),
        reasoning_tokens=_count(output_details.get("reasoning_tokens")),
        reported=_has_count(*raw_input, *raw_output),
    )


def openai_response_request_id(envelope: Mapping[str, object]) -> str | None:
    for key in ("id", "request_id"):
        value = envelope.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _first_mapping(*values: object) -> Mapping[str, object]:
    for value in values:
        if isinstance(value, Mapping):
            return value
    return {}


def _count(*values: object) -> int | None:
    for value in values:
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return value
    return None


def _has_count(*values: object) -> bool:
    return any(
        isinstance(value, int) and not isinstance(value, bool) and value >= 0
        for value in values
    )
