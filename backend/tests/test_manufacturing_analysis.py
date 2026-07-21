from __future__ import annotations

import unittest
from datetime import UTC, datetime

from factory_rfq.manufacturing import (
    ManufacturingAnalysisModule,
    QuoteAnalysisStatus,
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


if __name__ == "__main__":
    unittest.main()
