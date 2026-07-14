from __future__ import annotations

import unittest
from types import SimpleNamespace

from factory_rfq.agent.contracts import (
    AgentAction,
    AgentContextMismatchError,
    AgentNodeName,
    AgentNodeStatus,
    AgentRoutingError,
    AgentTraceEvent,
    AgentTrigger,
    AgentTriggerKind,
    InquiryContext,
    SkillDecision,
)
from factory_rfq.agent.main import InquiryAgent
from factory_rfq.agent.skills.requirement_intake import RequirementIntakeSkill
from factory_rfq.agent.tools.inquiry_context import InquiryViewContextTool


class StubInquiryContextTool:
    def __init__(self, context: InquiryContext) -> None:
        self.context = context
        self.requested_ids: list[str] = []

    def load(self, inquiry_id: str) -> InquiryContext:
        self.requested_ids.append(inquiry_id)
        return self.context


class RecordingObserver:
    def __init__(self) -> None:
        self.events: list[AgentTraceEvent] = []

    def record(self, event: AgentTraceEvent) -> None:
        self.events.append(event)


class AgentIntakeTests(unittest.TestCase):
    def test_agent_exposes_an_ordered_privacy_safe_trace_for_human_evaluation(self) -> None:
        observer = RecordingObserver()
        agent = InquiryAgent(
            context_reader=StubInquiryContextTool(
                InquiryContext(
                    inquiry_id="inquiry-001",
                    inquiry_version=3,
                    missing_fields=("material", "tolerance"),
                    manual_reason_codes=(),
                )
            ),
            routes={kind: RequirementIntakeSkill() for kind in AgentTriggerKind},
        )

        outcome = agent.handle(
            AgentTrigger(
                trigger_id="event-001",
                kind=AgentTriggerKind.INQUIRY_RECEIVED,
                inquiry_id="inquiry-001",
                inquiry_version=3,
            ),
            observer=observer,
        )

        self.assertEqual(outcome.action, AgentAction.REQUEST_INFORMATION)
        self.assertEqual(
            [event.node for event in observer.events],
            [
                AgentNodeName.TRIGGER_RECEIVED,
                AgentNodeName.ROUTE_SELECTED,
                AgentNodeName.CONTEXT_LOADED,
                AgentNodeName.CONTEXT_IDENTITY_VALIDATED,
                AgentNodeName.CONTEXT_VERSION_VALIDATED,
                AgentNodeName.SKILL_EVALUATED,
                AgentNodeName.OUTCOME_PRODUCED,
            ],
        )
        self.assertEqual(
            [event.sequence for event in observer.events],
            list(range(1, len(observer.events) + 1)),
        )
        self.assertTrue(
            all(event.status is AgentNodeStatus.SUCCEEDED for event in observer.events)
        )
        self.assertTrue(all(event.duration_ms >= 0 for event in observer.events))
        trace_text = repr(observer.events)
        self.assertNotIn("customer_ref", trace_text)
        self.assertNotIn("initial_message", trace_text)
        self.assertEqual(
            observer.events[-2].output_facts,
            (
                ("action", "request_information"),
                (
                    "reason_codes",
                    "missing_requirement:material,missing_requirement:tolerance",
                ),
                ("required_fields", "material,tolerance"),
            ),
        )

    def test_trace_records_the_exact_failed_node_before_propagating_an_agent_error(self) -> None:
        class FailingContextTool:
            def load(self, inquiry_id: str) -> InquiryContext:
                raise LookupError(f"missing {inquiry_id}")

        observer = RecordingObserver()
        agent = InquiryAgent(
            context_reader=FailingContextTool(),
            routes={kind: RequirementIntakeSkill() for kind in AgentTriggerKind},
        )

        with self.assertRaises(LookupError):
            agent.handle(
                AgentTrigger(
                    trigger_id="event-001",
                    kind=AgentTriggerKind.INQUIRY_RECEIVED,
                    inquiry_id="inquiry-001",
                    inquiry_version=1,
                ),
                observer=observer,
            )

        self.assertEqual(observer.events[-1].node, AgentNodeName.CONTEXT_LOADED)
        self.assertEqual(observer.events[-1].status, AgentNodeStatus.FAILED)
        self.assertEqual(observer.events[-1].error_code, "LookupError")
        self.assertNotIn("missing inquiry-001", repr(observer.events[-1]))

    def test_trigger_contract_rejects_missing_identity_and_invalid_version(self) -> None:
        invalid_values = (
            {"trigger_id": "", "inquiry_id": "inquiry-001", "inquiry_version": 1},
            {"trigger_id": "event-001", "inquiry_id": "", "inquiry_version": 1},
            {"trigger_id": "event-001", "inquiry_id": "inquiry-001", "inquiry_version": 0},
        )

        for values in invalid_values:
            with self.subTest(values=values), self.assertRaises(ValueError):
                AgentTrigger(kind=AgentTriggerKind.INQUIRY_RECEIVED, **values)

    def test_received_inquiry_requests_only_the_missing_requirements(self) -> None:
        context_tool = StubInquiryContextTool(
            InquiryContext(
                inquiry_id="inquiry-001",
                inquiry_version=3,
                missing_fields=("material", "tolerance"),
                manual_reason_codes=(),
            )
        )
        agent = InquiryAgent(
            context_reader=context_tool,
            routes={kind: RequirementIntakeSkill() for kind in AgentTriggerKind},
        )

        outcome = agent.handle(
            AgentTrigger(
                trigger_id="event-001",
                kind=AgentTriggerKind.INQUIRY_RECEIVED,
                inquiry_id="inquiry-001",
                inquiry_version=3,
            )
        )

        self.assertEqual(context_tool.requested_ids, ["inquiry-001"])
        self.assertEqual(outcome.action, AgentAction.REQUEST_INFORMATION)
        self.assertEqual(outcome.skill_id, "requirement-intake-v1")
        self.assertEqual(outcome.required_fields, ("material", "tolerance"))
        self.assertEqual(
            outcome.reason_codes,
            ("missing_requirement:material", "missing_requirement:tolerance"),
        )

    def test_changed_inquiry_version_supersedes_the_trigger_before_skill_execution(self) -> None:
        class MustNotRunSkill:
            skill_id = "must-not-run"

            def evaluate(self, context: InquiryContext):  # type: ignore[no-untyped-def]
                raise AssertionError("stale evidence must not reach a skill")

        agent = InquiryAgent(
            context_reader=StubInquiryContextTool(
                InquiryContext(
                    inquiry_id="inquiry-001",
                    inquiry_version=4,
                    missing_fields=(),
                    manual_reason_codes=(),
                )
            ),
            routes={kind: MustNotRunSkill() for kind in AgentTriggerKind},
        )

        outcome = agent.handle(
            AgentTrigger(
                trigger_id="event-001",
                kind=AgentTriggerKind.INQUIRY_CHANGED,
                inquiry_id="inquiry-001",
                inquiry_version=3,
            )
        )

        self.assertEqual(outcome.action, AgentAction.SUPERSEDED)
        self.assertEqual(outcome.inquiry_version, 4)
        self.assertEqual(outcome.reason_codes, ("inquiry_version_changed",))

    def test_context_for_another_inquiry_is_rejected_before_skill_execution(self) -> None:
        class MustNotRunSkill:
            skill_id = "must-not-run"

            def evaluate(self, context: InquiryContext):  # type: ignore[no-untyped-def]
                raise AssertionError("cross-inquiry evidence must not reach a skill")

        agent = InquiryAgent(
            context_reader=StubInquiryContextTool(
                InquiryContext(
                    inquiry_id="inquiry-other",
                    inquiry_version=3,
                    missing_fields=(),
                    manual_reason_codes=(),
                )
            ),
            routes={kind: MustNotRunSkill() for kind in AgentTriggerKind},
        )

        with self.assertRaises(AgentContextMismatchError):
            agent.handle(
                AgentTrigger(
                    trigger_id="event-001",
                    kind=AgentTriggerKind.INQUIRY_RECEIVED,
                    inquiry_id="inquiry-requested",
                    inquiry_version=3,
                )
            )

    def test_all_trigger_kinds_must_have_an_explicit_route_at_startup(self) -> None:
        with self.assertRaises(AgentRoutingError):
            InquiryAgent(
                context_reader=StubInquiryContextTool(
                    InquiryContext(
                        inquiry_id="inquiry-001",
                        inquiry_version=1,
                        missing_fields=(),
                        manual_reason_codes=(),
                    )
                ),
                routes={AgentTriggerKind.INQUIRY_RECEIVED: RequirementIntakeSkill()},
            )

    def test_skill_decision_cannot_emit_an_orchestration_only_action(self) -> None:
        with self.assertRaises((TypeError, ValueError)):
            SkillDecision(  # type: ignore[arg-type]
                action=AgentAction.SUPERSEDED,
                reason_codes=("must-not-be-allowed",),
            )

        with self.assertRaises(ValueError):
            SkillDecision(
                action=AgentAction.REQUEST_INFORMATION,
                reason_codes=("missing_requirement:material",),
            )

    def test_inquiry_tool_exposes_only_the_context_needed_by_skills(self) -> None:
        class StubInquiryReader:
            def get(self, inquiry_id: str):  # type: ignore[no-untyped-def]
                self.requested_id = inquiry_id
                return SimpleNamespace(
                    id=inquiry_id,
                    version=7,
                    missing_fields=("surface_treatment",),
                    risk_assessment=SimpleNamespace(reasons=("urgent_delivery",)),
                    customer_ref="must-not-leak",
                    audit_events=("must-not-leak",),
                )

        reader = StubInquiryReader()
        context = InquiryViewContextTool(reader).load("inquiry-007")

        self.assertEqual(reader.requested_id, "inquiry-007")
        self.assertEqual(
            context,
            InquiryContext(
                inquiry_id="inquiry-007",
                inquiry_version=7,
                missing_fields=("surface_treatment",),
                manual_reason_codes=("urgent_delivery",),
            ),
        )
        self.assertFalse(hasattr(context, "customer_ref"))
        self.assertFalse(hasattr(context, "audit_events"))


if __name__ == "__main__":
    unittest.main()
