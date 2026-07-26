from __future__ import annotations

import unittest
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from itertools import count

from factory_rfq.adapters.memory import InMemoryInquiryRepository
from factory_rfq.application.inquiry_module import InquiryModule
from factory_rfq.domain.commands import ReceiveInquiry
from factory_rfq.domain.model import Actor, ActorRole, Applied, InquiryView
from factory_rfq.domain.risk import ManualOnlyRiskPolicy
from factory_rfq.manufacturing import ManufacturingAnalysisModule
from factory_rfq.trial.application import TrialCommandService
from factory_rfq.trial.contracts import (
    ReceiveCustomerMessage,
    ResponseOrigin,
    SendOwnerReply,
    StoredTrialEvent,
)
from factory_rfq.trial.flow import InboundMessagePolicy
from factory_rfq.trial.inquiry_case import (
    authoritative_inquiry_input_fingerprint,
    build_inquiry_case_snapshot,
)
from factory_rfq.trial.memory import InMemoryTrialEventStore
from factory_rfq.trial.workspace import TrialIdempotencyConflict, TrialWorkspace

NOW = datetime(2026, 7, 22, 15, 0, tzinfo=UTC)


class OwnerReplyValidationRaceStore(InMemoryTrialEventStore):
    def __init__(self) -> None:
        super().__init__()
        self.before_owner_reply_validation: Callable[[], None] | None = None
        self._injected = False

    def validate_and_append_if_revision(
        self,
        events: tuple[StoredTrialEvent, ...],
        *,
        expected_revision: int,
        validation: Callable[[], None],
    ) -> bool:
        if (
            not self._injected
            and self.before_owner_reply_validation is not None
            and any(event.kind == "owner_reply_sent" for event in events)
        ):
            self._injected = True
            self.before_owner_reply_validation()
        return super().validate_and_append_if_revision(
            events,
            expected_revision=expected_revision,
            validation=validation,
        )


class ChangingInquiryReader:
    def __init__(self, inquiry: InquiryView) -> None:
        self._inquiry = inquiry
        self.changed = False
        self.read_count = 0

    def get(self, inquiry_id: str) -> InquiryView:
        if inquiry_id != self._inquiry.id:
            raise KeyError(inquiry_id)
        self.read_count += 1
        if not self.changed:
            return self._inquiry
        return replace(
            self._inquiry,
            version=self._inquiry.version + 1,
            missing_fields=tuple(sorted((*self._inquiry.missing_fields, "material"))),
        )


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

    def command(
        self,
        *,
        command_id: str = "owner-reply-command-001",
        body: str = "已完成分析，请补充材料要求。",
        manufacturing_question_keys: tuple[str, ...] = (),
        current_inquiry_version: int | None = None,
        current_inquiry_input_fingerprint: str | None = None,
    ) -> SendOwnerReply:
        return SendOwnerReply(
            command_id=command_id,
            conversation_id=self.conversation_id,
            manufacturing_analysis_id=self.analysis.id,
            expected_case_fingerprint=self.analysis.case_fingerprint,
            redacted_text=body,
            sent_by="owner-001",
            sent_at=NOW,
            current_inquiry_version=current_inquiry_version,
            current_inquiry_input_fingerprint=(
                current_inquiry_input_fingerprint
            ),
            owner_confirmed=True,
            manufacturing_question_keys=manufacturing_question_keys,
        )

    def test_owner_reply_is_append_only_idempotent_and_visible_in_conversation(self) -> None:
        first = self.workspace.send_owner_reply(self.command())
        repeated = self.workspace.send_owner_reply(self.command())

        self.assertEqual(repeated, first)
        self.assertEqual(first.origin, ResponseOrigin.OWNER)
        self.assertEqual(first.manufacturing_analysis_id, self.analysis.id)
        conversation = self.workspace.view_conversation(self.conversation_id)
        self.assertEqual(conversation.responses[-1], first)

    def test_owner_recommended_reply_persists_the_exact_customer_question_keys(
        self,
    ) -> None:
        customer_question_keys = tuple(
            item.key
            for item in self.analysis.manual_work_items
            if item.work_type.value == "customer_question"
            and item.detail in self.analysis.recommended_reply
        )
        response = self.workspace.send_owner_reply(
            self.command(
                body=self.analysis.recommended_reply,
                manufacturing_question_keys=customer_question_keys,
            )
        )

        self.assertTrue(customer_question_keys)
        self.assertEqual(response.guided_fields, ())
        self.assertEqual(
            response.sent_manufacturing_question_keys,
            customer_question_keys,
        )

    def test_owner_cannot_send_the_same_manufacturing_questions_twice(self) -> None:
        question_keys = tuple(
            item.key
            for item in self.analysis.manual_work_items
            if item.work_type.value == "customer_question"
            and item.detail in self.analysis.recommended_reply
        )
        self.workspace.send_owner_reply(
            self.command(
                body=self.analysis.recommended_reply,
                manufacturing_question_keys=question_keys,
            )
        )

        with self.assertRaisesRegex(ValueError, "already been sent"):
            self.workspace.send_owner_reply(
                self.command(
                    command_id="owner-reply-command-002",
                    body=self.analysis.recommended_reply,
                    manufacturing_question_keys=question_keys,
                )
            )

    def test_owner_reply_carries_question_identity_when_wording_is_edited(
        self,
    ) -> None:
        question_key = next(
            item.key
            for item in self.analysis.manual_work_items
            if item.work_type.value == "customer_question"
        )
        question = next(
            item.detail
            for item in self.analysis.manual_work_items
            if item.key == question_key
        )

        response = self.workspace.send_owner_reply(
            self.command(
                body=f"为了继续核价，麻烦您帮忙：{question}",
                manufacturing_question_keys=(question_key,),
            )
        )

        self.assertEqual(
            response.sent_manufacturing_question_keys,
            (question_key,),
        )

    def test_owner_reply_rejects_a_selected_question_removed_from_body(
        self,
    ) -> None:
        question_key = next(
            item.key
            for item in self.analysis.manual_work_items
            if item.work_type.value == "customer_question"
        )

        with self.assertRaisesRegex(ValueError, "missing from owner reply"):
            self.workspace.send_owner_reply(
                self.command(
                    body="为了继续核价，麻烦您确认一下刚才提到的资料。",
                    manufacturing_question_keys=(question_key,),
                )
            )

    def test_owner_reply_does_not_infer_question_identity_from_text(self) -> None:
        with self.assertRaisesRegex(
            ValueError,
            "must include manufacturing question keys",
        ):
            self.workspace.send_owner_reply(
                self.command(body=self.analysis.recommended_reply)
            )

    def test_owner_reply_rejects_an_unknown_manufacturing_question_key(
        self,
    ) -> None:
        with self.assertRaisesRegex(ValueError, "unknown manufacturing question"):
            self.workspace.send_owner_reply(
                self.command(
                    manufacturing_question_keys=("customer-question:unknown",),
                )
            )

    def test_owner_reply_rejects_command_reuse_with_different_text(self) -> None:
        self.workspace.send_owner_reply(self.command())

        with self.assertRaises(TrialIdempotencyConflict):
            self.workspace.send_owner_reply(self.command(body="另一段回复"))

    def test_existing_command_conflict_precedes_current_reply_policy(self) -> None:
        self.workspace.send_owner_reply(self.command())

        with self.assertRaises(TrialIdempotencyConflict):
            self.workspace.send_owner_reply(self.command(body="可以按88/件做。"))

    def test_existing_command_result_precedes_mutable_confirmation_validation(
        self,
    ) -> None:
        first = self.workspace.send_owner_reply(self.command())

        repeated = self.workspace.send_owner_reply(
            replace(self.command(), owner_confirmed=False)
        )

        self.assertEqual(repeated, first)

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

    def test_owner_reply_cannot_bypass_the_formal_quote_flow(self) -> None:
        for body in (
            "报价为每件 88 元，30% 预付，有效期 7 天。",
            "At 88 apiece, this works for us.",
            "88 works for us.",
        ):
            with self.subTest(body=body), self.assertRaisesRegex(
                ValueError,
                "formal quote",
            ):
                self.workspace.send_owner_reply(self.command(body=body))

        conversation = self.workspace.view_conversation(self.conversation_id)
        self.assertEqual(conversation.responses, ())

    def test_owner_reply_requires_explicit_final_confirmation(self) -> None:
        with self.assertRaisesRegex(ValueError, "explicit final confirmation"):
            self.workspace.send_owner_reply(
                replace(self.command(), owner_confirmed=False)
            )

        self.assertEqual(
            self.workspace.view_conversation(self.conversation_id).responses,
            (),
        )

    def test_owner_reply_is_blocked_while_new_customer_input_is_recomputing(self) -> None:
        receipt = self.workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-owner-reply-newer",
                customer_ref="customer-001",
                redacted_text="补充：数量改成 200 件。",
                received_at=NOW,
            )
        )
        self.assertEqual(receipt.conversation_id, self.conversation_id)

        with self.assertRaisesRegex(ValueError, "stale"):
            self.workspace.send_owner_reply(self.command())

    def test_owner_reply_rejects_a_changed_authoritative_inquiry_version(self) -> None:
        versioned = replace(
            self.analysis,
            id=f"{self.analysis.id}:inquiry-v1",
            inquiry_id="inquiry-001",
            source_inquiry_version=1,
        )
        self.workspace.record_manufacturing_analysis(versioned)

        with self.assertRaisesRegex(ValueError, "inquiry version"):
            self.workspace.send_owner_reply(
                replace(
                    self.command(current_inquiry_version=2),
                    manufacturing_analysis_id=versioned.id,
                )
            )

    def test_input_fingerprint_ignores_workflow_only_inquiry_version_changes(self) -> None:
        input_fingerprint = "a" * 64
        versioned = replace(
            self.analysis,
            id=f"{self.analysis.id}:input-fingerprint",
            inquiry_id="inquiry-001",
            source_inquiry_version=1,
            source_inquiry_input_fingerprint=input_fingerprint,
        )
        self.workspace.record_manufacturing_analysis(versioned)

        response = self.workspace.send_owner_reply(
            replace(
                self.command(
                    current_inquiry_version=9,
                    current_inquiry_input_fingerprint=input_fingerprint,
                ),
                manufacturing_analysis_id=versioned.id,
            )
        )

        self.assertEqual(response.origin, ResponseOrigin.OWNER)

    def test_authoritative_inquiry_is_rechecked_at_owner_reply_commit_boundary(
        self,
    ) -> None:
        store = OwnerReplyValidationRaceStore()
        workspace_ids = count(1)
        workspace = TrialWorkspace(
            event_store=store,
            id_factory=lambda: f"generated-race-{next(workspace_ids)}",
        )
        receipt = workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id="source-owner-reply-race",
                customer_ref="customer-race",
                redacted_text="请报价 100 件。",
                received_at=NOW,
            )
        )
        ids = count(1)
        inquiries = InquiryModule(
            repository=InMemoryInquiryRepository(),
            clock=lambda: NOW,
            id_factory=lambda: f"inquiry-generated-{next(ids)}",
            owner_actor_id="owner-001",
            quote_delivery_actor_id="quote-delivery",
            risk_policy=ManualOnlyRiskPolicy(),
        )
        created = inquiries.execute(
            ReceiveInquiry(
                customer_ref="customer-race",
                source_ref=f"trial:{receipt.conversation_id}",
                message="请报价 100 件。",
            ),
            actor=Actor("customer-race", ActorRole.CUSTOMER),
            command_id="create-race-inquiry",
        )
        self.assertIsInstance(created, Applied)
        assert isinstance(created, Applied)
        workspace.link_inquiry(receipt.conversation_id, created.inquiry.id)
        inquiry = inquiries.get(created.inquiry.id)
        input_fingerprint = authoritative_inquiry_input_fingerprint(inquiry)
        case = build_inquiry_case_snapshot(
            conversation=workspace.view_conversation(receipt.conversation_id),
            drawing_package=None,
            model_version="deepseek-v4-pro",
            rule_version="rules-v1",
            knowledge_version="knowledge-v1",
            captured_at=NOW,
            inquiry_version=inquiry.version,
            inquiry_input_fingerprint=input_fingerprint,
            authoritative_inquiry=inquiry,
        )
        analysis = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(case)
        workspace.record_manufacturing_analysis(analysis)
        reader = ChangingInquiryReader(inquiry)
        store.before_owner_reply_validation = lambda: setattr(reader, "changed", True)
        service = TrialCommandService(
            workspace=workspace,
            inbound_policy=InboundMessagePolicy(),
            clock=lambda: NOW,
            inquiries=reader,  # type: ignore[arg-type]
        )

        with self.assertRaisesRegex(ValueError, "inquiry inputs are stale"):
            service.send_owner_reply(
                command_id="owner-reply-race",
                actor=Actor("owner-001", ActorRole.OWNER),
                conversation_id=receipt.conversation_id,
                manufacturing_analysis_id=analysis.id,
                expected_case_fingerprint=analysis.case_fingerprint,
                body="已完成分析，请补充材料要求。",
                owner_confirmed=True,
            )

        self.assertEqual(reader.read_count, 2)
        self.assertFalse(any(event.kind == "owner_reply_sent" for event in store.read_all()))
        self.assertEqual(workspace.view_conversation(receipt.conversation_id).responses, ())

    def test_quote_mutations_are_blocked_while_manufacturing_refresh_is_pending(
        self,
    ) -> None:
        input_fingerprint = "b" * 64
        versioned = replace(
            self.analysis,
            id=f"{self.analysis.id}:pending-refresh",
            inquiry_id="inquiry-001",
            source_inquiry_version=1,
            source_inquiry_input_fingerprint=input_fingerprint,
        )
        self.workspace.record_manufacturing_analysis(versioned)
        self.workspace.queue_manufacturing_analysis_refresh(
            conversation_id=self.conversation_id,
            command_id="owner-edit:manufacturing-refresh",
            requested_at=NOW,
        )

        with self.assertRaisesRegex(ValueError, "recomputing"):
            self.workspace.require_current_manufacturing_analysis(
                self.conversation_id,
                current_inquiry_version=2,
                current_inquiry_input_fingerprint=input_fingerprint,
            )


if __name__ == "__main__":
    unittest.main()
