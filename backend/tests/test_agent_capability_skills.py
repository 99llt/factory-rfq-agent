from __future__ import annotations

import unittest
from datetime import UTC, datetime
from decimal import Decimal

from factory_rfq.agent.contracts import (
    AgentSkillContext,
    AgentStepResult,
    AutoQuoteReadinessRequest,
    CandidateRequirement,
    ConversationAction,
    ConversationRiskSignal,
    ConversationSkillDecision,
    ConversationTurn,
    CustomerIntent,
    FactoryDataStatus,
    FactoryInquiryRequest,
    FactoryInquiryResult,
    FactoryQueryKind,
    KnowledgeLookupRequest,
    NegotiationDetails,
    PlannedSkillName,
    PlannedSkillStep,
    ReferenceLookupRequest,
    RequirementField,
    ServiceAvailabilityRequest,
)
from factory_rfq.agent.skills.delivery_assessment import DeliveryAssessmentSkill
from factory_rfq.agent.skills.quality_assessment import QualityAssessmentSkill
from factory_rfq.agent.skills.quote_readiness import QuoteReadinessSkill
from factory_rfq.agent.skills.response_composition import ResponseCompositionSkill


def candidate(field: RequirementField, value: str) -> CandidateRequirement:
    return CandidateRequirement(
        field=field,
        value=value,
        source_message_id="message-001",
    )


def complete_candidates() -> tuple[CandidateRequirement, ...]:
    return (
        candidate(RequirementField.PART_NAME_OR_USE, "定位块"),
        candidate(RequirementField.MATERIAL, "6061-T6"),
        candidate(RequirementField.QUANTITY, "100"),
        candidate(RequirementField.TOLERANCE, "±0.02 mm"),
        candidate(RequirementField.SURFACE_TREATMENT, "本色阳极氧化"),
        candidate(RequirementField.REQUESTED_DELIVERY_DATE, "2026-08-01"),
    )


def intake_decision(
    *,
    action: ConversationAction = ConversationAction.ASK_INFORMATION,
    candidates: tuple[CandidateRequirement, ...] = (),
    questions: tuple[str, ...] = ("请补充缺少的信息。",),
    draft_response: str | None = "请补充缺少的信息。",
) -> ConversationSkillDecision:
    return ConversationSkillDecision(
        action=action,
        customer_intent=CustomerIntent.INQUIRY_INFORMATION,
        candidate_requirements=candidates,
        conflicts=(),
        negotiation_details=NegotiationDetails(),
        questions=questions,
        draft_response=draft_response,
        reason_codes=("intake_evaluated",),
    )


def context_for(
    skill: PlannedSkillName,
    *,
    decision: ConversationSkillDecision | None = None,
    risk_signals: tuple[ConversationRiskSignal, ...] = (),
    previous_results: tuple[AgentStepResult, ...] = (),
    tool_request: FactoryInquiryRequest | None = None,
    tool_result: FactoryInquiryResult | None = None,
) -> AgentSkillContext:
    turn = ConversationTurn(
        run_id="run-001",
        inquiry_id="inquiry-001",
        inquiry_version=1,
        message_id="message-001",
        message_text="请评估这份询盘。",
        risk_signals=risk_signals,
    )
    return AgentSkillContext(
        turn=turn,
        intake_decision=decision or intake_decision(),
        step=PlannedSkillStep(
            step_id=f"step-{skill.value}",
            skill=skill,
            reason_codes=("planned_for_test",),
        ),
        previous_results=previous_results,
        tool_request=tool_request,
        tool_result=tool_result,
    )


class QualityAssessmentSkillTests(unittest.TestCase):
    def test_missing_tolerance_stays_unknown_instead_of_becoming_a_quality_claim(
        self,
    ) -> None:
        result = QualityAssessmentSkill().execute(
            context_for(PlannedSkillName.QUALITY_ASSESSMENT)
        )

        self.assertEqual(result.skill, PlannedSkillName.QUALITY_ASSESSMENT)
        self.assertIn("quality_information_incomplete", result.reason_codes)
        self.assertFalse(result.human_review_required)
        self.assertEqual(result.evidence_refs, ())

    def test_high_precision_always_requires_owner_review(self) -> None:
        result = QualityAssessmentSkill().execute(
            context_for(
                PlannedSkillName.QUALITY_ASSESSMENT,
                decision=intake_decision(
                    candidates=(candidate(RequirementField.TOLERANCE, "±0.005 mm"),)
                ),
                risk_signals=(ConversationRiskSignal.HIGH_PRECISION,),
            )
        )

        self.assertTrue(result.human_review_required)
        self.assertIn("high_precision_requires_owner", result.reason_codes)

    def test_ordinary_quality_check_preserves_factory_evidence_without_a_claim(self) -> None:
        request = ReferenceLookupRequest(
            inquiry_id="inquiry-001",
            inquiry_version=1,
            kind=FactoryQueryKind.QUALITY_BOUNDARY,
            lookup_key="roughness",
            as_of=datetime(2026, 7, 15, tzinfo=UTC),
        )
        result = QualityAssessmentSkill().execute(
            context_for(
                PlannedSkillName.QUALITY_ASSESSMENT,
                decision=intake_decision(
                    candidates=(candidate(RequirementField.TOLERANCE, "±0.02 mm"),)
                ),
                tool_request=request,
                tool_result=FactoryInquiryResult(
                    inquiry_id="inquiry-001",
                    inquiry_version=1,
                    query_kind=FactoryQueryKind.QUALITY_BOUNDARY,
                    status=FactoryDataStatus.AVAILABLE,
                    reason_codes=("quality_boundary_available",),
                    evidence_refs=("quality:roughness@v2",),
                    record_count=1,
                ),
            )
        )

        self.assertIn("quality_factory_evidence_available", result.reason_codes)
        self.assertEqual(result.evidence_refs, ("quality:roughness@v2",))
        self.assertFalse(result.human_review_required)


class DeliveryAssessmentSkillTests(unittest.TestCase):
    def test_missing_requested_date_stays_in_clarification(self) -> None:
        result = DeliveryAssessmentSkill().execute(
            context_for(PlannedSkillName.DELIVERY_ASSESSMENT)
        )

        self.assertEqual(result.skill, PlannedSkillName.DELIVERY_ASSESSMENT)
        self.assertIn("delivery_information_incomplete", result.reason_codes)
        self.assertFalse(result.human_review_required)
        self.assertEqual(result.evidence_refs, ())

    def test_delivery_result_is_evidence_for_the_owner_not_a_customer_promise(
        self,
    ) -> None:
        request = ServiceAvailabilityRequest(
            inquiry_id="inquiry-001",
            inquiry_version=1,
            kind=FactoryQueryKind.DELIVERY,
            as_of=datetime(2026, 7, 15, tzinfo=UTC),
        )
        result = DeliveryAssessmentSkill().execute(
            context_for(
                PlannedSkillName.DELIVERY_ASSESSMENT,
                decision=intake_decision(
                    action=ConversationAction.NO_REPLY,
                    candidates=(
                        candidate(
                            RequirementField.REQUESTED_DELIVERY_DATE,
                            "2026-08-01",
                        ),
                    ),
                    questions=(),
                    draft_response=None,
                ),
                tool_request=request,
                tool_result=FactoryInquiryResult(
                    inquiry_id="inquiry-001",
                    inquiry_version=1,
                    query_kind=FactoryQueryKind.DELIVERY,
                    status=FactoryDataStatus.AVAILABLE,
                    reason_codes=("delivery_snapshot_available",),
                    evidence_refs=("delivery:snapshot@v4",),
                    record_count=1,
                ),
            )
        )

        self.assertTrue(result.human_review_required)
        self.assertIn("delivery_result_requires_owner", result.reason_codes)
        self.assertEqual(result.evidence_refs, ("delivery:snapshot@v4",))

    def test_urgent_delivery_requires_owner_even_before_a_provider_result(self) -> None:
        result = DeliveryAssessmentSkill().execute(
            context_for(
                PlannedSkillName.DELIVERY_ASSESSMENT,
                risk_signals=(ConversationRiskSignal.URGENT_DELIVERY,),
            )
        )

        self.assertTrue(result.human_review_required)
        self.assertIn("urgent_delivery_requires_owner", result.reason_codes)


class QuoteReadinessSkillTests(unittest.TestCase):
    def test_incomplete_requirements_never_become_an_auto_quote_candidate(self) -> None:
        result = QuoteReadinessSkill().execute(
            context_for(
                PlannedSkillName.QUOTE_READINESS,
                decision=intake_decision(
                    candidates=(candidate(RequirementField.QUANTITY, "100"),)
                ),
            )
        )

        self.assertEqual(result.skill, PlannedSkillName.QUOTE_READINESS)
        self.assertIn("quote_information_incomplete", result.reason_codes)
        self.assertFalse(result.human_review_required)
        self.assertEqual(result.evidence_refs, ())

    def test_auto_quote_candidate_remains_an_owner_approved_draft(self) -> None:
        request = AutoQuoteReadinessRequest(
            inquiry_id="inquiry-001",
            inquiry_version=1,
            material_code="6061-T6",
            quantity=100,
            process="CNC milling",
            tolerance_mm=Decimal("0.02"),
            estimated_machine_minutes=20,
            inspection_level="standard",
            feature_codes=frozenset(),
            requires_certificate=False,
            as_of=datetime(2026, 7, 15, tzinfo=UTC),
        )
        result = QuoteReadinessSkill().execute(
            context_for(
                PlannedSkillName.QUOTE_READINESS,
                decision=intake_decision(
                    action=ConversationAction.NO_REPLY,
                    candidates=complete_candidates(),
                    questions=(),
                    draft_response=None,
                ),
                tool_request=request,
                tool_result=FactoryInquiryResult(
                    inquiry_id="inquiry-001",
                    inquiry_version=1,
                    query_kind=FactoryQueryKind.AUTO_QUOTE_READINESS,
                    status=FactoryDataStatus.AVAILABLE,
                    reason_codes=("auto_quote_candidate",),
                    evidence_refs=("catalog:auto-quote@v5",),
                    record_count=1,
                    auto_quote_allowed=True,
                ),
            )
        )

        self.assertTrue(result.human_review_required)
        self.assertIn("auto_quote_candidate_requires_owner", result.reason_codes)
        self.assertEqual(result.evidence_refs, ("catalog:auto-quote@v5",))


class ResponseCompositionSkillTests(unittest.TestCase):
    def test_intake_clarification_survives_capability_aggregation(self) -> None:
        clarification = "请确认材料牌号，并补充预计数量。"
        result = ResponseCompositionSkill().execute(
            context_for(
                PlannedSkillName.RESPONSE_COMPOSITION,
                decision=intake_decision(
                    questions=("请确认材料牌号。", "请补充预计数量。"),
                    draft_response=clarification,
                ),
                previous_results=(
                    AgentStepResult(
                        step_id="step-process",
                        skill=PlannedSkillName.PROCESS_ASSESSMENT,
                        reason_codes=("process_information_incomplete",),
                    ),
                ),
            )
        )

        self.assertEqual(result.recommended_action, ConversationAction.ASK_INFORMATION)
        self.assertEqual(result.response_text, clarification)
        self.assertIn("intake_evaluated", result.reason_codes)
        self.assertIn("process_information_incomplete", result.reason_codes)

    def test_any_capability_blocker_becomes_a_safe_owner_handoff(self) -> None:
        result = ResponseCompositionSkill().execute(
            context_for(
                PlannedSkillName.RESPONSE_COMPOSITION,
                previous_results=(
                    AgentStepResult(
                        step_id="step-delivery",
                        skill=PlannedSkillName.DELIVERY_ASSESSMENT,
                        reason_codes=("delivery_result_requires_owner",),
                        human_review_required=True,
                        evidence_refs=("delivery:snapshot@v4",),
                    ),
                ),
            )
        )

        self.assertTrue(result.human_review_required)
        self.assertEqual(result.recommended_action, ConversationAction.HANDOFF)
        self.assertEqual(
            result.response_text,
            "该项询盘需要老板确认，我们整理后再回复您。",
        )
        self.assertIn("capability_blocker_requires_owner", result.reason_codes)
        self.assertEqual(result.evidence_refs, ("delivery:snapshot@v4",))

    def test_knowledge_answer_is_only_an_owner_approval_draft(self) -> None:
        request = KnowledgeLookupRequest(
            inquiry_id="inquiry-001",
            inquiry_version=1,
            question="你们怎么包装？",
        )
        result = ResponseCompositionSkill().execute(
            context_for(
                PlannedSkillName.RESPONSE_COMPOSITION,
                decision=intake_decision(
                    action=ConversationAction.NO_REPLY,
                    questions=(),
                    draft_response=None,
                ),
                tool_request=request,
                tool_result=FactoryInquiryResult(
                    inquiry_id="inquiry-001",
                    inquiry_version=1,
                    query_kind=FactoryQueryKind.KNOWLEDGE,
                    status=FactoryDataStatus.AVAILABLE,
                    reason_codes=("knowledge_answer_available",),
                    evidence_refs=("knowledge:packaging@v3",),
                    record_count=1,
                    answer="标准件采用防锈袋和周转箱包装。",
                ),
            )
        )

        self.assertTrue(result.human_review_required)
        self.assertEqual(result.recommended_action, ConversationAction.HANDOFF)
        self.assertEqual(result.response_text, "标准件采用防锈袋和周转箱包装。")
        self.assertIn("knowledge_answer_requires_owner_approval", result.reason_codes)
        self.assertEqual(result.evidence_refs, ("knowledge:packaging@v3",))


if __name__ == "__main__":
    unittest.main()
