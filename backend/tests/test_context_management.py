from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256

from factory_rfq.agent.contracts import (
    ConversationMessage,
    ConversationRole,
    ConversationTurn,
    DrawingAnalysisContext,
    DrawingFactCandidate,
)
from factory_rfq.manufacturing import ManufacturingAnalysisModule
from factory_rfq.orchestration.context_management import (
    AgentContextTarget,
    ContextAssembler,
    ContextPolicy,
    ContextSourceKind,
    ContextSourceRecord,
    ContextVersionSet,
)
from factory_rfq.trial.contracts import DrawingAnalysisSnapshot, DrawingFactSnapshot
from factory_rfq.trial.inquiry_case import (
    InquiryCaseSnapshot,
    InquiryFieldSnapshot,
    InquiryFieldSource,
    InquiryFieldStatus,
)

NOW = datetime(2026, 7, 23, 12, 0, tzinfo=UTC)


def _case() -> InquiryCaseSnapshot:
    return InquiryCaseSnapshot(
        conversation_id="conversation-1",
        inquiry_id="inquiry-1",
        latest_message_id="message-current",
        latest_message_text="请按图报价，100件。",
        fields=(),
        drawing_message_id="message-drawing",
        analysis_revision_id="drawing-v2",
        drawing_analyses=(),
        decision_ids=("decision-1",),
        knowledge_version="knowledge-v3",
        rule_version="rules-v4",
        model_version="model-v5",
        input_fingerprint=sha256(b"case-v1").hexdigest(),
        captured_at=NOW,
        inquiry_version=7,
        inquiry_input_fingerprint=sha256(b"inquiry-v7").hexdigest(),
    )


def _turn() -> ConversationTurn:
    history = tuple(
        ConversationMessage(
            message_id=f"history-{index}",
            role=(ConversationRole.CUSTOMER if index % 2 == 0 else ConversationRole.ASSISTANT),
            text=f"第 {index} 条历史消息",
        )
        for index in range(10)
    )
    return ConversationTurn(
        run_id="run-1",
        inquiry_id="inquiry-1",
        inquiry_version=7,
        message_id="message-current",
        message_text="请按图报价，100件。",
        history=history,
    )


class ContextManagementTests(unittest.TestCase):
    def test_conversation_context_is_bounded_and_manifest_is_replayable_without_raw_text(
        self,
    ) -> None:
        policy = ContextPolicy(
            target=AgentContextTarget.CONVERSATION,
            policy_version="conversation-context-v1",
            allowed_sources=frozenset(
                {
                    ContextSourceKind.LATEST_MESSAGE,
                    ContextSourceKind.RECENT_MESSAGES,
                    ContextSourceKind.REQUIREMENT_FIELDS,
                    ContextSourceKind.DRAWING_FACTS,
                    ContextSourceKind.MANUFACTURING_SUMMARY,
                }
            ),
            max_recent_messages=4,
            max_drawing_facts=24,
            max_knowledge_chunks=0,
            max_input_tokens=4_000,
        )
        assembler = ContextAssembler(
            policies={AgentContextTarget.CONVERSATION: policy},
            clock=lambda: NOW,
        )

        assembled = assembler.assemble_conversation(
            graph_run_id="langgraph:run-1",
            case_snapshot=_case(),
            turn=_turn(),
        )

        self.assertEqual(
            tuple(message.message_id for message in assembled.turn.history),
            ("history-6", "history-7", "history-8", "history-9"),
        )
        self.assertEqual(assembled.manifest.target, AgentContextTarget.CONVERSATION)
        self.assertEqual(assembled.manifest.policy_version, "conversation-context-v1")
        self.assertEqual(assembled.manifest.omitted_recent_messages, 6)
        self.assertLessEqual(
            assembled.manifest.estimated_input_tokens,
            assembled.manifest.max_input_tokens,
        )
        serialized_manifest = repr(assembled.manifest)
        self.assertNotIn("请按图报价", serialized_manifest)
        self.assertNotIn("第 9 条历史消息", serialized_manifest)
        self.assertIn("message:message-current", assembled.manifest.source_refs)
        self.assertEqual(len(assembled.manifest.manifest_id), 64)
        self.assertEqual(len(assembled.manifest.input_fingerprint), 64)

    def test_trace_summary_stays_compact_with_many_long_source_refs(self) -> None:
        policy = ContextPolicy(
            target=AgentContextTarget.CONVERSATION,
            policy_version="conversation-context-v1",
            allowed_sources=frozenset({ContextSourceKind.LATEST_MESSAGE}),
            max_recent_messages=0,
            max_drawing_facts=0,
            max_knowledge_chunks=0,
            max_input_tokens=4_000,
        )
        assembler = ContextAssembler(
            policies={AgentContextTarget.CONVERSATION: policy},
            clock=lambda: NOW,
        )
        assembled = assembler.assemble_conversation(
            graph_run_id="langgraph:run-1",
            case_snapshot=_case(),
            turn=_turn(),
        )
        long_refs = tuple(
            f"drawing:{'a' * 64}:page:{page}:region:0.1000,0.2000,0.3000,0.4000"
            for page in range(1, 80)
        )
        manifest = replace(
            assembled.manifest,
            sources=tuple(
                ContextSourceRecord(
                    kind=ContextSourceKind.DRAWING_FACTS,
                    source_ref=ref,
                    fingerprint=sha256(ref.encode()).hexdigest(),
                    selected_items=1,
                )
                for ref in long_refs
            ),
        )

        summary = dict(manifest.trace_summary())

        for key, value in summary.items():
            self.assertLessEqual(len(value), 4_000, key)
        self.assertIn("more", summary["context_source_refs"])

    def test_manifest_staleness_is_driven_by_business_versions_not_page_reads(
        self,
    ) -> None:
        assembler = ContextAssembler(clock=lambda: NOW)
        assembled = assembler.assemble_conversation(
            graph_run_id="langgraph:run-1",
            case_snapshot=_case(),
            turn=_turn(),
        )
        current = ContextVersionSet.from_case(_case())

        self.assertFalse(assembled.manifest.is_stale(current))
        self.assertTrue(
            assembled.manifest.is_stale(replace(current, analysis_revision_id="drawing-v3"))
        )
        self.assertTrue(
            assembled.manifest.is_stale(replace(current, knowledge_version="knowledge-v4"))
        )

    def test_default_conversation_policy_keeps_at_most_four_customer_turns(
        self,
    ) -> None:
        turn = replace(
            _turn(),
            history=tuple(
                ConversationMessage(
                    message_id=f"customer-{index}",
                    role=ConversationRole.CUSTOMER,
                    text=f"客户补充 {index}",
                )
                for index in range(8)
            ),
        )

        assembled = ContextAssembler(clock=lambda: NOW).assemble_conversation(
            graph_run_id="langgraph:customer-turn-budget",
            case_snapshot=_case(),
            turn=turn,
        )

        self.assertEqual(
            tuple(message.message_id for message in assembled.turn.history),
            ("customer-4", "customer-5", "customer-6", "customer-7"),
        )
        self.assertEqual(assembled.manifest.omitted_recent_messages, 4)

    def test_manufacturing_context_excludes_conversation_history_by_policy(self) -> None:
        assembler = ContextAssembler(clock=lambda: NOW)

        assembled = assembler.assemble_manufacturing(
            graph_run_id="langgraph:run-1",
            case_snapshot=_case(),
        )

        self.assertEqual(
            assembled.case_snapshot,
            replace(
                _case(),
                analysis_context_fingerprint=assembled.case_snapshot.analysis_context_fingerprint,
            ),
        )
        self.assertNotIn(
            ContextSourceKind.RECENT_MESSAGES,
            assembled.manifest.source_kinds,
        )
        self.assertIn(
            ContextSourceKind.REQUIREMENT_FIELDS,
            assembled.manifest.source_kinds,
        )
        self.assertEqual(assembled.manifest.omitted_recent_messages, 0)

    def test_manufacturing_context_enforces_the_drawing_fact_limit(self) -> None:
        policy = ContextPolicy(
            target=AgentContextTarget.MANUFACTURING,
            policy_version="manufacturing-context-test-v1",
            allowed_sources=frozenset(
                {
                    ContextSourceKind.LATEST_MESSAGE,
                    ContextSourceKind.REQUIREMENT_FIELDS,
                    ContextSourceKind.DRAWING_FACTS,
                }
            ),
            max_recent_messages=0,
            max_drawing_facts=3,
            max_knowledge_chunks=0,
            max_input_tokens=4_000,
        )
        facts = tuple(
            DrawingFactSnapshot(
                kind="thread",
                value=f"M{index}",
                confidence=0.99 - index / 100,
                evidence_ref=f"drawing:{'a' * 64}:shared-evidence",
                requires_owner_confirmation=False,
            )
            for index in range(5)
        )
        drawing_fields = tuple(
            InquiryFieldSnapshot(
                field="thread",
                value=fact.value,
                source=InquiryFieldSource.DRAWING,
                status=InquiryFieldStatus.OBSERVED,
                evidence_refs=(fact.evidence_ref,),
                updated_at=NOW,
                observation_kind=fact.kind,
                confidence=fact.confidence,
            )
            for fact in facts
        )
        case = replace(
            _case(),
            fields=drawing_fields,
            drawing_analyses=(
                DrawingAnalysisSnapshot(
                    attachment_id="attachment-1",
                    attachment_sha256="a" * 64,
                    disposition="analyzed",
                    facts=facts,
                    blocker_codes=(),
                    parser_version="drawing-v1",
                ),
            ),
        )

        assembled = ContextAssembler(
            policies={AgentContextTarget.MANUFACTURING: policy},
            clock=lambda: NOW,
        ).assemble_manufacturing(
            graph_run_id="langgraph:manufacturing-limit",
            case_snapshot=case,
        )

        selected_fields = tuple(
            field
            for field in assembled.case_snapshot.fields
            if field.source is InquiryFieldSource.DRAWING
        )
        selected_facts = tuple(
            fact for analysis in assembled.case_snapshot.drawing_analyses for fact in analysis.facts
        )
        self.assertEqual(len(selected_fields), 3)
        self.assertEqual(len(selected_facts), 3)
        self.assertEqual(assembled.manifest.omitted_drawing_facts, 2)

    def test_manufacturing_identity_changes_with_context_policy(self) -> None:
        base_policy = ContextPolicy(
            target=AgentContextTarget.MANUFACTURING,
            policy_version="manufacturing-context-v1",
            allowed_sources=frozenset(
                {
                    ContextSourceKind.LATEST_MESSAGE,
                    ContextSourceKind.REQUIREMENT_FIELDS,
                }
            ),
            max_recent_messages=0,
            max_drawing_facts=0,
            max_knowledge_chunks=0,
            max_input_tokens=4_000,
        )
        changed_policy = replace(
            base_policy,
            policy_version="manufacturing-context-v2",
        )
        first = ContextAssembler(
            policies={AgentContextTarget.MANUFACTURING: base_policy},
            clock=lambda: NOW,
        ).assemble_manufacturing(
            graph_run_id="langgraph:manufacturing-policy",
            case_snapshot=_case(),
        )
        second = ContextAssembler(
            policies={AgentContextTarget.MANUFACTURING: changed_policy},
            clock=lambda: NOW,
        ).assemble_manufacturing(
            graph_run_id="langgraph:manufacturing-policy",
            case_snapshot=_case(),
        )

        first_analysis = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(
            first.case_snapshot
        )
        second_analysis = ManufacturingAnalysisModule(clock=lambda: NOW).analyze(
            second.case_snapshot
        )
        direct_module = ManufacturingAnalysisModule(clock=lambda: NOW)
        direct_analysis = direct_module.analyze(_case())

        self.assertNotEqual(first.manifest.manifest_id, second.manifest.manifest_id)
        self.assertNotEqual(first_analysis.id, second_analysis.id)
        self.assertEqual(first_analysis.case_fingerprint, _case().input_fingerprint)
        self.assertEqual(second_analysis.case_fingerprint, _case().input_fingerprint)
        self.assertEqual(
            direct_analysis.id,
            "manufacturing-analysis:"
            + sha256(
                (
                    f"{_case().input_fingerprint}:"
                    f"{direct_module.module_version}"
                ).encode()
            ).hexdigest(),
        )

    def test_unconfirmed_drawing_values_are_excluded_from_the_conversation_window(
        self,
    ) -> None:
        turn = replace(
            _turn(),
            drawing_analyses=(
                DrawingAnalysisContext(
                    attachment_id="attachment-1",
                    attachment_sha256="a" * 64,
                    disposition="analyzed",
                    facts=(
                        DrawingFactCandidate(
                            kind="material",
                            value="6061-T6",
                            requirement_field=None,
                            confidence=0.99,
                            evidence_ref="drawing:material",
                            requires_owner_confirmation=False,
                        ),
                        DrawingFactCandidate(
                            kind="thread",
                            value="M42×4(P1)-6g",
                            requirement_field=None,
                            confidence=0.55,
                            evidence_ref="drawing:thread",
                            requires_owner_confirmation=True,
                        ),
                    ),
                    blocker_codes=(),
                    parser_version="drawing-v1",
                ),
            ),
        )

        assembled = ContextAssembler(clock=lambda: NOW).assemble_conversation(
            graph_run_id="langgraph:run-drawing",
            case_snapshot=_case(),
            turn=turn,
        )

        self.assertEqual(
            tuple(
                fact.value
                for analysis in assembled.turn.drawing_analyses
                for fact in analysis.facts
            ),
            ("6061-T6",),
        )
        self.assertEqual(assembled.manifest.omitted_drawing_facts, 1)
        self.assertIn(
            "unconfirmed_drawing_fact",
            assembled.turn.drawing_analyses[0].blocker_codes,
        )


if __name__ == "__main__":
    unittest.main()
