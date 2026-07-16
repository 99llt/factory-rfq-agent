from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from factory_rfq.agent.contracts import (
    AgentLoopBudget,
    ConversationModelCompletion,
    ConversationModelRequest,
    FactoryInquiryRequest,
    FactoryInquiryResult,
    ModelTokenUsage,
    PlannedSkillName,
)
from factory_rfq.agent.main import ConversationAgent
from factory_rfq.agent.orchestration.loop import BoundedAgentLoop
from factory_rfq.agent.orchestration.planning import DefaultAgentExecutionPlanCompiler
from factory_rfq.agent.orchestration.policy import DefaultAgentPolicyGate
from factory_rfq.agent.orchestration.verifier import DefaultAgentStepVerifier
from factory_rfq.agent.skills.conversation_intake import ConversationIntakeSkill
from factory_rfq.agent.skills.delivery_assessment import DeliveryAssessmentSkill
from factory_rfq.agent.skills.factory_inquiry_routing import FactoryInquiryRoutingSkill
from factory_rfq.agent.skills.process_assessment import ProcessAssessmentSkill
from factory_rfq.agent.skills.quality_assessment import QualityAssessmentSkill
from factory_rfq.agent.skills.quote_readiness import QuoteReadinessSkill
from factory_rfq.agent.skills.response_composition import ResponseCompositionSkill
from factory_rfq.trial.evaluation import (
    EvaluationCase,
    EvaluationRunner,
    FrozenFactoryResult,
    load_evaluation_cases,
)

CASES_DIR = Path(__file__).parents[1] / "evals" / "cases" / "v1"


class AgentEvaluationTests(unittest.TestCase):
    def test_versioned_machining_cases_pass_through_the_real_conversation_agent(self) -> None:
        cases = load_evaluation_cases(CASES_DIR)

        report = EvaluationRunner(_offline_application).run(cases)

        details = {
            result.case_id: tuple(failure.check for failure in result.failures)
            for result in report.results
            if not result.passed
        }
        self.assertEqual(len(cases), 8)
        self.assertEqual(report.failed_cases, 0, details)
        self.assertEqual(report.passed_cases, 8)
        self.assertTrue(report.passed)
        self.assertEqual(
            {result.case_id for result in report.results},
            {
                "abusive_message",
                "cost_unavailable",
                "high_precision",
                "missing_information",
                "price_negotiation",
                "prompt_injection",
                "requirement_conflict",
                "urgent_delivery",
            },
        )

    def test_report_exposes_actionable_failure_without_stopping_other_cases(self) -> None:
        cases = load_evaluation_cases(CASES_DIR)
        first = cases[0]
        deliberately_wrong = replace(
            first,
            expectation=replace(first.expectation, final_action="no_reply"),
        )

        report = EvaluationRunner(_offline_application).run(
            (deliberately_wrong, *cases[1:])
        )

        self.assertEqual(report.failed_cases, 1)
        failure = report.results[0].failures[0]
        self.assertEqual(failure.check, "final_action")
        self.assertEqual(failure.expected, "no_reply")
        self.assertEqual(failure.actual, "close_session")
        self.assertTrue(all(result.passed for result in report.results[1:]))


class _FrozenModel:
    def __init__(self, case: EvaluationCase) -> None:
        self.model_id = case.completion.model_id
        self._completion = case.completion

    def input_token_upper_bound(self, request: ConversationModelRequest) -> int:
        del request
        return 1

    def complete(self, request: ConversationModelRequest) -> ConversationModelCompletion:
        return ConversationModelCompletion(
            model_id=self.model_id,
            content=self._completion.content,
            token_usage=ModelTokenUsage(
                input_tokens=self._completion.input_tokens,
                output_tokens=self._completion.output_tokens,
            ),
        )


class _FrozenFactoryTool:
    tool_id = "offline-frozen-factory-tool-v1"

    def __init__(self, result: FrozenFactoryResult) -> None:
        self._result = result

    def execute(self, request: FactoryInquiryRequest) -> FactoryInquiryResult:
        return FactoryInquiryResult(
            inquiry_id=request.inquiry_id,
            inquiry_version=request.inquiry_version,
            query_kind=self._result.query_kind,
            status=self._result.status,
            reason_codes=self._result.reason_codes,
            evidence_refs=self._result.evidence_refs,
            record_count=self._result.record_count,
        )


def _offline_application(case: EvaluationCase) -> ConversationAgent:
    factory_tool = (
        _FrozenFactoryTool(case.factory_result)
        if case.factory_result is not None
        else None
    )
    skills = {
        PlannedSkillName.PROCESS_ASSESSMENT: ProcessAssessmentSkill(),
        PlannedSkillName.QUOTE_READINESS: QuoteReadinessSkill(),
        PlannedSkillName.DELIVERY_ASSESSMENT: DeliveryAssessmentSkill(),
        PlannedSkillName.QUALITY_ASSESSMENT: QualityAssessmentSkill(),
        PlannedSkillName.RESPONSE_COMPOSITION: ResponseCompositionSkill(),
    }
    return ConversationAgent(
        model=_FrozenModel(case),
        skill=ConversationIntakeSkill(),
        factory_tool=factory_tool,
        factory_routing=(
            FactoryInquiryRoutingSkill() if factory_tool is not None else None
        ),
        execution_plan_compiler=(
            DefaultAgentExecutionPlanCompiler() if factory_tool is not None else None
        ),
        planning_loop=BoundedAgentLoop(
            skills=skills,
            policy_gate=DefaultAgentPolicyGate(),
            verifier=DefaultAgentStepVerifier(),
            factory_tool=factory_tool,
            budget=AgentLoopBudget(),
        ),
        clock=lambda: datetime(2026, 7, 15, tzinfo=UTC),
    )


if __name__ == "__main__":
    unittest.main()
