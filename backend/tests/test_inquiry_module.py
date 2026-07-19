from __future__ import annotations

import unittest
from datetime import UTC, datetime
from itertools import count

from factory_rfq.adapters.memory import InMemoryInquiryRepository
from factory_rfq.application.inquiry_module import InquiryModule
from factory_rfq.domain.commands import (
    AppendInquiryAttachments,
    AssessRisk,
    ConfirmRequirements,
    CreateQuoteDraft,
    DecideProductionReview,
    DecideQuoteReview,
    MarkFormalQuoteSent,
    PresentSimulatedQuote,
    ReceiveInquiry,
    RecordCustomerAcceptance,
    SubmitQuoteDraft,
)
from factory_rfq.domain.model import (
    Actor,
    ActorRole,
    Applied,
    ArchivedAttachmentRef,
    InquiryStatus,
    OperatingMode,
    QuoteMode,
    Rejected,
    RequirementSet,
    ReviewDecision,
)


class InquiryModuleTests(unittest.TestCase):
    def setUp(self) -> None:
        ids = count(1)
        self.module = InquiryModule(
            repository=InMemoryInquiryRepository(),
            clock=lambda: datetime(2026, 7, 13, 10, 0, tzinfo=UTC),
            id_factory=lambda: f"id-{next(ids):03d}",
            owner_actor_id="owner-001",
            quote_delivery_actor_id="quote-delivery-adapter",
        )

    def _quote_waiting_for_review(self) -> Applied:
        received = self.module.execute(
            ReceiveInquiry("customer-001", "api:message-001", "普通铝件 100 件"),
            actor=Actor("customer-001", ActorRole.CUSTOMER),
            command_id="api:message-001",
        )
        completed = self.module.execute(
            ConfirmRequirements(
                inquiry_id=received.inquiry.id,
                requirements=RequirementSet(
                    material="6061-T6",
                    quantity=100,
                    process="3-axis-milling",
                    tolerance="±0.05mm",
                    requested_delivery_date="2026-08-01",
                ),
            ),
            actor=Actor("staff-001", ActorRole.STAFF),
            command_id="staff-action-001",
            expected_version=received.inquiry.version,
        )
        assessed = self.module.execute(
            AssessRisk(inquiry_id=received.inquiry.id),
            actor=Actor("rules-v1", ActorRole.SYSTEM),
            command_id="risk-job-001",
            expected_version=completed.inquiry.version,
        )
        drafted = self.module.execute(
            CreateQuoteDraft(
                inquiry_id=received.inquiry.id,
                total_minor=125_000,
                currency="CNY",
                mode=QuoteMode.AUTOMATIC,
                pricing_rule_version="pricing-v1",
            ),
            actor=Actor("pricing-v1", ActorRole.SYSTEM),
            command_id="pricing-job-001",
            expected_version=assessed.inquiry.version,
        )
        return self.module.execute(
            SubmitQuoteDraft(
                inquiry_id=received.inquiry.id,
                quote_version=drafted.inquiry.quote_draft.version,
            ),
            actor=Actor("staff-001", ActorRole.STAFF),
            command_id="staff-submit-001",
            expected_version=drafted.inquiry.version,
        )

    def _formal_quote_sent(self) -> Applied:
        submitted = self._quote_waiting_for_review()
        approved = self.module.execute(
            DecideQuoteReview(
                inquiry_id=submitted.inquiry.id,
                quote_version=submitted.inquiry.quote_draft.version,
                decision=ReviewDecision.APPROVED,
            ),
            actor=Actor("owner-001", ActorRole.OWNER),
            command_id="owner-review-001",
            expected_version=submitted.inquiry.version,
        )
        return self.module.execute(
            MarkFormalQuoteSent(
                inquiry_id=approved.inquiry.id,
                quote_version=approved.inquiry.formal_quote_version,
                delivery_ref="wecom:outbound-001",
            ),
            actor=Actor("quote-delivery-adapter", ActorRole.SYSTEM),
            command_id="wecom:outbound-001",
            expected_version=approved.inquiry.version,
        )

    def test_simulation_inquiry_uses_a_non_external_review_path(self) -> None:
        received = self.module.execute(
            ReceiveInquiry(
                customer_ref="demo-customer",
                source_ref="web-demo:session-1:message-1",
                message="6061 铝件 100 件，公差 ±0.05 mm",
                operating_mode=OperatingMode.SIMULATION,
            ),
            actor=Actor("trial-worker", ActorRole.SYSTEM),
            command_id="simulation-receive-1",
        )
        self.assertIsInstance(received, Applied)
        self.assertEqual(received.inquiry.operating_mode, OperatingMode.SIMULATION)

        confirmed = self.module.execute(
            ConfirmRequirements(
                inquiry_id=received.inquiry.id,
                requirements=RequirementSet(
                    material="6061-T6",
                    quantity=100,
                    process="3-axis-milling",
                    tolerance="±0.05mm",
                    requested_delivery_date="2026-08-01",
                ),
            ),
            actor=Actor("trial-worker", ActorRole.SYSTEM),
            command_id="simulation-confirm-1",
            expected_version=received.inquiry.version,
        )
        assessed = self.module.execute(
            AssessRisk(inquiry_id=received.inquiry.id),
            actor=Actor("trial-worker", ActorRole.SYSTEM),
            command_id="simulation-risk-1",
            expected_version=confirmed.inquiry.version,
        )
        automatic = self.module.execute(
            CreateQuoteDraft(
                inquiry_id=received.inquiry.id,
                total_minor=125_000,
                currency="CNY",
                mode=QuoteMode.AUTOMATIC,
                pricing_rule_version="pricing-v1",
            ),
            actor=Actor("trial-worker", ActorRole.SYSTEM),
            command_id="simulation-auto-quote-1",
            expected_version=assessed.inquiry.version,
        )
        self.assertIsInstance(automatic, Rejected)
        self.assertEqual(automatic.error.code, "simulation_automatic_quote_forbidden")

        drafted = self.module.execute(
            CreateQuoteDraft(
                inquiry_id=received.inquiry.id,
                total_minor=125_000,
                currency="CNY",
                mode=QuoteMode.MANUAL,
                pricing_rule_version="manual-simulation-v1",
            ),
            actor=Actor("owner-001", ActorRole.OWNER),
            command_id="simulation-manual-quote-1",
            expected_version=automatic.inquiry.version,
        )
        submitted = self.module.execute(
            SubmitQuoteDraft(
                inquiry_id=received.inquiry.id,
                quote_version=drafted.inquiry.quote_draft.version,
            ),
            actor=Actor("owner-001", ActorRole.OWNER),
            command_id="simulation-submit-1",
            expected_version=drafted.inquiry.version,
        )
        approved = self.module.execute(
            DecideQuoteReview(
                inquiry_id=received.inquiry.id,
                quote_version=submitted.inquiry.quote_draft.version,
                decision=ReviewDecision.APPROVED,
            ),
            actor=Actor("owner-001", ActorRole.OWNER),
            command_id="simulation-review-1",
            expected_version=submitted.inquiry.version,
        )
        external_send = self.module.execute(
            MarkFormalQuoteSent(
                inquiry_id=received.inquiry.id,
                quote_version=approved.inquiry.formal_quote_version,
                delivery_ref="wecom:must-not-send",
            ),
            actor=Actor("quote-delivery-adapter", ActorRole.SYSTEM),
            command_id="simulation-external-send-1",
            expected_version=approved.inquiry.version,
        )
        self.assertIsInstance(external_send, Rejected)
        self.assertEqual(external_send.error.code, "simulation_external_effect_forbidden")
        self.assertIsNone(external_send.inquiry.sent_quote_version)

        presented = self.module.execute(
            PresentSimulatedQuote(
                inquiry_id=received.inquiry.id,
                quote_version=approved.inquiry.formal_quote_version,
                presentation_ref="trial-channel:conversation-1:quote:1",
            ),
            actor=Actor("quote-delivery-adapter", ActorRole.SYSTEM),
            command_id="simulation-present-1",
            expected_version=external_send.inquiry.version,
        )
        self.assertEqual(presented.inquiry.status, InquiryStatus.SIMULATED_QUOTE_PRESENTED)
        self.assertEqual(presented.inquiry.simulated_quote_version, 1)

        accepted = self.module.execute(
            RecordCustomerAcceptance(
                inquiry_id=received.inquiry.id,
                quote_version=1,
                evidence_ref="trial-message:acceptance-1",
            ),
            actor=Actor("demo-customer", ActorRole.CUSTOMER),
            command_id="simulation-acceptance-1",
            expected_version=presented.inquiry.version,
        )
        self.assertEqual(
            accepted.inquiry.status,
            InquiryStatus.SIMULATED_PRODUCTION_REVIEW_PENDING,
        )
        completed = self.module.execute(
            DecideProductionReview(
                inquiry_id=received.inquiry.id,
                quote_version=1,
                decision=ReviewDecision.APPROVED,
            ),
            actor=Actor("owner-001", ActorRole.OWNER),
            command_id="simulation-production-review-1",
            expected_version=accepted.inquiry.version,
        )
        self.assertEqual(completed.inquiry.status, InquiryStatus.SIMULATION_COMPLETED)
        self.assertIsNone(completed.inquiry.production_release)

    def test_customer_can_receive_an_inquiry_and_retrieve_its_audit_record(self) -> None:
        result = self.module.execute(
            ReceiveInquiry(
                customer_ref="customer-001",
                source_ref="api:message-001",
                message="请按图报价 100 件",
            ),
            actor=Actor(id="customer-001", role=ActorRole.CUSTOMER),
            command_id="api:message-001",
        )

        self.assertIsInstance(result, Applied)
        view = self.module.get(result.inquiry.id)
        self.assertEqual(view.status, InquiryStatus.RECEIVED)
        self.assertEqual(view.version, 1)
        self.assertEqual(view.customer_ref, "customer-001")
        self.assertEqual(len(view.audit_events), 1)
        self.assertEqual(view.audit_events[0].action, "receive_inquiry")
        self.assertEqual(view.audit_events[0].actor_id, "customer-001")

    def test_new_drawing_invalidates_a_previous_risk_assessment(self) -> None:
        received = self.module.execute(
            ReceiveInquiry("customer-001", "api:append-drawing", "普通铝件 100 件"),
            actor=Actor("customer-001", ActorRole.CUSTOMER),
            command_id="api:append-drawing",
        )
        confirmed = self.module.execute(
            ConfirmRequirements(
                inquiry_id=received.inquiry.id,
                requirements=RequirementSet(
                    material="6061-T6",
                    quantity=100,
                    process="3-axis-milling",
                    tolerance="±0.05mm",
                    requested_delivery_date="2026-08-01",
                ),
            ),
            actor=Actor("owner-001", ActorRole.OWNER),
            command_id="owner-confirm-before-drawing",
            expected_version=received.inquiry.version,
        )
        assessed = self.module.execute(
            AssessRisk(inquiry_id=received.inquiry.id),
            actor=Actor("rules-v1", ActorRole.SYSTEM),
            command_id="assess-before-drawing",
            expected_version=confirmed.inquiry.version,
        )
        attachment = ArchivedAttachmentRef(
            id="attachment-late-001",
            filename="late-drawing.pdf",
            media_type="application/pdf",
            size_bytes=1_024,
            sha256="b" * 64,
            storage_key="accepted/attachment-late-001",
        )

        appended = self.module.execute(
            AppendInquiryAttachments(
                inquiry_id=received.inquiry.id,
                attachments=(attachment,),
            ),
            actor=Actor("customer-001", ActorRole.CUSTOMER),
            command_id="customer-adds-late-drawing",
            expected_version=assessed.inquiry.version,
        )

        self.assertIsInstance(appended, Applied)
        self.assertEqual(appended.inquiry.status, InquiryStatus.INFORMATION_PENDING)
        self.assertIsNone(appended.inquiry.risk_assessment)
        self.assertIn("drawing_review", appended.inquiry.missing_fields)

    def test_confirmed_text_requirements_preserve_part_use_and_surface_treatment(self) -> None:
        received = self.module.execute(
            ReceiveInquiry(
                customer_ref="trial-customer",
                source_ref="trial:message-requirements",
                message="需要加工一个设备支架，要求黑色阳极氧化",
            ),
            actor=Actor("trial-customer", ActorRole.CUSTOMER),
            command_id="trial:message-requirements",
        )

        confirmed = self.module.execute(
            ConfirmRequirements(
                inquiry_id=received.inquiry.id,
                requirements=RequirementSet(
                    part_name_or_use="设备视觉支架",
                    material="6061-T6",
                    quantity=100,
                    tolerance="±0.05 mm",
                    surface_treatment="黑色阳极氧化",
                    requested_delivery_date="2026-08-01",
                ),
            ),
            actor=Actor("owner-001", ActorRole.OWNER),
            command_id="owner-confirm-text-requirements",
            expected_version=received.inquiry.version,
        )

        self.assertIsInstance(confirmed, Applied)
        self.assertEqual(confirmed.inquiry.requirements.part_name_or_use, "设备视觉支架")
        self.assertEqual(confirmed.inquiry.requirements.surface_treatment, "黑色阳极氧化")

    def test_unknown_drawing_format_is_preserved_as_an_opaque_attachment(self) -> None:
        attachment = ArchivedAttachmentRef(
            id="attachment-001",
            filename="复杂零件.vendor-cad",
            media_type="application/octet-stream",
            size_bytes=4_096,
            sha256="a" * 64,
            storage_key="inquiries/staging/attachment-001",
        )

        result = self.module.execute(
            ReceiveInquiry(
                customer_ref="customer-001",
                source_ref="api:message-001",
                message="未知格式图纸也要保留",
                attachments=(attachment,),
            ),
            actor=Actor("customer-001", ActorRole.CUSTOMER),
            command_id="api:message-001",
        )

        self.assertIsInstance(result, Applied)
        self.assertEqual(result.inquiry.attachments, (attachment,))

    def test_duplicate_channel_message_returns_the_original_inquiry(self) -> None:
        command = ReceiveInquiry(
            customer_ref="customer-001",
            source_ref="wecom:message-001",
            message="重复投递也只能创建一笔询单",
        )
        actor = Actor("customer-001", ActorRole.CUSTOMER)

        first = self.module.execute(
            command,
            actor=actor,
            command_id="wecom:message-001",
        )
        repeated = self.module.execute(
            command,
            actor=actor,
            command_id="wecom:message-001",
        )

        self.assertIsInstance(repeated, Applied)
        self.assertEqual(repeated.inquiry.id, first.inquiry.id)
        self.assertEqual(len(repeated.inquiry.audit_events), 1)

    def test_same_channel_source_cannot_create_a_second_inquiry_with_a_new_command_id(self) -> None:
        command = ReceiveInquiry(
            customer_ref="customer-001",
            source_ref="wecom:message-001",
            message="渠道可能用新的幂等键重放同一消息",
        )
        actor = Actor("customer-001", ActorRole.CUSTOMER)

        first = self.module.execute(
            command,
            actor=actor,
            command_id="delivery-attempt-001",
        )
        repeated = self.module.execute(
            command,
            actor=actor,
            command_id="delivery-attempt-002",
        )

        self.assertIsInstance(repeated, Applied)
        self.assertEqual(repeated.inquiry.id, first.inquiry.id)

    def test_duplicate_state_command_returns_its_original_result(self) -> None:
        received = self.module.execute(
            ReceiveInquiry("customer-001", "api:message-001", "请报价"),
            actor=Actor("customer-001", ActorRole.CUSTOMER),
            command_id="api:message-001",
        )
        command = ConfirmRequirements(
            inquiry_id=received.inquiry.id,
            requirements=RequirementSet(material="6061-T6", quantity=100),
            missing_fields=("process",),
        )
        actor = Actor("staff-001", ActorRole.STAFF)

        first = self.module.execute(
            command,
            actor=actor,
            command_id="staff-command-001",
            expected_version=received.inquiry.version,
        )
        repeated = self.module.execute(
            command,
            actor=actor,
            command_id="staff-command-001",
            expected_version=received.inquiry.version,
        )

        self.assertIsInstance(repeated, Applied)
        self.assertEqual(repeated.inquiry.version, first.inquiry.version)
        self.assertEqual(len(repeated.inquiry.audit_events), 2)

    def test_ai_suggestion_cannot_confirm_authoritative_requirements(self) -> None:
        received = self.module.execute(
            ReceiveInquiry(
                customer_ref="customer-001",
                source_ref="api:message-001",
                message="请报价",
            ),
            actor=Actor(id="customer-001", role=ActorRole.CUSTOMER),
            command_id="api:message-001",
        )

        result = self.module.execute(
            ConfirmRequirements(
                inquiry_id=received.inquiry.id,
                requirements=RequirementSet(material="6061-T6", quantity=100),
                missing_fields=("process", "tolerance", "requested_delivery_date"),
            ),
            actor=Actor(id="extractor", role=ActorRole.AI),
            command_id="ai-job-001",
            expected_version=received.inquiry.version,
        )

        self.assertIsInstance(result, Rejected)
        self.assertEqual(result.error.code, "actor_forbidden")
        view = self.module.get(received.inquiry.id)
        self.assertEqual(view.status, InquiryStatus.RECEIVED)
        self.assertEqual(view.version, 1)
        self.assertEqual(view.audit_events[-1].outcome, "rejected")

    def test_stale_browser_version_cannot_overwrite_newer_inquiry_state(self) -> None:
        received = self.module.execute(
            ReceiveInquiry("customer-001", "api:message-001", "请报价"),
            actor=Actor("customer-001", ActorRole.CUSTOMER),
            command_id="api:message-001",
        )

        result = self.module.execute(
            ConfirmRequirements(
                inquiry_id=received.inquiry.id,
                requirements=RequirementSet(material="6061-T6", quantity=100),
                missing_fields=("process",),
            ),
            actor=Actor("staff-001", ActorRole.STAFF),
            command_id="staff-action-stale",
            expected_version=0,
        )

        self.assertIsInstance(result, Rejected)
        self.assertEqual(result.error.code, "stale_version")
        self.assertEqual(result.inquiry.version, 1)
        self.assertIsNone(result.inquiry.requirements)

    def test_state_command_without_an_expected_version_is_rejected_and_audited(self) -> None:
        received = self.module.execute(
            ReceiveInquiry("customer-001", "api:message-001", "请报价"),
            actor=Actor("customer-001", ActorRole.CUSTOMER),
            command_id="api:message-001",
        )

        result = self.module.execute(
            ConfirmRequirements(
                inquiry_id=received.inquiry.id,
                requirements=RequirementSet(material="6061-T6", quantity=100),
                missing_fields=("process",),
            ),
            actor=Actor("staff-001", ActorRole.STAFF),
            command_id="staff-action-no-version",
        )

        self.assertIsInstance(result, Rejected)
        self.assertEqual(result.error.code, "expected_version_required")
        self.assertEqual(result.inquiry.audit_events[-1].outcome, "rejected")

    def test_missing_requirements_move_the_inquiry_to_information_pending(self) -> None:
        received = self.module.execute(
            ReceiveInquiry(
                customer_ref="customer-001",
                source_ref="api:message-001",
                message="先帮我估一下",
            ),
            actor=Actor(id="customer-001", role=ActorRole.CUSTOMER),
            command_id="api:message-001",
        )

        result = self.module.execute(
            ConfirmRequirements(
                inquiry_id=received.inquiry.id,
                requirements=RequirementSet(material="6061-T6", quantity=100),
                missing_fields=("process", "tolerance", "requested_delivery_date"),
            ),
            actor=Actor(id="staff-001", role=ActorRole.STAFF),
            command_id="staff-action-001",
            expected_version=received.inquiry.version,
        )

        self.assertIsInstance(result, Applied)
        self.assertEqual(result.inquiry.status, InquiryStatus.INFORMATION_PENDING)
        self.assertEqual(result.inquiry.version, 2)
        self.assertEqual(
            result.inquiry.missing_fields,
            ("process", "tolerance", "requested_delivery_date"),
        )

    def test_complete_requirements_make_the_inquiry_ready_for_assessment(self) -> None:
        received = self.module.execute(
            ReceiveInquiry(
                customer_ref="customer-001",
                source_ref="api:message-001",
                message="6061 铝件，100 件，要求见图",
            ),
            actor=Actor(id="customer-001", role=ActorRole.CUSTOMER),
            command_id="api:message-001",
        )

        result = self.module.execute(
            ConfirmRequirements(
                inquiry_id=received.inquiry.id,
                requirements=RequirementSet(
                    material="6061-T6",
                    quantity=100,
                    process="3-axis-milling",
                    tolerance="±0.05mm",
                    requested_delivery_date="2026-08-01",
                ),
            ),
            actor=Actor(id="staff-001", role=ActorRole.STAFF),
            command_id="staff-action-001",
            expected_version=received.inquiry.version,
        )

        self.assertIsInstance(result, Applied)
        self.assertEqual(result.inquiry.status, InquiryStatus.READY_FOR_ASSESSMENT)

    def test_low_risk_assessment_creates_an_auto_quote_candidate(self) -> None:
        received = self.module.execute(
            ReceiveInquiry("customer-001", "api:message-001", "普通铝件 100 件"),
            actor=Actor("customer-001", ActorRole.CUSTOMER),
            command_id="api:message-001",
        )
        completed = self.module.execute(
            ConfirmRequirements(
                inquiry_id=received.inquiry.id,
                requirements=RequirementSet(
                    material="6061-T6",
                    quantity=100,
                    process="3-axis-milling",
                    tolerance="±0.05mm",
                    requested_delivery_date="2026-08-01",
                ),
            ),
            actor=Actor("staff-001", ActorRole.STAFF),
            command_id="staff-action-001",
            expected_version=received.inquiry.version,
        )

        assessed = self.module.execute(
            AssessRisk(inquiry_id=received.inquiry.id),
            actor=Actor("rules-v1", ActorRole.SYSTEM),
            command_id="risk-job-001",
            expected_version=completed.inquiry.version,
        )

        self.assertIsInstance(assessed, Applied)
        self.assertEqual(assessed.inquiry.status, InquiryStatus.AUTO_QUOTE_CANDIDATE)
        self.assertEqual(assessed.inquiry.risk_assessment.ruleset_version, "risk-v1")

    def test_risk_cannot_be_assessed_before_requirements_are_complete(self) -> None:
        received = self.module.execute(
            ReceiveInquiry("customer-001", "api:message-001", "资料还没齐"),
            actor=Actor("customer-001", ActorRole.CUSTOMER),
            command_id="api:message-001",
        )

        result = self.module.execute(
            AssessRisk(inquiry_id=received.inquiry.id),
            actor=Actor("rules-v1", ActorRole.SYSTEM),
            command_id="risk-job-premature",
            expected_version=received.inquiry.version,
        )

        self.assertIsInstance(result, Rejected)
        self.assertEqual(result.error.code, "invalid_transition")
        self.assertEqual(result.inquiry.status, InquiryStatus.RECEIVED)

    def test_ai_cannot_publish_an_authoritative_risk_assessment(self) -> None:
        received = self.module.execute(
            ReceiveInquiry("customer-001", "api:message-001", "普通铝件"),
            actor=Actor("customer-001", ActorRole.CUSTOMER),
            command_id="api:message-001",
        )
        completed = self.module.execute(
            ConfirmRequirements(
                inquiry_id=received.inquiry.id,
                requirements=RequirementSet(
                    material="6061-T6",
                    quantity=100,
                    process="3-axis-milling",
                    tolerance="±0.05mm",
                    requested_delivery_date="2026-08-01",
                ),
            ),
            actor=Actor("staff-001", ActorRole.STAFF),
            command_id="staff-action-001",
            expected_version=received.inquiry.version,
        )

        result = self.module.execute(
            AssessRisk(inquiry_id=received.inquiry.id),
            actor=Actor("ai-agent", ActorRole.AI),
            command_id="ai-risk-001",
            expected_version=completed.inquiry.version,
        )

        self.assertIsInstance(result, Rejected)
        self.assertEqual(result.error.code, "actor_forbidden")

    def test_manual_quote_cannot_skip_information_and_risk_routing(self) -> None:
        received = self.module.execute(
            ReceiveInquiry("customer-001", "api:message-001", "请报价"),
            actor=Actor("customer-001", ActorRole.CUSTOMER),
            command_id="api:message-001",
        )

        result = self.module.execute(
            CreateQuoteDraft(
                inquiry_id=received.inquiry.id,
                total_minor=100_000,
                currency="CNY",
                mode=QuoteMode.MANUAL,
                pricing_rule_version="manual-v1",
            ),
            actor=Actor("staff-001", ActorRole.STAFF),
            command_id="manual-quote-001",
            expected_version=received.inquiry.version,
        )

        self.assertIsInstance(result, Rejected)
        self.assertEqual(result.error.code, "invalid_transition")

    def test_high_precision_assessment_routes_the_inquiry_to_manual_handling(self) -> None:
        received = self.module.execute(
            ReceiveInquiry("customer-002", "api:message-002", "精密轴类零件"),
            actor=Actor("customer-002", ActorRole.CUSTOMER),
            command_id="api:message-002",
        )
        completed = self.module.execute(
            ConfirmRequirements(
                inquiry_id=received.inquiry.id,
                requirements=RequirementSet(
                    material="40Cr",
                    quantity=10,
                    process="turning",
                    tolerance="±0.005mm",
                    requested_delivery_date="2026-07-20",
                ),
            ),
            actor=Actor("staff-001", ActorRole.STAFF),
            command_id="staff-action-002",
            expected_version=received.inquiry.version,
        )

        assessed = self.module.execute(
            AssessRisk(inquiry_id=received.inquiry.id),
            actor=Actor("rules-v1", ActorRole.SYSTEM),
            command_id="risk-job-002",
            expected_version=completed.inquiry.version,
        )

        self.assertIsInstance(assessed, Applied)
        self.assertEqual(assessed.inquiry.status, InquiryStatus.MANUAL_HANDLING)

    def test_staff_cannot_approve_a_formal_quote(self) -> None:
        submitted = self._quote_waiting_for_review()

        result = self.module.execute(
            DecideQuoteReview(
                inquiry_id=submitted.inquiry.id,
                quote_version=submitted.inquiry.quote_draft.version,
                decision=ReviewDecision.APPROVED,
                note="尝试批准",
            ),
            actor=Actor("staff-001", ActorRole.STAFF),
            command_id="staff-review-001",
            expected_version=submitted.inquiry.version,
        )

        self.assertIsInstance(result, Rejected)
        self.assertEqual(result.error.code, "actor_forbidden")
        self.assertEqual(result.inquiry.status, InquiryStatus.QUOTE_REVIEW_PENDING)
        self.assertIsNone(result.inquiry.formal_quote_version)

    def test_staff_cannot_confirm_quote_delivery(self) -> None:
        submitted = self._quote_waiting_for_review()
        approved = self.module.execute(
            DecideQuoteReview(
                inquiry_id=submitted.inquiry.id,
                quote_version=submitted.inquiry.quote_draft.version,
                decision=ReviewDecision.APPROVED,
            ),
            actor=Actor("owner-001", ActorRole.OWNER),
            command_id="owner-review-for-delivery-001",
            expected_version=submitted.inquiry.version,
        )

        result = self.module.execute(
            MarkFormalQuoteSent(
                inquiry_id=approved.inquiry.id,
                quote_version=approved.inquiry.formal_quote_version,
                delivery_ref="unverified-manual-claim",
            ),
            actor=Actor("staff-001", ActorRole.STAFF),
            command_id="staff-delivery-claim-001",
            expected_version=approved.inquiry.version,
        )

        self.assertIsInstance(result, Rejected)
        self.assertEqual(result.error.code, "actor_forbidden")
        self.assertEqual(result.inquiry.status, InquiryStatus.QUOTE_APPROVED)

    def test_untrusted_system_subject_cannot_confirm_quote_delivery(self) -> None:
        submitted = self._quote_waiting_for_review()
        approved = self.module.execute(
            DecideQuoteReview(
                inquiry_id=submitted.inquiry.id,
                quote_version=submitted.inquiry.quote_draft.version,
                decision=ReviewDecision.APPROVED,
            ),
            actor=Actor("owner-001", ActorRole.OWNER),
            command_id="owner-review-for-untrusted-delivery-001",
            expected_version=submitted.inquiry.version,
        )

        result = self.module.execute(
            MarkFormalQuoteSent(
                inquiry_id=approved.inquiry.id,
                quote_version=approved.inquiry.formal_quote_version,
                delivery_ref="forged-external-receipt",
            ),
            actor=Actor("risk-system", ActorRole.SYSTEM),
            command_id="untrusted-delivery-claim-001",
            expected_version=approved.inquiry.version,
        )

        self.assertIsInstance(result, Rejected)
        self.assertEqual(result.error.code, "actor_forbidden")
        self.assertEqual(result.inquiry.status, InquiryStatus.QUOTE_APPROVED)
        self.assertIsNone(result.inquiry.sent_quote_delivery_ref)

    def test_owner_role_with_the_wrong_identity_cannot_approve_a_quote(self) -> None:
        submitted = self._quote_waiting_for_review()

        result = self.module.execute(
            DecideQuoteReview(
                inquiry_id=submitted.inquiry.id,
                quote_version=submitted.inquiry.quote_draft.version,
                decision=ReviewDecision.APPROVED,
            ),
            actor=Actor("not-the-configured-owner", ActorRole.OWNER),
            command_id="wrong-owner-review-001",
            expected_version=submitted.inquiry.version,
        )

        self.assertIsInstance(result, Rejected)
        self.assertEqual(result.error.code, "actor_forbidden")

    def test_first_owner_review_approves_the_quote_but_not_production(self) -> None:
        submitted = self._quote_waiting_for_review()

        result = self.module.execute(
            DecideQuoteReview(
                inquiry_id=submitted.inquiry.id,
                quote_version=submitted.inquiry.quote_draft.version,
                decision=ReviewDecision.APPROVED,
                note="报价可以发送",
            ),
            actor=Actor("owner-001", ActorRole.OWNER),
            command_id="owner-review-001",
            expected_version=submitted.inquiry.version,
        )

        self.assertIsInstance(result, Applied)
        self.assertEqual(result.inquiry.status, InquiryStatus.QUOTE_APPROVED)
        self.assertEqual(result.inquiry.formal_quote_version, result.inquiry.quote_draft.version)
        self.assertIsNone(result.inquiry.production_release)

    def test_owner_can_revoke_an_approved_quote_before_delivery(self) -> None:
        submitted = self._quote_waiting_for_review()
        approved = self.module.execute(
            DecideQuoteReview(
                inquiry_id=submitted.inquiry.id,
                quote_version=submitted.inquiry.quote_draft.version,
                decision=ReviewDecision.APPROVED,
                note="报价可以发送",
            ),
            actor=Actor("owner-001", ActorRole.OWNER),
            command_id="owner-review-before-drawing-race",
            expected_version=submitted.inquiry.version,
        )

        revoked = self.module.execute(
            DecideQuoteReview(
                inquiry_id=approved.inquiry.id,
                quote_version=approved.inquiry.quote_draft.version,
                decision=ReviewDecision.REJECTED,
                note="发送前收到新版图纸，撤销未发送报价",
            ),
            actor=Actor("owner-001", ActorRole.OWNER),
            command_id="owner-revoke-before-delivery",
            expected_version=approved.inquiry.version,
        )

        self.assertIsInstance(revoked, Applied)
        self.assertEqual(revoked.inquiry.status, InquiryStatus.QUOTE_DRAFT)
        self.assertIsNone(revoked.inquiry.formal_quote)
        self.assertIsNone(revoked.inquiry.formal_quote_version)
        self.assertEqual(
            tuple(review.decision for review in revoked.inquiry.reviews[-2:]),
            (ReviewDecision.APPROVED, ReviewDecision.REJECTED),
        )

    def test_revising_a_rejected_quote_preserves_immutable_quote_history(self) -> None:
        submitted = self._quote_waiting_for_review()
        rejected = self.module.execute(
            DecideQuoteReview(
                inquiry_id=submitted.inquiry.id,
                quote_version=submitted.inquiry.quote_draft.version,
                decision=ReviewDecision.REJECTED,
                note="价格需要调整",
            ),
            actor=Actor("owner-001", ActorRole.OWNER),
            command_id="owner-review-rejected",
            expected_version=submitted.inquiry.version,
        )

        revised = self.module.execute(
            CreateQuoteDraft(
                inquiry_id=rejected.inquiry.id,
                total_minor=130_000,
                currency="CNY",
                mode=QuoteMode.MANUAL,
                pricing_rule_version="manual-revision-v1",
            ),
            actor=Actor("staff-001", ActorRole.STAFF),
            command_id="quote-revision-002",
            expected_version=rejected.inquiry.version,
        )

        self.assertIsInstance(revised, Applied)
        self.assertEqual(tuple(q.version for q in revised.inquiry.quote_history), (1, 2))
        self.assertIsNone(revised.inquiry.formal_quote)

    def test_rejected_quote_can_revise_requirements_before_version_two(self) -> None:
        submitted = self._quote_waiting_for_review()
        rejected = self.module.execute(
            DecideQuoteReview(
                inquiry_id=submitted.inquiry.id,
                quote_version=submitted.inquiry.quote_draft.version,
                decision=ReviewDecision.REJECTED,
                note="drawing material was revised",
            ),
            actor=Actor("owner-001", ActorRole.OWNER),
            command_id="reject-before-requirement-revision",
            expected_version=submitted.inquiry.version,
        )

        revised_requirements = self.module.execute(
            ConfirmRequirements(
                inquiry_id=rejected.inquiry.id,
                requirements=RequirementSet(
                    material="7075-T6",
                    quantity=100,
                    process="3-axis-milling",
                    tolerance="±0.05mm",
                    requested_delivery_date="2026-08-01",
                ),
            ),
            actor=Actor("owner-001", ActorRole.OWNER),
            command_id="revise-rejected-quote-requirements",
            expected_version=rejected.inquiry.version,
        )

        self.assertIsInstance(revised_requirements, Applied)
        self.assertEqual(
            revised_requirements.inquiry.status,
            InquiryStatus.READY_FOR_ASSESSMENT,
        )
        self.assertEqual(revised_requirements.inquiry.requirements.material, "7075-T6")
        self.assertIsNone(revised_requirements.inquiry.risk_assessment)
        self.assertEqual(
            tuple(item.version for item in revised_requirements.inquiry.quote_history),
            (1,),
        )

    def test_owner_cannot_release_production_before_customer_acceptance(self) -> None:
        submitted = self._quote_waiting_for_review()
        approved = self.module.execute(
            DecideQuoteReview(
                inquiry_id=submitted.inquiry.id,
                quote_version=submitted.inquiry.quote_draft.version,
                decision=ReviewDecision.APPROVED,
            ),
            actor=Actor("owner-001", ActorRole.OWNER),
            command_id="owner-review-001",
            expected_version=submitted.inquiry.version,
        )

        result = self.module.execute(
            DecideProductionReview(
                inquiry_id=approved.inquiry.id,
                quote_version=approved.inquiry.formal_quote_version,
                decision=ReviewDecision.APPROVED,
                note="提前放行",
            ),
            actor=Actor("owner-001", ActorRole.OWNER),
            command_id="owner-production-review-001",
            expected_version=approved.inquiry.version,
        )

        self.assertIsInstance(result, Rejected)
        self.assertEqual(result.error.code, "customer_acceptance_required")
        self.assertIsNone(result.inquiry.production_release)

    def test_customer_cannot_accept_a_quote_that_has_not_been_sent(self) -> None:
        submitted = self._quote_waiting_for_review()
        approved = self.module.execute(
            DecideQuoteReview(
                inquiry_id=submitted.inquiry.id,
                quote_version=submitted.inquiry.quote_draft.version,
                decision=ReviewDecision.APPROVED,
            ),
            actor=Actor("owner-001", ActorRole.OWNER),
            command_id="owner-review-001",
            expected_version=submitted.inquiry.version,
        )

        result = self.module.execute(
            RecordCustomerAcceptance(
                inquiry_id=approved.inquiry.id,
                quote_version=approved.inquiry.formal_quote_version,
                evidence_ref="wecom:message-accepted",
            ),
            actor=Actor("customer-001", ActorRole.CUSTOMER),
            command_id="wecom:message-accepted",
            expected_version=approved.inquiry.version,
        )

        self.assertIsInstance(result, Rejected)
        self.assertEqual(result.error.code, "formal_quote_not_sent")

    def test_a_different_customer_cannot_accept_the_quote(self) -> None:
        sent = self._formal_quote_sent()

        result = self.module.execute(
            RecordCustomerAcceptance(
                inquiry_id=sent.inquiry.id,
                quote_version=sent.inquiry.sent_quote_version,
                evidence_ref="wecom:message-forged",
            ),
            actor=Actor("different-customer", ActorRole.CUSTOMER),
            command_id="wecom:message-forged",
            expected_version=sent.inquiry.version,
        )

        self.assertIsInstance(result, Rejected)
        self.assertEqual(result.error.code, "actor_forbidden")

    def test_second_owner_review_is_required_before_production_release(self) -> None:
        submitted = self._quote_waiting_for_review()
        approved = self.module.execute(
            DecideQuoteReview(
                inquiry_id=submitted.inquiry.id,
                quote_version=submitted.inquiry.quote_draft.version,
                decision=ReviewDecision.APPROVED,
            ),
            actor=Actor("owner-001", ActorRole.OWNER),
            command_id="owner-review-001",
            expected_version=submitted.inquiry.version,
        )
        sent = self.module.execute(
            MarkFormalQuoteSent(
                inquiry_id=approved.inquiry.id,
                quote_version=approved.inquiry.formal_quote_version,
                delivery_ref="wecom:outbound-001",
            ),
            actor=Actor("quote-delivery-adapter", ActorRole.SYSTEM),
            command_id="wecom:outbound-001",
            expected_version=approved.inquiry.version,
        )
        accepted = self.module.execute(
            RecordCustomerAcceptance(
                inquiry_id=sent.inquiry.id,
                quote_version=sent.inquiry.sent_quote_version,
                evidence_ref="wecom:message-accepted",
            ),
            actor=Actor("customer-001", ActorRole.CUSTOMER),
            command_id="wecom:message-accepted",
            expected_version=sent.inquiry.version,
        )

        self.assertIsNone(accepted.inquiry.production_release)
        self.assertEqual(accepted.inquiry.status, InquiryStatus.PRODUCTION_REVIEW_PENDING)

        released = self.module.execute(
            DecideProductionReview(
                inquiry_id=accepted.inquiry.id,
                quote_version=accepted.inquiry.customer_acceptance.quote_version,
                decision=ReviewDecision.APPROVED,
                note="允许生产",
            ),
            actor=Actor("owner-001", ActorRole.OWNER),
            command_id="owner-production-review-001",
            expected_version=accepted.inquiry.version,
        )

        self.assertIsInstance(released, Applied)
        self.assertEqual(released.inquiry.status, InquiryStatus.PRODUCTION_RELEASED)
        self.assertEqual(released.inquiry.production_release.quote_version, 1)
        self.assertEqual(len(released.inquiry.reviews), 2)

        reset_attempt = self.module.execute(
            ConfirmRequirements(
                inquiry_id=released.inquiry.id,
                requirements=RequirementSet(material="changed-after-release", quantity=1),
                missing_fields=("process",),
            ),
            actor=Actor("staff-001", ActorRole.STAFF),
            command_id="illegal-reset-after-release",
            expected_version=released.inquiry.version,
        )
        self.assertIsInstance(reset_attempt, Rejected)
        self.assertEqual(reset_attempt.inquiry.status, InquiryStatus.PRODUCTION_RELEASED)
        self.assertIsNotNone(reset_attempt.inquiry.production_release)


if __name__ == "__main__":
    unittest.main()
