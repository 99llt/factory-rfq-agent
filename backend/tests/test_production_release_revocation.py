from __future__ import annotations

import unittest
from datetime import UTC, datetime
from itertools import count

from factory_rfq.adapters.memory import InMemoryInquiryRepository
from factory_rfq.application.inquiry_module import InquiryModule
from factory_rfq.application.result_codec import decode_result, encode_result
from factory_rfq.domain.commands import (
    AssessRisk,
    ConfirmRequirements,
    CreateQuoteDraft,
    DecideProductionReview,
    DecideQuoteReview,
    MarkFormalQuoteSent,
    ReceiveInquiry,
    RecordCustomerAcceptance,
    RevokeProductionRelease,
    SubmitQuoteDraft,
)
from factory_rfq.domain.model import (
    Actor,
    ActorRole,
    Applied,
    InquiryStatus,
    QuoteMode,
    Rejected,
    RequirementSet,
    ReviewDecision,
)


class ProductionReleaseRevocationTests(unittest.TestCase):
    def setUp(self) -> None:
        ids = count(1)
        self.module = InquiryModule(
            repository=InMemoryInquiryRepository(),
            clock=lambda: datetime(2026, 7, 13, 10, 0, tzinfo=UTC),
            id_factory=lambda: f"id-{next(ids):03d}",
            owner_actor_id="owner-001",
            quote_delivery_actor_id="quote-delivery-adapter",
        )

    def _release(self) -> Applied:
        received = self.module.execute(
            ReceiveInquiry("customer-001", "api:release-001", "普通铝件 100 件"),
            actor=Actor("customer-001", ActorRole.CUSTOMER),
            command_id="receive-001",
        )
        self.assertIsInstance(received, Applied)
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
            command_id="requirements-001",
            expected_version=received.inquiry.version,
        )
        self.assertIsInstance(completed, Applied)
        assessed = self.module.execute(
            AssessRisk(received.inquiry.id),
            actor=Actor("risk-v1", ActorRole.SYSTEM),
            command_id="risk-001",
            expected_version=completed.inquiry.version,
        )
        self.assertIsInstance(assessed, Applied)
        drafted = self.module.execute(
            CreateQuoteDraft(
                inquiry_id=received.inquiry.id,
                total_minor=125_000,
                currency="CNY",
                mode=QuoteMode.AUTOMATIC,
                pricing_rule_version="pricing-v1",
            ),
            actor=Actor("pricing-v1", ActorRole.SYSTEM),
            command_id="draft-001",
            expected_version=assessed.inquiry.version,
        )
        self.assertIsInstance(drafted, Applied)
        submitted = self.module.execute(
            SubmitQuoteDraft(received.inquiry.id, quote_version=1),
            actor=Actor("staff-001", ActorRole.STAFF),
            command_id="submit-001",
            expected_version=drafted.inquiry.version,
        )
        self.assertIsInstance(submitted, Applied)
        approved = self.module.execute(
            DecideQuoteReview(
                received.inquiry.id,
                quote_version=1,
                decision=ReviewDecision.APPROVED,
            ),
            actor=Actor("owner-001", ActorRole.OWNER),
            command_id="quote-review-001",
            expected_version=submitted.inquiry.version,
        )
        self.assertIsInstance(approved, Applied)
        sent = self.module.execute(
            MarkFormalQuoteSent(received.inquiry.id, quote_version=1, delivery_ref="msg-001"),
            actor=Actor("quote-delivery-adapter", ActorRole.SYSTEM),
            command_id="send-001",
            expected_version=approved.inquiry.version,
        )
        self.assertIsInstance(sent, Applied)
        accepted = self.module.execute(
            RecordCustomerAcceptance(
                received.inquiry.id,
                quote_version=1,
                evidence_ref="msg-accepted-001",
            ),
            actor=Actor("customer-001", ActorRole.CUSTOMER),
            command_id="accept-001",
            expected_version=sent.inquiry.version,
        )
        self.assertIsInstance(accepted, Applied)
        released = self.module.execute(
            DecideProductionReview(
                received.inquiry.id,
                quote_version=1,
                decision=ReviewDecision.APPROVED,
                note="允许生产",
            ),
            actor=Actor("owner-001", ActorRole.OWNER),
            command_id="production-review-001",
            expected_version=accepted.inquiry.version,
        )
        self.assertIsInstance(released, Applied)
        return released

    def test_fixed_owner_can_revoke_a_release_without_deleting_the_release_fact(self) -> None:
        released = self._release()

        revoked = self.module.execute(
            RevokeProductionRelease(
                inquiry_id=released.inquiry.id,
                reason_code="customer_cancelled",
                evidence_ref="wecom:message-030",
            ),
            actor=Actor("owner-001", ActorRole.OWNER),
            command_id="revoke-001",
            expected_version=released.inquiry.version,
        )

        self.assertIsInstance(revoked, Applied)
        self.assertEqual(revoked.inquiry.status, InquiryStatus.PRODUCTION_RELEASE_REVOKED)
        self.assertIsNotNone(revoked.inquiry.production_release)
        self.assertEqual(len(revoked.inquiry.production_release_revocations), 1)
        fact = revoked.inquiry.production_release_revocations[0]
        self.assertEqual(fact.production_release_id, released.inquiry.production_release.id)
        self.assertEqual(fact.reason_code, "customer_cancelled")
        self.assertEqual(fact.evidence_ref, "wecom:message-030")
        self.assertEqual(revoked.inquiry.audit_events[-1].action, "revoke_production_release")

        replayed = decode_result(encode_result(revoked))
        self.assertEqual(replayed, revoked)

    def test_staff_cannot_revoke_a_production_release(self) -> None:
        released = self._release()

        rejected = self.module.execute(
            RevokeProductionRelease(
                inquiry_id=released.inquiry.id,
                reason_code="capacity_lost",
                evidence_ref="schedule:event-001",
            ),
            actor=Actor("staff-001", ActorRole.STAFF),
            command_id="revoke-forbidden-001",
            expected_version=released.inquiry.version,
        )

        self.assertIsInstance(rejected, Rejected)
        self.assertEqual(rejected.error.code, "actor_forbidden")
        self.assertEqual(rejected.inquiry.status, InquiryStatus.PRODUCTION_RELEASED)
        self.assertEqual(rejected.inquiry.production_release_revocations, ())

    def test_revocation_requires_reason_and_evidence(self) -> None:
        released = self._release()

        rejected = self.module.execute(
            RevokeProductionRelease(
                inquiry_id=released.inquiry.id,
                reason_code=" ",
                evidence_ref="",
            ),
            actor=Actor("owner-001", ActorRole.OWNER),
            command_id="revoke-invalid-001",
            expected_version=released.inquiry.version,
        )

        self.assertIsInstance(rejected, Rejected)
        self.assertEqual(rejected.error.code, "invalid_revocation")
        self.assertEqual(rejected.inquiry.status, InquiryStatus.PRODUCTION_RELEASED)


if __name__ == "__main__":
    unittest.main()
