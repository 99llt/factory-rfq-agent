"""Agent orchestration; concrete dependencies are injected by the composition root."""

from __future__ import annotations

from collections.abc import Mapping

from factory_rfq.agent.contracts import (
    AgentAction,
    AgentContextMismatchError,
    AgentOutcome,
    AgentRoutingError,
    AgentSkill,
    AgentTrigger,
    AgentTriggerKind,
    InquiryContextReader,
)


class InquiryAgent:
    def __init__(
        self,
        *,
        context_reader: InquiryContextReader,
        routes: Mapping[AgentTriggerKind, AgentSkill],
    ) -> None:
        expected = frozenset(AgentTriggerKind)
        if any(not isinstance(kind, AgentTriggerKind) for kind in routes):
            raise AgentRoutingError("Agent route keys must be AgentTriggerKind values.")
        configured = frozenset(routes)
        if configured != expected:
            missing = sorted(kind.value for kind in expected - configured)
            unexpected = sorted(str(kind) for kind in configured - expected)
            raise AgentRoutingError(
                f"Agent routes must cover every trigger kind; "
                f"missing={missing}, unexpected={unexpected}."
            )
        self._context_reader = context_reader
        self._routes = dict(routes)

    def handle(self, trigger: AgentTrigger) -> AgentOutcome:
        skill = self._routes[trigger.kind]
        context = self._context_reader.load(trigger.inquiry_id)
        if context.inquiry_id != trigger.inquiry_id:
            raise AgentContextMismatchError(
                "Inquiry context identity does not match the requested inquiry."
            )
        if context.inquiry_version != trigger.inquiry_version:
            return AgentOutcome(
                trigger_id=trigger.trigger_id,
                inquiry_id=context.inquiry_id,
                inquiry_version=context.inquiry_version,
                skill_id=skill.skill_id,
                action=AgentAction.SUPERSEDED,
                reason_codes=("inquiry_version_changed",),
            )
        decision = skill.evaluate(context)
        return AgentOutcome(
            trigger_id=trigger.trigger_id,
            inquiry_id=context.inquiry_id,
            inquiry_version=context.inquiry_version,
            skill_id=skill.skill_id,
            action=decision.action,
            reason_codes=decision.reason_codes,
            required_fields=decision.required_fields,
        )
