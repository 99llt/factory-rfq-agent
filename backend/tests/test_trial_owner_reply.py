from __future__ import annotations

import unittest
from datetime import UTC, datetime
from itertools import count

from factory_rfq.manufacturing import ManufacturingAnalysisModule
from factory_rfq.trial.contracts import (
    ReceiveCustomerMessage,
    ResponseOrigin,
    SendOwnerReply,
)
from factory_rfq.trial.inquiry_case import build_inquiry_case_snapshot
from factory_rfq.trial.memory import InMemoryTrialEventStore
from factory_rfq.trial.workspace import TrialIdempotencyConflict, TrialWorkspace

NOW = datetime(2026, 7, 22, 15, 0, tzinfo=UTC)


class TrialOwnerReplyTests(unittest.TestCase):
    def setUp(self) -> None:
        ids = count(1)
        self.workspace = TrialWorkspace(
            event_store=InMemoryTrialEventStore(),
            id_factory=lambda: f"generated-{next(ids):03d}",
        )
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-owner-reply",
                customer_ref="customer-001",
                redacted_text="请报价100件。",
                received_at=NOW,
            )
        )
        self.conversation_id = receipt.conversation_id
        case = build_inquiry_case_snapshot(
            conversation=self.workspace.view_conversation(self.conversation_id),
            drawing_package=None,
            model_version="deepseek-v4-pro",
            rule_version="rules-v1",
            knowledge_version="knowledge-v1",
            captured_at=NOW,
        )
        self.analysis = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)
        self.workspace.record_manufacturing_analysis(self.analysis)

    def command(self, *, body: str = "已完成分析，请补充材料要求。") -> SendOwnerReply:
        return SendOwnerReply(
            command_id="owner-reply-command-001",
            conversation_id=self.conversation_id,
            manufacturing_analysis_id=self.analysis.id,
            expected_case_fingerprint=self.analysis.case_fingerprint,
            redacted_text=body,
            sent_by="owner-001",
            sent_at=NOW,
        )

    def test_owner_reply_is_append_only_idempotent_and_visible_in_conversation(self) -> None:
        first = self.workspace.send_owner_reply(self.command())
        repeated = self.workspace.send_owner_reply(self.command())

        self.assertEqual(repeated, first)
        self.assertEqual(first.origin, ResponseOrigin.OWNER)
        self.assertEqual(first.manufacturing_analysis_id, self.analysis.id)
        conversation = self.workspace.view_conversation(self.conversation_id)
        self.assertEqual(conversation.responses[-1], first)

    def test_owner_reply_rejects_command_reuse_with_different_text(self) -> None:
        self.workspace.send_owner_reply(self.command())

        with self.assertRaises(TrialIdempotencyConflict):
            self.workspace.send_owner_reply(self.command(body="另一段回复"))

    def test_owner_reply_rejects_a_stale_manufacturing_analysis(self) -> None:
        stale = self.command()
        newer_case = build_inquiry_case_snapshot(
            conversation=self.workspace.view_conversation(self.conversation_id),
            drawing_package=None,
            model_version="deepseek-v4-pro",
            rule_version="rules-v2",
            knowledge_version="knowledge-v1",
            captured_at=NOW,
        )
        newer = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(newer_case)
        self.workspace.record_manufacturing_analysis(newer)

        with self.assertRaisesRegex(ValueError, "analysis changed"):
            self.workspace.send_owner_reply(stale)


if __name__ == "__main__":
    unittest.main()
