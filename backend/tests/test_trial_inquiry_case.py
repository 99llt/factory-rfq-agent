from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta

from factory_rfq.trial.contracts import (
    ConversationStatus,
    ConversationView,
    CustomerMessage,
    DrawingAnalysisSnapshot,
    DrawingFactSnapshot,
    DrawingPackageSnapshot,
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
        )
        replayed = build_inquiry_case_snapshot(
            conversation=conversation,
            drawing_package=package,
            model_version="deepseek-v4-pro",
            rule_version="rules-v1",
            knowledge_version="knowledge-v1",
            captured_at=NOW + timedelta(hours=1),
        )
        changed_knowledge = build_inquiry_case_snapshot(
            conversation=conversation,
            drawing_package=package,
            model_version="deepseek-v4-pro",
            rule_version="rules-v1",
            knowledge_version="knowledge-v2",
            captured_at=NOW,
        )

        self.assertEqual(first.input_fingerprint, replayed.input_fingerprint)
        self.assertNotEqual(first.input_fingerprint, changed_knowledge.input_fingerprint)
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


if __name__ == "__main__":
    unittest.main()
