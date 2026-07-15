from __future__ import annotations

import unittest
from datetime import UTC, datetime

from factory_rfq.agent.contracts import (
    AgentNodeName,
    AgentTraceEvent,
    CandidateRequirement,
    ConversationAction,
    ConversationModelCompletion,
    ConversationModelRequest,
    ConversationTurn,
    FactoryDataStatus,
    FactoryInquiryRequest,
    FactoryInquiryResult,
    FactoryQueryKind,
    FactoryRoutingRequest,
    ModelTokenUsage,
    ReferenceLookupRequest,
    RequirementField,
    SendPolicyDisposition,
    ServiceAvailabilityRequest,
)
from factory_rfq.agent.main import ConversationAgent
from factory_rfq.agent.skills.conversation_intake import ConversationIntakeSkill
from factory_rfq.agent.skills.factory_inquiry_routing import FactoryInquiryRoutingSkill


class StubModel:
    model_id = "stub-model"

    def __init__(self, content: str) -> None:
        self._content = content

    def complete(self, request: ConversationModelRequest) -> ConversationModelCompletion:
        return ConversationModelCompletion(
            model_id=self.model_id,
            content=self._content,
            token_usage=ModelTokenUsage(input_tokens=11, output_tokens=7),
        )


class StubFactoryTool:
    tool_id = "stub-factory-inquiry-v1"

    def __init__(self, result: FactoryInquiryResult) -> None:
        self.result = result
        self.requests: list[FactoryInquiryRequest] = []

    def execute(self, request: FactoryInquiryRequest) -> FactoryInquiryResult:
        self.requests.append(request)
        return self.result


class RecordingObserver:
    def __init__(self) -> None:
        self.events: list[AgentTraceEvent] = []

    def record(self, event: AgentTraceEvent) -> None:
        self.events.append(event)


NOW = datetime(2026, 7, 14, 10, 0, tzinfo=UTC)


def model_json(
    *,
    action: str = "ask_information",
    candidates: str = "[]",
    questions: str = '["请补充数量。"]',
) -> str:
    return (
        "{"
        f'"action":"{action}",'
        '"customer_intent":"inquiry_information",'
        f'"candidate_requirements":{candidates},'
        '"negotiation":{},'
        f'"questions":{questions},'
        '"draft_response":"请补充数量。",'
        '"reason_codes":["intake"]'
        "}"
    )


def agent(model_content: str, tool: StubFactoryTool) -> ConversationAgent:
    return ConversationAgent(
        model=StubModel(model_content),
        skill=ConversationIntakeSkill(),
        factory_tool=tool,
        factory_routing=FactoryInquiryRoutingSkill(),
        clock=lambda: NOW,
    )


class FactoryToolRoutingTests(unittest.TestCase):
    def test_routing_can_plan_one_read_only_query_for_three_distinct_skills(self) -> None:
        candidates = tuple(
            CandidateRequirement(
                field=field,
                value=("6061-T6" if field is RequirementField.MATERIAL else field.value),
                source_message_id="msg-multi-route",
            )
            for field in RequirementField
        )

        requests = FactoryInquiryRoutingSkill().plan_many(
            FactoryRoutingRequest(
                inquiry_id="inq-multi-route",
                inquiry_version=3,
                message_id="msg-multi-route",
                message_text=(
                    "machine VMC850-01: please check delivery and price for this part"
                ),
                candidates=candidates,
                conflicts=(),
                risk_signals=(),
                as_of=NOW,
            )
        )

        kinds = tuple(
            request.kind
            for request in requests
            if isinstance(request, ReferenceLookupRequest | ServiceAvailabilityRequest)
        )
        self.assertEqual(
            kinds,
            (
                FactoryQueryKind.MACHINE,
                FactoryQueryKind.DELIVERY,
                FactoryQueryKind.COST,
            ),
        )

    def test_routing_skill_reaches_each_exact_factory_data_family(self) -> None:
        routing = FactoryInquiryRoutingSkill()
        material = CandidateRequirement(
            field=RequirementField.MATERIAL,
            value="6061-T6",
            source_message_id="msg-route",
        )
        cases = (
            ("6061-T6的材料价是多少？", (material,), FactoryQueryKind.MATERIAL_PRICE),
            ("机台代码：VMC850-01 的能力如何？", (), FactoryQueryKind.MACHINE),
            (
                "工艺代码：3-axis-milling 是否支持？",
                (),
                FactoryQueryKind.PROCESS_CAPABILITY,
            ),
            ("质量特性：flatness 的边界是什么？", (), FactoryQueryKind.QUALITY_BOUNDARY),
            ("你们目前产能如何？", (), FactoryQueryKind.CAPACITY),
        )

        for message, candidates, expected_kind in cases:
            with self.subTest(expected_kind=expected_kind):
                request = routing.plan(
                    FactoryRoutingRequest(
                        inquiry_id="inq-route",
                        inquiry_version=5,
                        message_id="msg-route",
                        message_text=message,
                        candidates=candidates,
                        conflicts=(),
                        risk_signals=(),
                        as_of=NOW,
                    )
                )
                self.assertIsNotNone(request)
                if isinstance(request, ReferenceLookupRequest | ServiceAvailabilityRequest):
                    self.assertEqual(request.kind, expected_kind)
                else:
                    self.fail(f"Unexpected request type: {type(request).__name__}")

    def test_material_price_can_use_one_unconflicted_material_from_an_earlier_turn(self) -> None:
        request = FactoryInquiryRoutingSkill().plan(
            FactoryRoutingRequest(
                inquiry_id="inq-material-price",
                inquiry_version=2,
                message_id="msg-price",
                message_text="原材料价格是多少？",
                candidates=(
                    CandidateRequirement(
                        field=RequirementField.MATERIAL,
                        value="6061-T6",
                        source_message_id="msg-material-earlier",
                    ),
                ),
                conflicts=(),
                risk_signals=(),
                as_of=NOW,
            )
        )

        self.assertIsInstance(request, ReferenceLookupRequest)
        assert isinstance(request, ReferenceLookupRequest)
        self.assertEqual(request.kind, FactoryQueryKind.MATERIAL_PRICE)
        self.assertEqual(request.lookup_key, "6061-T6")

    def test_exact_material_candidate_uses_read_only_tool_and_records_evidence(self) -> None:
        tool = StubFactoryTool(
            FactoryInquiryResult(
                inquiry_id="inq-1",
                inquiry_version=7,
                query_kind=FactoryQueryKind.MATERIAL,
                status=FactoryDataStatus.AVAILABLE,
                reason_codes=("material_exact_match",),
                evidence_refs=("structured_record:material:mat-1@v3",),
                record_count=1,
            )
        )
        observer = RecordingObserver()

        outcome = agent(
            model_json(
                candidates=(
                    '[{"field":"material","value":"6061-T6",'
                    '"source_message_id":"msg-1"}]'
                )
            ),
            tool,
        ).handle(
            ConversationTurn(
                run_id="run-1",
                inquiry_id="inq-1",
                inquiry_version=7,
                message_id="msg-1",
                message_text="材料是6061-T6。",
            ),
            observer=observer,
        )

        self.assertEqual(outcome.action, ConversationAction.ASK_INFORMATION)
        self.assertIn("factory_data:material:available", outcome.reason_codes)
        self.assertEqual(len(tool.requests), 1)
        request = tool.requests[0]
        self.assertIsInstance(request, ReferenceLookupRequest)
        assert isinstance(request, ReferenceLookupRequest)
        self.assertEqual(request.lookup_key, "6061-T6")
        self.assertEqual(request.inquiry_version, 7)
        tool_events = [
            event
            for event in observer.events
            if event.node
            in {
                AgentNodeName.FACTORY_TOOL_ROUTE_EVALUATED,
                AgentNodeName.FACTORY_TOOL_REQUESTED,
                AgentNodeName.FACTORY_TOOL_COMPLETED,
                AgentNodeName.FACTORY_TOOL_RESULT_VALIDATED,
            }
        ]
        self.assertEqual(len(tool_events), 4)
        self.assertIn(
            "structured_record:material:mat-1@v3",
            tool_events[-1].evidence_refs,
        )

    def test_published_knowledge_answer_becomes_an_evidenced_owner_approval_draft(self) -> None:
        tool = StubFactoryTool(
            FactoryInquiryResult(
                inquiry_id="inq-2",
                inquiry_version=2,
                query_kind=FactoryQueryKind.KNOWLEDGE,
                status=FactoryDataStatus.AVAILABLE,
                reason_codes=("knowledge_answer_with_evidence",),
                evidence_refs=("knowledge_chunk:chunk-9@document:doc-2:v4",),
                record_count=1,
                answer="已发布资料规定支持月结与对公转账，具体账期以合同为准。",
            )
        )

        outcome = agent(model_json(), tool).handle(
            ConversationTurn(
                run_id="run-2",
                inquiry_id="inq-2",
                inquiry_version=2,
                message_id="msg-2",
                message_text="你们支持什么付款方式？",
            )
        )

        self.assertEqual(outcome.action, ConversationAction.HANDOFF)
        self.assertEqual(
            outcome.send_policy,
            SendPolicyDisposition.HUMAN_APPROVAL_REQUIRED,
        )
        self.assertEqual(
            outcome.draft_response,
            "已发布资料规定支持月结与对公转账，具体账期以合同为准。",
        )
        self.assertIn("factory_data:knowledge:available", outcome.reason_codes)
        self.assertIn("knowledge_answer_requires_owner_approval", outcome.reason_codes)

    def test_rag_answer_that_introduces_delivery_commitment_is_not_auto_sent(self) -> None:
        tool = StubFactoryTool(
            FactoryInquiryResult(
                inquiry_id="inq-restricted",
                inquiry_version=1,
                query_kind=FactoryQueryKind.KNOWLEDGE,
                status=FactoryDataStatus.AVAILABLE,
                reason_codes=("knowledge_answer_with_evidence",),
                evidence_refs=("knowledge_chunk:chunk-10@document:doc-3:v1",),
                record_count=1,
                answer="包装使用木箱，交期确定为7天。",
            )
        )

        outcome = agent(model_json(), tool).handle(
            ConversationTurn(
                run_id="run-restricted",
                inquiry_id="inq-restricted",
                message_id="msg-restricted",
                message_text="你们通常怎么包装？",
            )
        )

        self.assertEqual(outcome.action, ConversationAction.HANDOFF)
        self.assertEqual(
            outcome.send_policy,
            SendPolicyDisposition.HUMAN_APPROVAL_REQUIRED,
        )
        self.assertNotEqual(outcome.draft_response, "包装使用木箱，交期确定为7天。")
        self.assertIn("knowledge_answer_contains_restricted_topic", outcome.reason_codes)

    def test_complete_quote_request_fails_closed_when_cost_provider_is_unavailable(self) -> None:
        tool = StubFactoryTool(
            FactoryInquiryResult(
                inquiry_id="inq-3",
                inquiry_version=3,
                query_kind=FactoryQueryKind.COST,
                status=FactoryDataStatus.UNAVAILABLE,
                reason_codes=("cost_provider_unavailable",),
            )
        )
        candidates = tuple(
            CandidateRequirement(field=field, value="known", source_message_id="old")
            for field in RequirementField
        )

        outcome = agent(
            model_json(action="no_reply", questions="[]"),
            tool,
        ).handle(
            ConversationTurn(
                run_id="run-3",
                inquiry_id="inq-3",
                inquiry_version=3,
                message_id="msg-3",
                message_text="这些资料齐了，请问成品报价多少钱？",
                candidates=candidates,
            )
        )

        self.assertEqual(outcome.action, ConversationAction.HANDOFF)
        self.assertEqual(
            outcome.send_policy,
            SendPolicyDisposition.HUMAN_APPROVAL_REQUIRED,
        )
        self.assertIn("factory_data:cost:unavailable", outcome.reason_codes)
        self.assertIsInstance(tool.requests[0], ServiceAvailabilityRequest)

    def test_tool_result_for_another_inquiry_is_rejected_without_using_its_answer(self) -> None:
        tool = StubFactoryTool(
            FactoryInquiryResult(
                inquiry_id="other-inquiry",
                inquiry_version=1,
                query_kind=FactoryQueryKind.KNOWLEDGE,
                status=FactoryDataStatus.AVAILABLE,
                answer="不应被采用",
                evidence_refs=("knowledge_chunk:wrong@document:wrong:v1",),
                record_count=1,
            )
        )
        observer = RecordingObserver()

        outcome = agent(model_json(), tool).handle(
            ConversationTurn(
                run_id="run-4",
                inquiry_id="inq-4",
                inquiry_version=4,
                message_id="msg-4",
                message_text="你们支持什么付款方式？",
            ),
            observer=observer,
        )

        self.assertEqual(outcome.action, ConversationAction.HANDOFF)
        self.assertNotEqual(outcome.draft_response, "不应被采用")
        self.assertIn("factory_tool_context_mismatch", outcome.reason_codes)
        validation = next(
            event
            for event in observer.events
            if event.node is AgentNodeName.FACTORY_TOOL_RESULT_VALIDATED
        )
        self.assertEqual(validation.status.value, "failed")
        self.assertEqual(validation.error_code, "factory_tool_context_mismatch")
        self.assertNotIn(
            "knowledge_chunk:wrong@document:wrong:v1",
            {
                evidence_ref
                for event in observer.events
                for evidence_ref in event.evidence_refs
            },
        )

    def test_available_knowledge_without_evidence_fails_result_validation(self) -> None:
        tool = StubFactoryTool(
            FactoryInquiryResult(
                inquiry_id="inq-no-evidence",
                inquiry_version=1,
                query_kind=FactoryQueryKind.KNOWLEDGE,
                status=FactoryDataStatus.AVAILABLE,
                record_count=1,
                answer="没有证据的答案",
            )
        )
        observer = RecordingObserver()

        outcome = agent(model_json(), tool).handle(
            ConversationTurn(
                run_id="run-no-evidence",
                inquiry_id="inq-no-evidence",
                message_id="msg-no-evidence",
                message_text="你们支持什么付款方式？",
            ),
            observer=observer,
        )

        self.assertEqual(outcome.action, ConversationAction.HANDOFF)
        self.assertIn("factory_tool_evidence_missing", outcome.reason_codes)
        validation = next(
            event
            for event in observer.events
            if event.node is AgentNodeName.FACTORY_TOOL_RESULT_VALIDATED
        )
        self.assertEqual(validation.status.value, "failed")
        self.assertEqual(validation.error_code, "factory_tool_evidence_missing")

    def test_stale_result_without_a_record_fails_result_validation(self) -> None:
        tool = StubFactoryTool(
            FactoryInquiryResult(
                inquiry_id="inq-stale",
                inquiry_version=1,
                query_kind=FactoryQueryKind.MATERIAL,
                status=FactoryDataStatus.STALE,
                evidence_refs=("structured_record:material:stale@v1",),
                record_count=0,
            )
        )

        outcome = agent(
            model_json(
                action="no_reply",
                candidates=(
                    '[{"field":"material","value":"6061-T6",'
                    '"source_message_id":"msg-stale"}]'
                ),
                questions="[]",
            ),
            tool,
        ).handle(
            ConversationTurn(
                run_id="run-stale",
                inquiry_id="inq-stale",
                message_id="msg-stale",
                message_text="材料是6061-T6。",
            )
        )

        self.assertEqual(outcome.action, ConversationAction.HANDOFF)
        self.assertIn("factory_tool_record_count_invalid", outcome.reason_codes)


if __name__ == "__main__":
    unittest.main()
