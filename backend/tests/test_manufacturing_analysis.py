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
from factory_rfq.trial.contracts import DrawingAnalysisSnapshot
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
        self.assertGreaterEqual(len(result.cost_drivers), 3)
        self.assertLessEqual(len(result.cost_drivers), 5)
        self.assertIn("thread_coating_allowance", {risk.key for risk in result.risks})
        self.assertIn("STEP模型", result.missing_inputs)
        self.assertIn("硬质阳极膜厚", result.missing_inputs)
        self.assertLessEqual(len(result.customer_questions), 2)
        self.assertTrue(any("M42" in item for item in result.internal_reviews))
        self.assertIn("图纸分析已完成", result.recommended_reply)
        self.assertEqual(result.case_fingerprint, case.input_fingerprint)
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
        replayed = manufacturing_analysis_from_payload(legacy_payload, created_at=NOW)
        self.assertEqual(replayed.manual_work_items, ())


if __name__ == "__main__":
    unittest.main()
