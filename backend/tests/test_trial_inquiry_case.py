from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta

from factory_rfq.domain.model import (
    InquiryStatus,
    InquiryView,
    OperatingMode,
    RequirementSet,
)
from factory_rfq.trial.contracts import (
    CandidateHistoryEntry,
    CandidateRequirement,
    ConversationStatus,
    ConversationView,
    CustomerMessage,
    DrawingAnalysisSnapshot,
    DrawingCustomerConfirmation,
    DrawingFactSnapshot,
    DrawingPackageSnapshot,
    DrawingReviewCandidateSnapshot,
    DrawingReviewItemSnapshot,
    DrawingReviewType,
)
from factory_rfq.trial.inquiry_case import (
    InquiryFieldSource,
    InquiryFieldStatus,
    build_inquiry_case_snapshot,
)

NOW = datetime(2026, 7, 22, 9, 0, tzinfo=UTC)


class InquiryCaseSnapshotTests(unittest.TestCase):
    def test_fingerprint_binds_drawing_and_knowledge_versions_not_capture_time(self) -> None:
        message = CustomerMessage(
            id="message-001",
            conversation_id="conversation-001",
            source_message_id="source-001",
            redacted_text="数量1000件，15天左右。",
            received_at=NOW,
            accepted_for_processing=True,
        )
        conversation = ConversationView(
            id="conversation-001",
            inquiry_id="inquiry-001",
            customer_ref="customer-001",
            status=ConversationStatus.OPEN,
            closure_reason=None,
            reopened_from_conversation_id=None,
            messages=(message,),
            responses=(),
            requirements=(),
            evaluations=(),
            guided_fields=(),
            owner_tasks=(),
        )
        analysis = DrawingAnalysisSnapshot(
            attachment_id="attachment-001",
            attachment_sha256="a" * 64,
            disposition="analyzed",
            facts=(
                DrawingFactSnapshot(
                    kind="material",
                    value="6061-T6",
                    confidence=0.99,
                    evidence_ref=f"drawing:{'a' * 64}:page:1:line:1",
                    requires_owner_confirmation=False,
                ),
            ),
            blocker_codes=(),
            parser_version="fixture-v1",
        )
        package = DrawingPackageSnapshot(
            message_id="message-drawing",
            analysis_revision_id="drawing-revision-001",
            analyses=(analysis,),
            decisions=(),
            pending=False,
        )

        first = build_inquiry_case_snapshot(
            conversation=conversation,
            drawing_package=package,
            model_version="deepseek-v4-pro",
            rule_version="rules-v1",
            knowledge_version="knowledge-v1",
            captured_at=NOW,
            inquiry_version=3,
        )
        replayed = build_inquiry_case_snapshot(
            conversation=conversation,
            drawing_package=package,
            model_version="deepseek-v4-pro",
            rule_version="rules-v1",
            knowledge_version="knowledge-v1",
            captured_at=NOW + timedelta(hours=1),
            inquiry_version=3,
        )
        changed_knowledge = build_inquiry_case_snapshot(
            conversation=conversation,
            drawing_package=package,
            model_version="deepseek-v4-pro",
            rule_version="rules-v1",
            knowledge_version="knowledge-v2",
            captured_at=NOW,
            inquiry_version=3,
        )
        changed_inquiry = build_inquiry_case_snapshot(
            conversation=conversation,
            drawing_package=package,
            model_version="deepseek-v4-pro",
            rule_version="rules-v1",
            knowledge_version="knowledge-v1",
            captured_at=NOW,
            inquiry_version=4,
        )

        self.assertEqual(first.input_fingerprint, replayed.input_fingerprint)
        self.assertNotEqual(first.input_fingerprint, changed_knowledge.input_fingerprint)
        self.assertNotEqual(first.input_fingerprint, changed_inquiry.input_fingerprint)
        self.assertEqual(first.inquiry_version, 3)
        material = next(field for field in first.fields if field.field == "material")
        self.assertEqual(material.value, "6061-T6")
        self.assertEqual(material.source, InquiryFieldSource.DRAWING)
        self.assertEqual(material.status, InquiryFieldStatus.OBSERVED)
        self.assertTrue(
            any(
                field.field == "quantity" and field.status is InquiryFieldStatus.MISSING
                for field in first.fields
            )
        )

    def test_uncertain_drawing_fact_does_not_satisfy_required_quote_input(self) -> None:
        message = CustomerMessage(
            id="message-uncertain",
            conversation_id="conversation-uncertain",
            source_message_id="source-uncertain",
            redacted_text="请按图报价。",
            received_at=NOW,
            accepted_for_processing=True,
        )
        conversation = ConversationView(
            id="conversation-uncertain",
            inquiry_id="inquiry-uncertain",
            customer_ref="customer-uncertain",
            status=ConversationStatus.OPEN,
            closure_reason=None,
            reopened_from_conversation_id=None,
            messages=(message,),
            responses=(),
            requirements=(),
            evaluations=(),
            guided_fields=(),
            owner_tasks=(),
        )
        analysis = DrawingAnalysisSnapshot(
            attachment_id="attachment-uncertain",
            attachment_sha256="b" * 64,
            disposition="review_required",
            facts=(
                DrawingFactSnapshot(
                    kind="material",
                    value="6061-T6",
                    confidence=0.41,
                    evidence_ref=f"drawing:{'b' * 64}:page:1:line:1",
                    requires_owner_confirmation=True,
                ),
            ),
            blocker_codes=(),
            parser_version="fixture-v1",
        )

        snapshot = build_inquiry_case_snapshot(
            conversation=conversation,
            drawing_package=DrawingPackageSnapshot(
                message_id="message-uncertain",
                analysis_revision_id="drawing-revision-uncertain",
                analyses=(analysis,),
                decisions=(),
                pending=False,
            ),
            model_version="deepseek-v4-pro",
            rule_version="rules-v1",
            knowledge_version="knowledge-v1",
            captured_at=NOW,
        )

        material_rows = tuple(item for item in snapshot.fields if item.field == "material")
        self.assertEqual(
            {item.status for item in material_rows},
            {InquiryFieldStatus.UNCERTAIN, InquiryFieldStatus.MISSING},
        )

    def test_review_candidate_uses_the_same_quote_field_mapping_as_verified_facts(self) -> None:
        message = CustomerMessage(
            id="message-tolerance-review",
            conversation_id="conversation-tolerance-review",
            source_message_id="source-tolerance-review",
            redacted_text="请按图报价，数量 100 件。",
            received_at=NOW,
            accepted_for_processing=True,
        )
        conversation = ConversationView(
            id="conversation-tolerance-review",
            inquiry_id="inquiry-tolerance-review",
            customer_ref="customer-tolerance-review",
            status=ConversationStatus.OPEN,
            closure_reason=None,
            reopened_from_conversation_id=None,
            messages=(message,),
            responses=(),
            requirements=(),
            evaluations=(),
            guided_fields=(),
            owner_tasks=(),
        )
        sha256 = "c" * 64
        analysis = DrawingAnalysisSnapshot(
            attachment_id="attachment-tolerance-review",
            attachment_sha256=sha256,
            disposition="review_required",
            facts=(),
            blocker_codes=("drawing_fact_low_confidence:dimensional_tolerance",),
            parser_version="fixture-v1",
            review_items=(
                DrawingReviewItemSnapshot(
                    id="review-dimensional-tolerance",
                    review_type=DrawingReviewType.UNCERTAIN,
                    code="drawing_fact_low_confidence",
                    severity="blocker",
                    affected_field="dimensional_tolerance",
                    candidates=(
                        DrawingReviewCandidateSnapshot(
                            id="candidate-dimensional-tolerance",
                            value="Ø39.5 ±0.1 mm",
                            confidence=0.82,
                        ),
                    ),
                    relation="scope_uncertain",
                    resolution_mode="choose_one",
                ),
            ),
        )

        snapshot = build_inquiry_case_snapshot(
            conversation=conversation,
            drawing_package=DrawingPackageSnapshot(
                message_id=message.id,
                analysis_revision_id="drawing-revision-tolerance-review",
                analyses=(analysis,),
                decisions=(),
                pending=False,
            ),
            model_version="deepseek-v4-pro",
            rule_version="rules-v1",
            knowledge_version="knowledge-v1",
            captured_at=NOW,
        )

        self.assertTrue(
            any(
                item.field == "tolerance"
                and item.status is InquiryFieldStatus.UNCERTAIN
                and item.value == "Ø39.5 ±0.1 mm"
                for item in snapshot.fields
            )
        )
        self.assertFalse(
            any(item.field == "dimensional_tolerance" for item in snapshot.fields)
        )

    def test_authoritative_requirements_override_stale_trial_candidates(self) -> None:
        message = CustomerMessage(
            id="message-authoritative",
            conversation_id="conversation-authoritative",
            source_message_id="source-authoritative",
            redacted_text="Material was initially 6061-T6.",
            received_at=NOW,
            accepted_for_processing=True,
        )
        conversation = ConversationView(
            id="conversation-authoritative",
            inquiry_id="inquiry-authoritative",
            customer_ref="customer-authoritative",
            status=ConversationStatus.OPEN,
            closure_reason=None,
            reopened_from_conversation_id=None,
            messages=(message,),
            responses=(),
            requirements=(
                CandidateRequirement(
                    field="material",
                    current_value="6061-T6",
                    current_value_confirmed=False,
                    has_conflict=False,
                    history=(
                        CandidateHistoryEntry(
                            id="candidate-material-6061",
                            value="6061-T6",
                            source_message_id=message.id,
                            response_id="response-001",
                            confirmed=False,
                            recorded_at=NOW,
                        ),
                    ),
                ),
            ),
            evaluations=(),
            guided_fields=(),
            owner_tasks=(),
        )
        inquiry = InquiryView(
            id="inquiry-authoritative",
            customer_ref="customer-authoritative",
            source_ref="trial:conversation-authoritative",
            initial_message=message.redacted_text,
            status=InquiryStatus.READY_FOR_ASSESSMENT,
            version=4,
            created_at=NOW,
            updated_at=NOW + timedelta(minutes=1),
            attachments=(),
            requirements=RequirementSet(material="7075-T6", quantity=250),
            missing_fields=("tolerance",),
            risk_assessment=None,
            quote_draft=None,
            quote_history=(),
            formal_quote=None,
            formal_quote_version=None,
            sent_quote_version=None,
            sent_quote_delivery_ref=None,
            customer_acceptance=None,
            production_release=None,
            production_release_revocations=(),
            reviews=(),
            audit_events=(),
            operating_mode=OperatingMode.SIMULATION,
        )
        drawing_sha256 = "d" * 64
        drawing_package = DrawingPackageSnapshot(
            message_id=message.id,
            analysis_revision_id="drawing-revision-authoritative",
            analyses=(
                DrawingAnalysisSnapshot(
                    attachment_id="attachment-authoritative",
                    attachment_sha256=drawing_sha256,
                    disposition="analyzed",
                    facts=(
                        DrawingFactSnapshot(
                            kind="material",
                            value="6061-T6",
                            confidence=0.99,
                            evidence_ref=(
                                f"drawing:{drawing_sha256}:page:1:region:material"
                            ),
                            requires_owner_confirmation=False,
                        ),
                    ),
                    blocker_codes=(),
                    parser_version="fixture-v1",
                ),
            ),
            decisions=(),
            pending=False,
        )

        snapshot = build_inquiry_case_snapshot(
            conversation=conversation,
            drawing_package=drawing_package,
            model_version="deepseek-v4-pro",
            rule_version="rules-v1",
            knowledge_version="knowledge-v1",
            captured_at=NOW + timedelta(minutes=2),
            inquiry_version=inquiry.version,
            authoritative_inquiry=inquiry,
        )

        materials = tuple(
            item for item in snapshot.fields if item.field == "material"
        )
        authoritative_material = next(
            item for item in materials if item.source is InquiryFieldSource.OWNER
        )
        superseded_drawing_material = next(
            item for item in materials if item.source is InquiryFieldSource.DRAWING
        )
        self.assertEqual(authoritative_material.value, "7075-T6")
        self.assertEqual(authoritative_material.status, InquiryFieldStatus.CONFIRMED)
        self.assertEqual(superseded_drawing_material.value, "6061-T6")
        self.assertEqual(
            superseded_drawing_material.status,
            InquiryFieldStatus.CONFLICT,
        )
        self.assertEqual(
            superseded_drawing_material.evidence_refs,
            (f"drawing:{drawing_sha256}:page:1:region:material",),
        )
        quantity = next(item for item in snapshot.fields if item.field == "quantity")
        self.assertEqual(quantity.value, "250")
        self.assertEqual(quantity.status, InquiryFieldStatus.CONFIRMED)

    def test_customer_confirmed_drawing_units_become_confirmed_case_fields(
        self,
    ) -> None:
        message = CustomerMessage(
            id="message-unit-answer",
            conversation_id="conversation-unit-answer",
            source_message_id="source-unit-answer",
            redacted_text="是的",
            received_at=NOW,
            accepted_for_processing=True,
        )
        conversation = ConversationView(
            id="conversation-unit-answer",
            inquiry_id="inquiry-unit-answer",
            customer_ref="customer-unit-answer",
            status=ConversationStatus.OPEN,
            closure_reason=None,
            reopened_from_conversation_id=None,
            messages=(message,),
            responses=(),
            requirements=(),
            evaluations=(),
            guided_fields=(),
            owner_tasks=(),
        )
        package = DrawingPackageSnapshot(
            message_id="message-drawing",
            analysis_revision_id="revision-unit-answer",
            analyses=(
                DrawingAnalysisSnapshot(
                    attachment_id="attachment-unit-answer",
                    attachment_sha256="e" * 64,
                    disposition="review_required",
                    facts=(),
                    blocker_codes=("drawing_unit_not_declared",),
                    parser_version="fixture-v1",
                ),
            ),
            decisions=(),
            pending=False,
            customer_confirmations=(
                DrawingCustomerConfirmation(
                    field="weight_unit",
                    value="g",
                    source_message_id=message.id,
                    response_id="response-unit-question",
                ),
                DrawingCustomerConfirmation(
                    field="drawing_unit",
                    value="mm",
                    source_message_id=message.id,
                    response_id="response-unit-question",
                ),
            ),
        )

        snapshot = build_inquiry_case_snapshot(
            conversation=conversation,
            drawing_package=package,
            model_version="deepseek-v4-pro",
            rule_version="rules-v1",
            knowledge_version="knowledge-v1",
            captured_at=NOW + timedelta(minutes=1),
        )

        by_field = {
            field.field: field
            for field in snapshot.fields
            if field.field in {"weight_unit", "drawing_unit"}
        }
        self.assertEqual(by_field["weight_unit"].value, "g")
        self.assertEqual(by_field["drawing_unit"].value, "mm")
        self.assertTrue(
            all(
                field.status is InquiryFieldStatus.CONFIRMED
                and field.source is InquiryFieldSource.CUSTOMER
                for field in by_field.values()
            )
        )


if __name__ == "__main__":
    unittest.main()
