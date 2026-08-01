"""Stable typed contracts shared by Agent orchestration, skills, and tools."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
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
    DRAWING_CONTEXT_VALIDATED = "drawing_context_validated"
    FACTORY_TOOL_ROUTE_EVALUATED = "factory_tool_route_evaluated"
    FACTORY_TOOL_REQUESTED = "factory_tool_requested"
    FACTORY_TOOL_COMPLETED = "factory_tool_completed"
    FACTORY_TOOL_RESULT_VALIDATED = "factory_tool_result_validated"
    PLANNER_DECISION_VALIDATED = "planner_decision_validated"
    LOOP_BUDGET_EVALUATED = "loop_budget_evaluated"
    STEP_POLICY_EVALUATED = "step_policy_evaluated"
    TOOL_POLICY_EVALUATED = "tool_policy_evaluated"
    SKILL_STEP_EXECUTED = "skill_step_executed"
    STEP_VERIFIED = "step_verified"
    LOOP_COMPLETED = "loop_completed"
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


class ModelOutputTruncatedError(ModelUnavailableError):
    """Raised when the model exhausts its output budget before a complete answer."""

    def __init__(
        self,
        message: str,
        *,
        token_usage: ModelTokenUsage | None = None,
    ) -> None:
        super().__init__(message)
        self.token_usage = token_usage or ModelTokenUsage()


class ModelFormatError(AgentError):
    """Raised when a model result cannot satisfy the structured response contract."""


class RequirementField(StrEnum):
    PART_NAME_OR_USE = "part_name_or_use"
    MATERIAL = "material"
    QUANTITY = "quantity"
    PROCESS = "process"
    TOLERANCE = "tolerance"
    SURFACE_TREATMENT = "surface_treatment"
    REQUESTED_DELIVERY_DATE = "requested_delivery_date"
    DRAWING_UNIT = "drawing_unit"
    WEIGHT_UNIT = "weight_unit"
    THREAD_SPEC = "thread_spec"


REQUIRED_INTAKE_FIELDS: tuple[RequirementField, ...] = (
    RequirementField.PART_NAME_OR_USE,
    RequirementField.MATERIAL,
    RequirementField.QUANTITY,
    RequirementField.TOLERANCE,
    RequirementField.SURFACE_TREATMENT,
    RequirementField.REQUESTED_DELIVERY_DATE,
)


class ConversationRole(StrEnum):
    CUSTOMER = "customer"
    ASSISTANT = "assistant"


class ConversationAction(StrEnum):
    REPLY = "reply"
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


class ConversationContextStage(StrEnum):
    PRE_RFQ = "pre_rfq"
    RFQ_DISCOVERY = "rfq_discovery"
    QUOTE_PRESENTED = "quote_presented"


class ModelMode(StrEnum):
    STANDARD = "standard"
    THINKING = "thinking"
    NOT_CALLED = "not_called"


class SendPolicyDisposition(StrEnum):
    AUTO_SEND = "auto_send"
    HUMAN_APPROVAL_REQUIRED = "human_approval_required"
    SUPPRESSED = "suppressed"


class PlannedSkillName(StrEnum):
    """Closed capability set that the model may place in an Agent plan."""

    PROCESS_ASSESSMENT = "process_assessment"
    QUOTE_READINESS = "quote_readiness"
    DELIVERY_ASSESSMENT = "delivery_assessment"
    QUALITY_ASSESSMENT = "quality_assessment"
    RESPONSE_COMPOSITION = "response_composition"


class PolicyDisposition(StrEnum):
    ALLOW = "allow"
    REQUIRE_OWNER = "require_owner"
    DENY = "deny"
    STOP_BUDGET = "stop_budget"


class VerificationDisposition(StrEnum):
    ACCEPT = "accept"
    HANDOFF = "handoff"


class AgentLoopStopReason(StrEnum):
    COMPLETED = "completed"
    POLICY_DENIED = "policy_denied"
    BUDGET_EXHAUSTED = "budget_exhausted"
    TOOL_FAILED = "tool_failed"
    VERIFICATION_FAILED = "verification_failed"
    SKILL_FAILED = "skill_failed"


@dataclass(frozen=True, slots=True)
class AgentLoopBudget:
    """Hard cost proxy limits for one run; Tool and Skill counts are separate."""

    max_skill_steps: int = 5
    max_tool_calls: int = 3
    max_model_calls: int = 2
    max_total_tokens: int = 10_000
    max_duration_ms: int = 45_000

    def __post_init__(self) -> None:
        if any(
            value < 1
            for value in (
                self.max_skill_steps,
                self.max_tool_calls,
                self.max_model_calls,
                self.max_total_tokens,
                self.max_duration_ms,
            )
        ):
            raise ValueError("Every Agent Loop budget limit must be positive.")


@dataclass(frozen=True, slots=True)
class AgentLoopUsage:
    skill_steps: int = 0
    tool_calls: int = 0
    model_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    duration_ms: int = 0

    def __post_init__(self) -> None:
        if any(
            value < 0
            for value in (
                self.skill_steps,
                self.tool_calls,
                self.model_calls,
                self.input_tokens,
                self.output_tokens,
                self.duration_ms,
            )
        ):
            raise ValueError("Agent Loop usage must not be negative.")

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


class FactoryQueryKind(StrEnum):
    """Closed set of read-only factory queries an Agent may request."""

    MATERIAL = "material"
    MATERIAL_PRICE = "material_price"
    MACHINE = "machine"
    PROCESS_CAPABILITY = "process_capability"
    QUALITY_BOUNDARY = "quality_boundary"
    KNOWLEDGE = "knowledge"
    COST = "cost"
    CAPACITY = "capacity"
    DELIVERY = "delivery"
    AUTO_QUOTE_READINESS = "auto_quote_readiness"


class FactoryDataStatus(StrEnum):
    AVAILABLE = "available"
    NOT_FOUND = "not_found"
    AMBIGUOUS = "ambiguous"
    UNAVAILABLE = "unavailable"
    STALE = "stale"
    REFUSED = "refused"
    FAILED = "failed"


_REFERENCE_QUERY_KINDS = frozenset(
    {
        FactoryQueryKind.MATERIAL,
        FactoryQueryKind.MATERIAL_PRICE,
        FactoryQueryKind.MACHINE,
        FactoryQueryKind.PROCESS_CAPABILITY,
        FactoryQueryKind.QUALITY_BOUNDARY,
    }
)
_SERVICE_QUERY_KINDS = frozenset(
    {
        FactoryQueryKind.COST,
        FactoryQueryKind.CAPACITY,
        FactoryQueryKind.DELIVERY,
    }
)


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
    cache_hit_input_tokens: int = 0
    cache_miss_input_tokens: int = 0

    def __post_init__(self) -> None:
        if min(
            self.input_tokens,
            self.output_tokens,
            self.cache_hit_input_tokens,
            self.cache_miss_input_tokens,
        ) < 0:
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
    evidence_ref: str | None = None

    def __post_init__(self) -> None:
        if not self.value.strip():
            raise ValueError("Candidate requirement value must not be empty.")
        if not self.source_message_id.strip():
            raise ValueError("Candidate requirement source must not be empty.")
        if self.evidence_ref is not None and not self.evidence_ref.strip():
            raise ValueError("Candidate requirement evidence ref must not be empty.")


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
class DrawingFactCandidate:
    """Small bounded drawing candidate; raw OCR and file bytes never cross this seam."""

    kind: str
    value: str
    requirement_field: RequirementField | None
    confidence: float
    evidence_ref: str
    requires_owner_confirmation: bool = True
    subject_ref: str | None = None
    subject_label: str | None = None

    def __post_init__(self) -> None:
        if not self.kind.strip() or not self.value.strip() or not self.evidence_ref.strip():
            raise ValueError("Drawing fact candidates require kind, value, and evidence.")
        if not 0 <= self.confidence <= 1:
            raise ValueError("Drawing fact confidence must be between zero and one.")
        if self.subject_ref is not None and not self.subject_ref.strip():
            raise ValueError("Drawing fact subject reference must not be empty.")
        if self.subject_label is not None and not self.subject_label.strip():
            raise ValueError("Drawing fact subject label must not be empty.")


@dataclass(frozen=True, slots=True)
class DrawingAnalysisContext:
    attachment_id: str
    attachment_sha256: str
    disposition: str
    facts: tuple[DrawingFactCandidate, ...]
    blocker_codes: tuple[str, ...]
    parser_version: str
    source_message_id: str | None = None
    applied_decision_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.attachment_id.strip() or not self.disposition.strip():
            raise ValueError("Drawing analysis context requires identity and disposition.")
        if len(self.attachment_sha256) != 64 or any(
            char not in "0123456789abcdef" for char in self.attachment_sha256
        ):
            raise ValueError("Drawing analysis context sha256 must be lowercase hexadecimal.")
        if not self.parser_version.strip():
            raise ValueError("Drawing analysis context parser version must not be empty.")
        if any(not code.strip() for code in self.blocker_codes):
            raise ValueError("Drawing analysis blocker codes must not be empty.")
        if self.source_message_id is not None and not self.source_message_id.strip():
            raise ValueError("Drawing analysis source message id must not be empty.")
        if any(not item.strip() for item in self.applied_decision_ids):
            raise ValueError("Drawing analysis decision ids must not be empty.")
        if len(set(self.applied_decision_ids)) != len(self.applied_decision_ids):
            raise ValueError("Drawing analysis decision ids must be unique.")

    @property
    def requires_owner_review(self) -> bool:
        return (
            self.disposition != "analyzed"
            or bool(self.blocker_codes)
            or any(fact.requires_owner_confirmation for fact in self.facts)
        )


@dataclass(frozen=True, slots=True)
class DrawingCustomerResponse:
    """Safe customer wording plus the fields that wording asks them to supply."""

    text: str
    clarification_fields: tuple[RequirementField, ...] = ()

    def __post_init__(self) -> None:
        if not self.text.strip():
            raise ValueError("Drawing customer response text must not be empty.")
        if len(set(self.clarification_fields)) != len(self.clarification_fields):
            raise ValueError("Drawing clarification fields must not contain duplicates.")


@dataclass(frozen=True, slots=True)
class ManufacturingCustomerQuestion:
    key: str
    text: str
    affected_field: str | None = None
    suggested_value: str | None = None
    source_review_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.key.strip() or not self.text.strip():
            raise ValueError("Manufacturing customer question identity must not be empty.")
        if self.affected_field is not None and not self.affected_field.strip():
            raise ValueError("Manufacturing customer question field must not be empty.")
        if self.suggested_value is not None and not self.suggested_value.strip():
            raise ValueError("Manufacturing suggested value must not be empty.")
        if self.suggested_value is not None and self.affected_field is None:
            raise ValueError("Manufacturing suggested value requires an affected field.")
        if any(not value.strip() for value in self.source_review_ids):
            raise ValueError("Manufacturing source review ids must not be empty.")


@dataclass(frozen=True, slots=True)
class ManufacturingAnalysisContext:
    """Bounded business conclusions; full drawing facts stay outside chat context."""

    analysis_id: str
    quote_status: str
    core_conclusions: tuple[str, ...]
    process_route: tuple[str, ...]
    cost_drivers: tuple[str, ...]
    risks: tuple[str, ...]
    missing_inputs: tuple[str, ...]
    customer_questions: tuple[str, ...]
    internal_reviews: tuple[str, ...]
    recommended_reply: str
    customer_question_contexts: tuple[ManufacturingCustomerQuestion, ...] = ()


@dataclass(frozen=True, slots=True)
class PresentedQuoteContext:
    quote_version: int
    total_minor: int
    currency: str

    def __post_init__(self) -> None:
        if self.quote_version < 1:
            raise ValueError("Presented quote version must be positive.")
        if self.total_minor < 0:
            raise ValueError("Presented quote total must not be negative.")
        if not self.currency.strip():
            raise ValueError("Presented quote currency must not be empty.")


@dataclass(frozen=True, slots=True)
class ConversationBusinessContext:
    stage: ConversationContextStage = ConversationContextStage.PRE_RFQ
    recent_message_count: int = 0
    known_requirement_count: int = 0
    drawing_fact_count: int = 0
    drawing_present: bool = False
    presented_quote: PresentedQuoteContext | None = None

    def __post_init__(self) -> None:
        if min(
            self.recent_message_count,
            self.known_requirement_count,
            self.drawing_fact_count,
        ) < 0:
            raise ValueError("Conversation business-context counts must not be negative.")
        if (
            self.stage is ConversationContextStage.QUOTE_PRESENTED
        ) != (self.presented_quote is not None):
            raise ValueError(
                "Quote-presented conversation context must match its quote snapshot."
            )

    @property
    def has_rfq_context(self) -> bool:
        return self.stage is not ConversationContextStage.PRE_RFQ

    @property
    def has_presented_quote(self) -> bool:
        return self.presented_quote is not None


@dataclass(frozen=True, slots=True)
class ConversationTurn:
    """One untrusted customer turn presented at the Conversation Agent seam."""

    run_id: str
    inquiry_id: str
    message_id: str
    message_text: str
    inquiry_version: int = 1
    history: tuple[ConversationMessage, ...] = ()
    candidates: tuple[CandidateRequirement, ...] = ()
    clarification_attempts: tuple[ClarificationAttempt, ...] = ()
    risk_signals: tuple[ConversationRiskSignal, ...] = ()
    price_negotiation_attempts: int = 0
    negotiation_details: NegotiationDetails = NegotiationDetails()
    drawing_analyses: tuple[DrawingAnalysisContext, ...] = ()
    drawing_processing: bool = False
    manufacturing_analysis: ManufacturingAnalysisContext | None = None
    sent_manufacturing_question_keys: tuple[str, ...] = ()
    presented_quote: PresentedQuoteContext | None = None

    def __post_init__(self) -> None:
        for label, value in (
            ("run id", self.run_id),
            ("inquiry id", self.inquiry_id),
            ("message id", self.message_id),
            ("message text", self.message_text),
        ):
            if not value.strip():
                raise ValueError(f"Conversation {label} must not be empty.")
        if self.inquiry_version < 1:
            raise ValueError("Conversation inquiry version must be positive.")
        if self.price_negotiation_attempts < 0:
            raise ValueError("Price-negotiation attempts must not be negative.")
        if any(not value.strip() for value in self.sent_manufacturing_question_keys):
            raise ValueError("Sent manufacturing question keys must not be empty.")
        attachment_ids = tuple(item.attachment_id for item in self.drawing_analyses)
        if len(set(attachment_ids)) != len(attachment_ids):
            raise ValueError("Conversation drawing analyses must be unique per attachment.")


def conversation_business_context(turn: ConversationTurn) -> ConversationBusinessContext:
    """Classify business state without treating ordinary chat history as RFQ evidence."""

    drawing_fact_count = sum(len(analysis.facts) for analysis in turn.drawing_analyses)
    drawing_present = turn.drawing_processing or bool(turn.drawing_analyses)
    if turn.presented_quote is not None:
        stage = ConversationContextStage.QUOTE_PRESENTED
    elif turn.candidates or drawing_present:
        stage = ConversationContextStage.RFQ_DISCOVERY
    else:
        stage = ConversationContextStage.PRE_RFQ
    return ConversationBusinessContext(
        stage=stage,
        recent_message_count=len(turn.history),
        known_requirement_count=len(turn.candidates),
        drawing_fact_count=drawing_fact_count,
        drawing_present=drawing_present,
        presented_quote=turn.presented_quote,
    )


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
    format_repair: bool = False
    max_output_tokens: int | None = None
    drawing_facts: tuple[DrawingFactCandidate, ...] = ()
    drawing_fact_overflow_count: int = 0
    manufacturing_analysis: ManufacturingAnalysisContext | None = None
    business_context: ConversationBusinessContext = ConversationBusinessContext()

    def __post_init__(self) -> None:
        if self.format_repair and self.thinking:
            raise ValueError("Format repair must not enable hidden-reasoning mode.")
        if self.max_output_tokens is not None and self.max_output_tokens < 1:
            raise ValueError("Model output-token allowance must be positive.")
        if len(self.drawing_facts) > 24:
            raise ValueError("Model drawing context exceeds the bounded fact budget.")
        if any(fact.requires_owner_confirmation for fact in self.drawing_facts):
            raise ValueError("Unconfirmed drawing facts must not enter the model request.")
        if self.drawing_fact_overflow_count < 0:
            raise ValueError("Model drawing fact overflow count must not be negative.")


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
class ConversationSkillAttempt:
    """One typed model completion presented to a pure conversation skill."""

    request: ConversationModelRequest
    completion: ConversationModelCompletion


@dataclass(frozen=True, slots=True)
class PlannedSkillStep:
    step_id: str
    skill: PlannedSkillName
    reason_codes: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.step_id.strip():
            raise ValueError("Planned Agent step id must not be empty.")
        if not isinstance(self.skill, PlannedSkillName):
            raise TypeError("Planned Agent step skill must be a PlannedSkillName.")
        if not self.reason_codes or any(not item.strip() for item in self.reason_codes):
            raise ValueError("Planned Agent steps must have non-empty reason codes.")


@dataclass(frozen=True, slots=True)
class PlannerDecision:
    """A model proposal over high-level Skills, never raw tool or command names."""

    planner_version: str
    steps: tuple[PlannedSkillStep, ...]
    reason_codes: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.planner_version.strip():
            raise ValueError("Planner version must not be empty.")
        if not self.steps:
            raise ValueError("Planner decision must contain at least one step.")
        if len(self.steps) > len(PlannedSkillName):
            raise ValueError("Planner decision exceeds the closed Skill set.")
        step_ids = tuple(step.step_id for step in self.steps)
        skills = tuple(step.skill for step in self.steps)
        if len(set(step_ids)) != len(step_ids):
            raise ValueError("Planner step ids must be unique.")
        if len(set(skills)) != len(skills):
            raise ValueError("Planner cannot repeat a Skill in one bounded plan.")
        if skills[-1] is not PlannedSkillName.RESPONSE_COMPOSITION:
            raise ValueError("Response composition must be the final planned Skill.")
        if not self.reason_codes or any(not item.strip() for item in self.reason_codes):
            raise ValueError("Planner decision must have non-empty reason codes.")


_SAFE_RESPONSE_PLAN = PlannerDecision(
    planner_version="rfq-planner-v1",
    steps=(
        PlannedSkillStep(
            step_id="step-1",
            skill=PlannedSkillName.RESPONSE_COMPOSITION,
            reason_codes=("safe_response_fallback",),
        ),
    ),
    reason_codes=("safe_response_fallback",),
)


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
    planner_decision: PlannerDecision = _SAFE_RESPONSE_PLAN
    verified_requirement_fields: tuple[RequirementField, ...] = ()


@dataclass(frozen=True, slots=True)
class FactoryRoutingRequest:
    inquiry_id: str
    inquiry_version: int
    message_id: str
    message_text: str
    candidates: tuple[CandidateRequirement, ...]
    conflicts: tuple[RequirementConflict, ...]
    risk_signals: tuple[ConversationRiskSignal, ...]
    as_of: datetime

    def __post_init__(self) -> None:
        _validate_factory_request_identity(self.inquiry_id, self.inquiry_version)
        if not self.message_id.strip() or not self.message_text.strip():
            raise ValueError("Factory routing message identity and text must not be empty.")
        _validate_factory_as_of(self.as_of)


@dataclass(frozen=True, slots=True)
class ReferenceLookupRequest:
    inquiry_id: str
    inquiry_version: int
    kind: FactoryQueryKind
    lookup_key: str
    as_of: datetime

    def __post_init__(self) -> None:
        _validate_factory_request_identity(self.inquiry_id, self.inquiry_version)
        if self.kind not in _REFERENCE_QUERY_KINDS:
            raise ValueError("Reference lookup kind must select structured factory data.")
        if not self.lookup_key.strip():
            raise ValueError("Reference lookup key must not be empty.")
        _validate_factory_as_of(self.as_of)


@dataclass(frozen=True, slots=True)
class KnowledgeLookupRequest:
    inquiry_id: str
    inquiry_version: int
    question: str

    def __post_init__(self) -> None:
        _validate_factory_request_identity(self.inquiry_id, self.inquiry_version)
        if not self.question.strip():
            raise ValueError("Knowledge question must not be empty.")


@dataclass(frozen=True, slots=True)
class ServiceAvailabilityRequest:
    inquiry_id: str
    inquiry_version: int
    kind: FactoryQueryKind
    as_of: datetime

    def __post_init__(self) -> None:
        _validate_factory_request_identity(self.inquiry_id, self.inquiry_version)
        if self.kind not in _SERVICE_QUERY_KINDS:
            raise ValueError("Service availability kind must be cost, capacity, or delivery.")
        _validate_factory_as_of(self.as_of)


@dataclass(frozen=True, slots=True)
class AutoQuoteReadinessRequest:
    inquiry_id: str
    inquiry_version: int
    material_code: str
    quantity: int
    process: str
    tolerance_mm: Decimal
    estimated_machine_minutes: int
    inspection_level: str
    feature_codes: frozenset[str]
    requires_certificate: bool
    as_of: datetime

    def __post_init__(self) -> None:
        _validate_factory_request_identity(self.inquiry_id, self.inquiry_version)
        if not self.material_code.strip() or not self.process.strip():
            raise ValueError("Auto-quote material and process must not be empty.")
        if self.quantity < 1:
            raise ValueError("Auto-quote quantity must be positive.")
        if self.tolerance_mm <= 0:
            raise ValueError("Auto-quote tolerance must be positive.")
        if self.estimated_machine_minutes < 0:
            raise ValueError("Estimated machine minutes must not be negative.")
        if not self.inspection_level.strip():
            raise ValueError("Inspection level must not be empty.")
        if any(not item.strip() for item in self.feature_codes):
            raise ValueError("Feature codes must not contain empty values.")
        _validate_factory_as_of(self.as_of)


FactoryInquiryRequest: TypeAlias = (
    ReferenceLookupRequest
    | KnowledgeLookupRequest
    | ServiceAvailabilityRequest
    | AutoQuoteReadinessRequest
)


@dataclass(frozen=True, slots=True)
class SkillPolicyCheck:
    turn: ConversationTurn
    step: PlannedSkillStep
    budget: AgentLoopBudget
    usage: AgentLoopUsage


@dataclass(frozen=True, slots=True)
class ToolPolicyCheck:
    turn: ConversationTurn
    step: PlannedSkillStep
    request: FactoryInquiryRequest
    budget: AgentLoopBudget
    usage: AgentLoopUsage


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    disposition: PolicyDisposition
    reason_codes: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.reason_codes or any(not item.strip() for item in self.reason_codes):
            raise ValueError("Policy decisions must have non-empty reason codes.")


@dataclass(frozen=True, slots=True)
class FactoryInquiryResult:
    """Compact, privacy-safe result returned by a read-only factory tool."""

    inquiry_id: str
    inquiry_version: int
    query_kind: FactoryQueryKind
    status: FactoryDataStatus
    reason_codes: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    record_count: int = 0
    answer: str | None = None
    auto_quote_allowed: bool | None = None
    blocker_codes: tuple[str, ...] = ()
    versions: tuple[tuple[str, str], ...] = ()
    truncated: bool = False

    def __post_init__(self) -> None:
        _validate_factory_request_identity(self.inquiry_id, self.inquiry_version)
        if not isinstance(self.query_kind, FactoryQueryKind):
            raise TypeError("Factory result query kind must be a FactoryQueryKind.")
        if not isinstance(self.status, FactoryDataStatus):
            raise TypeError("Factory result status must be a FactoryDataStatus.")
        if self.record_count < 0:
            raise ValueError("Factory result record count must not be negative.")
        if any(not item.strip() for item in self.reason_codes):
            raise ValueError("Factory result reason codes must not be empty.")
        if any(not item.strip() for item in self.evidence_refs):
            raise ValueError("Factory result evidence references must not be empty.")
        if any(not item.strip() for item in self.blocker_codes):
            raise ValueError("Factory result blocker codes must not be empty.")
        if any(not name.strip() or not value.strip() for name, value in self.versions):
            raise ValueError("Factory result versions must have non-empty names and values.")
        if self.answer is not None:
            if self.query_kind is not FactoryQueryKind.KNOWLEDGE:
                raise ValueError("Only a knowledge result may contain an answer.")
            if not self.answer.strip():
                raise ValueError("Knowledge answer must not be empty.")
        if (
            self.auto_quote_allowed is not None
            and self.query_kind is not FactoryQueryKind.AUTO_QUOTE_READINESS
        ):
            raise ValueError("Only an auto-quote readiness result may allow auto quote.")


@dataclass(frozen=True, slots=True)
class AgentSkillContext:
    """Minimal, immutable context presented to one pure planned Skill."""

    turn: ConversationTurn
    intake_decision: ConversationSkillDecision
    step: PlannedSkillStep
    previous_results: tuple[AgentStepResult, ...]
    tool_request: FactoryInquiryRequest | None = None
    tool_result: FactoryInquiryResult | None = None

    def __post_init__(self) -> None:
        if self.tool_result is not None and self.tool_request is None:
            raise ValueError("A Skill cannot receive an unrequested Tool result.")

    @property
    def known_fields(self) -> frozenset[RequirementField]:
        candidates = (*self.turn.candidates, *self.intake_decision.candidate_requirements)
        return frozenset(
            candidate.field
            for candidate in candidates
            if candidate.value.strip().casefold() not in {"unknown", "不知道", "不清楚"}
        )

    @property
    def conflict_fields(self) -> frozenset[RequirementField]:
        return frozenset(conflict.field for conflict in self.intake_decision.conflicts)

    @property
    def requirements_complete(self) -> bool:
        return all(
            field in self.known_fields and field not in self.conflict_fields
            for field in REQUIRED_INTAKE_FIELDS
        )


@dataclass(frozen=True, slots=True)
class AgentStepResult:
    step_id: str
    skill: PlannedSkillName
    reason_codes: tuple[str, ...]
    human_review_required: bool = False
    evidence_refs: tuple[str, ...] = ()
    recommended_action: ConversationAction | None = None
    response_text: str | None = None

    def __post_init__(self) -> None:
        if not self.step_id.strip():
            raise ValueError("Agent step result id must not be empty.")
        if not self.reason_codes or any(not item.strip() for item in self.reason_codes):
            raise ValueError("Agent step results must have non-empty reason codes.")
        if any(not item.strip() for item in self.evidence_refs):
            raise ValueError("Agent step evidence references must not be empty.")
        if self.skill is not PlannedSkillName.RESPONSE_COMPOSITION and (
            self.recommended_action is not None or self.response_text is not None
        ):
            raise ValueError("Only the response Skill may recommend a customer response.")
        if self.response_text is not None and not self.response_text.strip():
            raise ValueError("Agent step response text must not be empty.")


@dataclass(frozen=True, slots=True)
class AgentLoopRequest:
    turn: ConversationTurn
    intake_decision: ConversationSkillDecision
    model_calls: int
    model_usage: ModelTokenUsage = ModelTokenUsage()
    factory_requests: tuple[FactoryInquiryRequest, ...] = ()

    def __post_init__(self) -> None:
        if self.model_calls < 0:
            raise ValueError("Agent Loop model-call usage must not be negative.")
        if any(
            request.inquiry_id != self.turn.inquiry_id
            or request.inquiry_version != self.turn.inquiry_version
            for request in self.factory_requests
        ):
            raise ValueError("Agent Loop Tool requests must match their inquiry context.")


@dataclass(frozen=True, slots=True)
class PlanPolicyCheck:
    request: AgentLoopRequest
    budget: AgentLoopBudget
    usage: AgentLoopUsage


AgentPolicyCheck: TypeAlias = PlanPolicyCheck | SkillPolicyCheck | ToolPolicyCheck


@dataclass(frozen=True, slots=True)
class AgentLoopOutcome:
    stop_reason: AgentLoopStopReason
    results: tuple[AgentStepResult, ...]
    usage: AgentLoopUsage
    action: ConversationAction
    response_text: str | None
    reason_codes: tuple[str, ...]
    human_review_required: bool

    def __post_init__(self) -> None:
        if not self.reason_codes or any(not item.strip() for item in self.reason_codes):
            raise ValueError("Agent Loop outcome must have non-empty reason codes.")
        if self.response_text is not None and not self.response_text.strip():
            raise ValueError("Agent Loop response text must not be empty.")


@dataclass(frozen=True, slots=True)
class ToolVerificationCheck:
    turn: ConversationTurn
    step: PlannedSkillStep
    request: FactoryInquiryRequest
    result: FactoryInquiryResult


@dataclass(frozen=True, slots=True)
class StepVerificationCheck:
    turn: ConversationTurn
    step: PlannedSkillStep
    result: AgentStepResult
    available_evidence_refs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if any(not item.strip() for item in self.available_evidence_refs):
            raise ValueError("Available verification evidence references must not be empty.")


AgentVerificationCheck: TypeAlias = ToolVerificationCheck | StepVerificationCheck


@dataclass(frozen=True, slots=True)
class VerificationDecision:
    disposition: VerificationDisposition
    reason_codes: tuple[str, ...]
    human_review_required: bool = False

    def __post_init__(self) -> None:
        if not self.reason_codes or any(not item.strip() for item in self.reason_codes):
            raise ValueError("Verification decisions must have non-empty reason codes.")


def factory_query_kind(request: FactoryInquiryRequest) -> FactoryQueryKind:
    if isinstance(request, KnowledgeLookupRequest):
        return FactoryQueryKind.KNOWLEDGE
    if isinstance(request, ReferenceLookupRequest | ServiceAvailabilityRequest):
        return request.kind
    return FactoryQueryKind.AUTO_QUOTE_READINESS


_FACTORY_QUERY_OWNER = {
    FactoryQueryKind.MATERIAL: PlannedSkillName.PROCESS_ASSESSMENT,
    FactoryQueryKind.MACHINE: PlannedSkillName.PROCESS_ASSESSMENT,
    FactoryQueryKind.PROCESS_CAPABILITY: PlannedSkillName.PROCESS_ASSESSMENT,
    FactoryQueryKind.QUALITY_BOUNDARY: PlannedSkillName.QUALITY_ASSESSMENT,
    FactoryQueryKind.CAPACITY: PlannedSkillName.DELIVERY_ASSESSMENT,
    FactoryQueryKind.DELIVERY: PlannedSkillName.DELIVERY_ASSESSMENT,
    FactoryQueryKind.MATERIAL_PRICE: PlannedSkillName.QUOTE_READINESS,
    FactoryQueryKind.COST: PlannedSkillName.QUOTE_READINESS,
    FactoryQueryKind.AUTO_QUOTE_READINESS: PlannedSkillName.QUOTE_READINESS,
    FactoryQueryKind.KNOWLEDGE: PlannedSkillName.RESPONSE_COMPOSITION,
}


def factory_request_owner_skill(request: FactoryInquiryRequest) -> PlannedSkillName:
    """Return the only Skill allowed to own one typed, read-only Tool request."""

    return _FACTORY_QUERY_OWNER[factory_query_kind(request)]


def factory_result_validation_error(
    request: FactoryInquiryRequest,
    result: FactoryInquiryResult,
) -> str | None:
    """Validate the shared read-only Tool contract at every execution seam."""

    if (
        result.inquiry_id != request.inquiry_id
        or result.inquiry_version != request.inquiry_version
    ):
        return "factory_tool_context_mismatch"
    if result.query_kind is not factory_query_kind(request):
        return "factory_tool_query_mismatch"
    if result.status is FactoryDataStatus.AVAILABLE:
        if result.record_count < 1:
            return "factory_tool_record_count_invalid"
        if not result.evidence_refs:
            return "factory_tool_evidence_missing"
        if result.query_kind is FactoryQueryKind.KNOWLEDGE and result.answer is None:
            return "factory_tool_answer_missing"
    if result.status is FactoryDataStatus.AMBIGUOUS and result.record_count < 2:
        return "factory_tool_record_count_invalid"
    if result.status is FactoryDataStatus.STALE and result.record_count < 1:
        return "factory_tool_record_count_invalid"
    if result.status in {FactoryDataStatus.AMBIGUOUS, FactoryDataStatus.STALE} and not (
        result.evidence_refs
    ):
        return "factory_tool_evidence_missing"
    if result.status is FactoryDataStatus.NOT_FOUND and result.record_count != 0:
        return "factory_tool_record_count_invalid"
    if result.query_kind is FactoryQueryKind.AUTO_QUOTE_READINESS:
        if result.auto_quote_allowed is None:
            return "auto_quote_decision_missing"
        if result.auto_quote_allowed:
            required_versions = {
                "factory_catalog",
                "cost_rules",
                "capacity_snapshot",
                "quality_rules",
            }
            if result.status is not FactoryDataStatus.AVAILABLE:
                return "auto_quote_available_status_required"
            if result.blocker_codes:
                return "auto_quote_blockers_inconsistent"
            if result.truncated:
                return "auto_quote_evidence_truncated"
            if {name for name, _ in result.versions} != required_versions:
                return "auto_quote_versions_incomplete"
    return None


def _validate_factory_request_identity(inquiry_id: str, inquiry_version: int) -> None:
    if not inquiry_id.strip():
        raise ValueError("Factory inquiry id must not be empty.")
    if inquiry_version < 1:
        raise ValueError("Factory inquiry version must be positive.")


def _validate_factory_as_of(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Factory query time must include a timezone.")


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
    customer_confirmed_fields: tuple[RequirementField, ...] = ()

    def __post_init__(self) -> None:
        if len(set(self.customer_confirmed_fields)) != len(
            self.customer_confirmed_fields
        ):
            raise ValueError("Customer-confirmed fields must not contain duplicates.")
        candidate_fields = {
            candidate.field for candidate in self.candidate_requirements
        }
        if any(
            field not in candidate_fields for field in self.customer_confirmed_fields
        ):
            raise ValueError(
                "Customer-confirmed fields must identify candidate requirements."
            )
        conflict_fields = {conflict.field for conflict in self.conflicts}
        if any(
            field in conflict_fields for field in self.customer_confirmed_fields
        ):
            raise ValueError(
                "Conflicting requirements must not be marked customer-confirmed."
            )


class InquiryContextReader(Protocol):
    def load(self, inquiry_id: str) -> InquiryContext: ...


class AgentSkill(Protocol):
    @property
    def skill_id(self) -> str: ...

    def evaluate(self, context: InquiryContext) -> SkillDecision: ...


class AgentTraceObserver(Protocol):
    def record(self, event: AgentTraceEvent) -> None: ...


class AgentNodeRecorder(Protocol):
    def record(
        self,
        node: AgentNodeName,
        *,
        status: AgentNodeStatus = AgentNodeStatus.SUCCEEDED,
        duration_ms: int = 0,
        input_facts: TraceFacts = (),
        output_facts: TraceFacts = (),
        evidence_refs: tuple[str, ...] = (),
        error_code: str | None = None,
    ) -> None: ...


class ConversationModel(Protocol):
    @property
    def model_id(self) -> str: ...

    def input_token_upper_bound(self, request: ConversationModelRequest) -> int: ...

    def complete(self, request: ConversationModelRequest) -> ConversationModelCompletion: ...


class ConversationSkill(Protocol):
    @property
    def skill_id(self) -> str: ...

    @property
    def prompt_version(self) -> str: ...

    def evaluate(self, attempt: ConversationSkillAttempt) -> ConversationSkillDecision: ...

    def merge_review(
        self,
        first: ConversationSkillDecision,
        review: ConversationSkillDecision,
    ) -> ConversationSkillDecision: ...

    def merge_evidence_candidates(
        self,
        decision: ConversationSkillDecision,
        evidence_candidates: tuple[CandidateRequirement, ...],
    ) -> ConversationSkillDecision: ...

    def verified_requirements(
        self,
        decision: ConversationSkillDecision,
    ) -> tuple[CandidateRequirement, ...]: ...


class DrawingHandoffResponseComposer(Protocol):
    """Composition-root seam for drawing progress/review response planning."""

    def __call__(
        self,
        request: ConversationModelRequest,
        decision: ConversationSkillDecision,
        drawing_analyses: tuple[DrawingAnalysisContext, ...] = (),
    ) -> DrawingCustomerResponse: ...


class PlannedAgentSkill(Protocol):
    @property
    def skill_name(self) -> PlannedSkillName: ...

    @property
    def skill_id(self) -> str: ...

    def execute(self, context: AgentSkillContext) -> AgentStepResult: ...


class AgentPolicyGate(Protocol):
    @property
    def policy_version(self) -> str: ...

    def authorize(self, check: AgentPolicyCheck) -> PolicyDecision: ...


class AgentStepVerifier(Protocol):
    @property
    def verifier_version(self) -> str: ...

    def verify(self, check: AgentVerificationCheck) -> VerificationDecision: ...


class AgentExecutionPlanCompiler(Protocol):
    @property
    def compiler_version(self) -> str: ...

    def compile(
        self,
        model_plan: PlannerDecision,
        factory_requests: tuple[FactoryInquiryRequest, ...],
    ) -> PlannerDecision: ...


class AgentPlanningLoop(Protocol):
    @property
    def loop_version(self) -> str: ...

    @property
    def budget(self) -> AgentLoopBudget: ...

    def run(
        self,
        request: AgentLoopRequest,
        *,
        recorder: AgentNodeRecorder | None = None,
    ) -> AgentLoopOutcome: ...


class FactoryInquiryTool(Protocol):
    @property
    def tool_id(self) -> str: ...

    def execute(self, request: FactoryInquiryRequest) -> FactoryInquiryResult: ...


class FactoryInquiryRoutingSkill(Protocol):
    @property
    def skill_id(self) -> str: ...

    def plan(self, request: FactoryRoutingRequest) -> FactoryInquiryRequest | None: ...

    def plan_many(
        self, request: FactoryRoutingRequest
    ) -> tuple[FactoryInquiryRequest, ...]: ...

    def apply(
        self,
        decision: ConversationSkillDecision,
        result: FactoryInquiryResult,
    ) -> ConversationSkillDecision: ...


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
