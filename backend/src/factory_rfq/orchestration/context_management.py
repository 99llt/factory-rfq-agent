"""Central, replayable context selection for LangGraph Agent nodes.

Business snapshots remain authoritative outside this module.  The assembler
selects the smallest node-specific view and records only identities, versions,
fingerprints, counts and budgets in the manifest; raw customer text and drawing
content never enter the manifest or LangGraph checkpoint state.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from hashlib import sha256

from factory_rfq.agent.contracts import (
    ConversationMessage,
    ConversationRole,
    ConversationTurn,
    DrawingAnalysisContext,
)
from factory_rfq.trial.inquiry_case import (
    InquiryCaseSnapshot,
    InquiryFieldSource,
)

__all__ = [
    "AgentContextTarget",
    "AssembledConversationContext",
    "AssembledManufacturingContext",
    "ContextAssembler",
    "ContextBudgetExceededError",
    "ContextManifest",
    "ContextPolicy",
    "ContextSourceKind",
    "ContextVersionSet",
    "default_context_policies",
]


class AgentContextTarget(StrEnum):
    DRAWING_VISION = "drawing_vision"
    CONVERSATION = "conversation"
    MANUFACTURING = "manufacturing"
    QUOTE = "quote"
    DELIVERY = "delivery"
    RESPONSE = "response"


class ContextSourceKind(StrEnum):
    LATEST_MESSAGE = "latest_message"
    RECENT_MESSAGES = "recent_messages"
    REQUIREMENT_FIELDS = "requirement_fields"
    DRAWING_FACTS = "drawing_facts"
    ATTACHMENT_METADATA = "attachment_metadata"
    OWNER_DECISIONS = "owner_decisions"
    MANUFACTURING_SUMMARY = "manufacturing_summary"
    KNOWLEDGE_CHUNKS = "knowledge_chunks"
    COST_SNAPSHOT = "cost_snapshot"
    CAPACITY_SNAPSHOT = "capacity_snapshot"


class ContextBudgetExceededError(RuntimeError):
    """The required authoritative input cannot fit the configured node budget."""


@dataclass(frozen=True, slots=True)
class ContextPolicy:
    target: AgentContextTarget
    policy_version: str
    allowed_sources: frozenset[ContextSourceKind]
    max_recent_messages: int
    max_drawing_facts: int
    max_knowledge_chunks: int
    max_input_tokens: int
    max_customer_turns: int = 4

    def __post_init__(self) -> None:
        if not self.policy_version.strip():
            raise ValueError("context policy version must not be empty")
        for name, value in (
            ("max_recent_messages", self.max_recent_messages),
            ("max_drawing_facts", self.max_drawing_facts),
            ("max_knowledge_chunks", self.max_knowledge_chunks),
            ("max_customer_turns", self.max_customer_turns),
        ):
            if value < 0:
                raise ValueError(f"{name} must not be negative")
        if self.max_input_tokens < 1:
            raise ValueError("max_input_tokens must be positive")
        if (
            self.target is AgentContextTarget.CONVERSATION
            and ContextSourceKind.LATEST_MESSAGE not in self.allowed_sources
        ):
            raise ValueError("conversation context must allow the latest message")


@dataclass(frozen=True, slots=True)
class ContextVersionSet:
    latest_message_id: str
    inquiry_version: int | None
    inquiry_input_fingerprint: str | None
    analysis_revision_id: str | None
    decision_ids: tuple[str, ...]
    knowledge_version: str
    rule_version: str
    model_version: str
    case_fingerprint: str

    @classmethod
    def from_case(cls, case: InquiryCaseSnapshot) -> ContextVersionSet:
        return cls(
            latest_message_id=case.latest_message_id,
            inquiry_version=case.inquiry_version,
            inquiry_input_fingerprint=case.inquiry_input_fingerprint,
            analysis_revision_id=case.analysis_revision_id,
            decision_ids=case.decision_ids,
            knowledge_version=case.knowledge_version,
            rule_version=case.rule_version,
            model_version=case.model_version,
            case_fingerprint=case.input_fingerprint,
        )


@dataclass(frozen=True, slots=True)
class ContextSourceRecord:
    kind: ContextSourceKind
    source_ref: str
    fingerprint: str
    selected_items: int
    omitted_items: int = 0

    def __post_init__(self) -> None:
        if not self.source_ref.strip():
            raise ValueError("context source reference must not be empty")
        if len(self.fingerprint) != 64:
            raise ValueError("context source fingerprint must be sha256")
        if self.selected_items < 0 or self.omitted_items < 0:
            raise ValueError("context source counts must not be negative")


@dataclass(frozen=True, slots=True)
class ContextManifest:
    manifest_id: str
    graph_run_id: str
    target: AgentContextTarget
    policy_version: str
    versions: ContextVersionSet
    sources: tuple[ContextSourceRecord, ...]
    input_fingerprint: str
    estimated_input_tokens: int
    max_input_tokens: int
    omitted_recent_messages: int
    omitted_drawing_facts: int
    omitted_knowledge_chunks: int
    assembled_at: datetime
    actual_input_tokens: int | None = None

    @property
    def source_refs(self) -> tuple[str, ...]:
        return tuple(source.source_ref for source in self.sources)

    @property
    def source_kinds(self) -> frozenset[ContextSourceKind]:
        return frozenset(source.kind for source in self.sources)

    def is_stale(self, current: ContextVersionSet) -> bool:
        return current != self.versions

    def with_actual_input_tokens(self, actual_input_tokens: int) -> ContextManifest:
        if actual_input_tokens < 0:
            raise ValueError("actual input tokens must not be negative")
        return replace(self, actual_input_tokens=actual_input_tokens)

    def trace_summary(self) -> tuple[tuple[str, str], ...]:
        """Compact persistence payload safe for NodeObservation."""

        return (
            ("context_manifest_id", self.manifest_id),
            ("context_target", self.target.value),
            ("context_policy_version", self.policy_version),
            ("context_input_fingerprint", self.input_fingerprint),
            ("context_case_fingerprint", self.versions.case_fingerprint),
            ("context_source_refs", _bounded_refs_summary(self.source_refs)),
            (
                "context_source_kinds",
                ",".join(sorted(kind.value for kind in self.source_kinds)) or "none",
            ),
            ("context_estimated_input_tokens", str(self.estimated_input_tokens)),
            ("context_max_input_tokens", str(self.max_input_tokens)),
            (
                "context_actual_input_tokens",
                (
                    str(self.actual_input_tokens)
                    if self.actual_input_tokens is not None
                    else "not_recorded"
                ),
            ),
            (
                "context_omitted_recent_messages",
                str(self.omitted_recent_messages),
            ),
            ("context_omitted_drawing_facts", str(self.omitted_drawing_facts)),
            (
                "context_omitted_knowledge_chunks",
                str(self.omitted_knowledge_chunks),
            ),
        )


_TRACE_REFS_LIMIT = 3_500


def _bounded_refs_summary(refs: tuple[str, ...], *, limit: int = _TRACE_REFS_LIMIT) -> str:
    """Join evidence refs within the NodeObservation compact-value budget."""

    if not refs:
        return "none"
    parts: list[str] = []
    total = 0
    for ref in refs:
        if total + len(ref) + 1 > limit:
            parts.append(f"+{len(refs) - len(parts)} more")
            break
        parts.append(ref)
        total += len(ref) + 1
    return ",".join(parts)


@dataclass(frozen=True, slots=True)
class AssembledConversationContext:
    turn: ConversationTurn
    manifest: ContextManifest


@dataclass(frozen=True, slots=True)
class AssembledManufacturingContext:
    case_snapshot: InquiryCaseSnapshot
    manifest: ContextManifest


def default_context_policies() -> dict[AgentContextTarget, ContextPolicy]:
    return {
        AgentContextTarget.DRAWING_VISION: ContextPolicy(
            target=AgentContextTarget.DRAWING_VISION,
            policy_version="drawing-vision-context-v1",
            allowed_sources=frozenset({ContextSourceKind.ATTACHMENT_METADATA}),
            max_recent_messages=0,
            max_drawing_facts=0,
            max_knowledge_chunks=0,
            max_input_tokens=24_000,
        ),
        AgentContextTarget.CONVERSATION: ContextPolicy(
            target=AgentContextTarget.CONVERSATION,
            policy_version="conversation-context-v1",
            allowed_sources=frozenset(
                {
                    ContextSourceKind.LATEST_MESSAGE,
                    ContextSourceKind.RECENT_MESSAGES,
                    ContextSourceKind.REQUIREMENT_FIELDS,
                    ContextSourceKind.DRAWING_FACTS,
                    ContextSourceKind.ATTACHMENT_METADATA,
                    ContextSourceKind.OWNER_DECISIONS,
                    ContextSourceKind.MANUFACTURING_SUMMARY,
                }
            ),
            max_recent_messages=8,
            max_drawing_facts=24,
            max_knowledge_chunks=0,
            max_input_tokens=10_000,
        ),
        AgentContextTarget.MANUFACTURING: ContextPolicy(
            target=AgentContextTarget.MANUFACTURING,
            policy_version="manufacturing-context-v1",
            allowed_sources=frozenset(
                {
                    ContextSourceKind.LATEST_MESSAGE,
                    ContextSourceKind.REQUIREMENT_FIELDS,
                    ContextSourceKind.DRAWING_FACTS,
                    ContextSourceKind.ATTACHMENT_METADATA,
                    ContextSourceKind.OWNER_DECISIONS,
                    ContextSourceKind.KNOWLEDGE_CHUNKS,
                }
            ),
            max_recent_messages=0,
            max_drawing_facts=256,
            max_knowledge_chunks=5,
            max_input_tokens=20_000,
        ),
        AgentContextTarget.QUOTE: ContextPolicy(
            target=AgentContextTarget.QUOTE,
            policy_version="quote-context-v1",
            allowed_sources=frozenset(
                {
                    ContextSourceKind.REQUIREMENT_FIELDS,
                    ContextSourceKind.DRAWING_FACTS,
                    ContextSourceKind.OWNER_DECISIONS,
                    ContextSourceKind.MANUFACTURING_SUMMARY,
                    ContextSourceKind.KNOWLEDGE_CHUNKS,
                    ContextSourceKind.COST_SNAPSHOT,
                }
            ),
            max_recent_messages=0,
            max_drawing_facts=48,
            max_knowledge_chunks=5,
            max_input_tokens=12_000,
        ),
        AgentContextTarget.DELIVERY: ContextPolicy(
            target=AgentContextTarget.DELIVERY,
            policy_version="delivery-context-v1",
            allowed_sources=frozenset(
                {
                    ContextSourceKind.REQUIREMENT_FIELDS,
                    ContextSourceKind.MANUFACTURING_SUMMARY,
                    ContextSourceKind.CAPACITY_SNAPSHOT,
                }
            ),
            max_recent_messages=0,
            max_drawing_facts=0,
            max_knowledge_chunks=0,
            max_input_tokens=6_000,
        ),
        AgentContextTarget.RESPONSE: ContextPolicy(
            target=AgentContextTarget.RESPONSE,
            policy_version="response-context-v1",
            allowed_sources=frozenset(
                {
                    ContextSourceKind.LATEST_MESSAGE,
                    ContextSourceKind.RECENT_MESSAGES,
                    ContextSourceKind.REQUIREMENT_FIELDS,
                    ContextSourceKind.MANUFACTURING_SUMMARY,
                }
            ),
            max_recent_messages=6,
            max_drawing_facts=0,
            max_knowledge_chunks=0,
            max_input_tokens=6_000,
        ),
    }


_QUOTE_CRITICAL_DRAWING_KINDS = frozenset(
    {
        "part_name",
        "material",
        "bounding_size",
        "weight",
        "process",
        "thread",
        "dimensional_tolerance",
        "geometric_tolerance",
        "surface_finish",
        "surface_treatment",
        "heat_treatment",
        "inspection_requirement",
        "drawing_requires_3d_model",
    }
)


class ContextAssembler:
    """Build immutable node inputs and a privacy-safe replay manifest."""

    def __init__(
        self,
        *,
        policies: Mapping[AgentContextTarget, ContextPolicy] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._policies = dict(policies or default_context_policies())
        self._clock = clock or (lambda: datetime.now(UTC))

    def assemble_manufacturing(
        self,
        *,
        graph_run_id: str,
        case_snapshot: InquiryCaseSnapshot,
    ) -> AssembledManufacturingContext:
        policy = self._policy(AgentContextTarget.MANUFACTURING)
        bounded_case, omitted_drawing_facts = _bounded_manufacturing_case(
            case_snapshot,
            policy=policy,
        )
        sources = _case_sources(
            bounded_case,
            policy=policy,
            omitted_drawing_facts=omitted_drawing_facts,
        )
        estimated = _estimate_case_tokens(bounded_case, policy=policy)
        self._require_budget(estimated, policy)
        manifest = _manifest(
            graph_run_id=graph_run_id,
            target=policy.target,
            policy=policy,
            case=case_snapshot,
            sources=sources,
            input_parts=(
                case_snapshot.input_fingerprint,
                *(source.fingerprint for source in sources),
            ),
            estimated_input_tokens=estimated,
            omitted_recent_messages=0,
            omitted_drawing_facts=omitted_drawing_facts,
            omitted_knowledge_chunks=0,
            assembled_at=self._clock(),
        )
        return AssembledManufacturingContext(
            case_snapshot=replace(
                bounded_case,
                analysis_context_fingerprint=_fingerprint_parts(
                    (policy.policy_version, manifest.input_fingerprint)
                ),
            ),
            manifest=manifest,
        )

    def assemble_conversation(
        self,
        *,
        graph_run_id: str,
        case_snapshot: InquiryCaseSnapshot,
        turn: ConversationTurn,
    ) -> AssembledConversationContext:
        policy = self._policy(AgentContextTarget.CONVERSATION)
        _validate_turn_identity(case_snapshot, turn)
        history = (
            _bounded_history(
                turn.history,
                max_messages=policy.max_recent_messages,
                max_customer_turns=policy.max_customer_turns,
            )
            if ContextSourceKind.RECENT_MESSAGES in policy.allowed_sources
            and policy.max_recent_messages
            else ()
        )
        omitted_history = len(turn.history) - len(history)
        drawing_analyses, omitted_facts = _bounded_drawing_analyses(
            turn.drawing_analyses,
            limit=policy.max_drawing_facts,
            allowed=ContextSourceKind.DRAWING_FACTS in policy.allowed_sources,
        )
        bounded = replace(
            turn,
            history=history,
            candidates=(
                turn.candidates
                if ContextSourceKind.REQUIREMENT_FIELDS in policy.allowed_sources
                else ()
            ),
            drawing_analyses=drawing_analyses,
            manufacturing_analysis=(
                turn.manufacturing_analysis
                if ContextSourceKind.MANUFACTURING_SUMMARY in policy.allowed_sources
                else None
            ),
        )
        estimated = _estimate_turn_tokens(bounded)
        while bounded.history and estimated > policy.max_input_tokens:
            bounded = replace(bounded, history=bounded.history[1:])
            omitted_history += 1
            estimated = _estimate_turn_tokens(bounded)
        self._require_budget(estimated, policy)
        sources = _conversation_sources(
            case_snapshot,
            bounded,
            omitted_history=omitted_history,
            omitted_drawing_facts=omitted_facts,
            policy=policy,
        )
        input_parts = (
            case_snapshot.input_fingerprint,
            _fingerprint_text(bounded.message_text),
            *(_fingerprint_text(message.text) for message in bounded.history),
            *(_fingerprint_text(candidate.value) for candidate in bounded.candidates),
            *(
                _fingerprint_text(fact.value)
                for analysis in bounded.drawing_analyses
                for fact in analysis.facts
            ),
            *(
                (bounded.manufacturing_analysis.analysis_id,)
                if bounded.manufacturing_analysis is not None
                else ()
            ),
        )
        manifest = _manifest(
            graph_run_id=graph_run_id,
            target=policy.target,
            policy=policy,
            case=case_snapshot,
            sources=sources,
            input_parts=input_parts,
            estimated_input_tokens=estimated,
            omitted_recent_messages=omitted_history,
            omitted_drawing_facts=omitted_facts,
            omitted_knowledge_chunks=0,
            assembled_at=self._clock(),
        )
        return AssembledConversationContext(turn=bounded, manifest=manifest)

    def _policy(self, target: AgentContextTarget) -> ContextPolicy:
        try:
            policy = self._policies[target]
        except KeyError as error:
            raise ValueError(f"context policy is not configured for {target.value}") from error
        if policy.target is not target:
            raise ValueError("context policy target does not match its registry key")
        return policy

    def policy_version(self, target: AgentContextTarget) -> str:
        """Return the active policy identity used for stale-resume checks."""

        return self._policy(target).policy_version

    @staticmethod
    def _require_budget(estimated: int, policy: ContextPolicy) -> None:
        if estimated > policy.max_input_tokens:
            raise ContextBudgetExceededError(
                f"{policy.target.value} context requires about {estimated} tokens; "
                f"budget is {policy.max_input_tokens}"
            )


def _validate_turn_identity(
    case: InquiryCaseSnapshot,
    turn: ConversationTurn,
) -> None:
    if turn.inquiry_id != case.inquiry_id:
        raise ValueError("conversation turn inquiry does not match the case snapshot")
    if turn.message_id != case.latest_message_id:
        raise ValueError("conversation turn message does not match the case snapshot")
    if case.inquiry_version is not None and turn.inquiry_version != case.inquiry_version:
        raise ValueError("conversation turn version does not match the case snapshot")


def _bounded_history(
    history: tuple[ConversationMessage, ...],
    *,
    max_messages: int,
    max_customer_turns: int,
) -> tuple[ConversationMessage, ...]:
    if max_messages == 0 or max_customer_turns == 0:
        return ()
    bounded = history[-max_messages:]
    customer_count = 0
    first_index = 0
    for index in range(len(bounded) - 1, -1, -1):
        if bounded[index].role is not ConversationRole.CUSTOMER:
            continue
        customer_count += 1
        if customer_count == max_customer_turns:
            first_index = index
            break
    return bounded[first_index:]


def _bounded_drawing_analyses(
    analyses: tuple[DrawingAnalysisContext, ...],
    *,
    limit: int,
    allowed: bool,
) -> tuple[tuple[DrawingAnalysisContext, ...], int]:
    facts = [
        (analysis_index, fact_index, fact)
        for analysis_index, analysis in enumerate(analyses)
        for fact_index, fact in enumerate(analysis.facts)
    ]
    if not allowed:
        selected_keys: set[tuple[int, int]] = set()
    else:
        ranked = sorted(
            (item for item in facts if not item[2].requires_owner_confirmation),
            key=lambda item: (
                (0 if item[2].kind.strip().casefold() in _QUOTE_CRITICAL_DRAWING_KINDS else 1),
                -item[2].confidence,
                item[0],
                item[1],
            ),
        )
        selected_keys = {
            (analysis_index, fact_index) for analysis_index, fact_index, _ in ranked[:limit]
        }
    bounded: list[DrawingAnalysisContext] = []
    for analysis_index, analysis in enumerate(analyses):
        selected = tuple(
            fact
            for fact_index, fact in enumerate(analysis.facts)
            if (analysis_index, fact_index) in selected_keys
        )
        omitted_unconfirmed = any(
            fact.requires_owner_confirmation and (analysis_index, fact_index) not in selected_keys
            for fact_index, fact in enumerate(analysis.facts)
        )
        blocker_codes = analysis.blocker_codes
        if omitted_unconfirmed and "unconfirmed_drawing_fact" not in blocker_codes:
            blocker_codes = (*blocker_codes, "unconfirmed_drawing_fact")
        bounded.append(
            replace(
                analysis,
                facts=selected,
                blocker_codes=blocker_codes,
            )
        )
    return tuple(bounded), len(facts) - len(selected_keys)


def _bounded_manufacturing_case(
    case: InquiryCaseSnapshot,
    *,
    policy: ContextPolicy,
) -> tuple[InquiryCaseSnapshot, int]:
    drawing_allowed = ContextSourceKind.DRAWING_FACTS in policy.allowed_sources
    drawing_fields = tuple(
        (field_index, field)
        for field_index, field in enumerate(case.fields)
        if field.source is InquiryFieldSource.DRAWING
    )
    drawing_facts = tuple(
        (analysis_index, fact_index, fact)
        for analysis_index, analysis in enumerate(case.drawing_analyses)
        for fact_index, fact in enumerate(analysis.facts)
    )
    selected_field_indexes = (
        {
            field_index
            for field_index, _ in sorted(
                drawing_fields,
                key=lambda item: (
                    (
                        0
                        if (item[1].observation_kind or item[1].field).strip().casefold()
                        in _QUOTE_CRITICAL_DRAWING_KINDS
                        else 1
                    ),
                    -(item[1].confidence if item[1].confidence is not None else 0.0),
                    item[0],
                ),
            )[: policy.max_drawing_facts]
        }
        if drawing_allowed and policy.max_drawing_facts
        else set()
    )
    selected_fact_indexes = (
        {
            (analysis_index, fact_index)
            for analysis_index, fact_index, _ in sorted(
                drawing_facts,
                key=lambda item: (
                    (
                        0
                        if item[2].kind.strip().casefold()
                        in _QUOTE_CRITICAL_DRAWING_KINDS
                        else 1
                    ),
                    -item[2].confidence,
                    item[0],
                    item[1],
                ),
            )[: policy.max_drawing_facts]
        }
        if drawing_allowed and policy.max_drawing_facts
        else set()
    )
    bounded_analyses = tuple(
        replace(
            analysis,
            facts=tuple(
                fact
                for fact_index, fact in enumerate(analysis.facts)
                if (analysis_index, fact_index) in selected_fact_indexes
            ),
        )
        for analysis_index, analysis in enumerate(case.drawing_analyses)
    )
    fields = (
        tuple(
            field
            for field_index, field in enumerate(case.fields)
            if field.source is not InquiryFieldSource.DRAWING
            or field_index in selected_field_indexes
        )
        if ContextSourceKind.REQUIREMENT_FIELDS in policy.allowed_sources
        else ()
    )
    bounded = replace(
        case,
        latest_message_text=(
            case.latest_message_text
            if ContextSourceKind.LATEST_MESSAGE in policy.allowed_sources
            else ""
        ),
        fields=fields,
        drawing_analyses=bounded_analyses,
        attachments=(
            case.attachments
            if ContextSourceKind.ATTACHMENT_METADATA in policy.allowed_sources
            else ()
        ),
        decision_ids=(
            case.decision_ids if ContextSourceKind.OWNER_DECISIONS in policy.allowed_sources else ()
        ),
        open_quote_review_ids=(
            case.open_quote_review_ids
            if ContextSourceKind.OWNER_DECISIONS in policy.allowed_sources
            else ()
        ),
    )
    omitted = max(
        len(drawing_fields) - len(selected_field_indexes),
        len(drawing_facts) - len(selected_fact_indexes),
    )
    return bounded, omitted


def _case_sources(
    case: InquiryCaseSnapshot,
    *,
    policy: ContextPolicy,
    omitted_drawing_facts: int = 0,
) -> tuple[ContextSourceRecord, ...]:
    records: list[ContextSourceRecord] = []
    if ContextSourceKind.LATEST_MESSAGE in policy.allowed_sources:
        records.append(
            _source(
                ContextSourceKind.LATEST_MESSAGE,
                f"message:{case.latest_message_id}",
                (case.latest_message_text,),
                selected_items=1,
            )
        )
    if ContextSourceKind.REQUIREMENT_FIELDS in policy.allowed_sources:
        refs = tuple(dict.fromkeys(ref for field in case.fields for ref in field.evidence_refs))
        records.append(
            _source(
                ContextSourceKind.REQUIREMENT_FIELDS,
                _joined_ref("requirements", refs),
                tuple(
                    f"{field.field}\x1f{field.value or ''}\x1f{field.status.value}"
                    for field in case.fields
                ),
                selected_items=len(case.fields),
            )
        )
    drawing_fact_count = sum(len(analysis.facts) for analysis in case.drawing_analyses)
    if ContextSourceKind.DRAWING_FACTS in policy.allowed_sources:
        records.append(
            _source(
                ContextSourceKind.DRAWING_FACTS,
                f"drawing-analysis:{case.analysis_revision_id or 'none'}",
                tuple(
                    f"{fact.kind}\x1f{fact.value}\x1f{fact.evidence_ref}"
                    for analysis in case.drawing_analyses
                    for fact in analysis.facts
                ),
                selected_items=drawing_fact_count,
                omitted_items=omitted_drawing_facts,
            )
        )
    if ContextSourceKind.ATTACHMENT_METADATA in policy.allowed_sources and case.attachments:
        records.append(
            _source(
                ContextSourceKind.ATTACHMENT_METADATA,
                "attachments:" + ",".join(item.sha256 for item in case.attachments),
                tuple(
                    f"{item.sha256}\x1f{item.media_type}\x1f{item.filename}"
                    for item in case.attachments
                ),
                selected_items=len(case.attachments),
            )
        )
    if ContextSourceKind.OWNER_DECISIONS in policy.allowed_sources and case.decision_ids:
        records.append(
            _source(
                ContextSourceKind.OWNER_DECISIONS,
                "drawing-decisions:" + ",".join(case.decision_ids),
                case.decision_ids,
                selected_items=len(case.decision_ids),
            )
        )
    return tuple(records)


def _conversation_sources(
    case: InquiryCaseSnapshot,
    turn: ConversationTurn,
    *,
    omitted_history: int,
    omitted_drawing_facts: int,
    policy: ContextPolicy,
) -> tuple[ContextSourceRecord, ...]:
    records: list[ContextSourceRecord] = [
        _source(
            ContextSourceKind.LATEST_MESSAGE,
            f"message:{turn.message_id}",
            (turn.message_text,),
            selected_items=1,
        )
    ]
    if ContextSourceKind.RECENT_MESSAGES in policy.allowed_sources:
        records.append(
            _source(
                ContextSourceKind.RECENT_MESSAGES,
                _joined_ref(
                    "recent-messages",
                    tuple(f"message:{item.message_id}" for item in turn.history),
                ),
                tuple(item.text for item in turn.history),
                selected_items=len(turn.history),
                omitted_items=omitted_history,
            )
        )
    if ContextSourceKind.REQUIREMENT_FIELDS in policy.allowed_sources:
        refs = tuple(
            dict.fromkeys(
                (
                    *(
                        candidate.evidence_ref or f"message:{candidate.source_message_id}"
                        for candidate in turn.candidates
                    ),
                    *(
                        ref
                        for field in case.fields
                        if field.source is InquiryFieldSource.OWNER
                        for ref in field.evidence_refs
                    ),
                )
            )
        )
        records.append(
            _source(
                ContextSourceKind.REQUIREMENT_FIELDS,
                _joined_ref("requirements", refs),
                tuple(
                    f"{candidate.field.value}\x1f{candidate.value}" for candidate in turn.candidates
                ),
                selected_items=len(turn.candidates),
            )
        )
    if ContextSourceKind.DRAWING_FACTS in policy.allowed_sources:
        facts = tuple(fact for analysis in turn.drawing_analyses for fact in analysis.facts)
        records.append(
            _source(
                ContextSourceKind.DRAWING_FACTS,
                f"drawing-analysis:{case.analysis_revision_id or 'none'}",
                tuple(f"{fact.kind}\x1f{fact.value}\x1f{fact.evidence_ref}" for fact in facts),
                selected_items=len(facts),
                omitted_items=omitted_drawing_facts,
            )
        )
    if ContextSourceKind.OWNER_DECISIONS in policy.allowed_sources and case.decision_ids:
        records.append(
            _source(
                ContextSourceKind.OWNER_DECISIONS,
                "drawing-decisions:" + ",".join(case.decision_ids),
                case.decision_ids,
                selected_items=len(case.decision_ids),
            )
        )
    if (
        ContextSourceKind.MANUFACTURING_SUMMARY in policy.allowed_sources
        and turn.manufacturing_analysis is not None
    ):
        analysis = turn.manufacturing_analysis
        records.append(
            _source(
                ContextSourceKind.MANUFACTURING_SUMMARY,
                f"manufacturing-analysis:{analysis.analysis_id}",
                (
                    analysis.quote_status,
                    *analysis.core_conclusions,
                    *analysis.process_route,
                    *analysis.cost_drivers,
                    *analysis.risks,
                    *analysis.missing_inputs,
                    *analysis.customer_questions,
                    *analysis.internal_reviews,
                ),
                selected_items=(
                    len(analysis.core_conclusions)
                    + len(analysis.process_route)
                    + len(analysis.cost_drivers)
                    + len(analysis.risks)
                    + len(analysis.missing_inputs)
                    + len(analysis.customer_questions)
                    + len(analysis.internal_reviews)
                ),
            )
        )
    return tuple(records)


def _source(
    kind: ContextSourceKind,
    source_ref: str,
    parts: tuple[str, ...],
    *,
    selected_items: int,
    omitted_items: int = 0,
) -> ContextSourceRecord:
    return ContextSourceRecord(
        kind=kind,
        source_ref=source_ref,
        fingerprint=_fingerprint_parts(parts),
        selected_items=selected_items,
        omitted_items=omitted_items,
    )


def _manifest(
    *,
    graph_run_id: str,
    target: AgentContextTarget,
    policy: ContextPolicy,
    case: InquiryCaseSnapshot,
    sources: tuple[ContextSourceRecord, ...],
    input_parts: tuple[str, ...],
    estimated_input_tokens: int,
    omitted_recent_messages: int,
    omitted_drawing_facts: int,
    omitted_knowledge_chunks: int,
    assembled_at: datetime,
) -> ContextManifest:
    if not graph_run_id.strip():
        raise ValueError("graph run id must not be empty")
    versions = ContextVersionSet.from_case(case)
    input_fingerprint = _fingerprint_parts(input_parts)
    payload = {
        "graph_run_id": graph_run_id,
        "target": target.value,
        "policy_version": policy.policy_version,
        "versions": {
            "latest_message_id": versions.latest_message_id,
            "inquiry_version": versions.inquiry_version,
            "inquiry_input_fingerprint": versions.inquiry_input_fingerprint,
            "analysis_revision_id": versions.analysis_revision_id,
            "decision_ids": versions.decision_ids,
            "knowledge_version": versions.knowledge_version,
            "rule_version": versions.rule_version,
            "model_version": versions.model_version,
            "case_fingerprint": versions.case_fingerprint,
        },
        "sources": [
            {
                "kind": source.kind.value,
                "source_ref": source.source_ref,
                "fingerprint": source.fingerprint,
                "selected_items": source.selected_items,
                "omitted_items": source.omitted_items,
            }
            for source in sources
        ],
        "input_fingerprint": input_fingerprint,
        "estimated_input_tokens": estimated_input_tokens,
        "max_input_tokens": policy.max_input_tokens,
        "omitted_recent_messages": omitted_recent_messages,
        "omitted_drawing_facts": omitted_drawing_facts,
        "omitted_knowledge_chunks": omitted_knowledge_chunks,
    }
    manifest_id = sha256(
        json.dumps(
            payload,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    return ContextManifest(
        manifest_id=manifest_id,
        graph_run_id=graph_run_id,
        target=target,
        policy_version=policy.policy_version,
        versions=versions,
        sources=sources,
        input_fingerprint=input_fingerprint,
        estimated_input_tokens=estimated_input_tokens,
        max_input_tokens=policy.max_input_tokens,
        omitted_recent_messages=omitted_recent_messages,
        omitted_drawing_facts=omitted_drawing_facts,
        omitted_knowledge_chunks=omitted_knowledge_chunks,
        assembled_at=assembled_at,
    )


def _estimate_case_tokens(
    case: InquiryCaseSnapshot,
    *,
    policy: ContextPolicy,
) -> int:
    parts: list[str] = []
    if ContextSourceKind.LATEST_MESSAGE in policy.allowed_sources:
        parts.append(case.latest_message_text)
    if ContextSourceKind.REQUIREMENT_FIELDS in policy.allowed_sources:
        parts.extend(f"{field.field} {field.value or ''}" for field in case.fields)
    if ContextSourceKind.DRAWING_FACTS in policy.allowed_sources:
        parts.extend(fact.value for analysis in case.drawing_analyses for fact in analysis.facts)
    return sum(_estimate_tokens(part) for part in parts)


def _estimate_turn_tokens(turn: ConversationTurn) -> int:
    parts: list[str] = [
        turn.message_text,
        *(message.text for message in turn.history),
        *(candidate.value for candidate in turn.candidates),
        *(fact.value for analysis in turn.drawing_analyses for fact in analysis.facts),
    ]
    if turn.manufacturing_analysis is not None:
        analysis = turn.manufacturing_analysis
        parts.extend(
            (
                *analysis.core_conclusions,
                *analysis.process_route,
                *analysis.cost_drivers,
                *analysis.risks,
                *analysis.missing_inputs,
                *analysis.customer_questions,
                *analysis.internal_reviews,
                analysis.recommended_reply,
            )
        )
    return sum(_estimate_tokens(part) for part in parts)


def _estimate_tokens(text: str) -> int:
    ascii_count = sum(ord(char) < 128 for char in text)
    non_ascii_count = len(text) - ascii_count
    return non_ascii_count + (ascii_count + 3) // 4


def _fingerprint_text(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def _fingerprint_parts(parts: tuple[str, ...]) -> str:
    digest = sha256()
    for part in parts:
        encoded = part.encode("utf-8")
        digest.update(len(encoded).to_bytes(8, "big"))
        digest.update(encoded)
    return digest.hexdigest()


def _joined_ref(prefix: str, refs: tuple[str, ...]) -> str:
    return f"{prefix}:{','.join(refs)}" if refs else f"{prefix}:none"
