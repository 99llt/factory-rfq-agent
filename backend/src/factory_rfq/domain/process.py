from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum


class ProcessTransitionError(ValueError):
    pass


class RequirementRevisionStatus(StrEnum):
    DRAFT = "draft"
    CONFIRMED = "confirmed"
    SUPERSEDED = "superseded"


class AttachmentProcessingStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    UNSUPPORTED = "unsupported"


class ManualWorkItemStatus(StrEnum):
    OPEN = "open"
    IN_PROGRESS = "in_progress"
    WAITING_FOR_CUSTOMER = "waiting_for_customer"
    RESOLVED = "resolved"
    CANCELLED = "cancelled"


class QuoteLineStatus(StrEnum):
    CALCULATED = "calculated"
    EXCLUDED = "excluded"


class PricingRunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    BLOCKED = "blocked"
    FAILED = "failed"


class DeliveryAttemptStatus(StrEnum):
    QUEUED = "queued"
    SENDING = "sending"
    DELIVERED = "delivered"
    FAILED = "failed"


class CustomerDecisionKind(StrEnum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    CHANGE_REQUESTED = "change_requested"
    COUNTER_OFFERED = "counter_offered"


class ProductionHandoffStatus(StrEnum):
    QUEUED = "queued"
    SENDING = "sending"
    ACKNOWLEDGED = "acknowledged"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class RequirementFact:
    name: str
    value: str | int
    evidence_ref: str


@dataclass(frozen=True, slots=True)
class RequirementRevision:
    id: str
    inquiry_id: str
    revision_no: int
    based_on_inquiry_version: int
    status: RequirementRevisionStatus
    facts: tuple[RequirementFact, ...]
    unknown_fields: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    created_at: datetime
    updated_at: datetime
    version: int
    confirmed_at: datetime | None = None
    confirmed_by: str | None = None

    @classmethod
    def draft(
        cls,
        *,
        id: str,
        inquiry_id: str,
        revision_no: int,
        based_on_inquiry_version: int,
        facts: tuple[RequirementFact, ...],
        unknown_fields: tuple[str, ...],
        evidence_refs: tuple[str, ...],
        created_at: datetime,
    ) -> RequirementRevision:
        return cls(
            id=id,
            inquiry_id=inquiry_id,
            revision_no=revision_no,
            based_on_inquiry_version=based_on_inquiry_version,
            status=RequirementRevisionStatus.DRAFT,
            facts=facts,
            unknown_fields=unknown_fields,
            evidence_refs=evidence_refs,
            created_at=created_at,
            updated_at=created_at,
            version=1,
        )

    def confirm(
        self,
        *,
        confirmed_by: str,
        evidence_ref: str,
        at: datetime,
    ) -> RequirementRevision:
        if self.status != RequirementRevisionStatus.DRAFT:
            raise ProcessTransitionError("Only a draft requirement revision can be confirmed.")
        return replace(
            self,
            status=RequirementRevisionStatus.CONFIRMED,
            evidence_refs=(*self.evidence_refs, evidence_ref),
            updated_at=at,
            confirmed_at=at,
            confirmed_by=confirmed_by,
            version=self.version + 1,
        )


@dataclass(frozen=True, slots=True)
class AttachmentProcessingAttempt:
    id: str
    inquiry_id: str
    attachment_id: str
    attachment_sha256: str
    attempt_no: int
    based_on_requirement_revision: int
    processor: str
    processor_version: str
    status: AttachmentProcessingStatus
    evidence_refs: tuple[str, ...]
    created_at: datetime
    updated_at: datetime
    version: int
    previous_attempt_id: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    result_ref: str | None = None
    error_code: str | None = None

    @classmethod
    def queued(
        cls,
        *,
        id: str,
        inquiry_id: str,
        attachment_id: str,
        attachment_sha256: str,
        attempt_no: int,
        based_on_requirement_revision: int,
        processor: str,
        processor_version: str,
        evidence_refs: tuple[str, ...],
        created_at: datetime,
        previous_attempt_id: str | None = None,
    ) -> AttachmentProcessingAttempt:
        return cls(
            id=id,
            inquiry_id=inquiry_id,
            attachment_id=attachment_id,
            attachment_sha256=attachment_sha256,
            attempt_no=attempt_no,
            based_on_requirement_revision=based_on_requirement_revision,
            processor=processor,
            processor_version=processor_version,
            status=AttachmentProcessingStatus.QUEUED,
            evidence_refs=evidence_refs,
            created_at=created_at,
            updated_at=created_at,
            version=1,
            previous_attempt_id=previous_attempt_id,
        )

    def start(self, *, at: datetime) -> AttachmentProcessingAttempt:
        if self.status != AttachmentProcessingStatus.QUEUED:
            raise ProcessTransitionError("Only a queued attachment attempt can start.")
        return replace(
            self,
            status=AttachmentProcessingStatus.RUNNING,
            started_at=at,
            updated_at=at,
            version=self.version + 1,
        )

    def succeed(
        self,
        *,
        result_ref: str,
        evidence_ref: str,
        at: datetime,
    ) -> AttachmentProcessingAttempt:
        if self.status != AttachmentProcessingStatus.RUNNING:
            raise ProcessTransitionError("Only a running attachment attempt can succeed.")
        return replace(
            self,
            status=AttachmentProcessingStatus.SUCCEEDED,
            result_ref=result_ref,
            evidence_refs=(*self.evidence_refs, evidence_ref),
            finished_at=at,
            updated_at=at,
            version=self.version + 1,
        )

    def fail(
        self,
        *,
        error_code: str,
        evidence_ref: str,
        at: datetime,
    ) -> AttachmentProcessingAttempt:
        if self.status != AttachmentProcessingStatus.RUNNING:
            raise ProcessTransitionError("Only a running attachment attempt can fail.")
        return replace(
            self,
            status=AttachmentProcessingStatus.FAILED,
            error_code=error_code,
            evidence_refs=(*self.evidence_refs, evidence_ref),
            finished_at=at,
            updated_at=at,
            version=self.version + 1,
        )

    def mark_unsupported(
        self,
        *,
        evidence_ref: str,
        at: datetime,
    ) -> AttachmentProcessingAttempt:
        if self.status not in {
            AttachmentProcessingStatus.QUEUED,
            AttachmentProcessingStatus.RUNNING,
        }:
            raise ProcessTransitionError("Only an active attachment attempt can be unsupported.")
        return replace(
            self,
            status=AttachmentProcessingStatus.UNSUPPORTED,
            evidence_refs=(*self.evidence_refs, evidence_ref),
            finished_at=at,
            updated_at=at,
            version=self.version + 1,
        )

    def retry(
        self,
        *,
        id: str,
        processor_version: str,
        evidence_ref: str,
        at: datetime,
    ) -> AttachmentProcessingAttempt:
        if self.status not in {
            AttachmentProcessingStatus.FAILED,
            AttachmentProcessingStatus.UNSUPPORTED,
        }:
            raise ProcessTransitionError("Only a failed attachment attempt can be retried.")
        return AttachmentProcessingAttempt.queued(
            id=id,
            inquiry_id=self.inquiry_id,
            attachment_id=self.attachment_id,
            attachment_sha256=self.attachment_sha256,
            attempt_no=self.attempt_no + 1,
            based_on_requirement_revision=self.based_on_requirement_revision,
            processor=self.processor,
            processor_version=processor_version,
            evidence_refs=(*self.evidence_refs, evidence_ref),
            created_at=at,
            previous_attempt_id=self.id,
        )


@dataclass(frozen=True, slots=True)
class ManualWorkItem:
    id: str
    inquiry_id: str
    based_on_requirement_revision: int
    status: ManualWorkItemStatus
    reason_codes: tuple[str, ...]
    evidence_refs: tuple[str, ...]
    created_at: datetime
    updated_at: datetime
    due_at: datetime | None
    version: int
    assignee_id: str | None = None
    resolution: str | None = None
    resolved_at: datetime | None = None

    @classmethod
    def open(
        cls,
        *,
        id: str,
        inquiry_id: str,
        based_on_requirement_revision: int,
        reason_codes: tuple[str, ...],
        evidence_refs: tuple[str, ...],
        created_at: datetime,
        due_at: datetime | None,
    ) -> ManualWorkItem:
        return cls(
            id=id,
            inquiry_id=inquiry_id,
            based_on_requirement_revision=based_on_requirement_revision,
            status=ManualWorkItemStatus.OPEN,
            reason_codes=reason_codes,
            evidence_refs=evidence_refs,
            created_at=created_at,
            updated_at=created_at,
            due_at=due_at,
            version=1,
        )

    def assign(self, *, assignee_id: str, at: datetime) -> ManualWorkItem:
        if self.status != ManualWorkItemStatus.OPEN:
            raise ProcessTransitionError("Only an open manual work item can be assigned.")
        return replace(
            self,
            status=ManualWorkItemStatus.IN_PROGRESS,
            assignee_id=assignee_id,
            updated_at=at,
            version=self.version + 1,
        )

    def wait_for_customer(self, *, evidence_ref: str, at: datetime) -> ManualWorkItem:
        if self.status != ManualWorkItemStatus.IN_PROGRESS:
            raise ProcessTransitionError("Only active manual work can wait for a customer.")
        return replace(
            self,
            status=ManualWorkItemStatus.WAITING_FOR_CUSTOMER,
            evidence_refs=(*self.evidence_refs, evidence_ref),
            updated_at=at,
            version=self.version + 1,
        )

    def resolve(
        self,
        *,
        resolution: str,
        evidence_ref: str,
        at: datetime,
    ) -> ManualWorkItem:
        if self.status not in {
            ManualWorkItemStatus.IN_PROGRESS,
            ManualWorkItemStatus.WAITING_FOR_CUSTOMER,
        }:
            raise ProcessTransitionError("Only active manual work can be resolved.")
        return replace(
            self,
            status=ManualWorkItemStatus.RESOLVED,
            resolution=resolution,
            evidence_refs=(*self.evidence_refs, evidence_ref),
            resolved_at=at,
            updated_at=at,
            version=self.version + 1,
        )

    def cancel(self, *, evidence_ref: str, at: datetime) -> ManualWorkItem:
        if self.status in {
            ManualWorkItemStatus.RESOLVED,
            ManualWorkItemStatus.CANCELLED,
        }:
            raise ProcessTransitionError("Completed manual work cannot be cancelled.")
        return replace(
            self,
            status=ManualWorkItemStatus.CANCELLED,
            evidence_refs=(*self.evidence_refs, evidence_ref),
            updated_at=at,
            version=self.version + 1,
        )


@dataclass(frozen=True, slots=True)
class QuoteLine:
    id: str
    inquiry_item_ref: str
    description: str
    status: QuoteLineStatus
    quantity: int
    unit_price_minor: int
    subtotal_minor: int
    currency: str
    based_on_requirement_revision: int
    pricing_rule_version: str
    evidence_refs: tuple[str, ...]
    calculated_at: datetime
    version: int

    @classmethod
    def calculated(
        cls,
        *,
        id: str,
        inquiry_item_ref: str,
        description: str,
        quantity: int,
        unit_price_minor: int,
        currency: str,
        based_on_requirement_revision: int,
        pricing_rule_version: str,
        evidence_refs: tuple[str, ...],
        calculated_at: datetime,
    ) -> QuoteLine:
        if quantity <= 0 or unit_price_minor < 0:
            raise ValueError("Quote line quantity must be positive and price non-negative.")
        return cls(
            id=id,
            inquiry_item_ref=inquiry_item_ref,
            description=description,
            status=QuoteLineStatus.CALCULATED,
            quantity=quantity,
            unit_price_minor=unit_price_minor,
            subtotal_minor=quantity * unit_price_minor,
            currency=currency,
            based_on_requirement_revision=based_on_requirement_revision,
            pricing_rule_version=pricing_rule_version,
            evidence_refs=evidence_refs,
            calculated_at=calculated_at,
            version=1,
        )


@dataclass(frozen=True, slots=True)
class PricingRun:
    id: str
    inquiry_id: str
    attempt_no: int
    based_on_requirement_revision: int
    factory_catalog_version: str
    cost_rule_version: str
    capacity_rule_version: str
    quality_rule_version: str
    currency: str
    status: PricingRunStatus
    evidence_refs: tuple[str, ...]
    created_at: datetime
    updated_at: datetime
    version: int
    previous_run_id: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    lines: tuple[QuoteLine, ...] = ()
    total_minor: int | None = None
    blocker_codes: tuple[str, ...] = ()
    error_code: str | None = None

    @classmethod
    def queued(
        cls,
        *,
        id: str,
        inquiry_id: str,
        attempt_no: int,
        based_on_requirement_revision: int,
        factory_catalog_version: str,
        cost_rule_version: str,
        capacity_rule_version: str,
        quality_rule_version: str,
        currency: str,
        evidence_refs: tuple[str, ...],
        created_at: datetime,
        previous_run_id: str | None = None,
    ) -> PricingRun:
        return cls(
            id=id,
            inquiry_id=inquiry_id,
            attempt_no=attempt_no,
            based_on_requirement_revision=based_on_requirement_revision,
            factory_catalog_version=factory_catalog_version,
            cost_rule_version=cost_rule_version,
            capacity_rule_version=capacity_rule_version,
            quality_rule_version=quality_rule_version,
            currency=currency,
            status=PricingRunStatus.QUEUED,
            evidence_refs=evidence_refs,
            created_at=created_at,
            updated_at=created_at,
            version=1,
            previous_run_id=previous_run_id,
        )

    def start(self, *, at: datetime) -> PricingRun:
        if self.status != PricingRunStatus.QUEUED:
            raise ProcessTransitionError("Only a queued pricing run can start.")
        return replace(
            self,
            status=PricingRunStatus.RUNNING,
            started_at=at,
            updated_at=at,
            version=self.version + 1,
        )

    def succeed(
        self,
        *,
        lines: tuple[QuoteLine, ...],
        evidence_ref: str,
        at: datetime,
    ) -> PricingRun:
        if self.status != PricingRunStatus.RUNNING:
            raise ProcessTransitionError("Only a running pricing run can succeed.")
        if not lines or any(line.currency != self.currency for line in lines):
            raise ValueError("A pricing result needs lines in the run currency.")
        return replace(
            self,
            status=PricingRunStatus.SUCCEEDED,
            lines=lines,
            total_minor=sum(line.subtotal_minor for line in lines),
            evidence_refs=(*self.evidence_refs, evidence_ref),
            finished_at=at,
            updated_at=at,
            version=self.version + 1,
        )

    def block(
        self,
        *,
        blocker_codes: tuple[str, ...],
        evidence_ref: str,
        at: datetime,
    ) -> PricingRun:
        if self.status not in {PricingRunStatus.QUEUED, PricingRunStatus.RUNNING}:
            raise ProcessTransitionError("Only an active pricing run can be blocked.")
        return replace(
            self,
            status=PricingRunStatus.BLOCKED,
            blocker_codes=blocker_codes,
            evidence_refs=(*self.evidence_refs, evidence_ref),
            finished_at=at,
            updated_at=at,
            version=self.version + 1,
        )

    def fail(self, *, error_code: str, evidence_ref: str, at: datetime) -> PricingRun:
        if self.status != PricingRunStatus.RUNNING:
            raise ProcessTransitionError("Only a running pricing run can fail.")
        return replace(
            self,
            status=PricingRunStatus.FAILED,
            error_code=error_code,
            evidence_refs=(*self.evidence_refs, evidence_ref),
            finished_at=at,
            updated_at=at,
            version=self.version + 1,
        )

    def retry(self, *, id: str, evidence_ref: str, at: datetime) -> PricingRun:
        if self.status not in {PricingRunStatus.BLOCKED, PricingRunStatus.FAILED}:
            raise ProcessTransitionError("Only an unsuccessful pricing run can be retried.")
        return PricingRun.queued(
            id=id,
            inquiry_id=self.inquiry_id,
            attempt_no=self.attempt_no + 1,
            based_on_requirement_revision=self.based_on_requirement_revision,
            factory_catalog_version=self.factory_catalog_version,
            cost_rule_version=self.cost_rule_version,
            capacity_rule_version=self.capacity_rule_version,
            quality_rule_version=self.quality_rule_version,
            currency=self.currency,
            evidence_refs=(*self.evidence_refs, evidence_ref),
            created_at=at,
            previous_run_id=self.id,
        )


@dataclass(frozen=True, slots=True)
class DeliveryAttempt:
    id: str
    inquiry_id: str
    quote_version: int
    attempt_no: int
    channel: str
    recipient_ref: str
    status: DeliveryAttemptStatus
    evidence_refs: tuple[str, ...]
    created_at: datetime
    updated_at: datetime
    version: int
    previous_attempt_id: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    delivery_ref: str | None = None
    error_code: str | None = None

    @classmethod
    def queued(
        cls,
        *,
        id: str,
        inquiry_id: str,
        quote_version: int,
        attempt_no: int,
        channel: str,
        recipient_ref: str,
        evidence_refs: tuple[str, ...],
        created_at: datetime,
        previous_attempt_id: str | None = None,
    ) -> DeliveryAttempt:
        if quote_version < 1 or attempt_no < 1:
            raise ValueError("Delivery quote version and attempt number must be positive.")
        return cls(
            id=id,
            inquiry_id=inquiry_id,
            quote_version=quote_version,
            attempt_no=attempt_no,
            channel=channel,
            recipient_ref=recipient_ref,
            status=DeliveryAttemptStatus.QUEUED,
            evidence_refs=evidence_refs,
            created_at=created_at,
            updated_at=created_at,
            version=1,
            previous_attempt_id=previous_attempt_id,
        )

    def start(self, *, at: datetime) -> DeliveryAttempt:
        if self.status != DeliveryAttemptStatus.QUEUED:
            raise ProcessTransitionError("Only a queued delivery attempt can start.")
        return replace(
            self,
            status=DeliveryAttemptStatus.SENDING,
            started_at=at,
            updated_at=at,
            version=self.version + 1,
        )

    def deliver(
        self,
        *,
        delivery_ref: str,
        evidence_ref: str,
        at: datetime,
    ) -> DeliveryAttempt:
        if self.status != DeliveryAttemptStatus.SENDING:
            raise ProcessTransitionError("Only a sending delivery attempt can succeed.")
        return replace(
            self,
            status=DeliveryAttemptStatus.DELIVERED,
            delivery_ref=delivery_ref,
            evidence_refs=(*self.evidence_refs, evidence_ref),
            finished_at=at,
            updated_at=at,
            version=self.version + 1,
        )

    def fail(
        self,
        *,
        error_code: str,
        evidence_ref: str,
        at: datetime,
    ) -> DeliveryAttempt:
        if self.status != DeliveryAttemptStatus.SENDING:
            raise ProcessTransitionError("Only a sending delivery attempt can fail.")
        return replace(
            self,
            status=DeliveryAttemptStatus.FAILED,
            error_code=error_code,
            evidence_refs=(*self.evidence_refs, evidence_ref),
            finished_at=at,
            updated_at=at,
            version=self.version + 1,
        )

    def retry(self, *, id: str, evidence_ref: str, at: datetime) -> DeliveryAttempt:
        if self.status != DeliveryAttemptStatus.FAILED:
            raise ProcessTransitionError("Only a failed delivery attempt can be retried.")
        return DeliveryAttempt.queued(
            id=id,
            inquiry_id=self.inquiry_id,
            quote_version=self.quote_version,
            attempt_no=self.attempt_no + 1,
            channel=self.channel,
            recipient_ref=self.recipient_ref,
            evidence_refs=(*self.evidence_refs, evidence_ref),
            created_at=at,
            previous_attempt_id=self.id,
        )


@dataclass(frozen=True, slots=True)
class CustomerDecision:
    id: str
    inquiry_id: str
    quote_version: int
    kind: CustomerDecisionKind
    customer_id: str
    evidence_ref: str
    note: str
    recorded_at: datetime

    @classmethod
    def record(
        cls,
        *,
        id: str,
        inquiry_id: str,
        quote_version: int,
        kind: CustomerDecisionKind,
        customer_id: str,
        evidence_ref: str,
        note: str,
        recorded_at: datetime,
    ) -> CustomerDecision:
        if quote_version < 1 or not evidence_ref.strip():
            raise ValueError("Customer decisions require a quote version and evidence.")
        return cls(
            id=id,
            inquiry_id=inquiry_id,
            quote_version=quote_version,
            kind=kind,
            customer_id=customer_id,
            evidence_ref=evidence_ref,
            note=note,
            recorded_at=recorded_at,
        )


@dataclass(frozen=True, slots=True)
class ProductionReleaseRevocation:
    id: str
    inquiry_id: str
    production_release_id: str
    quote_version: int
    revoked_by: str
    reason_code: str
    evidence_ref: str
    revoked_at: datetime

    @classmethod
    def record(
        cls,
        *,
        id: str,
        inquiry_id: str,
        production_release_id: str,
        quote_version: int,
        revoked_by: str,
        reason_code: str,
        evidence_ref: str,
        revoked_at: datetime,
    ) -> ProductionReleaseRevocation:
        if quote_version < 1 or not reason_code.strip() or not evidence_ref.strip():
            raise ValueError("A production release revocation requires reason and evidence.")
        return cls(
            id=id,
            inquiry_id=inquiry_id,
            production_release_id=production_release_id,
            quote_version=quote_version,
            revoked_by=revoked_by,
            reason_code=reason_code,
            evidence_ref=evidence_ref,
            revoked_at=revoked_at,
        )


@dataclass(frozen=True, slots=True)
class ProductionHandoff:
    id: str
    inquiry_id: str
    production_release_id: str
    quote_version: int
    requirement_revision: int
    attachment_ids: tuple[str, ...]
    destination: str
    status: ProductionHandoffStatus
    evidence_refs: tuple[str, ...]
    created_at: datetime
    updated_at: datetime
    version: int
    started_at: datetime | None = None
    finished_at: datetime | None = None
    downstream_ref: str | None = None
    error_code: str | None = None

    @classmethod
    def queued(
        cls,
        *,
        id: str,
        inquiry_id: str,
        production_release_id: str,
        quote_version: int,
        requirement_revision: int,
        attachment_ids: tuple[str, ...],
        destination: str,
        evidence_refs: tuple[str, ...],
        created_at: datetime,
    ) -> ProductionHandoff:
        if quote_version < 1 or requirement_revision < 1:
            raise ValueError("Production handoff versions must be positive.")
        return cls(
            id=id,
            inquiry_id=inquiry_id,
            production_release_id=production_release_id,
            quote_version=quote_version,
            requirement_revision=requirement_revision,
            attachment_ids=attachment_ids,
            destination=destination,
            status=ProductionHandoffStatus.QUEUED,
            evidence_refs=evidence_refs,
            created_at=created_at,
            updated_at=created_at,
            version=1,
        )

    def start(self, *, at: datetime) -> ProductionHandoff:
        if self.status != ProductionHandoffStatus.QUEUED:
            raise ProcessTransitionError("Only a queued production handoff can start.")
        return replace(
            self,
            status=ProductionHandoffStatus.SENDING,
            started_at=at,
            updated_at=at,
            version=self.version + 1,
        )

    def acknowledge(
        self,
        *,
        downstream_ref: str,
        evidence_ref: str,
        at: datetime,
    ) -> ProductionHandoff:
        if self.status != ProductionHandoffStatus.SENDING:
            raise ProcessTransitionError("Only a sending production handoff can be acknowledged.")
        return replace(
            self,
            status=ProductionHandoffStatus.ACKNOWLEDGED,
            downstream_ref=downstream_ref,
            evidence_refs=(*self.evidence_refs, evidence_ref),
            finished_at=at,
            updated_at=at,
            version=self.version + 1,
        )

    def fail(
        self,
        *,
        error_code: str,
        evidence_ref: str,
        at: datetime,
    ) -> ProductionHandoff:
        if self.status != ProductionHandoffStatus.SENDING:
            raise ProcessTransitionError("Only a sending production handoff can fail.")
        return replace(
            self,
            status=ProductionHandoffStatus.FAILED,
            error_code=error_code,
            evidence_refs=(*self.evidence_refs, evidence_ref),
            finished_at=at,
            updated_at=at,
            version=self.version + 1,
        )

    def cancel(self, *, evidence_ref: str, at: datetime) -> ProductionHandoff:
        if self.status not in {
            ProductionHandoffStatus.QUEUED,
            ProductionHandoffStatus.FAILED,
        }:
            raise ProcessTransitionError("Only an inactive handoff can be cancelled.")
        return replace(
            self,
            status=ProductionHandoffStatus.CANCELLED,
            evidence_refs=(*self.evidence_refs, evidence_ref),
            finished_at=at,
            updated_at=at,
            version=self.version + 1,
        )
