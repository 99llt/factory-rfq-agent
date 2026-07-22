from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from threading import RLock

from factory_rfq.application.ports import InquiryRepository, RepositoryVersionConflict
from factory_rfq.domain.commands import (
    AppendInquiryAttachments,
    AssessRisk,
    ConfirmRequirements,
    CreateQuoteDraft,
    DecideProductionReview,
    DecideQuoteReview,
    InquiryCommand,
    MarkFormalQuoteSent,
    PresentSimulatedQuote,
    ReceiveInquiry,
    RecordCustomerAcceptance,
    RevokeProductionRelease,
    SubmitQuoteDraft,
)
from factory_rfq.domain.model import (
    Actor,
    ActorRole,
    Applied,
    AuditEvent,
    CommandError,
    CustomerAcceptance,
    FormalQuote,
    Inquiry,
    InquiryStatus,
    InquiryView,
    OperatingMode,
    ProductionRelease,
    QuoteDraft,
    QuoteMode,
    Rejected,
    ReviewDecision,
    ReviewKind,
    ReviewRecord,
    RiskAssessment,
    RiskLevel,
)
from factory_rfq.domain.process import ProductionReleaseRevocation
from factory_rfq.domain.risk import ConservativeRiskPolicy, RiskPolicy


class InquiryNotFound(LookupError):
    pass


class InquiryModule:
    """The sole interface for changing authoritative inquiry state."""

    def __init__(
        self,
        *,
        repository: InquiryRepository,
        clock: Callable[[], datetime],
        id_factory: Callable[[], str],
        owner_actor_id: str,
        quote_delivery_actor_id: str,
        remember_command_results: bool = True,
        risk_policy: RiskPolicy | None = None,
    ) -> None:
        if not quote_delivery_actor_id.strip():
            raise ValueError("Quote delivery actor id must not be empty.")
        if quote_delivery_actor_id == owner_actor_id:
            raise ValueError("Quote delivery actor must be distinct from the owner.")
        self._repository = repository
        self._clock = clock
        self._id_factory = id_factory
        self._owner_actor_id = owner_actor_id
        self._quote_delivery_actor_id = quote_delivery_actor_id
        self._remember_command_results = remember_command_results
        self._risk_policy = risk_policy or ConservativeRiskPolicy()
        self._lock = RLock()
        self._command_results: dict[str, tuple[object, Actor, int | None, Applied | Rejected]] = {}

    def execute(
        self,
        command: InquiryCommand,
        *,
        actor: Actor,
        command_id: str,
        expected_version: int | None = None,
    ) -> Applied | Rejected:
        with self._lock:
            return self._execute_locked(
                command,
                actor=actor,
                command_id=command_id,
                expected_version=expected_version,
            )

    def _execute_locked(
        self,
        command: InquiryCommand,
        *,
        actor: Actor,
        command_id: str,
        expected_version: int | None,
    ) -> Applied | Rejected:
        recorded = self._command_results.get(command_id) if self._remember_command_results else None
        if recorded is not None:
            recorded_command, recorded_actor, recorded_version, recorded_result = recorded
            if (
                recorded_command == command
                and recorded_actor == actor
                and recorded_version == expected_version
            ):
                return recorded_result
            return Rejected(
                CommandError(
                    "command_id_conflict",
                    "The command id was already used with different content.",
                ),
                None,
            )

        current: Inquiry | None = None
        if not isinstance(command, ReceiveInquiry) and expected_version is None:
            current = self._repository.get(command.inquiry_id)
            result: Applied | Rejected = (
                Rejected(
                    CommandError("inquiry_not_found", "Inquiry does not exist."),
                    None,
                )
                if current is None
                else self._reject(
                    current,
                    actor,
                    self._action_name(command),
                    "expected_version_required",
                )
            )
            self._remember(command_id, command, actor, expected_version, result)
            return result

        if not isinstance(command, ReceiveInquiry):
            current = self._repository.get(command.inquiry_id)
            if current is None:
                result = Rejected(
                    CommandError("inquiry_not_found", "Inquiry does not exist."), None
                )
                self._remember(command_id, command, actor, expected_version, result)
                return result
            if current.version != expected_version:
                result = self._reject(
                    current,
                    actor,
                    self._action_name(command),
                    "stale_version",
                )
                self._remember(command_id, command, actor, expected_version, result)
                return result

        try:
            result = self._execute_once(command, actor, current)
        except RepositoryVersionConflict:
            current = (
                None
                if isinstance(command, ReceiveInquiry)
                else self._repository.get(command.inquiry_id)
            )
            result = Rejected(
                CommandError("stale_version", "Inquiry changed during this command."),
                None if current is None else self._to_view(current),
            )
        self._remember(command_id, command, actor, expected_version, result)
        return result

    def _execute_once(
        self,
        command: InquiryCommand,
        actor: Actor,
        inquiry: Inquiry | None,
    ) -> Applied | Rejected:
        if not self._actor_is_allowed(command, actor):
            if isinstance(command, ReceiveInquiry):
                return Rejected(
                    CommandError("actor_forbidden", "Actor cannot receive inquiries."),
                    None,
                )
            if inquiry is None:
                return Rejected(CommandError("inquiry_not_found", "Inquiry does not exist."), None)
            return self._reject(
                inquiry,
                actor,
                self._action_name(command),
                "actor_forbidden",
            )

        if isinstance(command, ReceiveInquiry):
            return self._receive_inquiry(command, actor)
        if inquiry is None:
            return Rejected(CommandError("inquiry_not_found", "Inquiry does not exist."), None)
        if isinstance(command, ConfirmRequirements):
            return self._confirm_requirements(inquiry, command, actor)
        if isinstance(command, AppendInquiryAttachments):
            return self._append_inquiry_attachments(inquiry, command, actor)
        if isinstance(command, AssessRisk):
            return self._assess_risk(inquiry, command, actor)
        if isinstance(command, CreateQuoteDraft):
            return self._create_quote_draft(inquiry, command, actor)
        if isinstance(command, SubmitQuoteDraft):
            return self._submit_quote_draft(inquiry, command, actor)
        if isinstance(command, DecideQuoteReview):
            return self._decide_quote_review(inquiry, command, actor)
        if isinstance(command, DecideProductionReview):
            return self._decide_production_review(inquiry, command, actor)
        if isinstance(command, RecordCustomerAcceptance):
            return self._record_customer_acceptance(inquiry, command, actor)
        if isinstance(command, MarkFormalQuoteSent):
            return self._mark_formal_quote_sent(inquiry, command, actor)
        if isinstance(command, PresentSimulatedQuote):
            return self._present_simulated_quote(inquiry, command, actor)
        if isinstance(command, RevokeProductionRelease):
            return self._revoke_production_release(inquiry, command, actor)

        raise AssertionError(f"Unsupported command: {type(command).__name__}")

    def _receive_inquiry(self, command: ReceiveInquiry, actor: Actor) -> Applied | Rejected:
        if (
            command.operating_mode is OperatingMode.SIMULATION
            and actor.role is not ActorRole.SYSTEM
        ):
            return Rejected(
                CommandError(
                    "simulation_source_forbidden",
                    "Only a trusted system adapter can create simulation inquiries.",
                ),
                None,
            )
        if actor.role == ActorRole.CUSTOMER and actor.id != command.customer_ref:
            return Rejected(
                CommandError(
                    "actor_forbidden",
                    "A customer cannot create an inquiry for a different customer.",
                ),
                None,
            )
        existing = self._repository.find_by_source_ref(command.source_ref)
        if existing is not None:
            if (
                existing.customer_ref == command.customer_ref
                and existing.initial_message == command.message
                and existing.attachments == command.attachments
                and existing.operating_mode is command.operating_mode
            ):
                return Applied(self._to_view(existing))
            return Rejected(
                CommandError(
                    "source_ref_conflict",
                    "The source reference is already bound to different content.",
                ),
                self._to_view(existing),
            )

        now = self._clock()
        inquiry = Inquiry(
            id=self._id_factory(),
            customer_ref=command.customer_ref,
            source_ref=command.source_ref,
            initial_message=command.message,
            status=InquiryStatus.RECEIVED,
            version=1,
            created_at=now,
            updated_at=now,
            attachments=command.attachments,
            operating_mode=command.operating_mode,
        )
        inquiry.audit_events.append(
            AuditEvent(
                id=self._id_factory(),
                action="receive_inquiry",
                actor_id=actor.id,
                actor_role=actor.role,
                occurred_at=now,
                inquiry_version=inquiry.version,
            )
        )
        self._repository.add(inquiry)
        return Applied(inquiry=self._to_view(inquiry))

    def _actor_is_allowed(self, command: object, actor: Actor) -> bool:
        if actor.role == ActorRole.OWNER and actor.id != self._owner_actor_id:
            return False
        if isinstance(command, ReceiveInquiry):
            allowed = {
                ActorRole.CUSTOMER,
                ActorRole.STAFF,
                ActorRole.OWNER,
                ActorRole.SYSTEM,
            }
        elif isinstance(
            command,
            AppendInquiryAttachments | ConfirmRequirements | AssessRisk | CreateQuoteDraft,
        ):
            allowed = {ActorRole.STAFF, ActorRole.OWNER, ActorRole.SYSTEM}
            if isinstance(command, AppendInquiryAttachments):
                allowed = {*allowed, ActorRole.CUSTOMER}
        elif isinstance(command, SubmitQuoteDraft):
            allowed = {ActorRole.STAFF, ActorRole.OWNER}
        elif isinstance(command, DecideQuoteReview | DecideProductionReview):
            allowed = {ActorRole.OWNER}
        elif isinstance(command, RecordCustomerAcceptance):
            allowed = {ActorRole.CUSTOMER, ActorRole.SYSTEM}
        elif isinstance(command, MarkFormalQuoteSent | PresentSimulatedQuote):
            return actor.role == ActorRole.SYSTEM and actor.id == self._quote_delivery_actor_id
        elif isinstance(command, RevokeProductionRelease):
            allowed = {ActorRole.OWNER}
        else:
            return False
        return actor.role in allowed

    def _append_inquiry_attachments(
        self,
        inquiry: Inquiry,
        command: AppendInquiryAttachments,
        actor: Actor,
    ) -> Applied | Rejected:
        if actor.role is ActorRole.CUSTOMER and actor.id != inquiry.customer_ref:
            return self._reject(
                inquiry,
                actor,
                "append_inquiry_attachments",
                "actor_forbidden",
            )
        if inquiry.status not in {
            InquiryStatus.RECEIVED,
            InquiryStatus.INFORMATION_PENDING,
            InquiryStatus.READY_FOR_ASSESSMENT,
            InquiryStatus.AUTO_QUOTE_CANDIDATE,
            InquiryStatus.MANUAL_HANDLING,
        }:
            return self._reject(
                inquiry,
                actor,
                "append_inquiry_attachments",
                "requirement_revision_required",
            )
        existing_by_id = {item.id: item for item in inquiry.attachments}
        for attachment in command.attachments:
            existing = existing_by_id.get(attachment.id)
            if existing is not None and existing != attachment:
                return self._reject(
                    inquiry,
                    actor,
                    "append_inquiry_attachments",
                    "attachment_identity_conflict",
                )
        existing_hashes = {item.sha256 for item in inquiry.attachments}
        additions = tuple(
            item
            for item in command.attachments
            if item.id not in existing_by_id and item.sha256 not in existing_hashes
        )
        if not additions:
            return Applied(self._to_view(inquiry))
        inquiry.attachments = (*inquiry.attachments, *additions)
        inquiry.risk_assessment = None
        inquiry.status = InquiryStatus.INFORMATION_PENDING
        inquiry.missing_fields = tuple(
            dict.fromkeys((*inquiry.missing_fields, "drawing_review"))
        )
        self._apply(inquiry, actor, "append_inquiry_attachments", self._clock())
        return Applied(self._to_view(inquiry))

    def _remember(
        self,
        command_id: str,
        command: object,
        actor: Actor,
        expected_version: int | None,
        result: Applied | Rejected,
    ) -> None:
        if not self._remember_command_results:
            return
        self._command_results[command_id] = (
            command,
            actor,
            expected_version,
            result,
        )

    def _confirm_requirements(
        self, inquiry: Inquiry, command: ConfirmRequirements, actor: Actor
    ) -> Applied | Rejected:
        if inquiry.status not in {
            InquiryStatus.RECEIVED,
            InquiryStatus.INFORMATION_PENDING,
            InquiryStatus.READY_FOR_ASSESSMENT,
            InquiryStatus.AUTO_QUOTE_CANDIDATE,
            InquiryStatus.MANUAL_HANDLING,
            # Rejected and not-yet-submitted drafts may be superseded. The old
            # immutable draft stays in quote_history while revised requirements
            # invalidate risk assessment before a new draft is created.
            InquiryStatus.QUOTE_DRAFT,
        }:
            return self._reject(
                inquiry,
                actor,
                "confirm_requirements",
                "invalid_transition",
            )

        now = self._clock()
        inquiry.requirements = command.requirements
        inquiry.missing_fields = command.missing_fields
        inquiry.risk_assessment = None
        inquiry.status = (
            InquiryStatus.INFORMATION_PENDING
            if command.missing_fields
            else InquiryStatus.READY_FOR_ASSESSMENT
        )
        self._apply(inquiry, actor, "confirm_requirements", now)
        return Applied(inquiry=self._to_view(inquiry))

    def _assess_risk(
        self, inquiry: Inquiry, command: AssessRisk, actor: Actor
    ) -> Applied | Rejected:
        if inquiry.status != InquiryStatus.READY_FOR_ASSESSMENT:
            return self._reject(inquiry, actor, "assess_risk", "invalid_transition")
        now = self._clock()
        if inquiry.requirements is None:
            return self._reject(inquiry, actor, "assess_risk", "requirements_required")
        policy_result = self._risk_policy.evaluate(inquiry.requirements, now)
        inquiry.risk_assessment = RiskAssessment(
            level=policy_result.level,
            reasons=policy_result.reasons,
            ruleset_version=policy_result.ruleset_version,
            inquiry_version=inquiry.version + 1,
            assessed_at=now,
        )
        if policy_result.level == RiskLevel.LOW:
            inquiry.status = InquiryStatus.AUTO_QUOTE_CANDIDATE
        else:
            inquiry.status = InquiryStatus.MANUAL_HANDLING
        self._apply(inquiry, actor, "assess_risk", now)
        return Applied(inquiry=self._to_view(inquiry))

    def _create_quote_draft(
        self, inquiry: Inquiry, command: CreateQuoteDraft, actor: Actor
    ) -> Applied | Rejected:
        if command.total_minor <= 0 or len(command.currency) != 3 or not command.currency.isupper():
            return self._reject(inquiry, actor, "create_quote_draft", "invalid_quote")
        if command.mode == QuoteMode.MANUAL and actor.role == ActorRole.SYSTEM:
            return self._reject(inquiry, actor, "create_quote_draft", "actor_forbidden")
        if (
            inquiry.operating_mode is OperatingMode.SIMULATION
            and command.mode is QuoteMode.AUTOMATIC
        ):
            return self._reject(
                inquiry,
                actor,
                "create_quote_draft",
                "simulation_automatic_quote_forbidden",
            )
        if (
            command.mode == QuoteMode.AUTOMATIC
            and inquiry.status != InquiryStatus.AUTO_QUOTE_CANDIDATE
        ):
            return self._reject(inquiry, actor, "create_quote_draft", "invalid_transition")
        if command.mode == QuoteMode.MANUAL and inquiry.status not in {
            InquiryStatus.MANUAL_HANDLING,
            InquiryStatus.AUTO_QUOTE_CANDIDATE,
            InquiryStatus.QUOTE_DRAFT,
        }:
            return self._reject(inquiry, actor, "create_quote_draft", "invalid_transition")
        now = self._clock()
        quote_version = 1 if inquiry.quote_draft is None else inquiry.quote_draft.version + 1
        quote_draft = QuoteDraft(
            id=self._id_factory(),
            version=quote_version,
            total_minor=command.total_minor,
            currency=command.currency,
            mode=command.mode,
            pricing_rule_version=command.pricing_rule_version,
            based_on_inquiry_version=inquiry.version,
            created_at=now,
            note=command.note,
        )
        inquiry.quote_draft = quote_draft
        inquiry.quote_history.append(quote_draft)
        inquiry.formal_quote = None
        inquiry.formal_quote_version = None
        inquiry.status = InquiryStatus.QUOTE_DRAFT
        self._apply(inquiry, actor, "create_quote_draft", now)
        return Applied(self._to_view(inquiry))

    def _submit_quote_draft(
        self, inquiry: Inquiry, command: SubmitQuoteDraft, actor: Actor
    ) -> Applied | Rejected:
        if (
            inquiry.status != InquiryStatus.QUOTE_DRAFT
            or inquiry.quote_draft is None
            or inquiry.quote_draft.version != command.quote_version
        ):
            return self._reject(inquiry, actor, "submit_quote_draft", "invalid_transition")
        inquiry.status = InquiryStatus.QUOTE_REVIEW_PENDING
        self._apply(inquiry, actor, "submit_quote_draft", self._clock())
        return Applied(self._to_view(inquiry))

    def _decide_quote_review(
        self, inquiry: Inquiry, command: DecideQuoteReview, actor: Actor
    ) -> Applied | Rejected:
        if actor.role != ActorRole.OWNER:
            return self._reject(inquiry, actor, "decide_quote_review", "actor_forbidden")
        deciding_pending_review = inquiry.status is InquiryStatus.QUOTE_REVIEW_PENDING
        revoking_approved_before_delivery = (
            inquiry.status is InquiryStatus.QUOTE_APPROVED
            and command.decision is ReviewDecision.REJECTED
            and inquiry.sent_quote_version is None
            and inquiry.simulated_quote_version is None
        )
        if (
            not (deciding_pending_review or revoking_approved_before_delivery)
            or inquiry.quote_draft is None
            or inquiry.quote_draft.version != command.quote_version
        ):
            return self._reject(inquiry, actor, "decide_quote_review", "invalid_transition")
        now = self._clock()
        review = ReviewRecord(
            id=self._id_factory(),
            kind=ReviewKind.QUOTE,
            decision=command.decision,
            quote_version=command.quote_version,
            reviewer_id=actor.id,
            note=command.note,
            decided_at=now,
        )
        inquiry.reviews.append(review)
        if command.decision == ReviewDecision.APPROVED:
            inquiry.formal_quote = FormalQuote(
                quote_draft=inquiry.quote_draft,
                approved_review_id=review.id,
                approved_at=now,
            )
            inquiry.formal_quote_version = command.quote_version
            inquiry.status = InquiryStatus.QUOTE_APPROVED
        else:
            inquiry.formal_quote = None
            inquiry.formal_quote_version = None
            inquiry.status = InquiryStatus.QUOTE_DRAFT
        self._apply(inquiry, actor, "decide_quote_review", now)
        return Applied(self._to_view(inquiry))

    def _decide_production_review(
        self, inquiry: Inquiry, command: DecideProductionReview, actor: Actor
    ) -> Applied | Rejected:
        if actor.role != ActorRole.OWNER:
            return self._reject(inquiry, actor, "decide_production_review", "actor_forbidden")
        if (
            inquiry.customer_acceptance is None
            or inquiry.customer_acceptance.quote_version != command.quote_version
        ):
            return self._reject(
                inquiry,
                actor,
                "decide_production_review",
                "customer_acceptance_required",
            )
        expected_status = (
            InquiryStatus.SIMULATED_PRODUCTION_REVIEW_PENDING
            if inquiry.operating_mode is OperatingMode.SIMULATION
            else InquiryStatus.PRODUCTION_REVIEW_PENDING
        )
        expected_presented_version = (
            inquiry.simulated_quote_version
            if inquiry.operating_mode is OperatingMode.SIMULATION
            else inquiry.sent_quote_version
        )
        if (
            inquiry.status != expected_status
            or inquiry.quote_draft is None
            or inquiry.quote_draft.version != command.quote_version
            or inquiry.formal_quote_version != command.quote_version
            or expected_presented_version != command.quote_version
        ):
            return self._reject(inquiry, actor, "decide_production_review", "invalid_transition")
        now = self._clock()
        inquiry.reviews.append(
            ReviewRecord(
                id=self._id_factory(),
                kind=ReviewKind.PRODUCTION,
                decision=command.decision,
                quote_version=command.quote_version,
                reviewer_id=actor.id,
                note=command.note,
                decided_at=now,
            )
        )
        if command.decision == ReviewDecision.APPROVED:
            if inquiry.operating_mode is OperatingMode.SIMULATION:
                inquiry.status = InquiryStatus.SIMULATION_COMPLETED
            else:
                inquiry.production_release = ProductionRelease(
                    id=self._id_factory(),
                    quote_version=command.quote_version,
                    authorized_by=actor.id,
                    released_at=now,
                )
                inquiry.status = InquiryStatus.PRODUCTION_RELEASED
        else:
            inquiry.status = (
                InquiryStatus.SIMULATION_HOLD
                if inquiry.operating_mode is OperatingMode.SIMULATION
                else InquiryStatus.PRODUCTION_HOLD
            )
        self._apply(inquiry, actor, "decide_production_review", now)
        return Applied(self._to_view(inquiry))

    def _record_customer_acceptance(
        self, inquiry: Inquiry, command: RecordCustomerAcceptance, actor: Actor
    ) -> Applied | Rejected:
        if actor.role == ActorRole.CUSTOMER and actor.id != inquiry.customer_ref:
            return self._reject(
                inquiry,
                actor,
                "record_customer_acceptance",
                "actor_forbidden",
            )
        expected_status = (
            InquiryStatus.SIMULATED_QUOTE_PRESENTED
            if inquiry.operating_mode is OperatingMode.SIMULATION
            else InquiryStatus.QUOTE_SENT
        )
        expected_presented_version = (
            inquiry.simulated_quote_version
            if inquiry.operating_mode is OperatingMode.SIMULATION
            else inquiry.sent_quote_version
        )
        if (
            inquiry.status != expected_status
            or inquiry.quote_draft is None
            or inquiry.quote_draft.version != command.quote_version
            or inquiry.formal_quote_version != command.quote_version
            or expected_presented_version != command.quote_version
        ):
            return self._reject(
                inquiry,
                actor,
                "record_customer_acceptance",
                "formal_quote_not_sent",
            )
        now = self._clock()
        inquiry.customer_acceptance = CustomerAcceptance(
            quote_version=command.quote_version,
            evidence_ref=command.evidence_ref,
            recorded_by=actor.id,
            accepted_at=now,
        )
        inquiry.status = (
            InquiryStatus.SIMULATED_PRODUCTION_REVIEW_PENDING
            if inquiry.operating_mode is OperatingMode.SIMULATION
            else InquiryStatus.PRODUCTION_REVIEW_PENDING
        )
        self._apply(inquiry, actor, "record_customer_acceptance", now)
        return Applied(self._to_view(inquiry))

    def _mark_formal_quote_sent(
        self, inquiry: Inquiry, command: MarkFormalQuoteSent, actor: Actor
    ) -> Applied | Rejected:
        if inquiry.operating_mode is OperatingMode.SIMULATION:
            return self._reject(
                inquiry,
                actor,
                "mark_formal_quote_sent",
                "simulation_external_effect_forbidden",
            )
        if (
            inquiry.status != InquiryStatus.QUOTE_APPROVED
            or inquiry.formal_quote_version != command.quote_version
        ):
            return self._reject(inquiry, actor, "mark_formal_quote_sent", "invalid_transition")
        now = self._clock()
        inquiry.sent_quote_version = command.quote_version
        inquiry.sent_quote_delivery_ref = command.delivery_ref
        inquiry.status = InquiryStatus.QUOTE_SENT
        self._apply(inquiry, actor, "mark_formal_quote_sent", now)
        return Applied(self._to_view(inquiry))

    def _present_simulated_quote(
        self,
        inquiry: Inquiry,
        command: PresentSimulatedQuote,
        actor: Actor,
    ) -> Applied | Rejected:
        if inquiry.operating_mode is not OperatingMode.SIMULATION:
            return self._reject(
                inquiry,
                actor,
                "present_simulated_quote",
                "simulation_only_command",
            )
        if (
            inquiry.status is not InquiryStatus.QUOTE_APPROVED
            or inquiry.formal_quote_version != command.quote_version
            or not command.presentation_ref.strip()
        ):
            return self._reject(
                inquiry,
                actor,
                "present_simulated_quote",
                "invalid_transition",
            )
        inquiry.simulated_quote_version = command.quote_version
        inquiry.simulated_quote_presentation_ref = command.presentation_ref
        inquiry.status = InquiryStatus.SIMULATED_QUOTE_PRESENTED
        self._apply(inquiry, actor, "present_simulated_quote", self._clock())
        return Applied(self._to_view(inquiry))

    def _revoke_production_release(
        self,
        inquiry: Inquiry,
        command: RevokeProductionRelease,
        actor: Actor,
    ) -> Applied | Rejected:
        if actor.role != ActorRole.OWNER:
            return self._reject(
                inquiry,
                actor,
                "revoke_production_release",
                "actor_forbidden",
            )
        if (
            inquiry.status != InquiryStatus.PRODUCTION_RELEASED
            or inquiry.production_release is None
        ):
            return self._reject(
                inquiry,
                actor,
                "revoke_production_release",
                "invalid_transition",
            )
        if not command.reason_code.strip() or not command.evidence_ref.strip():
            return self._reject(
                inquiry,
                actor,
                "revoke_production_release",
                "invalid_revocation",
            )
        now = self._clock()
        inquiry.production_release_revocations.append(
            ProductionReleaseRevocation.record(
                id=self._id_factory(),
                inquiry_id=inquiry.id,
                production_release_id=inquiry.production_release.id,
                quote_version=inquiry.production_release.quote_version,
                revoked_by=actor.id,
                reason_code=command.reason_code.strip(),
                evidence_ref=command.evidence_ref.strip(),
                revoked_at=now,
            )
        )
        inquiry.status = InquiryStatus.PRODUCTION_RELEASE_REVOKED
        self._apply(inquiry, actor, "revoke_production_release", now)
        return Applied(self._to_view(inquiry))

    def _apply(self, inquiry: Inquiry, actor: Actor, action: str, now: datetime) -> None:
        expected_version = inquiry.version
        inquiry.version += 1
        inquiry.updated_at = now
        inquiry.audit_events.append(
            AuditEvent(
                id=self._id_factory(),
                action=action,
                actor_id=actor.id,
                actor_role=actor.role,
                occurred_at=now,
                inquiry_version=inquiry.version,
            )
        )
        self._repository.save(inquiry, expected_version=expected_version)

    def _reject(self, inquiry: Inquiry, actor: Actor, action: str, error_code: str) -> Rejected:
        inquiry.audit_events.append(
            AuditEvent(
                id=self._id_factory(),
                action=action,
                actor_id=actor.id,
                actor_role=actor.role,
                occurred_at=self._clock(),
                inquiry_version=inquiry.version,
                outcome="rejected",
                error_code=error_code,
            )
        )
        self._repository.save(inquiry, expected_version=inquiry.version)
        return Rejected(
            CommandError(error_code, error_code.replace("_", " ")),
            self._to_view(inquiry),
        )

    @staticmethod
    def _action_name(command: object) -> str:
        name = type(command).__name__
        return "".join(
            f"_{character.lower()}" if character.isupper() else character for character in name
        ).lstrip("_")

    def get(self, inquiry_id: str) -> InquiryView:
        inquiry = self._repository.get(inquiry_id)
        if inquiry is None:
            raise InquiryNotFound(inquiry_id)
        return self._to_view(inquiry)

    @staticmethod
    def _to_view(inquiry: Inquiry) -> InquiryView:
        return InquiryView(
            id=inquiry.id,
            customer_ref=inquiry.customer_ref,
            source_ref=inquiry.source_ref,
            initial_message=inquiry.initial_message,
            status=inquiry.status,
            version=inquiry.version,
            created_at=inquiry.created_at,
            updated_at=inquiry.updated_at,
            attachments=inquiry.attachments,
            requirements=inquiry.requirements,
            missing_fields=inquiry.missing_fields,
            risk_assessment=inquiry.risk_assessment,
            quote_draft=inquiry.quote_draft,
            quote_history=tuple(inquiry.quote_history),
            formal_quote=inquiry.formal_quote,
            formal_quote_version=inquiry.formal_quote_version,
            sent_quote_version=inquiry.sent_quote_version,
            sent_quote_delivery_ref=inquiry.sent_quote_delivery_ref,
            customer_acceptance=inquiry.customer_acceptance,
            production_release=inquiry.production_release,
            production_release_revocations=tuple(inquiry.production_release_revocations),
            reviews=tuple(inquiry.reviews),
            audit_events=tuple(inquiry.audit_events),
            operating_mode=inquiry.operating_mode,
            simulated_quote_version=inquiry.simulated_quote_version,
            simulated_quote_presentation_ref=inquiry.simulated_quote_presentation_ref,
        )
