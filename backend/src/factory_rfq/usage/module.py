"""Token usage query module with provider-neutral summaries."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

from factory_rfq.trial.contracts import AgentRunView, NodeStatus

from .contracts import (
    ModelCallStatus,
    ModelOperation,
    ModelUsageRecord,
    ModelUsageSource,
    ProviderCallUsage,
)


@dataclass(frozen=True, slots=True)
class UsageTotals:
    call_count: int
    failed_calls: int
    unknown_usage_calls: int
    unknown_input_calls: int
    unknown_output_calls: int
    unknown_text_input_calls: int
    unknown_image_calls: int
    unknown_cached_input_calls: int
    unknown_reasoning_calls: int
    input_tokens: int
    output_tokens: int
    text_input_tokens: int
    image_tokens: int
    cached_input_tokens: int
    reasoning_tokens: int
    total_tokens: int


@dataclass(frozen=True, slots=True)
class OperationUsageSummary:
    operation: ModelOperation
    totals: UsageTotals


@dataclass(frozen=True, slots=True)
class ModelUsageSummary:
    provider: str
    model_id: str
    totals: UsageTotals


@dataclass(frozen=True, slots=True)
class DailyUsageSummary:
    day: str
    totals: UsageTotals


@dataclass(frozen=True, slots=True)
class UsageCallView:
    id: str
    occurred_at: datetime
    operation: ModelOperation
    provider: str
    model_id: str
    status: ModelCallStatus
    input_tokens: int | None
    output_tokens: int | None
    text_input_tokens: int | None
    image_tokens: int | None
    cached_input_tokens: int | None
    reasoning_tokens: int | None
    total_tokens: int | None
    usage_reported: bool
    correlation_ref: str | None


@dataclass(frozen=True, slots=True)
class TokenUsageSummary:
    generated_at: datetime
    since: datetime
    window_days: int
    totals: UsageTotals
    by_operation: tuple[OperationUsageSummary, ...]
    by_model: tuple[ModelUsageSummary, ...]
    daily: tuple[DailyUsageSummary, ...]
    recent_calls: tuple[UsageCallView, ...]


class AgentRunViewReader(Protocol):
    def list_run_views(self) -> tuple[AgentRunView, ...]: ...


class TrialWorkspaceUsageSource:
    """Adapts existing append-only Agent nodes into provider call records."""

    def __init__(self, workspace: AgentRunViewReader) -> None:
        self._workspace = workspace

    def list_records(self, *, since: datetime) -> tuple[ModelUsageRecord, ...]:
        records: list[ModelUsageRecord] = []
        for view in self._workspace.list_run_views():
            if view.run.model_name == "local-rule-fallback":
                continue
            for node in view.nodes:
                if node.name != "model_completed" or node.observed_at < since:
                    continue
                reported = node.input_tokens + node.output_tokens > 0
                call = ProviderCallUsage(
                    operation=ModelOperation.INQUIRY_TEXT,
                    provider=_text_provider(view.run.model_name),
                    model_id=view.run.model_name,
                    status=(
                        ModelCallStatus.FAILED
                        if node.status is NodeStatus.FAILED
                        else ModelCallStatus.SUCCEEDED
                    ),
                    input_tokens=node.input_tokens if reported else None,
                    output_tokens=node.output_tokens if reported else None,
                    text_input_tokens=node.input_tokens if reported else None,
                    image_tokens=0,
                    usage_reported=reported,
                    correlation_ref=f"agent_run:{view.run.id}:node:{node.sequence}",
                )
                records.append(
                    ModelUsageRecord(
                        id=f"trial:{view.run.id}:{node.sequence}",
                        occurred_at=node.observed_at,
                        call=call,
                    )
                )
        return tuple(records)


class TokenUsageModule:
    """One summary interface hides all usage sources and accounting rules."""

    def __init__(
        self,
        *,
        sources: tuple[ModelUsageSource, ...],
        clock: Callable[[], datetime],
        business_timezone: str = "Asia/Shanghai",
        recent_limit: int = 100,
    ) -> None:
        if not sources or recent_limit < 1:
            raise ValueError("Token usage requires sources and a positive recent limit")
        self._sources = sources
        self._clock = clock
        self._timezone = ZoneInfo(business_timezone)
        self._recent_limit = recent_limit

    def summary(self, *, days: int) -> TokenUsageSummary:
        if not 1 <= days <= 90:
            raise ValueError("Token usage window must be between 1 and 90 days")
        generated_at = self._clock()
        if generated_at.tzinfo is None or generated_at.utcoffset() is None:
            raise ValueError("Token usage clock must include a timezone")
        since = generated_at - timedelta(days=days)
        records = _deduplicated(
            record
            for source in self._sources
            for record in source.list_records(since=since)
            if record.occurred_at >= since
        )
        ordered = tuple(sorted(records, key=lambda item: (item.occurred_at, item.id), reverse=True))
        by_operation: dict[ModelOperation, list[ModelUsageRecord]] = defaultdict(list)
        by_model: dict[tuple[str, str], list[ModelUsageRecord]] = defaultdict(list)
        by_day: dict[str, list[ModelUsageRecord]] = defaultdict(list)
        for record in ordered:
            by_operation[record.call.operation].append(record)
            by_model[(record.call.provider, record.call.model_id)].append(record)
            day = record.occurred_at.astimezone(self._timezone).date().isoformat()
            by_day[day].append(record)
        return TokenUsageSummary(
            generated_at=generated_at,
            since=since,
            window_days=days,
            totals=_totals(ordered),
            by_operation=tuple(
                OperationUsageSummary(operation=operation, totals=_totals(items))
                for operation, items in sorted(by_operation.items(), key=lambda item: item[0].value)
            ),
            by_model=tuple(
                ModelUsageSummary(provider=key[0], model_id=key[1], totals=_totals(items))
                for key, items in sorted(by_model.items())
            ),
            daily=tuple(
                DailyUsageSummary(day=day, totals=_totals(items))
                for day, items in sorted(by_day.items())
            ),
            recent_calls=tuple(_call_view(record) for record in ordered[: self._recent_limit]),
        )


def _deduplicated(records: Iterable[ModelUsageRecord]) -> tuple[ModelUsageRecord, ...]:
    by_id: dict[str, ModelUsageRecord] = {}
    for record in records:
        by_id.setdefault(record.id, record)
    return tuple(by_id.values())


def _totals(records: Iterable[ModelUsageRecord]) -> UsageTotals:
    values = tuple(records)
    input_tokens = sum(record.call.input_tokens or 0 for record in values)
    output_tokens = sum(record.call.output_tokens or 0 for record in values)
    return UsageTotals(
        call_count=len(values),
        failed_calls=sum(record.call.status is ModelCallStatus.FAILED for record in values),
        unknown_usage_calls=sum(
            not record.call.usage_reported
            or record.call.input_tokens is None
            or record.call.output_tokens is None
            for record in values
        ),
        unknown_input_calls=sum(record.call.input_tokens is None for record in values),
        unknown_output_calls=sum(record.call.output_tokens is None for record in values),
        unknown_text_input_calls=sum(
            record.call.text_input_tokens is None for record in values
        ),
        unknown_image_calls=sum(record.call.image_tokens is None for record in values),
        unknown_cached_input_calls=sum(
            record.call.cached_input_tokens is None for record in values
        ),
        unknown_reasoning_calls=sum(
            record.call.reasoning_tokens is None for record in values
        ),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        text_input_tokens=sum(record.call.text_input_tokens or 0 for record in values),
        image_tokens=sum(record.call.image_tokens or 0 for record in values),
        cached_input_tokens=sum(record.call.cached_input_tokens or 0 for record in values),
        reasoning_tokens=sum(record.call.reasoning_tokens or 0 for record in values),
        total_tokens=input_tokens + output_tokens,
    )


def _call_view(record: ModelUsageRecord) -> UsageCallView:
    call = record.call
    return UsageCallView(
        id=record.id,
        occurred_at=record.occurred_at,
        operation=call.operation,
        provider=call.provider,
        model_id=call.model_id,
        status=call.status,
        input_tokens=call.input_tokens,
        output_tokens=call.output_tokens,
        text_input_tokens=call.text_input_tokens,
        image_tokens=call.image_tokens,
        cached_input_tokens=call.cached_input_tokens,
        reasoning_tokens=call.reasoning_tokens,
        total_tokens=call.total_tokens,
        usage_reported=call.usage_reported,
        correlation_ref=call.correlation_ref,
    )


def _text_provider(model_name: str) -> str:
    return "deepseek" if model_name.casefold().startswith("deepseek") else "text-model"
