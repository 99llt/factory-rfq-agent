"""Stable contracts for the local text-channel trial workspace.

The trial module deliberately owns no authoritative inquiry state.  It records a
customer-facing test conversation, the work handed to an Agent worker, observable
run nodes, and human evaluation data.  Text crossing this boundary must already be
redacted; raw credentials and hidden model reasoning are not part of any contract.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from factory_rfq.domain.model import ArchivedAttachmentRef

MAX_ATTACHMENTS_PER_MESSAGE = 5
MAX_ACCEPTED_DRAWING_REVIEW_CANDIDATES = 4_096
MANUFACTURING_QUESTION_REQUEST_PREFIX = "manufacturing-question:"


def manufacturing_question_request_field(question_key: str) -> str:
    if not question_key.strip():
        raise ValueError("manufacturing question key must not be empty")
    return f"{MANUFACTURING_QUESTION_REQUEST_PREFIX}{question_key}"


def manufacturing_question_key_from_request_field(field: str) -> str | None:
    if not field.startswith(MANUFACTURING_QUESTION_REQUEST_PREFIX):
        return None
    question_key = field.removeprefix(MANUFACTURING_QUESTION_REQUEST_PREFIX)
    if not question_key.strip():
        raise ValueError("manufacturing question request field has an empty key")
    return question_key


def validate_sent_manufacturing_question_keys(
    *,
    requested_fields: tuple[str, ...],
    question_keys: tuple[str, ...],
) -> None:
    _validate_manufacturing_question_keys(question_keys)
    requested_question_keys = {
        question_key
        for field in requested_fields
        if (question_key := manufacturing_question_key_from_request_field(field))
        is not None
    }
    if not set(question_keys).issubset(requested_question_keys):
        raise ValueError(
            "sent manufacturing questions must also be present in requested_fields"
        )


def _validate_manufacturing_question_keys(
    question_keys: tuple[str, ...],
) -> None:
    if any(not key.strip() for key in question_keys):
        raise ValueError(
            "sent_manufacturing_question_keys must not contain empty values"
        )
    if len(set(question_keys)) != len(question_keys):
        raise ValueError(
            "sent_manufacturing_question_keys must not contain duplicates"
        )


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
    MANUFACTURING_INPUT_CHANGED = "manufacturing_input_changed"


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


class DrawingReviewType(StrEnum):
    UNCERTAIN = "uncertain"
    CONFLICT = "conflict"
    UNSUPPORTED = "unsupported"


class DrawingReviewDecisionAction(StrEnum):
    CHOOSE = "choose"
    ACCEPT_CANDIDATES = "accept_candidates"
    IGNORE = "ignore"
    MANUAL_VALUE = "manual_value"
    ASSIGN_SCOPE = "assign_scope"
    UNABLE_TO_DETERMINE = "unable_to_determine"


class DrawingReviewCarryForwardStatus(StrEnum):
    INHERITED = "inherited"
    INVALIDATED = "invalidated"


@dataclass(frozen=True, slots=True)
class ReceiveCustomerMessage:
    source_message_id: str
    customer_ref: str
    redacted_text: str
    received_at: datetime
    safety: MessageSafety = MessageSafety.NORMAL
    attachments: tuple[ArchivedAttachmentRef, ...] = ()
    drawing_analyses: tuple[DrawingAnalysisSnapshot, ...] = ()
    initial_drawing_revision: DrawingAnalysisRevisionDraft | None = None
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
        if self.drawing_analyses and self.initial_drawing_revision is not None:
            raise ValueError(
                "a customer message cannot carry both legacy snapshots and a revision draft"
            )
        effective_analyses = (
            self.initial_drawing_revision.analyses
            if self.initial_drawing_revision is not None
            else self.drawing_analyses
        )
        if self.pending_drawing_analysis_task_id is not None and effective_analyses:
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
        analysis_ids = tuple(item.attachment_id for item in effective_analyses)
        if len(set(analysis_ids)) != len(analysis_ids):
            raise ValueError("customer message drawing analyses must not be duplicated")
        attachments_by_id = {item.id: item for item in self.attachments}
        if effective_analyses and set(analysis_ids) != set(attachments_by_id):
            raise ValueError(
                "a complete customer message drawing revision must cover all attachments"
            )
        if any(
            analysis.attachment_id not in attachments_by_id
            or attachments_by_id[analysis.attachment_id].sha256
            != analysis.attachment_sha256
            for analysis in effective_analyses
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
    analysis_revision_id: str | None = None

    def __post_init__(self) -> None:
        if self.analysis_revision_id is not None:
            _required("work item analysis revision id", self.analysis_revision_id)
            if self.trigger is not WorkTrigger.DRAWING_ANALYSIS_COMPLETED:
                raise ValueError(
                    "only drawing follow-up work can bind an analysis revision"
                )


@dataclass(frozen=True, slots=True)
class ProcessedTrialWork:
    work_item_id: str
    run_id: str
    status: str
    response_id: str | None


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


@dataclass(frozen=True, slots=True)
class FrozenDrawingInput:
    """Exact drawing review input consumed by one Agent run."""

    run_id: str
    source_message_id: str | None
    decision_ids: tuple[str, ...]
    frozen_at: datetime
    analysis_revision_id: str | None = None

    def __post_init__(self) -> None:
        _required("frozen drawing run id", self.run_id)
        if self.source_message_id is not None:
            _required("frozen drawing source message id", self.source_message_id)
        if self.analysis_revision_id is not None:
            _required(
                "frozen drawing analysis revision id",
                self.analysis_revision_id,
            )
        if any(not item.strip() for item in self.decision_ids):
            raise ValueError("frozen drawing decision ids must not be empty")
        if len(set(self.decision_ids)) != len(self.decision_ids):
            raise ValueError("frozen drawing decision ids must be unique")
        if self.source_message_id is None and self.decision_ids:
            raise ValueError("frozen drawing decisions require a source message")
        if self.source_message_id is None and self.analysis_revision_id is not None:
            raise ValueError("frozen drawing revision requires a source message")
        _aware("frozen drawing time", self.frozen_at)


@dataclass(frozen=True, slots=True)
class DrawingQuoteBasis:
    """Immutable drawing facts against which one manual quote was prepared."""

    id: str
    command_id: str
    conversation_id: str
    inquiry_id: str
    quote_version: int
    active_drawing_message_id: str | None
    active_analysis_revision_id: str | None
    attachment_fingerprint: str
    fact_digest: str
    decision_ids: tuple[str, ...]
    workspace_revision: int
    recorded_at: datetime

    def __post_init__(self) -> None:
        for name, value in (
            ("drawing quote basis id", self.id),
            ("drawing quote basis command id", self.command_id),
            ("drawing quote basis conversation id", self.conversation_id),
            ("drawing quote basis inquiry id", self.inquiry_id),
        ):
            _required(name, value)
        if self.quote_version < 1:
            raise ValueError("drawing quote basis version must be positive")
        if self.active_drawing_message_id is not None:
            _required(
                "drawing quote basis active message id",
                self.active_drawing_message_id,
            )
        if self.active_analysis_revision_id is not None:
            _required(
                "drawing quote basis active analysis revision id",
                self.active_analysis_revision_id,
            )
        _lower_hex_digest(
            "drawing quote attachment fingerprint",
            self.attachment_fingerprint,
        )
        _lower_hex_digest("drawing quote fact digest", self.fact_digest)
        if any(not item.strip() for item in self.decision_ids):
            raise ValueError("drawing quote basis decision ids must not be empty")
        if tuple(sorted(set(self.decision_ids))) != self.decision_ids:
            raise ValueError(
                "drawing quote basis decision ids must be sorted and unique"
            )
        if self.active_drawing_message_id is None and self.decision_ids:
            raise ValueError("drawing quote decisions require an active drawing message")
        if (
            self.active_drawing_message_id is None
            and self.active_analysis_revision_id is not None
        ):
            raise ValueError("drawing quote analysis revision requires an active message")
        if self.workspace_revision < 0:
            raise ValueError("drawing quote workspace revision must not be negative")
        _aware("drawing quote basis time", self.recorded_at)


@dataclass(frozen=True, slots=True)
class DrawingQuoteBasisValidation:
    """Append-only proof that a drawing basis passed one approval-boundary CAS check.

    This is deliberately not a quote approval.  The authoritative inquiry module
    may still reject its approval command (for example on version conflict).  The
    final pre-presentation validation is the drawing-revision linearization point;
    drawing events appended after it are subsequent customer revisions.
    """

    id: str
    command_id: str
    basis_id: str
    conversation_id: str
    inquiry_id: str
    quote_version: int
    validated_by: str
    workspace_revision: int
    validated_at: datetime

    def __post_init__(self) -> None:
        for name, value in (
            ("drawing quote basis validation id", self.id),
            ("drawing quote basis validation command id", self.command_id),
            ("drawing quote basis validation basis id", self.basis_id),
            ("drawing quote basis validation conversation id", self.conversation_id),
            ("drawing quote basis validation inquiry id", self.inquiry_id),
            ("drawing quote basis validation actor", self.validated_by),
        ):
            _required(name, value)
        if self.quote_version < 1:
            raise ValueError("drawing quote basis validation version must be positive")
        if self.workspace_revision < 0:
            raise ValueError(
                "drawing quote basis validation revision must not be negative"
            )
        _aware("drawing quote basis validation time", self.validated_at)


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
    manufacturing_refresh_command_id: str | None = None
    sent_manufacturing_question_keys: tuple[str, ...] = ()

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
        if any(
            manufacturing_question_key_from_request_field(field) is not None
            for field in self.guided_fields
        ):
            raise ValueError(
                "manufacturing question keys must not be stored in guided_fields"
            )
        validate_sent_manufacturing_question_keys(
            requested_fields=self.requested_fields,
            question_keys=self.sent_manufacturing_question_keys,
        )
        if self.manufacturing_refresh_command_id is not None:
            _required(
                "manufacturing refresh command id",
                self.manufacturing_refresh_command_id,
            )


@dataclass(frozen=True, slots=True)
class PreparedAgentCompletion:
    """Durable, redacted command prepared before a primary Graph commits it."""

    id: str
    graph_run_id: str
    run_id: str
    case_fingerprint: str
    context_manifest_id: str
    context_summary: TraceSummary
    context_source_refs: tuple[str, ...]
    command: CompleteAgentRun
    outcome_action: str
    outcome_send_policy: str
    model_call_count: int
    input_tokens: int
    output_tokens: int
    prepared_at: datetime

    def __post_init__(self) -> None:
        for name, value in (
            ("prepared completion id", self.id),
            ("prepared completion graph run id", self.graph_run_id),
            ("prepared completion run id", self.run_id),
            ("prepared completion outcome action", self.outcome_action),
            ("prepared completion send policy", self.outcome_send_policy),
        ):
            _required(name, value)
        _lower_hex_digest(
            "prepared completion case fingerprint",
            self.case_fingerprint,
        )
        _lower_hex_digest(
            "prepared completion context manifest id",
            self.context_manifest_id,
        )
        if self.command.run_id != self.run_id:
            raise ValueError("prepared completion command targets a different run")
        if min(self.model_call_count, self.input_tokens, self.output_tokens) < 0:
            raise ValueError("prepared completion usage values must not be negative")
        if any(not ref.strip() for ref in self.context_source_refs):
            raise ValueError(
                "prepared completion context references must not be empty"
            )
        _aware("prepared completion time", self.prepared_at)


class ResponseOrigin(StrEnum):
    AGENT = "agent"
    OWNER = "owner"


@dataclass(frozen=True, slots=True)
class SendOwnerReply:
    command_id: str
    conversation_id: str
    manufacturing_analysis_id: str
    expected_case_fingerprint: str
    redacted_text: str
    sent_by: str
    sent_at: datetime
    current_inquiry_version: int | None = None
    current_inquiry_input_fingerprint: str | None = None
    owner_confirmed: bool = False
    manufacturing_question_keys: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name, value in (
            ("command_id", self.command_id),
            ("conversation_id", self.conversation_id),
            ("manufacturing_analysis_id", self.manufacturing_analysis_id),
            ("expected_case_fingerprint", self.expected_case_fingerprint),
            ("redacted_text", self.redacted_text),
            ("sent_by", self.sent_by),
        ):
            _required(name, value)
        _aware("sent_at", self.sent_at)
        if len(self.redacted_text) > 4_000:
            raise ValueError("owner reply must not exceed 4000 characters")
        if self.current_inquiry_version is not None and self.current_inquiry_version < 0:
            raise ValueError("current inquiry version must not be negative")
        if self.current_inquiry_input_fingerprint is not None and (
            len(self.current_inquiry_input_fingerprint) != 64
            or any(
                char not in "0123456789abcdef"
                for char in self.current_inquiry_input_fingerprint
            )
        ):
            raise ValueError("current inquiry input fingerprint must be lowercase sha256")
        _validate_manufacturing_question_keys(self.manufacturing_question_keys)


@dataclass(frozen=True, slots=True)
class ResolveManufacturingWork:
    command_id: str
    conversation_id: str
    manufacturing_analysis_id: str
    expected_case_fingerprint: str
    work_item_keys: tuple[str, ...]
    note: str
    resolved_by: str
    resolved_at: datetime

    def __post_init__(self) -> None:
        for name, value in (
            ("command_id", self.command_id),
            ("conversation_id", self.conversation_id),
            ("manufacturing_analysis_id", self.manufacturing_analysis_id),
            ("expected_case_fingerprint", self.expected_case_fingerprint),
            ("resolved_by", self.resolved_by),
        ):
            _required(name, value)
        _aware("manufacturing work resolution time", self.resolved_at)
        if not self.work_item_keys:
            raise ValueError("manufacturing work resolution requires at least one item")
        for key in self.work_item_keys:
            _required("manufacturing work item key", key)
        if len(set(self.work_item_keys)) != len(self.work_item_keys):
            raise ValueError("manufacturing work item keys must be unique")
        if len(self.work_item_keys) > 100:
            raise ValueError("manufacturing work resolution exceeds 100 items")
        if len(self.note) > 4_000:
            raise ValueError("manufacturing work resolution note is too long")


@dataclass(frozen=True, slots=True)
class ManufacturingWorkResolution:
    id: str
    command_id: str
    conversation_id: str
    manufacturing_analysis_id: str
    expected_case_fingerprint: str
    work_item_keys: tuple[str, ...]
    note: str
    resolved_by: str
    resolved_at: datetime

    def __post_init__(self) -> None:
        _required("manufacturing work resolution id", self.id)
        ResolveManufacturingWork(
            command_id=self.command_id,
            conversation_id=self.conversation_id,
            manufacturing_analysis_id=self.manufacturing_analysis_id,
            expected_case_fingerprint=self.expected_case_fingerprint,
            work_item_keys=self.work_item_keys,
            note=self.note,
            resolved_by=self.resolved_by,
            resolved_at=self.resolved_at,
        )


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
    origin: ResponseOrigin = ResponseOrigin.AGENT
    manufacturing_analysis_id: str | None = None
    sent_by: str | None = None
    sent_manufacturing_question_keys: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for field in (*self.requested_fields, *self.guided_fields):
            _required("response field", field)
        if len(set(self.requested_fields)) != len(self.requested_fields):
            raise ValueError("requested_fields must not contain duplicates")
        if len(set(self.guided_fields)) != len(self.guided_fields):
            raise ValueError("guided_fields must not contain duplicates")
        if any(
            manufacturing_question_key_from_request_field(field) is not None
            for field in self.guided_fields
        ):
            raise ValueError(
                "manufacturing question keys must not be stored in guided_fields"
            )
        _validate_manufacturing_question_keys(
            self.sent_manufacturing_question_keys
        )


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
    reason_code: str | None = None

    def __post_init__(self) -> None:
        _required("owner task id", self.id)
        _required("owner task conversation id", self.conversation_id)
        _required("owner task response id", self.response_id)
        _aware("owner task created time", self.created_at)
        if self.reason_code is not None:
            _required("owner task reason code", self.reason_code)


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
    sent_manufacturing_question_keys: tuple[str, ...] = ()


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
    sent_manufacturing_question_keys: tuple[str, ...] = ()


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
    subject_ref: str | None = None
    subject_label: str | None = None

    def __post_init__(self) -> None:
        _required("drawing fact kind", self.kind)
        _required("drawing fact value", self.value)
        _required("drawing fact evidence_ref", self.evidence_ref)
        if not 0 <= self.confidence <= 1:
            raise ValueError("drawing fact confidence must be between zero and one")
        if self.evidence is not None and self.evidence.ref != self.evidence_ref:
            raise ValueError("drawing fact evidence snapshot must match its evidence ref")
        if self.subject_ref is not None:
            _required("drawing fact subject ref", self.subject_ref)
            if len(self.subject_ref) > 200:
                raise ValueError("drawing fact subject ref is too long")
        if self.subject_label is not None:
            _required("drawing fact subject label", self.subject_label)
            if len(self.subject_label) > 200:
                raise ValueError("drawing fact subject label is too long")


@dataclass(frozen=True, slots=True)
class DrawingReviewCandidateSnapshot:
    """One bounded candidate retained for owner review and deterministic replay."""

    id: str
    value: str
    confidence: float | None
    evidence: tuple[DrawingEvidenceSnapshot, ...] = ()
    subject_ref: str | None = None
    subject_label: str | None = None
    subject_status: str = "unknown"

    def __post_init__(self) -> None:
        _required("drawing review candidate id", self.id)
        _required("drawing review candidate value", self.value)
        if self.confidence is not None and not 0 <= self.confidence <= 1:
            raise ValueError(
                "drawing review candidate confidence must be between zero and one"
            )
        if len({item.ref for item in self.evidence}) != len(self.evidence):
            raise ValueError("drawing review candidate evidence must be unique")
        if self.subject_ref is not None:
            _required("drawing review candidate subject ref", self.subject_ref)
        if self.subject_label is not None:
            _required("drawing review candidate subject label", self.subject_label)
        if self.subject_status not in {"unknown", "hint", "confirmed"}:
            raise ValueError("drawing review candidate subject status is invalid")


@dataclass(frozen=True, slots=True)
class AcceptedDrawingReviewCandidate:
    candidate_id: str
    subject_ref: str | None = None
    subject_label: str | None = None
    candidate_value: str | None = None

    def __post_init__(self) -> None:
        _required("accepted drawing review candidate id", self.candidate_id)
        if len(self.candidate_id) > 500:
            raise ValueError("accepted drawing review candidate id is too long")
        if self.subject_ref is not None:
            _required("accepted drawing review subject ref", self.subject_ref)
            if len(self.subject_ref) > 200:
                raise ValueError("accepted drawing review subject ref is too long")
        if self.subject_label is not None:
            _required("accepted drawing review subject label", self.subject_label)
            if len(self.subject_label) > 200:
                raise ValueError("accepted drawing review subject label is too long")
        if self.candidate_value is not None:
            _required("accepted drawing review candidate value", self.candidate_value)
            if len(self.candidate_value) > 500:
                raise ValueError("accepted drawing review candidate value is too long")


@dataclass(frozen=True, slots=True)
class DrawingReviewItemSnapshot:
    """Immutable, owner-facing reason why a drawing fact is not yet verified."""

    id: str
    review_type: DrawingReviewType
    code: str
    severity: str
    affected_field: str | None
    candidates: tuple[DrawingReviewCandidateSnapshot, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    page: int | None = None
    occurrence_count: int | None = None
    reason_codes: tuple[str, ...] = ()
    relation: str | None = None
    resolution_mode: str | None = None

    def __post_init__(self) -> None:
        _required("drawing review item id", self.id)
        _required("drawing review item code", self.code)
        _required("drawing review item severity", self.severity)
        if self.affected_field is not None:
            _required("drawing review item affected field", self.affected_field)
        if len({item.id for item in self.candidates}) != len(self.candidates):
            raise ValueError("drawing review candidates must be unique")
        if any(not ref.strip() for ref in self.evidence_refs):
            raise ValueError("drawing review evidence refs must not be empty")
        if self.page is not None and self.page < 1:
            raise ValueError("drawing review item page must be positive")
        if self.occurrence_count is not None and self.occurrence_count < 1:
            raise ValueError("drawing review occurrence count must be positive")
        if any(not item.strip() for item in self.reason_codes):
            raise ValueError("drawing review reason codes must not be empty")
        if len(set(self.reason_codes)) != len(self.reason_codes):
            raise ValueError("drawing review reason codes must be unique")
        if self.relation is not None:
            _required("drawing review relation", self.relation)
        if self.resolution_mode not in {
            None,
            "choose_one",
            "accept_candidates",
            "confirm_candidate",
            "manual_only",
        }:
            raise ValueError("drawing review resolution mode is invalid")


@dataclass(frozen=True, slots=True)
class DrawingReviewDecisionInput:
    command_id: str
    message_id: str
    review_item_id: str
    action: DrawingReviewDecisionAction
    decided_by: str
    decided_at: datetime
    candidate_id: str | None = None
    manual_value: str | None = None
    subject_ref: str | None = None
    accepted_candidates: tuple[AcceptedDrawingReviewCandidate, ...] = ()
    note: str = ""
    expected_analysis_revision_id: str | None = None

    def __post_init__(self) -> None:
        _required("drawing review decision command id", self.command_id)
        _required("drawing review decision message id", self.message_id)
        _required("drawing review decision item id", self.review_item_id)
        _required("drawing review decision actor", self.decided_by)
        _aware("drawing review decision time", self.decided_at)
        if self.expected_analysis_revision_id is not None:
            _required(
                "expected drawing analysis revision id",
                self.expected_analysis_revision_id,
            )
        _validate_drawing_review_decision_fields(
            action=self.action,
            candidate_id=self.candidate_id,
            manual_value=self.manual_value,
            subject_ref=self.subject_ref,
            accepted_candidates=self.accepted_candidates,
            note=self.note,
        )


@dataclass(frozen=True, slots=True)
class DrawingReviewDecision:
    id: str
    command_id: str
    message_id: str
    review_item_id: str
    action: DrawingReviewDecisionAction
    decided_by: str
    decided_at: datetime
    candidate_id: str | None = None
    resolved_value: str | None = None
    subject_ref: str | None = None
    accepted_candidates: tuple[AcceptedDrawingReviewCandidate, ...] = ()
    note: str = ""
    supersedes_decision_id: str | None = None
    analysis_revision_id: str | None = None
    inherited_from_decision_id: str | None = None

    def __post_init__(self) -> None:
        _required("drawing review decision id", self.id)
        _required("drawing review decision command id", self.command_id)
        _required("drawing review decision message id", self.message_id)
        _required("drawing review decision item id", self.review_item_id)
        _required("drawing review decision actor", self.decided_by)
        _aware("drawing review decision time", self.decided_at)
        if self.resolved_value is not None:
            _required("drawing review resolved value", self.resolved_value)
        if self.supersedes_decision_id is not None:
            _required(
                "drawing review superseded decision id",
                self.supersedes_decision_id,
            )
        if self.analysis_revision_id is not None:
            _required(
                "drawing review decision analysis revision id",
                self.analysis_revision_id,
            )
        if self.inherited_from_decision_id is not None:
            _required(
                "inherited drawing review source decision id",
                self.inherited_from_decision_id,
            )
        _validate_drawing_review_decision_fields(
            action=self.action,
            candidate_id=self.candidate_id,
            manual_value=(
                self.resolved_value
                if self.action is DrawingReviewDecisionAction.MANUAL_VALUE
                else None
            ),
            subject_ref=self.subject_ref,
            accepted_candidates=self.accepted_candidates,
            note=self.note,
        )
        if self.action in {
            DrawingReviewDecisionAction.CHOOSE,
            DrawingReviewDecisionAction.ASSIGN_SCOPE,
        } and self.resolved_value is None:
            raise ValueError("chosen drawing review decisions require a resolved value")
        if self.action in {
            DrawingReviewDecisionAction.ACCEPT_CANDIDATES,
            DrawingReviewDecisionAction.IGNORE,
            DrawingReviewDecisionAction.UNABLE_TO_DETERMINE,
        } and self.resolved_value is not None:
            raise ValueError(
                "drawing review action must not include a resolved value"
            )


@dataclass(frozen=True, slots=True)
class DrawingReviewCarryForwardEvaluation:
    """Auditable result of evaluating one prior decision against a new revision."""

    id: str
    source_revision_id: str
    target_revision_id: str
    source_decision_id: str
    source_review_item_id: str
    status: DrawingReviewCarryForwardStatus
    reason_code: str
    evaluated_at: datetime
    target_review_item_id: str | None = None
    target_decision_id: str | None = None

    def __post_init__(self) -> None:
        for name, value in (
            ("carry-forward id", self.id),
            ("carry-forward source revision id", self.source_revision_id),
            ("carry-forward target revision id", self.target_revision_id),
            ("carry-forward source decision id", self.source_decision_id),
            ("carry-forward source review item id", self.source_review_item_id),
            ("carry-forward reason code", self.reason_code),
        ):
            _required(f"drawing review {name}", value)
        _aware("drawing review carry-forward time", self.evaluated_at)
        if self.target_review_item_id is not None:
            _required(
                "drawing review carry-forward target item id",
                self.target_review_item_id,
            )
        if self.target_decision_id is not None:
            _required(
                "drawing review carry-forward target decision id",
                self.target_decision_id,
            )
        if self.status is DrawingReviewCarryForwardStatus.INHERITED and (
            self.target_review_item_id is None or self.target_decision_id is None
        ):
            raise ValueError("inherited drawing reviews require target item and decision")
        if self.status is DrawingReviewCarryForwardStatus.INVALIDATED and (
            self.target_decision_id is not None
        ):
            raise ValueError("invalidated drawing reviews must not have a target decision")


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
    review_items: tuple[DrawingReviewItemSnapshot, ...] = ()
    schema_version: int = 3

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
        if self.schema_version < 1:
            raise ValueError("drawing analysis schema version must be positive")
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
        for item in self.review_items:
            candidate_evidence_refs = {
                evidence.ref
                for candidate in item.candidates
                for evidence in candidate.evidence
            }
            if any(
                ref not in candidate_evidence_refs
                and not ref.startswith(evidence_prefix)
                for ref in item.evidence_refs
            ):
                raise ValueError(
                    "cross-attachment drawing review refs require candidate evidence"
                )

    @property
    def requires_owner_review(self) -> bool:
        return (
            self.disposition != "analyzed"
            or bool(self.blocker_codes)
            or bool(self.review_items)
            or any(fact.requires_owner_confirmation for fact in self.facts)
        )


@dataclass(frozen=True, slots=True)
class DrawingAnalysisRevisionVersions:
    """Versioned analyzer provenance for one immutable drawing revision."""

    analyzer: str
    model: str
    prompt: str
    verifier: str
    policy: str

    def __post_init__(self) -> None:
        for name, value in (
            ("analyzer", self.analyzer),
            ("model", self.model),
            ("prompt", self.prompt),
            ("verifier", self.verifier),
            ("policy", self.policy),
        ):
            _required(f"drawing analysis {name} version", value)


@dataclass(frozen=True, slots=True)
class DrawingAnalysisRevisionDraft:
    """Complete normalized package plus the provenance needed to persist V1."""

    analyses: tuple[DrawingAnalysisSnapshot, ...]
    versions: DrawingAnalysisRevisionVersions
    recorded_at: datetime
    source_task_id: str | None = None
    source_report_id: str | None = None

    def __post_init__(self) -> None:
        if not self.analyses:
            raise ValueError("drawing analysis revision draft must contain analyses")
        _aware("drawing analysis revision draft recorded time", self.recorded_at)
        attachment_ids = tuple(item.attachment_id for item in self.analyses)
        if len(set(attachment_ids)) != len(attachment_ids):
            raise ValueError(
                "drawing analysis revision draft attachments must be unique"
            )
        if self.source_task_id is not None:
            _required("drawing analysis revision source task id", self.source_task_id)
        if self.source_report_id is not None:
            _required("drawing analysis revision source report id", self.source_report_id)


@dataclass(frozen=True, slots=True)
class SettleInitialDrawingAnalysis:
    """Persist one explicit V1 and queue the revision-bound follow-up run."""

    command_id: str
    message_id: str
    revision: DrawingAnalysisRevisionDraft

    def __post_init__(self) -> None:
        _required("initial drawing analysis command id", self.command_id)
        _required("initial drawing analysis message id", self.message_id)


@dataclass(frozen=True, slots=True)
class RequestDrawingReanalysis:
    """Bind one queued vision task to the active package revision by CAS."""

    command_id: str
    message_id: str
    expected_active_revision_id: str
    source_task_id: str
    requested_at: datetime

    def __post_init__(self) -> None:
        _required("drawing reanalysis request command id", self.command_id)
        _required("drawing reanalysis request message id", self.message_id)
        _required(
            "drawing reanalysis request expected active revision id",
            self.expected_active_revision_id,
        )
        _required("drawing reanalysis request source task id", self.source_task_id)
        _aware("drawing reanalysis request time", self.requested_at)


@dataclass(frozen=True, slots=True)
class DrawingReanalysisRequest:
    """Append-only identity for one in-flight package reanalysis."""

    id: str
    command_id: str
    message_id: str
    base_revision_id: str
    source_task_id: str
    attachment_sha256s: tuple[str, ...]
    requested_at: datetime

    def __post_init__(self) -> None:
        _required("drawing reanalysis request id", self.id)
        _required("drawing reanalysis request command id", self.command_id)
        _required("drawing reanalysis request message id", self.message_id)
        _required("drawing reanalysis request base revision id", self.base_revision_id)
        _required("drawing reanalysis request source task id", self.source_task_id)
        if not self.attachment_sha256s:
            raise ValueError("drawing reanalysis request must bind attachment hashes")
        if any(
            len(item) != 64
            or any(char not in "0123456789abcdef" for char in item)
            for item in self.attachment_sha256s
        ):
            raise ValueError("drawing reanalysis request attachment hashes are invalid")
        _aware("drawing reanalysis request time", self.requested_at)


@dataclass(frozen=True, slots=True)
class SettleDrawingReanalysis:
    """Freeze one completed reanalysis without replacing an older revision."""

    command_id: str
    message_id: str
    source_task_id: str
    source_report_id: str
    expected_active_revision_id: str
    analyses: tuple[DrawingAnalysisSnapshot, ...]
    versions: DrawingAnalysisRevisionVersions
    recorded_at: datetime

    def __post_init__(self) -> None:
        _required("drawing reanalysis command id", self.command_id)
        _required("drawing reanalysis message id", self.message_id)
        _required("drawing reanalysis source task id", self.source_task_id)
        _required("drawing reanalysis source report id", self.source_report_id)
        _required(
            "drawing reanalysis expected active revision id",
            self.expected_active_revision_id,
        )
        _aware("drawing reanalysis recorded time", self.recorded_at)
        if not self.analyses:
            raise ValueError("drawing reanalysis must contain analyses")


@dataclass(frozen=True, slots=True)
class DrawingAnalysisRevision:
    """One append-only analysis generation for all attachments on a message."""

    id: str
    command_id: str
    message_id: str
    version: int
    analyses: tuple[DrawingAnalysisSnapshot, ...]
    versions: DrawingAnalysisRevisionVersions
    recorded_at: datetime
    source_task_id: str | None
    source_report_id: str | None
    supersedes_revision_id: str | None

    def __post_init__(self) -> None:
        _required("drawing analysis revision id", self.id)
        _required("drawing analysis revision command id", self.command_id)
        _required("drawing analysis revision message id", self.message_id)
        _aware("drawing analysis revision recorded time", self.recorded_at)
        if self.version < 1:
            raise ValueError("drawing analysis revision version must be positive")
        if not self.analyses:
            raise ValueError("drawing analysis revision must contain analyses")
        if self.source_task_id is not None:
            _required("drawing analysis revision source task id", self.source_task_id)
        if self.source_report_id is not None:
            _required("drawing analysis revision source report id", self.source_report_id)
        if self.supersedes_revision_id is not None:
            _required(
                "drawing analysis superseded revision id",
                self.supersedes_revision_id,
            )


@dataclass(frozen=True, slots=True)
class DrawingCustomerConfirmation:
    """Customer-originated fact that can close one customer-answerable review."""

    field: str
    value: str
    source_message_id: str
    response_id: str

    def __post_init__(self) -> None:
        for label, value in (
            ("field", self.field),
            ("value", self.value),
            ("source message id", self.source_message_id),
            ("response id", self.response_id),
        ):
            _required(f"drawing customer confirmation {label}", value)


@dataclass(frozen=True, slots=True)
class DrawingPackageSnapshot:
    """One state-revision-consistent drawing package for Agent and owner reads."""

    message_id: str
    analysis_revision_id: str | None
    analyses: tuple[DrawingAnalysisSnapshot, ...]
    decisions: tuple[DrawingReviewDecision, ...]
    pending: bool
    revision_history: tuple[DrawingAnalysisRevision, ...] = ()
    carry_forwards: tuple[DrawingReviewCarryForwardEvaluation, ...] = ()
    pending_reanalysis: DrawingReanalysisRequest | None = None
    customer_confirmations: tuple[DrawingCustomerConfirmation, ...] = ()

    def __post_init__(self) -> None:
        _required("drawing package message id", self.message_id)
        if self.analysis_revision_id is not None:
            _required("drawing package analysis revision id", self.analysis_revision_id)
        if self.analyses and self.analysis_revision_id is None and not self.pending:
            raise ValueError("complete drawing package requires an analysis revision")
        if any(decision.message_id != self.message_id for decision in self.decisions):
            raise ValueError("drawing package decisions must belong to its message")
        if any(
            decision.analysis_revision_id != self.analysis_revision_id
            for decision in self.decisions
        ):
            raise ValueError("drawing package decisions must belong to its revision")
        if (
            self.revision_history
            and self.analysis_revision_id is not None
            and self.analysis_revision_id
            not in {revision.id for revision in self.revision_history}
        ):
            raise ValueError("drawing package history must contain its active revision")
        if any(
            item.target_revision_id
            not in {revision.id for revision in self.revision_history}
            for item in self.carry_forwards
        ):
            raise ValueError("drawing carry-forward audit must belong to package history")
        if (
            self.pending_reanalysis is not None
            and self.pending_reanalysis.message_id != self.message_id
        ):
            raise ValueError("pending drawing reanalysis must belong to package message")


@dataclass(frozen=True, slots=True)
class DrawingQuoteSnapshot:
    """One revision-consistent view of the active drawing package and decisions."""

    conversation_id: str
    workspace_revision: int
    active_message_id: str | None
    active_analysis_revision_id: str | None
    attachment_sha256s: tuple[str, ...]
    analyses: tuple[DrawingAnalysisSnapshot, ...]
    decisions: tuple[DrawingReviewDecision, ...]
    pending: bool = False
    customer_confirmations: tuple[DrawingCustomerConfirmation, ...] = ()

    def __post_init__(self) -> None:
        _required("drawing quote snapshot conversation id", self.conversation_id)
        if self.workspace_revision < 0:
            raise ValueError("drawing quote snapshot revision must not be negative")
        if tuple(sorted(self.attachment_sha256s)) != self.attachment_sha256s:
            raise ValueError("drawing quote attachment hashes must be sorted")
        if any(
            len(value) != 64
            or any(char not in "0123456789abcdef" for char in value)
            for value in self.attachment_sha256s
        ):
            raise ValueError("drawing quote attachment hashes must be lowercase hexadecimal")
        if self.active_message_id is None:
            if (
                self.active_analysis_revision_id is not None
                or self.attachment_sha256s
                or self.analyses
                or self.decisions
                or self.pending
            ):
                raise ValueError("drawing quote content requires an active message")
            return
        _required("drawing quote active message id", self.active_message_id)
        if self.active_analysis_revision_id is not None:
            _required(
                "drawing quote active analysis revision id",
                self.active_analysis_revision_id,
            )
        if (self.analyses or self.decisions) and self.active_analysis_revision_id is None:
            raise ValueError("drawing quote content requires an analysis revision")
        if any(
            analysis.attachment_sha256 not in self.attachment_sha256s
            for analysis in self.analyses
        ):
            raise ValueError("drawing quote analyses must belong to the active package")
        if any(
            decision.message_id != self.active_message_id
            for decision in self.decisions
        ):
            raise ValueError("drawing quote decisions must belong to the active message")
        if any(
            decision.analysis_revision_id != self.active_analysis_revision_id
            for decision in self.decisions
        ):
            raise ValueError("drawing quote decisions must belong to the active revision")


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
    drawing_review_decisions: tuple[DrawingReviewDecision, ...] = ()
    drawing_processing: bool = False
    guided_fields: tuple[str, ...] = ()
    price_negotiation_attempts: int = 0
    dry_run: bool = True
    drawing_message_id: str | None = None
    sent_manufacturing_question_keys: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.price_negotiation_attempts < 0:
            raise ValueError("price_negotiation_attempts must not be negative")
        if any(not field.strip() for field in self.guided_fields):
            raise ValueError("guided_fields must not contain empty values")
        _validate_manufacturing_question_keys(
            self.sent_manufacturing_question_keys
        )
        attachment_ids = tuple(item.attachment_id for item in self.drawing_analyses)
        if len(set(attachment_ids)) != len(attachment_ids):
            raise ValueError("replay drawing analyses must be unique per attachment")
        decision_ids = tuple(item.id for item in self.drawing_review_decisions)
        if len(set(decision_ids)) != len(decision_ids):
            raise ValueError("replay drawing review decisions must be unique")
        if self.drawing_message_id is not None:
            _required("replay drawing message id", self.drawing_message_id)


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

    def append_and_execute_if_revision(
        self,
        events: tuple[StoredTrialEvent, ...],
        *,
        expected_revision: int,
        operation: Callable[[], None],
    ) -> bool:
        """Append a permit and execute its local side effect under one store lock."""
        ...

    def validate_and_append_if_revision(
        self,
        events: tuple[StoredTrialEvent, ...],
        *,
        expected_revision: int,
        validation: Callable[[], None],
    ) -> bool:
        """Run a read-only validation and then append under one store lock."""
        ...


def _required(name: str, value: str) -> None:
    if not value.strip():
        raise ValueError(f"{name} must not be empty")


def _lower_hex_digest(name: str, value: str) -> None:
    if len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
        raise ValueError(f"{name} must be lowercase hexadecimal")


def _validate_drawing_review_decision_fields(
    *,
    action: DrawingReviewDecisionAction,
    candidate_id: str | None,
    manual_value: str | None,
    subject_ref: str | None,
    accepted_candidates: tuple[AcceptedDrawingReviewCandidate, ...],
    note: str,
) -> None:
    for name, value in (
        ("candidate id", candidate_id),
        ("manual value", manual_value),
        ("subject ref", subject_ref),
    ):
        if value is not None:
            _required(f"drawing review {name}", value)
    if len(note) > 4_000:
        raise ValueError("drawing review decision note is too long")
    if manual_value is not None and len(manual_value) > 500:
        raise ValueError("drawing review manual value is too long")
    if subject_ref is not None and len(subject_ref) > 200:
        raise ValueError("drawing review subject ref is too long")
    if len(accepted_candidates) > MAX_ACCEPTED_DRAWING_REVIEW_CANDIDATES:
        raise ValueError("drawing review accepted candidates exceed the limit")
    accepted_ids = tuple(item.candidate_id for item in accepted_candidates)
    if len(set(accepted_ids)) != len(accepted_ids):
        raise ValueError("drawing review accepted candidates must be unique")
    if action is DrawingReviewDecisionAction.CHOOSE:
        valid = (
            candidate_id is not None
            and manual_value is None
            and subject_ref is None
            and not accepted_candidates
        )
    elif action is DrawingReviewDecisionAction.ACCEPT_CANDIDATES:
        valid = (
            candidate_id is None
            and manual_value is None
            and subject_ref is None
            and len(accepted_candidates) >= 2
        )
    elif action is DrawingReviewDecisionAction.MANUAL_VALUE:
        valid = (
            candidate_id is None
            and manual_value is not None
            and subject_ref is None
            and not accepted_candidates
        )
    elif action is DrawingReviewDecisionAction.ASSIGN_SCOPE:
        valid = (
            candidate_id is not None
            and manual_value is None
            and subject_ref is not None
            and not accepted_candidates
        )
    else:
        valid = (
            candidate_id is None
            and manual_value is None
            and subject_ref is None
            and not accepted_candidates
        )
    if not valid:
        raise ValueError(f"drawing review {action.value} fields are ambiguous")


def _aware(name: str, value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must include a timezone")


def _normalized_trace_key(value: str) -> str:
    return "".join(character for character in value.casefold() if character.isalnum())
