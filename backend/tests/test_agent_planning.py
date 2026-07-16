from __future__ import annotations

import json
import unittest
from datetime import UTC, datetime

from factory_rfq.agent.contracts import (
    AgentLoopBudget,
    AgentLoopRequest,
    AgentLoopStopReason,
    AgentLoopUsage,
    AgentNodeName,
    AgentSkillContext,
    AgentStepResult,
    AgentTraceEvent,
    CandidateRequirement,
    ConversationAction,
    ConversationModelCompletion,
    ConversationModelRequest,
    ConversationSkillAttempt,
    ConversationSkillDecision,
    ConversationTurn,
    FactoryDataStatus,
    FactoryInquiryResult,
    FactoryQueryKind,
    ModelTokenUsage,
    PlannedAgentSkill,
    PlannedSkillName,
    PlannedSkillStep,
    PolicyDisposition,
    ReferenceLookupRequest,
    RequirementField,
    ServiceAvailabilityRequest,
    StepVerificationCheck,
    ToolPolicyCheck,
    ToolVerificationCheck,
    VerificationDisposition,
    factory_query_kind,
)
from factory_rfq.agent.main import ConversationAgent
from factory_rfq.agent.orchestration.loop import BoundedAgentLoop
from factory_rfq.agent.orchestration.planning import DefaultAgentExecutionPlanCompiler
from factory_rfq.agent.orchestration.policy import DefaultAgentPolicyGate
from factory_rfq.agent.orchestration.verifier import DefaultAgentStepVerifier
from factory_rfq.agent.skills.conversation_intake import ConversationIntakeSkill
from factory_rfq.agent.skills.factory_inquiry_routing import FactoryInquiryRoutingSkill
from factory_rfq.agent.skills.process_assessment import ProcessAssessmentSkill


class AgentPlanningTests(unittest.TestCase):
    def test_ai_completion_proposes_a_typed_ordered_skill_plan(self) -> None:
        completion = ConversationModelCompletion(
            model_id="frozen-deepseek",
            content=json.dumps(
                {
                    "action": "ask_information",
                    "customer_intent": "inquiry_information",
                    "candidate_requirements": [],
                    "negotiation": {},
                    "questions": ["请补充材料。"],
                    "draft_response": "请补充材料。",
                    "reason_codes": ["missing_material"],
                    "next_skills": [
                        "process_assessment",
                        "quote_readiness",
                        "response_composition",
                    ],
                    "plan_reason_codes": ["material_needs_process_check"],
                },
                ensure_ascii=False,
            ),
        )

        decision = ConversationIntakeSkill().evaluate(
            ConversationSkillAttempt(
                request=ConversationModelRequest(
                    message_id="message-001",
                    message_text="想做一批定位块，材料还没确定。",
                    recent_messages=(),
                    candidates=(),
                    missing_fields=(),
                    clarification_attempts=(),
                ),
                completion=completion,
            )
        )

        self.assertEqual(decision.planner_decision.planner_version, "rfq-planner-v1")
        self.assertEqual(
            tuple(step.skill for step in decision.planner_decision.steps),
            (
                PlannedSkillName.PROCESS_ASSESSMENT,
                PlannedSkillName.QUOTE_READINESS,
                PlannedSkillName.RESPONSE_COMPOSITION,
            ),
        )
        self.assertEqual(
            decision.planner_decision.reason_codes,
            ("material_needs_process_check",),
        )

    def test_policy_gate_binds_each_read_only_tool_to_its_owning_skill(self) -> None:
        turn = ConversationTurn(
            run_id="run-policy",
            inquiry_id="inquiry-policy",
            inquiry_version=3,
            message_id="message-policy",
            message_text="请确认交期。",
        )
        request = ServiceAvailabilityRequest(
            inquiry_id=turn.inquiry_id,
            inquiry_version=turn.inquiry_version,
            kind=FactoryQueryKind.DELIVERY,
            as_of=datetime(2026, 7, 15, tzinfo=UTC),
        )
        budget = AgentLoopBudget()
        usage = AgentLoopUsage()
        gate = DefaultAgentPolicyGate()

        allowed = gate.authorize(
            ToolPolicyCheck(
                turn=turn,
                step=PlannedSkillStep(
                    step_id="step-1",
                    skill=PlannedSkillName.DELIVERY_ASSESSMENT,
                    reason_codes=("delivery_question",),
                ),
                request=request,
                budget=budget,
                usage=usage,
            )
        )
        denied = gate.authorize(
            ToolPolicyCheck(
                turn=turn,
                step=PlannedSkillStep(
                    step_id="step-1",
                    skill=PlannedSkillName.QUOTE_READINESS,
                    reason_codes=("wrong_owner",),
                ),
                request=request,
                budget=budget,
                usage=usage,
            )
        )

        self.assertEqual(allowed.disposition, PolicyDisposition.ALLOW)
        self.assertEqual(denied.disposition, PolicyDisposition.DENY)
        self.assertIn("tool_not_allowed_for_skill", denied.reason_codes)

    def test_verifier_rejects_available_factory_data_without_evidence(self) -> None:
        turn = ConversationTurn(
            run_id="run-verifier",
            inquiry_id="inquiry-verifier",
            inquiry_version=2,
            message_id="message-verifier",
            message_text="交期多久？",
        )
        step = PlannedSkillStep(
            step_id="step-1",
            skill=PlannedSkillName.DELIVERY_ASSESSMENT,
            reason_codes=("delivery_check",),
        )
        request = ServiceAvailabilityRequest(
            inquiry_id=turn.inquiry_id,
            inquiry_version=turn.inquiry_version,
            kind=FactoryQueryKind.DELIVERY,
            as_of=datetime(2026, 7, 15, tzinfo=UTC),
        )

        decision = DefaultAgentStepVerifier().verify(
            ToolVerificationCheck(
                turn=turn,
                step=step,
                request=request,
                result=FactoryInquiryResult(
                    inquiry_id=turn.inquiry_id,
                    inquiry_version=turn.inquiry_version,
                    query_kind=FactoryQueryKind.DELIVERY,
                    status=FactoryDataStatus.AVAILABLE,
                    record_count=1,
                ),
            )
        )

        self.assertEqual(decision.disposition, VerificationDisposition.HANDOFF)
        self.assertIn("factory_tool_evidence_missing", decision.reason_codes)

    def test_process_skill_uses_only_verified_typed_factory_evidence(self) -> None:
        intake = ConversationIntakeSkill().evaluate(
            ConversationSkillAttempt(
                request=ConversationModelRequest(
                    message_id="message-process",
                    message_text="6061-T6铝合金定位块",
                    recent_messages=(),
                    candidates=(),
                    missing_fields=(),
                    clarification_attempts=(),
                ),
                completion=ConversationModelCompletion(
                    model_id="frozen-deepseek",
                    content=json.dumps(
                        {
                            "action": "ask_information",
                            "customer_intent": "inquiry_information",
                            "candidate_requirements": [
                                {"field": "part_name_or_use", "value": "定位块"},
                                {"field": "material", "value": "6061-T6"},
                            ],
                            "negotiation": {},
                            "questions": ["请补充数量。"],
                            "draft_response": "请补充数量。",
                            "reason_codes": ["intake"],
                            "next_skills": [
                                "process_assessment",
                                "response_composition",
                            ],
                        },
                        ensure_ascii=False,
                    ),
                ),
            )
        )
        turn = ConversationTurn(
            run_id="run-process",
            inquiry_id="inquiry-process",
            inquiry_version=1,
            message_id="message-process",
            message_text="6061-T6铝合金定位块",
            candidates=(
                CandidateRequirement(
                    field=RequirementField.MATERIAL,
                    value="6061-T6",
                    source_message_id="message-process",
                ),
            ),
        )
        tool_request = ReferenceLookupRequest(
            inquiry_id=turn.inquiry_id,
            inquiry_version=turn.inquiry_version,
            kind=FactoryQueryKind.MATERIAL,
            lookup_key="6061-T6",
            as_of=datetime(2026, 7, 15, tzinfo=UTC),
        )

        result = ProcessAssessmentSkill().execute(
            AgentSkillContext(
                turn=turn,
                intake_decision=intake,
                step=intake.planner_decision.steps[0],
                previous_results=(),
                tool_request=tool_request,
                tool_result=FactoryInquiryResult(
                    inquiry_id=turn.inquiry_id,
                    inquiry_version=turn.inquiry_version,
                    query_kind=FactoryQueryKind.MATERIAL,
                    status=FactoryDataStatus.AVAILABLE,
                    reason_codes=("material_available",),
                    evidence_refs=("material:6061-t6@v3",),
                    record_count=1,
                ),
            )
        )

        self.assertEqual(result.skill, PlannedSkillName.PROCESS_ASSESSMENT)
        self.assertIn("process_factory_evidence_available", result.reason_codes)
        self.assertEqual(result.evidence_refs, ("material:6061-t6@v3",))
        self.assertFalse(result.human_review_required)

    def test_verifier_blocks_an_unapproved_commercial_commitment_after_a_step(self) -> None:
        turn = ConversationTurn(
            run_id="run-response",
            inquiry_id="inquiry-response",
            message_id="message-response",
            message_text="能便宜点并保证三天交吗？",
        )
        step = PlannedSkillStep(
            step_id="step-1",
            skill=PlannedSkillName.RESPONSE_COMPOSITION,
            reason_codes=("compose_reply",),
        )

        decision = DefaultAgentStepVerifier().verify(
            StepVerificationCheck(
                turn=turn,
                step=step,
                result=AgentStepResult(
                    step_id=step.step_id,
                    skill=step.skill,
                    reason_codes=("reply_composed",),
                    recommended_action=None,
                    response_text="保证三天交货，最低100元。",
                ),
            )
        )

        self.assertEqual(decision.disposition, VerificationDisposition.HANDOFF)
        self.assertIn("unapproved_commercial_commitment", decision.reason_codes)

    def test_verifier_rejects_skill_evidence_not_produced_by_a_verified_tool(self) -> None:
        turn = ConversationTurn(
            run_id="run-fabricated-evidence",
            inquiry_id="inquiry-fabricated-evidence",
            message_id="message-fabricated-evidence",
            message_text="这种材料能做吗？",
        )
        step = PlannedSkillStep(
            step_id="step-1",
            skill=PlannedSkillName.PROCESS_ASSESSMENT,
            reason_codes=("process_check",),
        )

        decision = DefaultAgentStepVerifier().verify(
            StepVerificationCheck(
                turn=turn,
                step=step,
                result=AgentStepResult(
                    step_id=step.step_id,
                    skill=step.skill,
                    reason_codes=("process_claim",),
                    evidence_refs=("fabricated:material@v99",),
                ),
                available_evidence_refs=(),
            )
        )

        self.assertEqual(decision.disposition, VerificationDisposition.HANDOFF)
        self.assertIn("skill_step_evidence_unverified", decision.reason_codes)

    def test_bounded_loop_verifies_every_executed_skill_step(self) -> None:
        intake = ConversationIntakeSkill().evaluate(
            ConversationSkillAttempt(
                request=ConversationModelRequest(
                    message_id="message-loop",
                    message_text="想做6061定位块。",
                    recent_messages=(),
                    candidates=(),
                    missing_fields=(),
                    clarification_attempts=(),
                ),
                completion=ConversationModelCompletion(
                    model_id="frozen-deepseek",
                    content=json.dumps(
                        {
                            "action": "ask_information",
                            "customer_intent": "inquiry_information",
                            "candidate_requirements": [],
                            "negotiation": {},
                            "questions": ["请补充数量。"],
                            "draft_response": "请补充数量。",
                            "reason_codes": ["intake"],
                            "next_skills": [
                                "process_assessment",
                                "quote_readiness",
                                "response_composition",
                            ],
                        },
                        ensure_ascii=False,
                    ),
                ),
            )
        )
        turn = ConversationTurn(
            run_id="run-loop",
            inquiry_id="inquiry-loop",
            message_id="message-loop",
            message_text="想做6061定位块。",
        )
        recorder = _NodeRecorder()
        loop = BoundedAgentLoop(
            skills={skill: _StaticSkill(skill) for skill in PlannedSkillName},
            policy_gate=DefaultAgentPolicyGate(),
            verifier=DefaultAgentStepVerifier(),
            factory_tool=None,
            budget=AgentLoopBudget(),
        )

        outcome = loop.run(
            AgentLoopRequest(
                turn=turn,
                intake_decision=intake,
                model_calls=1,
            ),
            recorder=recorder,
        )

        self.assertEqual(outcome.stop_reason, AgentLoopStopReason.COMPLETED)
        self.assertEqual(outcome.usage.skill_steps, 3)
        executed = [
            index
            for index, node in enumerate(recorder.nodes)
            if node is AgentNodeName.SKILL_STEP_EXECUTED
        ]
        verified = [
            index
            for index, node in enumerate(recorder.nodes)
            if node is AgentNodeName.STEP_VERIFIED
        ]
        self.assertEqual(len(executed), 3)
        self.assertEqual(len(verified), 3)
        self.assertTrue(all(run < check for run, check in zip(executed, verified, strict=True)))

    def test_conversation_agent_delegates_the_ai_plan_to_the_bounded_loop(self) -> None:
        model = _FrozenModel(
            {
                "action": "ask_information",
                "customer_intent": "inquiry_information",
                "candidate_requirements": [],
                "negotiation": {},
                "questions": ["请补充材料。"],
                "draft_response": "请补充材料。",
                "reason_codes": ["intake"],
                "next_skills": ["quote_readiness", "response_composition"],
            }
        )
        loop = BoundedAgentLoop(
            skills={skill: _StaticSkill(skill) for skill in PlannedSkillName},
            policy_gate=DefaultAgentPolicyGate(),
            verifier=DefaultAgentStepVerifier(),
            factory_tool=None,
            budget=AgentLoopBudget(),
        )
        trace = _TraceObserver()
        agent = ConversationAgent(
            model=model,
            skill=ConversationIntakeSkill(),
            planning_loop=loop,
        )

        outcome = agent.handle(
            ConversationTurn(
                run_id="run-agent-loop",
                inquiry_id="inquiry-agent-loop",
                message_id="message-agent-loop",
                message_text="想做一批零件。",
            ),
            observer=trace,
        )

        self.assertEqual(outcome.action.value, "ask_information")
        self.assertIn("test_skill_executed", outcome.reason_codes)
        nodes = tuple(event.node for event in trace.events)
        self.assertIn(AgentNodeName.PLANNER_DECISION_VALIDATED, nodes)
        self.assertEqual(nodes.count(AgentNodeName.SKILL_STEP_EXECUTED), 2)
        self.assertEqual(nodes.count(AgentNodeName.STEP_VERIFIED), 2)

    def test_sparse_material_inquiry_keeps_clarifying_instead_of_handing_off(self) -> None:
        model = _FrozenModel(
            {
                "action": "ask_information",
                "customer_intent": "inquiry_information",
                "candidate_requirements": [
                    {"field": "material", "value": "铝合金"},
                    {"field": "quantity", "value": "100"},
                ],
                "negotiation": {},
                "questions": [
                    "请提供零件名称或用途。",
                    "请说明加工工艺。",
                    "请提供图纸或三维模型。",
                ],
                "draft_response": "请补充零件用途、加工工艺和图纸。",
                "reason_codes": ["missing_critical_info"],
                "next_skills": ["response_composition"],
            }
        )
        tool = _FactoryTool()
        loop = BoundedAgentLoop(
            skills={skill: _StaticSkill(skill) for skill in PlannedSkillName},
            policy_gate=DefaultAgentPolicyGate(),
            verifier=DefaultAgentStepVerifier(),
            factory_tool=tool,
            budget=AgentLoopBudget(),
        )
        agent = ConversationAgent(
            model=model,
            skill=ConversationIntakeSkill(),
            factory_tool=tool,
            factory_routing=FactoryInquiryRoutingSkill(),
            execution_plan_compiler=DefaultAgentExecutionPlanCompiler(),
            planning_loop=loop,
            clock=lambda: datetime(2026, 7, 16, tzinfo=UTC),
        )

        outcome = agent.handle(
            ConversationTurn(
                run_id="run-sparse-material",
                inquiry_id="inquiry-sparse-material",
                message_id="message-sparse-material",
                message_text="我要做100个铝合金件",
            )
        )

        self.assertEqual(outcome.action, ConversationAction.ASK_INFORMATION)
        self.assertEqual(len(outcome.questions), 3)
        self.assertEqual(len(tool.requests), 1)
        self.assertNotIn("planned_tool_owner_skill_missing", outcome.reason_codes)

    def test_deterministic_factory_route_compiles_its_missing_owner_skill(self) -> None:
        model = _FrozenModel(
            {
                "action": "ask_information",
                "customer_intent": "inquiry_information",
                "candidate_requirements": [
                    {"field": "part_name_or_use", "value": "定位块"},
                    {"field": "material", "value": "6061-T6"},
                    {"field": "process", "value": "CNC铣削"},
                    {"field": "quantity", "value": "100"},
                    {"field": "tolerance", "value": "±0.05mm"},
                    {"field": "surface_treatment", "value": "黑色阳极氧化"},
                    {"field": "requested_delivery_date", "value": "15天"},
                ],
                "negotiation": {},
                "questions": ["请上传图纸。"],
                "draft_response": "资料已记录，请上传图纸。",
                "reason_codes": ["drawing_missing"],
                "next_skills": ["response_composition"],
            }
        )
        tool = _FactoryTool()
        loop = BoundedAgentLoop(
            skills={skill: _StaticSkill(skill) for skill in PlannedSkillName},
            policy_gate=DefaultAgentPolicyGate(),
            verifier=DefaultAgentStepVerifier(),
            factory_tool=tool,
            budget=AgentLoopBudget(),
        )
        agent = ConversationAgent(
            model=model,
            skill=ConversationIntakeSkill(),
            factory_tool=tool,
            factory_routing=FactoryInquiryRoutingSkill(),
            execution_plan_compiler=DefaultAgentExecutionPlanCompiler(),
            planning_loop=loop,
            clock=lambda: datetime(2026, 7, 16, tzinfo=UTC),
        )

        outcome = agent.handle(
            ConversationTurn(
                run_id="run-compiled-tool-owner",
                inquiry_id="inquiry-compiled-tool-owner",
                message_id="message-compiled-tool-owner",
                message_text="我要做100个6061-T6铝合金定位块",
            )
        )

        self.assertEqual(outcome.action, ConversationAction.ASK_INFORMATION)
        self.assertEqual(len(tool.requests), 1)
        self.assertNotIn("planned_tool_owner_skill_missing", outcome.reason_codes)

    def test_loop_stops_before_skills_when_the_model_token_budget_is_exhausted(self) -> None:
        intake = ConversationIntakeSkill().evaluate(
            ConversationSkillAttempt(
                request=ConversationModelRequest(
                    message_id="message-budget",
                    message_text="请评估。",
                    recent_messages=(),
                    candidates=(),
                    missing_fields=(),
                    clarification_attempts=(),
                ),
                completion=ConversationModelCompletion(
                    model_id="frozen-deepseek",
                    content=json.dumps(
                        {
                            "action": "ask_information",
                            "customer_intent": "inquiry_information",
                            "candidate_requirements": [],
                            "negotiation": {},
                            "questions": ["请补充材料。"],
                            "draft_response": "请补充材料。",
                            "reason_codes": ["intake"],
                            "next_skills": ["response_composition"],
                        }
                    ),
                ),
            )
        )
        recorder = _NodeRecorder()
        loop = BoundedAgentLoop(
            skills={skill: _StaticSkill(skill) for skill in PlannedSkillName},
            policy_gate=DefaultAgentPolicyGate(),
            verifier=DefaultAgentStepVerifier(),
            factory_tool=None,
            budget=AgentLoopBudget(max_total_tokens=100),
        )

        outcome = loop.run(
            AgentLoopRequest(
                turn=ConversationTurn(
                    run_id="run-budget",
                    inquiry_id="inquiry-budget",
                    message_id="message-budget",
                    message_text="请评估。",
                ),
                intake_decision=intake,
                model_calls=1,
                model_usage=ModelTokenUsage(input_tokens=80, output_tokens=21),
            ),
            recorder=recorder,
        )

        self.assertEqual(outcome.stop_reason, AgentLoopStopReason.BUDGET_EXHAUSTED)
        self.assertEqual(outcome.usage.skill_steps, 0)
        self.assertNotIn(AgentNodeName.SKILL_STEP_EXECUTED, recorder.nodes)
        self.assertIn("token_budget_exhausted", outcome.reason_codes)

    def test_loop_authorizes_and_verifies_a_read_only_tool_before_its_skill(self) -> None:
        intake = ConversationIntakeSkill().evaluate(
            ConversationSkillAttempt(
                request=ConversationModelRequest(
                    message_id="message-tool-loop",
                    message_text="6061-T6定位块",
                    recent_messages=(),
                    candidates=(),
                    missing_fields=(),
                    clarification_attempts=(),
                ),
                completion=ConversationModelCompletion(
                    model_id="frozen-deepseek",
                    content=json.dumps(
                        {
                            "action": "ask_information",
                            "customer_intent": "inquiry_information",
                            "candidate_requirements": [
                                {"field": "part_name_or_use", "value": "定位块"},
                                {"field": "material", "value": "6061-T6"},
                            ],
                            "negotiation": {},
                            "questions": ["请补充数量。"],
                            "draft_response": "请补充数量。",
                            "reason_codes": ["intake"],
                            "next_skills": [
                                "process_assessment",
                                "response_composition",
                            ],
                        }
                    ),
                ),
            )
        )
        turn = ConversationTurn(
            run_id="run-tool-loop",
            inquiry_id="inquiry-tool-loop",
            message_id="message-tool-loop",
            message_text="6061-T6定位块",
        )
        request = ReferenceLookupRequest(
            inquiry_id=turn.inquiry_id,
            inquiry_version=turn.inquiry_version,
            kind=FactoryQueryKind.MATERIAL,
            lookup_key="6061-T6",
            as_of=datetime(2026, 7, 15, tzinfo=UTC),
        )
        tool = _FactoryTool()
        skills: dict[PlannedSkillName, PlannedAgentSkill] = {
            skill: _StaticSkill(skill) for skill in PlannedSkillName
        }
        skills[PlannedSkillName.PROCESS_ASSESSMENT] = ProcessAssessmentSkill()
        recorder = _NodeRecorder()
        loop = BoundedAgentLoop(
            skills=skills,
            policy_gate=DefaultAgentPolicyGate(),
            verifier=DefaultAgentStepVerifier(),
            factory_tool=tool,
            budget=AgentLoopBudget(),
        )

        outcome = loop.run(
            AgentLoopRequest(
                turn=turn,
                intake_decision=intake,
                model_calls=1,
                factory_requests=(request,),
            ),
            recorder=recorder,
        )

        self.assertEqual(outcome.stop_reason, AgentLoopStopReason.COMPLETED)
        self.assertEqual(tool.requests, [request])
        policy_index = recorder.nodes.index(AgentNodeName.TOOL_POLICY_EVALUATED)
        call_index = recorder.nodes.index(AgentNodeName.FACTORY_TOOL_REQUESTED)
        verified_index = recorder.nodes.index(AgentNodeName.FACTORY_TOOL_RESULT_VALIDATED)
        skill_index = recorder.nodes.index(AgentNodeName.SKILL_STEP_EXECUTED)
        self.assertLess(policy_index, call_index)
        self.assertLess(call_index, verified_index)
        self.assertLess(verified_index, skill_index)

    def test_unverified_tool_evidence_never_enters_the_current_run_trace(self) -> None:
        turn = ConversationTurn(
            run_id="run-evidence-isolation",
            inquiry_id="inquiry-current",
            message_id="message-evidence-isolation",
            message_text="Check 6061-T6 availability.",
        )
        request = ReferenceLookupRequest(
            inquiry_id=turn.inquiry_id,
            inquiry_version=turn.inquiry_version,
            kind=FactoryQueryKind.MATERIAL,
            lookup_key="6061-T6",
            as_of=datetime(2026, 7, 15, tzinfo=UTC),
        )
        recorder = _NodeRecorder()
        loop = BoundedAgentLoop(
            skills={skill: _StaticSkill(skill) for skill in PlannedSkillName},
            policy_gate=DefaultAgentPolicyGate(),
            verifier=DefaultAgentStepVerifier(),
            factory_tool=_MismatchedFactoryTool(),
            budget=AgentLoopBudget(),
        )

        outcome = loop.run(
            AgentLoopRequest(
                turn=turn,
                intake_decision=_intake_with_plan(
                    PlannedSkillName.PROCESS_ASSESSMENT,
                    PlannedSkillName.RESPONSE_COMPOSITION,
                ),
                model_calls=1,
                factory_requests=(request,),
            ),
            recorder=recorder,
        )

        self.assertEqual(outcome.stop_reason, AgentLoopStopReason.VERIFICATION_FAILED)
        self.assertIn("factory_tool_context_mismatch", outcome.reason_codes)
        self.assertTrue(
            all(
                "other-customer:material@v1" not in evidence_refs
                for _, evidence_refs in recorder.records
            )
        )

    def test_final_step_cannot_complete_after_the_duration_budget_is_exhausted(self) -> None:
        recorder = _NodeRecorder()
        loop = BoundedAgentLoop(
            skills={skill: _StaticSkill(skill) for skill in PlannedSkillName},
            policy_gate=DefaultAgentPolicyGate(),
            verifier=DefaultAgentStepVerifier(),
            factory_tool=None,
            budget=AgentLoopBudget(max_duration_ms=1),
            monotonic_ns=_SequenceClock(0, 0, 0, 2_000_000),
        )

        outcome = loop.run(
            AgentLoopRequest(
                turn=ConversationTurn(
                    run_id="run-duration-budget",
                    inquiry_id="inquiry-duration-budget",
                    message_id="message-duration-budget",
                    message_text="Please assess this inquiry.",
                ),
                intake_decision=_intake_with_plan(
                    PlannedSkillName.RESPONSE_COMPOSITION,
                ),
                model_calls=1,
            ),
            recorder=recorder,
        )

        self.assertEqual(outcome.stop_reason, AgentLoopStopReason.BUDGET_EXHAUSTED)
        self.assertEqual(outcome.usage.skill_steps, 1)
        self.assertIn("duration_budget_exhausted", outcome.reason_codes)
        self.assertEqual(recorder.nodes.count(AgentNodeName.STEP_VERIFIED), 1)

    def test_loop_can_collect_verified_evidence_from_multiple_owned_tools(self) -> None:
        turn = ConversationTurn(
            run_id="run-multiple-tools",
            inquiry_id="inquiry-multiple-tools",
            message_id="message-multiple-tools",
            message_text="Check material, delivery, and cost.",
        )
        requests = (
            ReferenceLookupRequest(
                inquiry_id=turn.inquiry_id,
                inquiry_version=turn.inquiry_version,
                kind=FactoryQueryKind.MATERIAL,
                lookup_key="6061-T6",
                as_of=datetime(2026, 7, 15, tzinfo=UTC),
            ),
            ServiceAvailabilityRequest(
                inquiry_id=turn.inquiry_id,
                inquiry_version=turn.inquiry_version,
                kind=FactoryQueryKind.DELIVERY,
                as_of=datetime(2026, 7, 15, tzinfo=UTC),
            ),
            ServiceAvailabilityRequest(
                inquiry_id=turn.inquiry_id,
                inquiry_version=turn.inquiry_version,
                kind=FactoryQueryKind.COST,
                as_of=datetime(2026, 7, 15, tzinfo=UTC),
            ),
        )
        tool = _MultiFactoryTool()
        loop = BoundedAgentLoop(
            skills={skill: _StaticSkill(skill) for skill in PlannedSkillName},
            policy_gate=DefaultAgentPolicyGate(),
            verifier=DefaultAgentStepVerifier(),
            factory_tool=tool,
            budget=AgentLoopBudget(max_tool_calls=3),
        )

        outcome = loop.run(
            AgentLoopRequest(
                turn=turn,
                intake_decision=_intake_with_plan(
                    PlannedSkillName.PROCESS_ASSESSMENT,
                    PlannedSkillName.DELIVERY_ASSESSMENT,
                    PlannedSkillName.QUOTE_READINESS,
                    PlannedSkillName.RESPONSE_COMPOSITION,
                ),
                model_calls=1,
                factory_requests=requests,
            )
        )

        self.assertEqual(outcome.stop_reason, AgentLoopStopReason.COMPLETED)
        self.assertEqual(outcome.usage.tool_calls, 3)
        self.assertEqual(tool.requests, list(requests))

    def test_shared_model_call_budget_blocks_a_thinking_retry_before_calling_ai(self) -> None:
        model = _CountingModel(
            {
                "action": "ask_information",
                "customer_intent": "inquiry_information",
                "candidate_requirements": [
                    {"field": "material", "value": "6061-T6"}
                ],
                "negotiation": {},
                "questions": ["Please provide the quantity."],
                "draft_response": "Please provide the quantity.",
                "reason_codes": ["low_confidence"],
                "next_skills": ["response_composition"],
            }
        )
        loop = BoundedAgentLoop(
            skills={skill: _StaticSkill(skill) for skill in PlannedSkillName},
            policy_gate=DefaultAgentPolicyGate(),
            verifier=DefaultAgentStepVerifier(),
            factory_tool=None,
            budget=AgentLoopBudget(max_model_calls=1),
        )
        agent = ConversationAgent(
            model=model,
            skill=ConversationIntakeSkill(),
            planning_loop=loop,
        )

        outcome = agent.handle(
            ConversationTurn(
                run_id="run-model-budget",
                inquiry_id="inquiry-model-budget",
                message_id="message-model-budget",
                message_text="I am not sure what I need.",
            )
        )

        self.assertEqual(model.calls, 1)
        self.assertEqual(outcome.model_call_count, 1)
        self.assertFalse(outcome.format_retry_used)
        self.assertFalse(outcome.thinking_review_used)
        self.assertEqual(
            [(item.field, item.value) for item in outcome.candidate_requirements],
            [],
        )
        self.assertIn("model_call_budget_exhausted", outcome.reason_codes)

    def test_shared_token_budget_blocks_a_thinking_retry_before_calling_ai(self) -> None:
        model = _CountingModel(
            {
                "action": "ask_information",
                "customer_intent": "inquiry_information",
                "candidate_requirements": [],
                "negotiation": {},
                "questions": ["Please provide the quantity."],
                "draft_response": "Please provide the quantity.",
                "reason_codes": ["low_confidence"],
                "next_skills": ["response_composition"],
            }
        )
        loop = BoundedAgentLoop(
            skills={skill: _StaticSkill(skill) for skill in PlannedSkillName},
            policy_gate=DefaultAgentPolicyGate(),
            verifier=DefaultAgentStepVerifier(),
            factory_tool=None,
            budget=AgentLoopBudget(max_model_calls=2, max_total_tokens=201),
        )
        agent = ConversationAgent(
            model=model,
            skill=ConversationIntakeSkill(),
            planning_loop=loop,
        )

        outcome = agent.handle(
            ConversationTurn(
                run_id="run-token-retry-budget",
                inquiry_id="inquiry-token-retry-budget",
                message_id="message-token-retry-budget",
                message_text="I am not sure what I need.",
            )
        )

        self.assertEqual(model.calls, 1)
        self.assertEqual(outcome.model_call_count, 1)
        self.assertFalse(outcome.format_retry_used)
        self.assertFalse(outcome.thinking_review_used)
        self.assertIn("token_budget_exhausted", outcome.reason_codes)

    def test_token_budget_that_cannot_cover_input_blocks_the_initial_model_call(self) -> None:
        model = _CountingModel(
            {
                "action": "ask_information",
                "customer_intent": "inquiry_information",
                "candidate_requirements": [],
                "negotiation": {},
                "questions": ["Please provide the quantity."],
                "draft_response": "Please provide the quantity.",
                "reason_codes": ["intake"],
                "next_skills": ["response_composition"],
            }
        )
        loop = BoundedAgentLoop(
            skills={skill: _StaticSkill(skill) for skill in PlannedSkillName},
            policy_gate=DefaultAgentPolicyGate(),
            verifier=DefaultAgentStepVerifier(),
            factory_tool=None,
            budget=AgentLoopBudget(max_total_tokens=1),
        )
        agent = ConversationAgent(
            model=model,
            skill=ConversationIntakeSkill(),
            planning_loop=loop,
        )

        outcome = agent.handle(
            ConversationTurn(
                run_id="run-initial-token-budget",
                inquiry_id="inquiry-initial-token-budget",
                message_id="message-initial-token-budget",
                message_text="Please assess this inquiry.",
            )
        )

        self.assertEqual(model.calls, 0)
        self.assertEqual(outcome.model_call_count, 0)
        self.assertIn("token_budget_exhausted", outcome.reason_codes)


class _NodeRecorder:
    def __init__(self) -> None:
        self.nodes: list[AgentNodeName] = []
        self.records: list[tuple[AgentNodeName, tuple[str, ...]]] = []

    def record(self, node: AgentNodeName, **details: object) -> None:
        self.nodes.append(node)
        evidence_refs = details.get("evidence_refs", ())
        assert isinstance(evidence_refs, tuple)
        self.records.append((node, evidence_refs))


class _StaticSkill:
    def __init__(self, skill: PlannedSkillName) -> None:
        self.skill_name = skill
        self.skill_id = f"test-{skill.value}"

    def execute(self, context: AgentSkillContext) -> AgentStepResult:
        return AgentStepResult(
            step_id=context.step.step_id,
            skill=self.skill_name,
            reason_codes=("test_skill_executed",),
            recommended_action=(
                context.intake_decision.action
                if self.skill_name is PlannedSkillName.RESPONSE_COMPOSITION
                else None
            ),
            response_text=(
                context.intake_decision.draft_response
                if self.skill_name is PlannedSkillName.RESPONSE_COMPOSITION
                else None
            ),
        )


class _FrozenModel:
    model_id = "frozen-deepseek"

    def __init__(self, payload: dict[str, object]) -> None:
        self._content = json.dumps(payload, ensure_ascii=False)

    def input_token_upper_bound(self, request: ConversationModelRequest) -> int:
        del request
        return 1

    def complete(self, request: ConversationModelRequest) -> ConversationModelCompletion:
        return ConversationModelCompletion(
            model_id=self.model_id,
            content=self._content,
            token_usage=ModelTokenUsage(input_tokens=120, output_tokens=80),
        )


class _CountingModel(_FrozenModel):
    def __init__(self, payload: dict[str, object]) -> None:
        super().__init__(payload)
        self.calls = 0

    def complete(self, request: ConversationModelRequest) -> ConversationModelCompletion:
        self.calls += 1
        return super().complete(request)


class _TraceObserver:
    def __init__(self) -> None:
        self.events: list[AgentTraceEvent] = []

    def record(self, event: AgentTraceEvent) -> None:
        self.events.append(event)


class _FactoryTool:
    tool_id = "test-read-only-factory-tool"

    def __init__(self) -> None:
        self.requests: list[ReferenceLookupRequest] = []

    def execute(self, request: object) -> FactoryInquiryResult:
        assert isinstance(request, ReferenceLookupRequest)
        self.requests.append(request)
        return FactoryInquiryResult(
            inquiry_id=request.inquiry_id,
            inquiry_version=request.inquiry_version,
            query_kind=request.kind,
            status=FactoryDataStatus.AVAILABLE,
            reason_codes=("material_available",),
            evidence_refs=("material:6061-t6@v3",),
            record_count=1,
        )


class _MismatchedFactoryTool:
    tool_id = "test-mismatched-factory-tool"

    def execute(self, request: object) -> FactoryInquiryResult:
        assert isinstance(request, ReferenceLookupRequest)
        return FactoryInquiryResult(
            inquiry_id="inquiry-other-customer",
            inquiry_version=request.inquiry_version,
            query_kind=request.kind,
            status=FactoryDataStatus.AVAILABLE,
            reason_codes=("material_available",),
            evidence_refs=("other-customer:material@v1",),
            record_count=1,
        )


class _MultiFactoryTool:
    tool_id = "test-multi-factory-tool"

    def __init__(self) -> None:
        self.requests: list[object] = []

    def execute(self, request: object) -> FactoryInquiryResult:
        assert isinstance(request, ReferenceLookupRequest | ServiceAvailabilityRequest)
        self.requests.append(request)
        kind = factory_query_kind(request)
        return FactoryInquiryResult(
            inquiry_id=request.inquiry_id,
            inquiry_version=request.inquiry_version,
            query_kind=kind,
            status=FactoryDataStatus.AVAILABLE,
            reason_codes=(f"{kind.value}_available",),
            evidence_refs=(f"{kind.value}:record@v1",),
            record_count=1,
        )


class _SequenceClock:
    def __init__(self, *values: int) -> None:
        self._values = list(values)
        self._last = values[-1]

    def __call__(self) -> int:
        if self._values:
            self._last = self._values.pop(0)
        return self._last


def _intake_with_plan(*skills: PlannedSkillName) -> ConversationSkillDecision:
    return ConversationIntakeSkill().evaluate(
        ConversationSkillAttempt(
            request=ConversationModelRequest(
                message_id="message-plan-helper",
                message_text="Please assess this inquiry.",
                recent_messages=(),
                candidates=(),
                missing_fields=(),
                clarification_attempts=(),
            ),
            completion=ConversationModelCompletion(
                model_id="frozen-deepseek",
                content=json.dumps(
                    {
                        "action": "ask_information",
                        "customer_intent": "inquiry_information",
                        "candidate_requirements": [],
                        "negotiation": {},
                        "questions": ["Please provide the missing requirements."],
                        "draft_response": "Please provide the missing requirements.",
                        "reason_codes": ["intake"],
                        "next_skills": [skill.value for skill in skills],
                    }
                ),
            ),
        )
    )


if __name__ == "__main__":
    unittest.main()
