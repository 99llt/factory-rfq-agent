from __future__ import annotations

from dataclasses import dataclass
from typing import TypeAlias

from factory_rfq.domain.model import (
    ArchivedAttachmentRef,
    OperatingMode,
    QuoteMode,
    RequirementSet,
    ReviewDecision,
)


@dataclass(frozen=True, slots=True)
class ReceiveInquiry:
    customer_ref: str
    source_ref: str
    message: str
    attachments: tuple[ArchivedAttachmentRef, ...] = ()
    operating_mode: OperatingMode = OperatingMode.LIVE


@dataclass(frozen=True, slots=True)
class AppendInquiryAttachments:
    inquiry_id: str
    attachments: tuple[ArchivedAttachmentRef, ...]

    def __post_init__(self) -> None:
        if not self.inquiry_id.strip() or not self.attachments:
            raise ValueError("Appending inquiry attachments requires an inquiry and files.")
        attachment_ids = tuple(item.id for item in self.attachments)
        if len(set(attachment_ids)) != len(attachment_ids):
            raise ValueError("Appended inquiry attachments must not be duplicated.")


@dataclass(frozen=True, slots=True)
class ConfirmRequirements:
    inquiry_id: str
    requirements: RequirementSet
    missing_fields: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AssessRisk:
    inquiry_id: str


@dataclass(frozen=True, slots=True)
class CreateQuoteDraft:
    inquiry_id: str
    total_minor: int
    currency: str
    mode: QuoteMode
    pricing_rule_version: str
    note: str = ""


@dataclass(frozen=True, slots=True)
class SubmitQuoteDraft:
    inquiry_id: str
    quote_version: int


@dataclass(frozen=True, slots=True)
class DecideQuoteReview:
    inquiry_id: str
    quote_version: int
    decision: ReviewDecision
    note: str = ""


@dataclass(frozen=True, slots=True)
class DecideProductionReview:
    inquiry_id: str
    quote_version: int
    decision: ReviewDecision
    note: str = ""


@dataclass(frozen=True, slots=True)
class RecordCustomerAcceptance:
    inquiry_id: str
    quote_version: int
    evidence_ref: str


@dataclass(frozen=True, slots=True)
class MarkFormalQuoteSent:
    inquiry_id: str
    quote_version: int
    delivery_ref: str


@dataclass(frozen=True, slots=True)
class PresentSimulatedQuote:
    inquiry_id: str
    quote_version: int
    presentation_ref: str


@dataclass(frozen=True, slots=True)
class RevokeProductionRelease:
    inquiry_id: str
    reason_code: str
    evidence_ref: str


InquiryCommand: TypeAlias = (
    ReceiveInquiry
    | AppendInquiryAttachments
    | ConfirmRequirements
    | AssessRisk
    | CreateQuoteDraft
    | SubmitQuoteDraft
    | DecideQuoteReview
    | DecideProductionReview
    | RecordCustomerAcceptance
    | MarkFormalQuoteSent
    | PresentSimulatedQuote
    | RevokeProductionRelease
)
