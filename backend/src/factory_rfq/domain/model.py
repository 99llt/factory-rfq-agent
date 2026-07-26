from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from factory_rfq.domain.process import ProductionReleaseRevocation


class ActorRole(StrEnum):
    CUSTOMER = "customer"
    STAFF = "staff"
    OWNER = "owner"
    AI = "ai"
    SYSTEM = "system"


class InquiryStatus(StrEnum):
    RECEIVED = "received"
    INFORMATION_PENDING = "information_pending"
    READY_FOR_ASSESSMENT = "ready_for_assessment"
    AUTO_QUOTE_CANDIDATE = "auto_quote_candidate"
    MANUAL_HANDLING = "manual_handling"
    QUOTE_DRAFT = "quote_draft"
    QUOTE_REVIEW_PENDING = "quote_review_pending"
    QUOTE_APPROVED = "quote_approved"
    QUOTE_SENT = "quote_sent"
    PRODUCTION_REVIEW_PENDING = "production_review_pending"
    PRODUCTION_HOLD = "production_hold"
    PRODUCTION_RELEASED = "production_released"
    PRODUCTION_RELEASE_REVOKED = "production_release_revoked"
    SIMULATED_QUOTE_PRESENTED = "simulated_quote_presented"
    SIMULATED_PRODUCTION_REVIEW_PENDING = "simulated_production_review_pending"
    SIMULATION_COMPLETED = "simulation_completed"
    SIMULATION_HOLD = "simulation_hold"


class OperatingMode(StrEnum):
    LIVE = "live"
    SIMULATION = "simulation"


class RiskLevel(StrEnum):
    UNKNOWN = "unknown"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class QuoteMode(StrEnum):
    AUTOMATIC = "automatic"
    MANUAL = "manual"


class ReviewDecision(StrEnum):
    APPROVED = "approved"
    REJECTED = "rejected"


class ReviewKind(StrEnum):
    QUOTE = "quote"
    PRODUCTION = "production"


@dataclass(frozen=True, slots=True)
class Actor:
    id: str
    role: ActorRole


@dataclass(frozen=True, slots=True)
class ArchivedAttachmentRef:
    id: str
    filename: str
    media_type: str
    size_bytes: int
    sha256: str
    storage_key: str


@dataclass(frozen=True, slots=True)
class RequirementSet:
    material: str | None = None
    quantity: int | None = None
    process: str | None = None
    tolerance: str | None = None
    requested_delivery_date: str | None = None
    part_name_or_use: str | None = None
    surface_treatment: str | None = None
    drawing_unit: str | None = None
    weight_unit: str | None = None
    thread_spec: str | None = None


@dataclass(frozen=True, slots=True)
class RiskAssessment:
    level: RiskLevel
    reasons: tuple[str, ...]
    ruleset_version: str
    inquiry_version: int
    assessed_at: datetime


@dataclass(frozen=True, slots=True)
class QuoteDraft:
    id: str
    version: int
    total_minor: int
    currency: str
    mode: QuoteMode
    pricing_rule_version: str
    based_on_inquiry_version: int
    created_at: datetime
    note: str = ""


@dataclass(frozen=True, slots=True)
class ReviewRecord:
    id: str
    kind: ReviewKind
    decision: ReviewDecision
    quote_version: int
    reviewer_id: str
    note: str
    decided_at: datetime


@dataclass(frozen=True, slots=True)
class FormalQuote:
    quote_draft: QuoteDraft
    approved_review_id: str
    approved_at: datetime


@dataclass(frozen=True, slots=True)
class CustomerAcceptance:
    quote_version: int
    evidence_ref: str
    recorded_by: str
    accepted_at: datetime


@dataclass(frozen=True, slots=True)
class ProductionRelease:
    id: str
    quote_version: int
    authorized_by: str
    released_at: datetime


@dataclass(frozen=True, slots=True)
class AuditEvent:
    id: str
    action: str
    actor_id: str
    actor_role: ActorRole
    occurred_at: datetime
    inquiry_version: int
    outcome: str = "applied"
    error_code: str | None = None


@dataclass(slots=True)
class Inquiry:
    id: str
    customer_ref: str
    source_ref: str
    initial_message: str
    status: InquiryStatus
    version: int
    created_at: datetime
    updated_at: datetime
    attachments: tuple[ArchivedAttachmentRef, ...] = ()
    requirements: RequirementSet | None = None
    missing_fields: tuple[str, ...] = ()
    risk_assessment: RiskAssessment | None = None
    quote_draft: QuoteDraft | None = None
    quote_history: list[QuoteDraft] = field(default_factory=list)
    formal_quote: FormalQuote | None = None
    formal_quote_version: int | None = None
    sent_quote_version: int | None = None
    sent_quote_delivery_ref: str | None = None
    customer_acceptance: CustomerAcceptance | None = None
    production_release: ProductionRelease | None = None
    production_release_revocations: list[ProductionReleaseRevocation] = field(default_factory=list)
    reviews: list[ReviewRecord] = field(default_factory=list)
    audit_events: list[AuditEvent] = field(default_factory=list)
    operating_mode: OperatingMode = OperatingMode.LIVE
    simulated_quote_version: int | None = None
    simulated_quote_presentation_ref: str | None = None


@dataclass(frozen=True, slots=True)
class InquiryView:
    id: str
    customer_ref: str
    source_ref: str
    initial_message: str
    status: InquiryStatus
    version: int
    created_at: datetime
    updated_at: datetime
    attachments: tuple[ArchivedAttachmentRef, ...]
    requirements: RequirementSet | None
    missing_fields: tuple[str, ...]
    risk_assessment: RiskAssessment | None
    quote_draft: QuoteDraft | None
    quote_history: tuple[QuoteDraft, ...]
    formal_quote: FormalQuote | None
    formal_quote_version: int | None
    sent_quote_version: int | None
    sent_quote_delivery_ref: str | None
    customer_acceptance: CustomerAcceptance | None
    production_release: ProductionRelease | None
    production_release_revocations: tuple[ProductionReleaseRevocation, ...]
    reviews: tuple[ReviewRecord, ...]
    audit_events: tuple[AuditEvent, ...]
    operating_mode: OperatingMode = OperatingMode.LIVE
    simulated_quote_version: int | None = None
    simulated_quote_presentation_ref: str | None = None


@dataclass(frozen=True, slots=True)
class Applied:
    inquiry: InquiryView


@dataclass(frozen=True, slots=True)
class CommandError:
    code: str
    message: str


@dataclass(frozen=True, slots=True)
class Rejected:
    error: CommandError
    inquiry: InquiryView | None
