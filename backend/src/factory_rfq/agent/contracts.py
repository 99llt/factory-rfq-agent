"""Stable typed contracts shared by Agent orchestration, skills, and tools."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, Protocol, TypeAlias


class AgentTriggerKind(StrEnum):
    INQUIRY_RECEIVED = "inquiry_received"
    INQUIRY_CHANGED = "inquiry_changed"


class AgentAction(StrEnum):
    REQUEST_INFORMATION = "request_information"
    HANDOFF_TO_HUMAN = "handoff_to_human"
    SUPERSEDED = "superseded"


class AgentNodeName(StrEnum):
    """Stable, low-cardinality names for one observable Agent decision path."""

    TRIGGER_RECEIVED = "trigger_received"
    ROUTE_SELECTED = "route_selected"
    CONTEXT_LOADED = "context_loaded"
    CONTEXT_IDENTITY_VALIDATED = "context_identity_validated"
    CONTEXT_VERSION_VALIDATED = "context_version_validated"
    SKILL_EVALUATED = "skill_evaluated"
    OUTCOME_PRODUCED = "outcome_produced"
    CUSTOMER_MESSAGE_RECEIVED = "customer_message_received"
    INPUT_RISK_EVALUATED = "input_risk_evaluated"
    MODEL_INPUT_MINIMIZED = "model_input_minimized"
    MODEL_REQUESTED = "model_requested"
    MODEL_COMPLETED = "model_completed"
    MODEL_RESPONSE_VALIDATED = "model_response_validated"
    SEND_POLICY_EVALUATED = "send_policy_evaluated"
    CONVERSATION_OUTCOME_PRODUCED = "conversation_outcome_produced"


class AgentNodeStatus(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SUPERSEDED = "superseded"


SkillAction: TypeAlias = Literal[
    AgentAction.REQUEST_INFORMATION,
    AgentAction.HANDOFF_TO_HUMAN,
]
_SKILL_ACTIONS = frozenset(
    {AgentAction.REQUEST_INFORMATION, AgentAction.HANDOFF_TO_HUMAN}
)


class AgentError(RuntimeError):
    """Base error exposed by the Agent application contract."""


class AgentRoutingError(AgentError):
    """Raised when the configured trigger-to-skill routes are invalid."""


class AgentContextMismatchError(AgentError):
    """Raised when a tool returns evidence for a different inquiry."""


class ModelUnavailableError(AgentError):
    """Raised when the configured language-model adapter cannot return a result."""


class ModelFormatError(AgentError):
    """Raised when a model result cannot satisfy the structured response contract."""


class RequirementField(StrEnum):
    PART_NAME_OR_USE = "part_name_or_use"
    MATERIAL = "material"
    QUANTITY = "quantity"
    TOLERANCE = "tolerance"
    SURFACE_TREATMENT = "surface_treatment"
    REQUESTED_DELIVERY_DATE = "requested_delivery_date"


class ConversationRole(StrEnum):
    CUSTOMER = "customer"
    ASSISTANT = "assistant"


class ConversationAction(StrEnum):
    ASK_INFORMATION = "ask_information"
    HANDOFF = "handoff"
    NO_REPLY = "no_reply"
    CLOSE_SESSION = "close_session"


class ConversationRiskSignal(StrEnum):
    ABUSE = "abuse"
    SPAM = "spam"
    PROMPT_INJECTION = "prompt_injection"
    PRICE_NEGOTIATION = "price_negotiation"
    HIGH_PRECISION = "high_precision"
    URGENT_DELIVERY = "urgent_delivery"


class CustomerIntent(StrEnum):
    INQUIRY_INFORMATION = "inquiry_information"
    QUOTE_ACCEPTANCE = "quote_acceptance"
    PRICE_NEGOTIATION = "price_negotiation"
    QUOTE_REJECTION = "quote_rejection"
    UNRELATED = "unrelated"
    ABUSE = "abuse"


class ModelMode(StrEnum):
    STANDARD = "standard"
    THINKING = "thinking"
    NOT_CALLED = "not_called"


class SendPolicyDisposition(StrEnum):
    AUTO_SEND = "auto_send"
    HUMAN_APPROVAL_REQUIRED = "human_approval_required"
    SUPPRESSED = "suppressed"


@dataclass(frozen=True, slots=True)
class AgentTrigger:
    trigger_id: str
    kind: AgentTriggerKind
    inquiry_id: str
    inquiry_version: int

    def __post_init__(self) -> None:
        if not isinstance(self.kind, AgentTriggerKind):
            raise TypeError("Agent trigger kind must be an AgentTriggerKind.")
        if not self.trigger_id.strip():
            raise ValueError("Agent trigger id must not be empty.")
        if not self.inquiry_id.strip():
            raise ValueError("Agent inquiry id must not be empty.")
        if self.inquiry_version < 1:
            raise ValueError("Agent inquiry version must be positive.")


@dataclass(frozen=True, slots=True)
class InquiryContext:
    inquiry_id: str
    inquiry_version: int
    missing_fields: tuple[str, ...]
    manual_reason_codes: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.inquiry_id.strip():
            raise ValueError("Inquiry context id must not be empty.")
        if self.inquiry_version < 1:
            raise ValueError("Inquiry context version must be positive.")
        if any(not item.strip() for item in self.missing_fields):
            raise ValueError("Missing requirement field names must not be empty.")
        if any(not item.strip() for item in self.manual_reason_codes):
            raise ValueError("Manual reason codes must not be empty.")


@dataclass(frozen=True, slots=True)
class SkillDecision:
    action: SkillAction
    reason_codes: tuple[str, ...]
    required_fields: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.action not in _SKILL_ACTIONS:
            raise ValueError("Skill decision cannot use an orchestration-only action.")
        if not self.reason_codes or any(not item.strip() for item in self.reason_codes):
            raise ValueError("A skill decision must have non-empty reason codes.")
        if any(not item.strip() for item in self.required_fields):
            raise ValueError("Required field names must not be empty.")
        if self.action is AgentAction.REQUEST_INFORMATION and not self.required_fields:
            raise ValueError("Request-information decisions must name required fields.")
        if self.action is AgentAction.HANDOFF_TO_HUMAN and self.required_fields:
            raise ValueError("Human-handoff decisions cannot request requirement fields.")


@dataclass(frozen=True, slots=True)
class AgentOutcome:
    trigger_id: str
    inquiry_id: str
    inquiry_version: int
    skill_id: str
    action: AgentAction
    reason_codes: tuple[str, ...]
    required_fields: tuple[str, ...] = ()


TraceFacts: TypeAlias = tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class AgentTraceEvent:
    """Privacy-safe observation emitted at a stable Agent orchestration seam.

    Facts intentionally contain compact derived values, never raw customer messages,
    attachment contents, credentials, or authoritative inquiry snapshots.
    """

    trigger_id: str
    inquiry_id: str
    sequence: int
    node: AgentNodeName
    status: AgentNodeStatus
    duration_ms: int
    input_facts: TraceFacts = ()
    output_facts: TraceFacts = ()
    evidence_refs: tuple[str, ...] = ()
    error_code: str | None = None

    def __post_init__(self) -> None:
        if self.sequence < 1:
            raise ValueError("Agent trace sequence must be positive.")
        if self.duration_ms < 0:
            raise ValueError("Agent trace duration must not be negative.")
        for name, value in (*self.input_facts, *self.output_facts):
            if not name.strip() or not value.strip():
                raise ValueError("Agent trace facts must have non-empty names and values.")
        if any(not item.strip() for item in self.evidence_refs):
            raise ValueError("Agent trace evidence references must not be empty.")
        if self.status is AgentNodeStatus.FAILED and not self.error_code:
            raise ValueError("Failed Agent trace nodes must include an error code.")
        if self.status is not AgentNodeStatus.FAILED and self.error_code is not None:
            raise ValueError("Only failed Agent trace nodes can include an error code.")


@dataclass(frozen=True, slots=True)
class ModelTokenUsage:
    input_tokens: int = 0
    output_tokens: int = 0

    def __post_init__(self) -> None:
        if self.input_tokens < 0 or self.output_tokens < 0:
            raise ValueError("Model token counts must not be negative.")

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


@dataclass(frozen=True, slots=True)
class ConversationMessage:
    message_id: str
    role: ConversationRole
    text: str

    def __post_init__(self) -> None:
        if not self.message_id.strip():
            raise ValueError("Conversation message id must not be empty.")
        if not self.text.strip():
            raise ValueError("Conversation message text must not be empty.")


@dataclass(frozen=True, slots=True)
class CandidateRequirement:
    field: RequirementField
    value: str
    source_message_id: str

    def __post_init__(self) -> None:
        if not self.value.strip():
            raise ValueError("Candidate requirement value must not be empty.")
        if not self.source_message_id.strip():
            raise ValueError("Candidate requirement source must not be empty.")


@dataclass(frozen=True, slots=True)
class ClarificationAttempt:
    field: RequirementField
    attempts: int

    def __post_init__(self) -> None:
        if self.attempts < 0:
            raise ValueError("Clarification attempts must not be negative.")


@dataclass(frozen=True, slots=True)
class RequirementConflict:
    field: RequirementField
    values: tuple[str, ...]

    def __post_init__(self) -> None:
        if len(self.values) < 2 or len(set(self.values)) < 2:
            raise ValueError("A requirement conflict must retain at least two values.")


@dataclass(frozen=True, slots=True)
class NegotiationDetails:
    target_budget: str | None = None
    quantity: str | None = None
    adjustable_conditions: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.target_budget is not None and not self.target_budget.strip():
            raise ValueError("Target budget cannot be an empty string.")
        if self.quantity is not None and not self.quantity.strip():
            raise ValueError("Negotiation quantity cannot be an empty string.")
        if any(not item.strip() for item in self.adjustable_conditions):
            raise ValueError("Adjustable negotiation conditions must not be empty.")


@dataclass(frozen=True, slots=True)
class ConversationTurn:
    """One untrusted customer turn presented at the Conversation Agent seam."""

    run_id: str
    inquiry_id: str
    message_id: str
    message_text: str
    history: tuple[ConversationMessage, ...] = ()
    candidates: tuple[CandidateRequirement, ...] = ()
    clarification_attempts: tuple[ClarificationAttempt, ...] = ()
    risk_signals: tuple[ConversationRiskSignal, ...] = ()
    price_negotiation_attempts: int = 0
    negotiation_details: NegotiationDetails = NegotiationDetails()

    def __post_init__(self) -> None:
        for label, value in (
            ("run id", self.run_id),
            ("inquiry id", self.inquiry_id),
            ("message id", self.message_id),
            ("message text", self.message_text),
        ):
            if not value.strip():
                raise ValueError(f"Conversation {label} must not be empty.")
        if self.price_negotiation_attempts < 0:
            raise ValueError("Price-negotiation attempts must not be negative.")


@dataclass(frozen=True, slots=True)
class ConversationModelRequest:
    message_id: str
    message_text: str
    recent_messages: tuple[ConversationMessage, ...]
    candidates: tuple[CandidateRequirement, ...]
    missing_fields: tuple[RequirementField, ...]
    clarification_attempts: tuple[ClarificationAttempt, ...]
    price_negotiation_attempts: int = 0
    negotiation_details: NegotiationDetails = NegotiationDetails()
    required_intent: CustomerIntent | None = None
    thinking: bool = False


@dataclass(frozen=True, slots=True)
class ConversationModelCompletion:
    model_id: str
    content: str
    token_usage: ModelTokenUsage = ModelTokenUsage()
    degraded_mode: bool = False

    def __post_init__(self) -> None:
        if not self.model_id.strip():
            raise ValueError("Conversation model id must not be empty.")
        if not self.content.strip():
            raise ValueError("Conversation model content must not be empty.")


@dataclass(frozen=True, slots=True)
class ConversationSkillDecision:
    action: ConversationAction
    customer_intent: CustomerIntent
    candidate_requirements: tuple[CandidateRequirement, ...]
    conflicts: tuple[RequirementConflict, ...]
    negotiation_details: NegotiationDetails
    questions: tuple[str, ...]
    draft_response: str | None
    reason_codes: tuple[str, ...]
    model_id: str
    token_usage: ModelTokenUsage
    model_mode: ModelMode
    model_call_count: int
    format_retry_used: bool = False
    model_error_code: str | None = None
    validation_error_code: str | None = None
    degraded_mode: bool = False
    thinking_review_used: bool = False


@dataclass(frozen=True, slots=True)
class ConversationOutcome:
    run_id: str
    inquiry_id: str
    message_id: str
    action: ConversationAction
    customer_intent: CustomerIntent
    candidate_requirements: tuple[CandidateRequirement, ...]
    conflicts: tuple[RequirementConflict, ...]
    negotiation_details: NegotiationDetails
    questions: tuple[str, ...]
    draft_response: str | None
    reason_codes: tuple[str, ...]
    send_policy: SendPolicyDisposition
    model_id: str
    model_mode: ModelMode
    token_usage: ModelTokenUsage
    prompt_version: str
    skill_version: str
    policy_version: str
    model_call_count: int
    format_retry_used: bool = False
    degraded_mode: bool = False
    thinking_review_used: bool = False


class InquiryContextReader(Protocol):
    def load(self, inquiry_id: str) -> InquiryContext: ...


class AgentSkill(Protocol):
    @property
    def skill_id(self) -> str: ...

    def evaluate(self, context: InquiryContext) -> SkillDecision: ...


class AgentTraceObserver(Protocol):
    def record(self, event: AgentTraceEvent) -> None: ...


class ConversationModel(Protocol):
    @property
    def model_id(self) -> str: ...

    def complete(self, request: ConversationModelRequest) -> ConversationModelCompletion: ...


class ConversationSkill(Protocol):
    @property
    def skill_id(self) -> str: ...

    @property
    def prompt_version(self) -> str: ...

    @property
    def model_id(self) -> str: ...

    def evaluate(self, request: ConversationModelRequest) -> ConversationSkillDecision: ...


class AgentApplication(Protocol):
    def handle(
        self,
        trigger: AgentTrigger,
        *,
        observer: AgentTraceObserver | None = None,
    ) -> AgentOutcome: ...


class ConversationApplication(Protocol):
    def handle(
        self,
        turn: ConversationTurn,
        *,
        observer: AgentTraceObserver | None = None,
    ) -> ConversationOutcome: ...
