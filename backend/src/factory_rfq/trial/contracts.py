"""Stable contracts for the local text-channel trial workspace.

The trial module deliberately owns no authoritative inquiry state.  It records a
customer-facing test conversation, the work handed to an Agent worker, observable
run nodes, and human evaluation data.  Text crossing this boundary must already be
redacted; raw credentials and hidden model reasoning are not part of any contract.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from factory_rfq.domain.model import ArchivedAttachmentRef

MAX_ATTACHMENTS_PER_MESSAGE = 5


class MessageSafety(StrEnum):
    NORMAL = "normal"
    ABUSIVE = "abusive"


class InboundChannel(StrEnum):
    INTERNAL_TRIAL = "internal_trial"
    CUSTOMER_DEMO = "customer_demo"


class ConversationStatus(StrEnum):
    OPEN = "open"
    CLOSED = "closed"


class ConversationClosureReason(StrEnum):
    ABUSE = "abuse"
    SPAM = "spam"


class WorkStatus(StrEnum):
    PENDING = "pending"
    CLAIMED = "claimed"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class WorkTrigger(StrEnum):
    CUSTOMER_MESSAGE = "customer_message"
    DRAWING_ANALYSIS_COMPLETED = "drawing_analysis_completed"


class AgentRunStatus(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class NodeStatus(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"


class TrialAgentAction(StrEnum):
    REPLY = "reply"
    REQUEST_INFORMATION = "request_information"
    HANDOFF_TO_OWNER = "handoff_to_owner"
    READY_FOR_MANUAL_QUOTE = "ready_for_manual_quote"


class CustomerIntent(StrEnum):
    INQUIRY_INFORMATION = "inquiry_information"
    QUOTE_ACCEPTANCE = "quote_acceptance"
    PRICE_NEGOTIATION = "price_negotiation"
    QUOTE_REJECTION = "quote_rejection"
    UNRELATED = "unrelated"
    ABUSE = "abuse"


class OwnerTaskKind(StrEnum):
    HUMAN_HANDOFF = "human_handoff"
    QUOTE_ACCEPTANCE_CONFIRMATION = "quote_acceptance_confirmation"
    PRICE_NEGOTIATION = "price_negotiation"
    QUOTE_REJECTION_REVIEW = "quote_rejection_review"


class OwnerTaskStatus(StrEnum):
    OPEN = "open"
    RESOLVED = "resolved"


class EvaluationVerdict(StrEnum):
    CORRECT = "correct"
    PARTIAL = "partial"
    INCORRECT = "incorrect"


@dataclass(frozen=True, slots=True)
class ReceiveCustomerMessage:
    source_message_id: str
    customer_ref: str
    redacted_text: str
    received_at: datetime
    safety: MessageSafety = MessageSafety.NORMAL
    attachments: tuple[ArchivedAttachmentRef, ...] = ()
    drawing_analyses: tuple[DrawingAnalysisSnapshot, ...] = ()
    channel: InboundChannel = InboundChannel.INTERNAL_TRIAL
    pending_drawing_analysis_task_id: str | None = None

    def __post_init__(self) -> None:
        _required("source_message_id", self.source_message_id)
        _required("customer_ref", self.customer_ref)
        _required("redacted_text", self.redacted_text)
        _aware("received_at", self.received_at)
        if self.pending_drawing_analysis_task_id is not None:
            _required(
                "pending_drawing_analysis_task_id",
                self.pending_drawing_analysis_task_id,
            )
        if self.pending_drawing_analysis_task_id is not None and self.drawing_analyses:
            raise ValueError(
                "a customer message cannot carry both frozen and pending drawing analyses"
            )
        attachment_ids = tuple(item.id for item in self.attachments)
        if len(self.attachments) > MAX_ATTACHMENTS_PER_MESSAGE:
            raise ValueError(
                f"a trial message may contain at most {MAX_ATTACHMENTS_PER_MESSAGE} attachments"
            )
        if len(set(attachment_ids)) != len(attachment_ids):
            raise ValueError("customer message attachments must not be duplicated")
        analysis_ids = tuple(item.attachment_id for item in self.drawing_analyses)
        if len(set(analysis_ids)) != len(analysis_ids):
            raise ValueError("customer message drawing analyses must not be duplicated")
        attachments_by_id = {item.id: item for item in self.attachments}
        if any(
            analysis.attachment_id not in attachments_by_id
            or attachments_by_id[analysis.attachment_id].sha256
            != analysis.attachment_sha256
            for analysis in self.drawing_analyses
        ):
            raise ValueError("drawing analyses must match the customer message attachments")


@dataclass(frozen=True, slots=True)
class MessageReceipt:
    conversation_id: str
    message_id: str
    work_item_id: str | None
    accepted_for_processing: bool
    closed_reason: str | None = None
    reopened_from_conversation_id: str | None = None


@dataclass(frozen=True, slots=True)
class CustomerMessage:
    id: str
    conversation_id: str
    source_message_id: str
    redacted_text: str
    received_at: datetime
    accepted_for_processing: bool
    attachments: tuple[ArchivedAttachmentRef, ...] = ()
    pending_drawing_analysis_task_id: str | None = None


@dataclass(frozen=True, slots=True)
class WorkItem:
    id: str
    conversation_id: str
    message_id: str
    status: WorkStatus
    created_at: datetime
    trigger: WorkTrigger = WorkTrigger.CUSTOMER_MESSAGE
    worker_id: str | None = None
    claimed_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class WorkerHeartbeat:
    worker_id: str
    observed_at: datetime

    def __post_init__(self) -> None:
        _required("worker_id", self.worker_id)
        _aware("observed_at", self.observed_at)


@dataclass(frozen=True, slots=True)
class AgentRunSpec:
    work_item_id: str
    model_name: str
    prompt_version: str
    skill_versions: tuple[str, ...]
    rule_version: str
    code_version: str
    started_at: datetime

    def __post_init__(self) -> None:
        for name, value in (
            ("work_item_id", self.work_item_id),
            ("model_name", self.model_name),
            ("prompt_version", self.prompt_version),
            ("rule_version", self.rule_version),
            ("code_version", self.code_version),
        ):
            _required(name, value)
        if not self.skill_versions or any(not item.strip() for item in self.skill_versions):
            raise ValueError("skill_versions must contain non-empty version names")
        _aware("started_at", self.started_at)


@dataclass(frozen=True, slots=True)
class AgentRun:
    id: str
    work_item_id: str
    conversation_id: str
    message_id: str
    model_name: str
    prompt_version: str
    skill_versions: tuple[str, ...]
    rule_version: str
    code_version: str
    status: AgentRunStatus
    started_at: datetime
    completed_at: datetime | None = None
    error_code: str | None = None


TraceSummary = tuple[tuple[str, str], ...]


_FORBIDDEN_TRACE_KEYS = (
    "api_key",
    "authorization",
    "password",
    "secret",
    "chain_of_thought",
    "hidden_reasoning",
    "hidden_thought",
)


@dataclass(frozen=True, slots=True)
class NodeObservation:
    run_id: str
    name: str
    status: NodeStatus
    duration_ms: int
    input_summary: TraceSummary
    output_summary: TraceSummary
    evidence_refs: tuple[str, ...]
    observed_at: datetime
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_micros: int = 0
    error_code: str | None = None

    def __post_init__(self) -> None:
        _required("run_id", self.run_id)
        _required("name", self.name)
        _aware("observed_at", self.observed_at)
        normalized_name = _normalized_trace_key(self.name)
        if any(
            _normalized_trace_key(forbidden) in normalized_name
            for forbidden in _FORBIDDEN_TRACE_KEYS
        ):
            raise ValueError("hidden reasoning and secrets cannot be Agent node names")
        for name, numeric_value in (
            ("duration_ms", self.duration_ms),
            ("input_tokens", self.input_tokens),
            ("output_tokens", self.output_tokens),
            ("estimated_cost_micros", self.estimated_cost_micros),
        ):
            if numeric_value < 0:
                raise ValueError(f"{name} must not be negative")
        for key, summary_value in (*self.input_summary, *self.output_summary):
            _required("trace summary key", key)
            _required("trace summary value", summary_value)
            normalized = _normalized_trace_key(key)
            if any(
                _normalized_trace_key(forbidden) in normalized
                for forbidden in _FORBIDDEN_TRACE_KEYS
            ):
                raise ValueError(f"trace summary key is forbidden: {key}")
            if len(summary_value) > 4_000:
                raise ValueError("trace summary values must be compact")
        if any(not item.strip() for item in self.evidence_refs):
            raise ValueError("evidence references must not be empty")
        if self.status is NodeStatus.FAILED and not self.error_code:
            raise ValueError("failed nodes must include an error_code")
        if self.status is not NodeStatus.FAILED and self.error_code is not None:
            raise ValueError("only failed nodes can include an error_code")
        if self.error_code is not None and (
            len(self.error_code) > 200 or any(char.isspace() for char in self.error_code)
        ):
            raise ValueError("error_code must be a compact type/code, not an exception message")


@dataclass(frozen=True, slots=True)
class AgentNode:
    sequence: int
    name: str
    status: NodeStatus
    duration_ms: int
    input_summary: TraceSummary
    output_summary: TraceSummary
    evidence_refs: tuple[str, ...]
    observed_at: datetime
    input_tokens: int
    output_tokens: int
    estimated_cost_micros: int
    error_code: str | None


@dataclass(frozen=True, slots=True)
class CandidateRequirementInput:
    field: str
    value: str
    source_message_id: str
    confirmed: bool = False
    evidence_ref: str | None = None

    def __post_init__(self) -> None:
        _required("candidate field", self.field)
        _required("candidate value", self.value)
        _required("candidate source_message_id", self.source_message_id)
        if self.evidence_ref is not None:
            _required("candidate evidence_ref", self.evidence_ref)


@dataclass(frozen=True, slots=True)
class CompleteAgentRun:
    run_id: str
    action: TrialAgentAction
    redacted_response_text: str
    candidates: tuple[CandidateRequirementInput, ...]
    requested_fields: tuple[str, ...]
    guided_fields: tuple[str, ...]
    completed_at: datetime
    customer_intent: CustomerIntent | None = None

    def __post_init__(self) -> None:
        _required("run_id", self.run_id)
        _required("redacted_response_text", self.redacted_response_text)
        _aware("completed_at", self.completed_at)
        for field in (*self.requested_fields, *self.guided_fields):
            _required("requirement field", field)
        if len(set(self.requested_fields)) != len(self.requested_fields):
            raise ValueError("requested_fields must not contain duplicates")
        if len(set(self.guided_fields)) != len(self.guided_fields):
            raise ValueError("guided_fields must not contain duplicates")


@dataclass(frozen=True, slots=True)
class AgentResponse:
    id: str
    run_id: str
    message_id: str
    conversation_id: str
    action: TrialAgentAction
    redacted_text: str
    requested_fields: tuple[str, ...]
    guided_fields: tuple[str, ...]
    created_at: datetime
    customer_intent: CustomerIntent | None


@dataclass(frozen=True, slots=True)
class CandidateHistoryEntry:
    id: str
    value: str
    source_message_id: str
    response_id: str
    confirmed: bool
    recorded_at: datetime
    evidence_ref: str | None = None


@dataclass(frozen=True, slots=True)
class CandidateRequirement:
    field: str
    current_value: str | None
    current_value_confirmed: bool
    has_conflict: bool
    history: tuple[CandidateHistoryEntry, ...]


@dataclass(frozen=True, slots=True)
class ConfirmCandidate:
    conversation_id: str
    field: str
    value: str
    confirmed_at: datetime
    source_message_id: str | None = None

    def __post_init__(self) -> None:
        _required("conversation_id", self.conversation_id)
        _required("candidate field", self.field)
        _required("candidate value", self.value)
        _aware("confirmed_at", self.confirmed_at)
        if self.source_message_id is not None:
            _required("source_message_id", self.source_message_id)


@dataclass(frozen=True, slots=True)
class OwnerTask:
    id: str
    conversation_id: str
    response_id: str
    kind: OwnerTaskKind
    status: OwnerTaskStatus
    created_at: datetime


@dataclass(frozen=True, slots=True)
class ResponseEvaluationInput:
    command_id: str
    response_id: str
    verdict: EvaluationVerdict
    expected_action: TrialAgentAction | None
    expected_fields: tuple[str, ...]
    issue_tags: tuple[str, ...]
    note: str
    evaluated_at: datetime
    expected_candidates: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        _required("command_id", self.command_id)
        _required("response_id", self.response_id)
        _aware("evaluated_at", self.evaluated_at)
        if any(not item.strip() for item in (*self.expected_fields, *self.issue_tags)):
            raise ValueError("evaluation fields and issue tags must not be empty")
        for field, value in self.expected_candidates:
            _required("expected candidate field", field)
            _required("expected candidate value", value)


@dataclass(frozen=True, slots=True)
class ResponseEvaluation:
    id: str
    response_id: str
    verdict: EvaluationVerdict
    expected_action: TrialAgentAction | None
    expected_fields: tuple[str, ...]
    expected_candidates: tuple[tuple[str, str], ...]
    issue_tags: tuple[str, ...]
    note: str
    evaluated_at: datetime


@dataclass(frozen=True, slots=True)
class ConversationTurn:
    customer_message_id: str
    customer_text: str
    customer_received_at: datetime
    agent_response_id: str | None
    agent_response_text: str | None
    agent_action: TrialAgentAction | None


@dataclass(frozen=True, slots=True)
class AgentTrialContext:
    conversation_id: str
    inquiry_id: str | None
    recent_turns: tuple[ConversationTurn, ...]
    requirements: tuple[CandidateRequirement, ...]
    guided_fields: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ConversationView:
    id: str
    inquiry_id: str | None
    customer_ref: str
    status: ConversationStatus
    closure_reason: ConversationClosureReason | None
    reopened_from_conversation_id: str | None
    messages: tuple[CustomerMessage, ...]
    responses: tuple[AgentResponse, ...]
    requirements: tuple[CandidateRequirement, ...]
    evaluations: tuple[ResponseEvaluation, ...]
    guided_fields: tuple[str, ...]
    owner_tasks: tuple[OwnerTask, ...]
    channel: InboundChannel = InboundChannel.INTERNAL_TRIAL


@dataclass(frozen=True, slots=True)
class DrawingEvidenceSnapshot:
    """Bounded owner-facing evidence; it is persisted but never sent to the chat model."""

    attachment_id: str
    attachment_sha256: str
    ref: str
    page: int
    kind: str
    excerpt: str
    line: int | None = None
    normalized_bbox: tuple[float, float, float, float] | None = None

    def __post_init__(self) -> None:
        _required("drawing evidence attachment_id", self.attachment_id)
        _required("drawing evidence ref", self.ref)
        _required("drawing evidence kind", self.kind)
        _required("drawing evidence excerpt", self.excerpt)
        if len(self.excerpt) > 500:
            raise ValueError("drawing evidence excerpt must be bounded")
        if len(self.attachment_sha256) != 64 or any(
            char not in "0123456789abcdef" for char in self.attachment_sha256
        ):
            raise ValueError("drawing evidence sha256 must be lowercase hexadecimal")
        if not self.ref.startswith(f"drawing:{self.attachment_sha256}:"):
            raise ValueError("drawing evidence ref must match its attachment hash")
        if self.page < 1 or (self.line is not None and self.line < 1):
            raise ValueError("drawing evidence page and line must be positive")
        if self.normalized_bbox is not None:
            x, y, width, height = self.normalized_bbox
            if not all(0 <= value <= 1 for value in self.normalized_bbox):
                raise ValueError("drawing evidence bbox must be normalized")
            if width <= 0 or height <= 0 or x + width > 1 or y + height > 1:
                raise ValueError("drawing evidence bbox must have a valid area")


@dataclass(frozen=True, slots=True)
class DrawingFactSnapshot:
    """Frozen normalized fact used by deterministic replay; never raw OCR text."""

    kind: str
    value: str
    confidence: float
    evidence_ref: str
    requires_owner_confirmation: bool = True
    evidence: DrawingEvidenceSnapshot | None = None

    def __post_init__(self) -> None:
        _required("drawing fact kind", self.kind)
        _required("drawing fact value", self.value)
        _required("drawing fact evidence_ref", self.evidence_ref)
        if not 0 <= self.confidence <= 1:
            raise ValueError("drawing fact confidence must be between zero and one")
        if self.evidence is not None and self.evidence.ref != self.evidence_ref:
            raise ValueError("drawing fact evidence snapshot must match its evidence ref")


@dataclass(frozen=True, slots=True)
class DrawingAnalysisSnapshot:
    """Immutable analysis input restored when an evaluated response is replayed."""

    attachment_id: str
    attachment_sha256: str
    disposition: str
    facts: tuple[DrawingFactSnapshot, ...]
    blocker_codes: tuple[str, ...]
    parser_version: str
    warnings: tuple[str, ...] = ()
    pages_processed: int = 0

    def __post_init__(self) -> None:
        _required("drawing attachment_id", self.attachment_id)
        _required("drawing disposition", self.disposition)
        _required("drawing parser_version", self.parser_version)
        if len(self.attachment_sha256) != 64 or any(
            char not in "0123456789abcdef" for char in self.attachment_sha256
        ):
            raise ValueError("drawing attachment sha256 must be lowercase hexadecimal")
        if any(not code.strip() for code in (*self.blocker_codes, *self.warnings)):
            raise ValueError("drawing analysis codes must not be empty")
        if self.pages_processed < 0:
            raise ValueError("drawing pages processed must not be negative")
        evidence_prefix = f"drawing:{self.attachment_sha256}:"
        if any(not fact.evidence_ref.startswith(evidence_prefix) for fact in self.facts):
            raise ValueError("drawing fact snapshot evidence must match its attachment")
        if any(
            fact.evidence is not None
            and (
                fact.evidence.attachment_id != self.attachment_id
                or fact.evidence.attachment_sha256 != self.attachment_sha256
            )
            for fact in self.facts
        ):
            raise ValueError("drawing evidence snapshot must match its analysis attachment")

    @property
    def requires_owner_review(self) -> bool:
        return (
            self.disposition != "analyzed"
            or bool(self.blocker_codes)
            or any(fact.requires_owner_confirmation for fact in self.facts)
        )


@dataclass(frozen=True, slots=True)
class AgentRunView:
    run: AgentRun
    nodes: tuple[AgentNode, ...]
    total_input_tokens: int
    total_output_tokens: int
    estimated_cost_micros: int


@dataclass(frozen=True, slots=True)
class ReplayInput:
    conversation_id: str
    target_response_id: str
    turns: tuple[ConversationTurn, ...]
    requirements: tuple[CandidateRequirement, ...]
    reference_evaluation: ResponseEvaluation
    drawing_analyses: tuple[DrawingAnalysisSnapshot, ...] = ()
    drawing_processing: bool = False
    guided_fields: tuple[str, ...] = ()
    price_negotiation_attempts: int = 0
    dry_run: bool = True

    def __post_init__(self) -> None:
        if self.price_negotiation_attempts < 0:
            raise ValueError("price_negotiation_attempts must not be negative")
        if any(not field.strip() for field in self.guided_fields):
            raise ValueError("guided_fields must not contain empty values")
        attachment_ids = tuple(item.attachment_id for item in self.drawing_analyses)
        if len(set(attachment_ids)) != len(attachment_ids):
            raise ValueError("replay drawing analyses must be unique per attachment")


@dataclass(frozen=True, slots=True)
class ReplayOutput:
    action: TrialAgentAction
    extracted_fields: tuple[str, ...]
    requested_fields: tuple[str, ...]
    redacted_response_text: str
    extracted_candidates: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class ReplayReport:
    conversation_id: str
    evaluated_responses: int
    action_evaluated: int
    action_matches: int
    requested_fields_evaluated: int
    requested_fields_matches: int
    candidates_evaluated: int
    candidate_matches: int


class ReplayRunner(Protocol):
    def run(self, replay_input: ReplayInput) -> ReplayOutput: ...


@dataclass(frozen=True, slots=True)
class StoredTrialEvent:
    kind: str
    occurred_at: datetime
    payload_json: str


class TrialEventStore(Protocol):
    def append(self, events: tuple[StoredTrialEvent, ...]) -> None: ...

    def read_all(self) -> tuple[StoredTrialEvent, ...]: ...

    def append_if_revision(
        self,
        events: tuple[StoredTrialEvent, ...],
        *,
        expected_revision: int,
    ) -> bool: ...


def _required(name: str, value: str) -> None:
    if not value.strip():
        raise ValueError(f"{name} must not be empty")


def _aware(name: str, value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must include a timezone")


def _normalized_trace_key(value: str) -> str:
    return "".join(character for character in value.casefold() if character.isalnum())
