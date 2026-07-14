from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta

from factory_rfq.domain.process import (
    AttachmentProcessingAttempt,
    AttachmentProcessingStatus,
    CustomerDecision,
    CustomerDecisionKind,
    DeliveryAttempt,
    DeliveryAttemptStatus,
    ManualWorkItem,
    ManualWorkItemStatus,
    PricingRun,
    PricingRunStatus,
    ProductionHandoff,
    ProductionHandoffStatus,
    ProductionReleaseRevocation,
    QuoteLine,
    QuoteLineStatus,
    RequirementFact,
    RequirementRevision,
    RequirementRevisionStatus,
)

NOW = datetime(2026, 7, 13, 10, 0, tzinfo=UTC)


class ProcessEntityTests(unittest.TestCase):
    def test_requirement_revision_is_confirmed_with_versioned_evidence(self) -> None:
        draft = RequirementRevision.draft(
            id="requirements-002",
            inquiry_id="inquiry-001",
            revision_no=2,
            based_on_inquiry_version=4,
            facts=(
                RequirementFact("material", "6061-T6", "message-014"),
                RequirementFact("quantity", 100, "message-014"),
            ),
            unknown_fields=("tolerance",),
            evidence_refs=("message-014",),
            created_at=NOW,
        )

        confirmed = draft.confirm(
            confirmed_by="staff-001",
            evidence_ref="staff-check-002",
            at=NOW + timedelta(minutes=5),
        )

        self.assertEqual(draft.status, RequirementRevisionStatus.DRAFT)
        self.assertEqual(confirmed.status, RequirementRevisionStatus.CONFIRMED)
        self.assertEqual(confirmed.version, 2)
        self.assertEqual(confirmed.confirmed_at, NOW + timedelta(minutes=5))
        self.assertEqual(confirmed.confirmed_by, "staff-001")
        self.assertEqual(
            confirmed.evidence_refs,
            ("message-014", "staff-check-002"),
        )

    def test_failed_attachment_processing_can_be_retried_without_losing_evidence(self) -> None:
        queued = AttachmentProcessingAttempt.queued(
            id="attachment-attempt-001",
            inquiry_id="inquiry-001",
            attachment_id="attachment-001",
            attachment_sha256="a" * 64,
            attempt_no=1,
            based_on_requirement_revision=2,
            processor="vendor-cad-parser",
            processor_version="3.2.0",
            evidence_refs=("archive-record-001",),
            created_at=NOW,
        )

        running = queued.start(at=NOW + timedelta(minutes=1))
        failed = running.fail(
            error_code="parser_timeout",
            evidence_ref="parser-log-001",
            at=NOW + timedelta(minutes=3),
        )
        retry = failed.retry(
            id="attachment-attempt-002",
            processor_version="3.2.1",
            evidence_ref="retry-request-001",
            at=NOW + timedelta(minutes=4),
        )

        self.assertEqual(failed.status, AttachmentProcessingStatus.FAILED)
        self.assertEqual(failed.finished_at, NOW + timedelta(minutes=3))
        self.assertEqual(failed.version, 3)
        self.assertEqual(failed.evidence_refs[-1], "parser-log-001")
        self.assertEqual(retry.status, AttachmentProcessingStatus.QUEUED)
        self.assertEqual(retry.attempt_no, 2)
        self.assertEqual(retry.previous_attempt_id, failed.id)
        self.assertEqual(retry.processor_version, "3.2.1")

    def test_manual_work_item_records_assignment_waiting_and_resolution(self) -> None:
        opened = ManualWorkItem.open(
            id="manual-work-001",
            inquiry_id="inquiry-001",
            based_on_requirement_revision=2,
            reason_codes=("tight_tolerance", "drawing_requires_review"),
            evidence_refs=("risk-assessment-002",),
            created_at=NOW,
            due_at=NOW + timedelta(hours=8),
        )

        assigned = opened.assign(assignee_id="staff-001", at=NOW + timedelta(minutes=2))
        waiting = assigned.wait_for_customer(
            evidence_ref="clarification-question-001",
            at=NOW + timedelta(minutes=10),
        )
        resolved = waiting.resolve(
            resolution="customer_confirmed_surface_finish",
            evidence_ref="customer-message-015",
            at=NOW + timedelta(hours=1),
        )

        self.assertEqual(waiting.status, ManualWorkItemStatus.WAITING_FOR_CUSTOMER)
        self.assertEqual(resolved.status, ManualWorkItemStatus.RESOLVED)
        self.assertEqual(resolved.assignee_id, "staff-001")
        self.assertEqual(resolved.version, 4)
        self.assertEqual(resolved.resolved_at, NOW + timedelta(hours=1))
        self.assertEqual(resolved.evidence_refs[-1], "customer-message-015")

    def test_pricing_run_preserves_rule_versions_and_evidenced_quote_lines(self) -> None:
        line = QuoteLine.calculated(
            id="quote-line-001",
            inquiry_item_ref="item-001",
            description="6061-T6 milling",
            quantity=100,
            unit_price_minor=1_250,
            currency="CNY",
            based_on_requirement_revision=2,
            pricing_rule_version="pricing-v3",
            evidence_refs=("tool-result-001",),
            calculated_at=NOW + timedelta(minutes=2),
        )
        queued = PricingRun.queued(
            id="pricing-run-001",
            inquiry_id="inquiry-001",
            attempt_no=1,
            based_on_requirement_revision=2,
            factory_catalog_version="factory-2026-07",
            cost_rule_version="cost-v4",
            capacity_rule_version="capacity-v2",
            quality_rule_version="quality-v5",
            currency="CNY",
            evidence_refs=("requirements-002",),
            created_at=NOW,
        )

        completed = queued.start(at=NOW + timedelta(minutes=1)).succeed(
            lines=(line,),
            evidence_ref="pricing-result-001",
            at=NOW + timedelta(minutes=3),
        )

        self.assertEqual(line.status, QuoteLineStatus.CALCULATED)
        self.assertEqual(line.subtotal_minor, 125_000)
        self.assertEqual(completed.status, PricingRunStatus.SUCCEEDED)
        self.assertEqual(completed.total_minor, 125_000)
        self.assertEqual(completed.version, 3)
        self.assertEqual(completed.cost_rule_version, "cost-v4")
        self.assertEqual(completed.evidence_refs[-1], "pricing-result-001")

    def test_failed_quote_delivery_can_retry_without_losing_the_first_attempt(self) -> None:
        queued = DeliveryAttempt.queued(
            id="delivery-001",
            inquiry_id="inquiry-001",
            quote_version=2,
            attempt_no=1,
            channel="wecom",
            recipient_ref="customer-001",
            evidence_refs=("quote:2",),
            created_at=NOW,
        )

        failed = queued.start(at=NOW).fail(
            error_code="channel_timeout",
            evidence_ref="channel:error-001",
            at=NOW + timedelta(minutes=1),
        )
        retried = failed.retry(
            id="delivery-002",
            evidence_ref="operator:retry-001",
            at=NOW + timedelta(minutes=2),
        )

        self.assertEqual(failed.status, DeliveryAttemptStatus.FAILED)
        self.assertEqual(retried.status, DeliveryAttemptStatus.QUEUED)
        self.assertEqual(retried.previous_attempt_id, failed.id)
        self.assertEqual(retried.attempt_no, 2)
        self.assertIn("channel:error-001", retried.evidence_refs)

    def test_customer_rejection_and_change_request_are_preserved_as_decisions(self) -> None:
        rejected = CustomerDecision.record(
            id="decision-001",
            inquiry_id="inquiry-001",
            quote_version=2,
            kind=CustomerDecisionKind.REJECTED,
            customer_id="customer-001",
            evidence_ref="wecom:message-020",
            note="价格超出预算",
            recorded_at=NOW,
        )
        changed = CustomerDecision.record(
            id="decision-002",
            inquiry_id="inquiry-001",
            quote_version=2,
            kind=CustomerDecisionKind.CHANGE_REQUESTED,
            customer_id="customer-001",
            evidence_ref="wecom:message-021",
            note="数量改为 200 件",
            recorded_at=NOW + timedelta(minutes=5),
        )

        self.assertEqual(rejected.kind, CustomerDecisionKind.REJECTED)
        self.assertEqual(changed.kind, CustomerDecisionKind.CHANGE_REQUESTED)
        self.assertNotEqual(rejected.evidence_ref, changed.evidence_ref)

    def test_production_release_revocation_and_handoff_ack_are_separate_facts(self) -> None:
        revocation = ProductionReleaseRevocation.record(
            id="revocation-001",
            inquiry_id="inquiry-001",
            production_release_id="release-001",
            quote_version=2,
            revoked_by="owner-001",
            reason_code="customer_cancelled",
            evidence_ref="wecom:message-030",
            revoked_at=NOW,
        )
        queued = ProductionHandoff.queued(
            id="handoff-001",
            inquiry_id="inquiry-001",
            production_release_id="release-001",
            quote_version=2,
            requirement_revision=3,
            attachment_ids=("attachment-001",),
            destination="mes",
            evidence_refs=("release:release-001",),
            created_at=NOW,
        )
        acknowledged = queued.start(at=NOW).acknowledge(
            downstream_ref="mes:work-order-001",
            evidence_ref="mes:ack-001",
            at=NOW + timedelta(minutes=1),
        )

        self.assertEqual(revocation.production_release_id, "release-001")
        self.assertEqual(acknowledged.status, ProductionHandoffStatus.ACKNOWLEDGED)
        self.assertEqual(acknowledged.downstream_ref, "mes:work-order-001")


if __name__ == "__main__":
    unittest.main()
