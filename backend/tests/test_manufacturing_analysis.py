from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime

from factory_rfq.manufacturing import (
    ManualWorkType,
    ManufacturingAnalysisModule,
    QuoteAnalysisStatus,
)
from factory_rfq.manufacturing.contracts import (
    manufacturing_analysis_from_payload,
    manufacturing_analysis_payload,
)
from factory_rfq.trial.contracts import (
    DrawingAnalysisSnapshot,
    DrawingReviewCandidateSnapshot,
    DrawingReviewItemSnapshot,
    DrawingReviewType,
)
from factory_rfq.trial.inquiry_case import (
    InquiryAttachmentSnapshot,
    InquiryCaseSnapshot,
    InquiryFieldSnapshot,
    InquiryFieldSource,
    InquiryFieldStatus,
)

NOW = datetime(2026, 7, 22, 10, 0, tzinfo=UTC)


def _field(
    field: str,
    value: str,
    *,
    kind: str | None = None,
    evidence: str,
    source: InquiryFieldSource = InquiryFieldSource.DRAWING,
    status: InquiryFieldStatus = InquiryFieldStatus.OBSERVED,
    confidence: float | None = 0.98,
) -> InquiryFieldSnapshot:
    return InquiryFieldSnapshot(
        field=field,
        value=value,
        source=source,
        status=status,
        evidence_refs=(evidence,),
        updated_at=NOW,
        observation_kind=kind,
        confidence=confidence,
    )


class ManufacturingAnalysisModuleTests(unittest.TestCase):
    def test_manual_work_taxonomy_is_closed_to_the_six_owner_routes(self) -> None:
        self.assertEqual(
            {item.value for item in ManualWorkType},
            {
                "customer_question",
                "internal_engineering",
                "quick_confirm",
                "system_retry",
                "hidden",
                "quote_blocker",
            },
        )

    def test_analyze_turns_drawing_facts_into_a_bounded_quote_brief(self) -> None:
        case = InquiryCaseSnapshot(
            conversation_id="conversation-001",
            inquiry_id="inquiry-001",
            latest_message_id="message-002",
            latest_message_text="数量1000件，15天左右，其他按图纸。",
            fields=(
                _field("material", "6061-T6", kind="material", evidence="drawing:material"),
                _field("thread", "M42×4(P1)-6g", kind="thread", evidence="drawing:thread:1"),
                _field("thread", "M43×0.5-6H", kind="thread", evidence="drawing:thread:2"),
                _field(
                    "surface_treatment",
                    "#120喷砂 + 黑色硬质阳极氧化",
                    kind="surface_treatment",
                    evidence="drawing:surface",
                ),
                _field(
                    "tolerance",
                    "同轴度 0.05 mm",
                    kind="geometric_tolerance",
                    evidence="drawing:gdt",
                ),
                _field(
                    "technical_note",
                    "未注尺寸按3D模型；A面不允许接触痕",
                    kind="technical_note",
                    evidence="drawing:note",
                ),
                _field(
                    "quantity",
                    "1000",
                    evidence="message:002",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
                _field(
                    "requested_delivery_date",
                    "15天左右",
                    evidence="message:002",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
            ),
            drawing_message_id="message-001",
            analysis_revision_id="drawing-revision-001",
            drawing_analyses=(),
            decision_ids=(),
            knowledge_version="knowledge-v1",
            rule_version="rules-v1",
            model_version="deepseek-v4-pro",
            input_fingerprint="a" * 64,
            captured_at=NOW,
            inquiry_version=7,
            inquiry_input_fingerprint="c" * 64,
            attachments=(
                InquiryAttachmentSnapshot(
                    filename="drawing.pdf",
                    media_type="application/pdf",
                    sha256="b" * 64,
                ),
            ),
        )

        result = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)

        self.assertEqual(result.quote_status, QuoteAnalysisStatus.PRELIMINARY_READY)
        self.assertGreaterEqual(len(result.process_route), 4)
        self.assertIn("thread_machining", {step.key for step in result.process_route})
        self.assertIn("surface_finishing", {step.key for step in result.process_route})
        self.assertEqual(len(result.cost_drivers), 6)
        self.assertIn("delivery_capacity", {item.key for item in result.cost_drivers})
        delivery_driver = next(
            item for item in result.cost_drivers if item.key == "delivery_capacity"
        )
        self.assertIn("15天左右", delivery_driver.reason)
        self.assertIn("thread_coating_allowance", {risk.key for risk in result.risks})
        self.assertIn("STEP模型", result.missing_inputs)
        self.assertIn("硬质阳极膜厚", result.missing_inputs)
        self.assertLessEqual(len(result.customer_questions), 2)
        self.assertTrue(any("M42" in item for item in result.internal_reviews))
        self.assertIn("图纸分析已完成", result.recommended_reply)
        self.assertEqual(result.case_fingerprint, case.input_fingerprint)
        self.assertEqual(result.source_message_id, "message-002")
        self.assertEqual(result.source_analysis_revision_id, "drawing-revision-001")
        self.assertEqual(result.source_decision_ids, ())
        self.assertEqual(result.source_inquiry_version, 7)
        self.assertEqual(result.source_inquiry_input_fingerprint, "c" * 64)
        replayed = manufacturing_analysis_from_payload(
            manufacturing_analysis_payload(result),
            created_at=NOW,
        )
        self.assertEqual(replayed.source_message_id, result.source_message_id)
        self.assertEqual(
            replayed.source_analysis_revision_id,
            result.source_analysis_revision_id,
        )
        self.assertEqual(replayed.source_inquiry_version, 7)
        self.assertEqual(replayed.source_inquiry_input_fingerprint, "c" * 64)
        work_types = {item.work_type for item in result.manual_work_items}
        self.assertIn(ManualWorkType.CUSTOMER_QUESTION, work_types)
        self.assertIn(ManualWorkType.INTERNAL_ENGINEERING, work_types)
        self.assertTrue(
            all(
                not item.owner_action_required
                for item in result.manual_work_items
                if item.work_type is ManualWorkType.CUSTOMER_QUESTION
            )
        )

    def test_analysis_keeps_all_customer_questions_for_collapsed_overflow(self) -> None:
        missing = tuple(
            InquiryFieldSnapshot(
                field=field,
                value=None,
                source=InquiryFieldSource.SYSTEM,
                status=InquiryFieldStatus.MISSING,
                evidence_refs=(),
                updated_at=NOW,
            )
            for field in (
                "part_name_or_use",
                "material",
                "quantity",
                "tolerance",
                "surface_treatment",
                "requested_delivery_date",
            )
        )
        case = InquiryCaseSnapshot(
            conversation_id="conversation-overflow",
            inquiry_id="inquiry-overflow",
            latest_message_id="message-overflow",
            latest_message_text="请帮我报价。",
            fields=missing,
            drawing_message_id=None,
            analysis_revision_id=None,
            drawing_analyses=(),
            decision_ids=(),
            knowledge_version="knowledge-v1",
            rule_version="rules-v1",
            model_version="deepseek-v4-pro",
            input_fingerprint="f" * 64,
            captured_at=NOW,
        )

        result = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)

        self.assertEqual(len(result.customer_questions), 6)
        self.assertIn("请补充零件名称或用途。", result.customer_questions)
        self.assertIn("请告知期望交期。", result.customer_questions)

    def test_uncertain_drawing_facts_do_not_change_the_quote_brief(self) -> None:
        case = InquiryCaseSnapshot(
            conversation_id="conversation-uncertain",
            inquiry_id="inquiry-uncertain",
            latest_message_id="message-uncertain",
            latest_message_text="6061-T6，100件，30天交付。",
            fields=(
                _field("material", "6061-T6", kind="material", evidence="drawing:material"),
                _field(
                    "quantity",
                    "100",
                    evidence="message:uncertain",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
                _field(
                    "requested_delivery_date",
                    "30天",
                    evidence="message:uncertain",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
                _field(
                    "technical_note",
                    "未注尺寸必须依据3D模型",
                    kind="technical_note",
                    evidence="drawing:uncertain-note",
                    status=InquiryFieldStatus.UNCERTAIN,
                    confidence=0.31,
                ),
                _field(
                    "thread",
                    "M42×4(P1)-6g",
                    kind="thread",
                    evidence="drawing:uncertain-thread",
                    status=InquiryFieldStatus.UNCERTAIN,
                    confidence=0.30,
                ),
            ),
            drawing_message_id="message-uncertain",
            analysis_revision_id="revision-uncertain",
            drawing_analyses=(),
            decision_ids=(),
            knowledge_version="knowledge-v1",
            rule_version="rules-v1",
            model_version="deepseek-v4-pro",
            input_fingerprint="1" * 64,
            captured_at=NOW,
            attachments=(
                InquiryAttachmentSnapshot(
                    filename="drawing.pdf",
                    media_type="application/pdf",
                    sha256="2" * 64,
                ),
            ),
        )

        result = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)

        self.assertNotIn("STEP模型", result.missing_inputs)
        self.assertFalse(any("M42" in item for item in result.internal_reviews))

    def test_verified_inspection_requirement_satisfies_anodize_thickness_input(self) -> None:
        case = InquiryCaseSnapshot(
            conversation_id="conversation-anodize-thickness",
            inquiry_id="inquiry-anodize-thickness",
            latest_message_id="message-anodize-thickness",
            latest_message_text="100 件，表面处理按图。",
            fields=(
                _field(
                    "material",
                    "6061-T6",
                    kind="material",
                    evidence="drawing:material",
                ),
                _field(
                    "quantity",
                    "100",
                    evidence="message:anodize-thickness",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
                _field(
                    "surface_treatment",
                    "黑色硬质阳极氧化",
                    kind="surface_treatment",
                    evidence="drawing:surface",
                ),
                _field(
                    "inspection_requirement",
                    "硬质阳极膜厚 20±2 μm，按 ISO 2360 检验",
                    kind="inspection_requirement",
                    evidence="drawing:inspection",
                ),
            ),
            drawing_message_id="message-anodize-thickness",
            analysis_revision_id="revision-anodize-thickness",
            drawing_analyses=(),
            decision_ids=(),
            knowledge_version="knowledge-v1",
            rule_version="rules-v1",
            model_version="deepseek-v4-pro",
            input_fingerprint="7" * 64,
            captured_at=NOW,
        )

        result = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)

        self.assertNotIn("硬质阳极膜厚", result.missing_inputs)
        self.assertFalse(any("膜厚" in item for item in result.customer_questions))

    def test_authoritative_inquiry_fact_supersedes_legacy_drawing_observation(
        self,
    ) -> None:
        authoritative_evidence = "inquiry:inquiry-authoritative:requirements:v4"
        case = InquiryCaseSnapshot(
            conversation_id="conversation-authoritative",
            inquiry_id="inquiry-authoritative",
            latest_message_id="message-authoritative",
            latest_message_text="材料由老板确认，数量100件。",
            fields=(
                _field(
                    "material",
                    "6061-T6",
                    kind="material",
                    evidence="drawing:material:legacy",
                ),
                _field(
                    "material",
                    "7075-T6",
                    evidence=authoritative_evidence,
                    source=InquiryFieldSource.OWNER,
                    status=InquiryFieldStatus.CONFIRMED,
                    confidence=None,
                ),
                _field(
                    "quantity",
                    "100",
                    evidence="message:authoritative",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
            ),
            drawing_message_id="message-drawing",
            analysis_revision_id="drawing-revision-legacy",
            drawing_analyses=(),
            decision_ids=(),
            knowledge_version="knowledge-v1",
            rule_version="rules-v1",
            model_version="deepseek-v4-pro",
            input_fingerprint="9" * 64,
            captured_at=NOW,
        )

        result = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)

        material_summary = result.core_conclusions[0]
        material_driver = next(
            item for item in result.cost_drivers if item.key == "material"
        )
        self.assertIn("7075-T6", material_summary)
        self.assertNotIn("6061-T6", material_summary)
        self.assertIn("7075-T6", material_driver.reason)
        self.assertNotIn("6061-T6", material_driver.reason)
        self.assertEqual(material_driver.evidence_refs, (authoritative_evidence,))
        self.assertNotIn("threads", {item.key for item in result.cost_drivers})

    def test_uncertain_drawing_field_stays_internal_instead_of_duplicate_customer_question(
        self,
    ) -> None:
        case = InquiryCaseSnapshot(
            conversation_id="conversation-review",
            inquiry_id="inquiry-review",
            latest_message_id="message-review",
            latest_message_text="请按图报价100件。",
            fields=(
                _field(
                    "quantity",
                    "100",
                    evidence="message:review",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
                _field(
                    "material",
                    "6061-T6",
                    kind="material",
                    evidence="drawing:uncertain-material",
                    status=InquiryFieldStatus.UNCERTAIN,
                    confidence=0.41,
                ),
                InquiryFieldSnapshot(
                    field="material",
                    value=None,
                    source=InquiryFieldSource.SYSTEM,
                    status=InquiryFieldStatus.MISSING,
                    evidence_refs=(),
                    updated_at=NOW,
                ),
            ),
            drawing_message_id="message-review",
            analysis_revision_id="revision-review",
            drawing_analyses=(),
            decision_ids=(),
            knowledge_version="knowledge-v1",
            rule_version="rules-v1",
            model_version="deepseek-v4-pro",
            input_fingerprint="3" * 64,
            captured_at=NOW,
            open_quote_review_ids=("review-material",),
        )

        result = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)

        self.assertEqual(result.quote_status, QuoteAnalysisStatus.MANUAL_REQUIRED)
        self.assertNotIn("材料要求", result.missing_inputs)
        self.assertFalse(any("材料" in item for item in result.customer_questions))

    def test_complete_ordinary_inquiry_requires_no_owner_operations(self) -> None:
        case = InquiryCaseSnapshot(
            conversation_id="conversation-complete",
            inquiry_id="inquiry-complete",
            latest_message_id="message-complete",
            latest_message_text="100件，材料6061-T6，普通车削件。",
            fields=(
                _field("material", "6061-T6", kind="material", evidence="drawing:material"),
                _field(
                    "quantity",
                    "100",
                    evidence="message:complete",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
            ),
            drawing_message_id=None,
            analysis_revision_id=None,
            drawing_analyses=(),
            decision_ids=(),
            knowledge_version="knowledge-v1",
            rule_version="rules-v1",
            model_version="deepseek-v4-pro",
            input_fingerprint="c" * 64,
            captured_at=NOW,
        )

        result = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)

        self.assertEqual(result.quote_status, QuoteAnalysisStatus.FORMAL_READY)
        self.assertEqual(result.owner_action_count, 0)
        self.assertTrue(
            all(
                item.work_type in {ManualWorkType.QUICK_CONFIRM, ManualWorkType.HIDDEN}
                for item in result.manual_work_items
            )
        )

        blocked = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(
            replace(
                case,
                input_fingerprint="d" * 64,
                open_quote_review_ids=("review-true-conflict",),
            )
        )
        self.assertEqual(blocked.quote_status, QuoteAnalysisStatus.MANUAL_REQUIRED)
        self.assertEqual(blocked.manual_work_items[0].work_type, ManualWorkType.QUOTE_BLOCKER)
        self.assertTrue(blocked.manual_work_items[0].owner_action_required)

        resolved = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(
            replace(
                case,
                input_fingerprint="e" * 64,
                drawing_analyses=(
                    DrawingAnalysisSnapshot(
                        attachment_id="attachment-resolved",
                        attachment_sha256="f" * 64,
                        disposition="review_required",
                        facts=(),
                        blocker_codes=("drawing_fact_conflict:material",),
                        parser_version="fixture-v3",
                    ),
                ),
                open_quote_review_ids=(),
            )
        )
        self.assertEqual(resolved.quote_status, QuoteAnalysisStatus.FORMAL_READY)

        legacy_payload = manufacturing_analysis_payload(result)
        legacy_payload.pop("manual_work_items")
        legacy_payload.pop("source_message_id")
        legacy_payload.pop("source_analysis_revision_id")
        legacy_payload.pop("source_decision_ids")
        legacy_payload.pop("source_inquiry_version")
        legacy_payload.pop("source_inquiry_input_fingerprint")
        replayed = manufacturing_analysis_from_payload(legacy_payload, created_at=NOW)
        self.assertEqual(replayed.manual_work_items, ())
        self.assertIsNone(replayed.source_message_id)
        self.assertIsNone(replayed.source_analysis_revision_id)
        self.assertEqual(replayed.source_decision_ids, ())
        self.assertIsNone(replayed.source_inquiry_version)
        self.assertIsNone(replayed.source_inquiry_input_fingerprint)

    def test_each_open_drawing_blocker_keeps_field_candidates_and_subject(self) -> None:
        reviews = (
            DrawingReviewItemSnapshot(
                id="review-main-thread",
                review_type=DrawingReviewType.CONFLICT,
                code="drawing_fact_conflict:thread",
                severity="high",
                affected_field="thread",
                candidates=(
                    DrawingReviewCandidateSnapshot(
                        id="candidate-m42",
                        value="M42×4(P1)-6g",
                        confidence=0.94,
                        subject_ref="main-thread",
                    ),
                ),
            ),
            DrawingReviewItemSnapshot(
                id="review-side-thread",
                review_type=DrawingReviewType.CONFLICT,
                code="drawing_fact_conflict:thread",
                severity="high",
                affected_field="thread",
                candidates=(
                    DrawingReviewCandidateSnapshot(
                        id="candidate-m25",
                        value="M2.5-6H",
                        confidence=0.92,
                        subject_ref="side-hole",
                    ),
                ),
            ),
        )
        case = InquiryCaseSnapshot(
            conversation_id="conversation-review-items",
            inquiry_id="inquiry-review-items",
            latest_message_id="message-review-items",
            latest_message_text="100件，按图加工。",
            fields=(
                _field("material", "6061-T6", kind="material", evidence="drawing:material"),
                _field(
                    "quantity",
                    "100",
                    evidence="message:review-items",
                    source=InquiryFieldSource.CUSTOMER,
                    confidence=None,
                ),
            ),
            drawing_message_id="message-review-items",
            analysis_revision_id="revision-review-items",
            drawing_analyses=(
                DrawingAnalysisSnapshot(
                    attachment_id="attachment-review-items",
                    attachment_sha256="f" * 64,
                    disposition="review_required",
                    facts=(),
                    blocker_codes=("drawing_fact_conflict:thread",),
                    parser_version="fixture-v3",
                    review_items=reviews,
                ),
            ),
            decision_ids=(),
            knowledge_version="knowledge-v1",
            rule_version="rules-v1",
            model_version="deepseek-v4-pro",
            input_fingerprint="f" * 64,
            captured_at=NOW,
            open_quote_review_ids=("review-main-thread", "review-side-thread"),
        )

        result = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)
        blockers = tuple(
            item
            for item in result.manual_work_items
            if item.work_type is ManualWorkType.QUOTE_BLOCKER
        )

        self.assertEqual(len(blockers), 2)
        self.assertEqual(
            {(item.affected_field, item.candidate_values, item.subject_ref) for item in blockers},
            {
                ("thread", ("M42×4(P1)-6g",), "main-thread"),
                ("thread", ("M2.5-6H",), "side-hole"),
            },
        )


if __name__ == "__main__":
    unittest.main()
