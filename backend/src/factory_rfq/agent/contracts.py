"""Stable typed contracts shared by Agent orchestration, skills, and tools."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, Protocol, TypeAlias


class AgentTriggerKind(StrEnum):
    INQUIRY_RECEIVED = "inquiry_received"
    INQUIRY_CHANGED = "inquiry_changed"


class AgentAction(StrEnum):
    REQUEST_INFORMATION = "request_information"
    HANDOFF_TO_HUMAN = "handoff_to_human"
    SUPERSEDED = "superseded"


SkillAction: TypeAlias = Literal[
    AgentAction.REQUEST_INFORMATION,
    AgentAction.HANDOFF_TO_HUMAN,
]
_SKILL_ACTIONS = frozenset(
    {AgentAction.REQUEST_INFORMATION, AgentAction.HANDOFF_TO_HUMAN}
)


class AgentError(RuntimeError):
    """Base error exposed by the Agent application contract."""


class AgentRoutingError(AgentError):
    """Raised when the configured trigger-to-skill routes are invalid."""


class AgentContextMismatchError(AgentError):
    """Raised when a tool returns evidence for a different inquiry."""


@dataclass(frozen=True, slots=True)
class AgentTrigger:
    trigger_id: str
    kind: AgentTriggerKind
    inquiry_id: str
    inquiry_version: int

    def __post_init__(self) -> None:
        if not isinstance(self.kind, AgentTriggerKind):
            raise TypeError("Agent trigger kind must be an AgentTriggerKind.")
        if not self.trigger_id.strip():
            raise ValueError("Agent trigger id must not be empty.")
        if not self.inquiry_id.strip():
            raise ValueError("Agent inquiry id must not be empty.")
        if self.inquiry_version < 1:
            raise ValueError("Agent inquiry version must be positive.")


@dataclass(frozen=True, slots=True)
class InquiryContext:
    inquiry_id: str
    inquiry_version: int
    missing_fields: tuple[str, ...]
    manual_reason_codes: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.inquiry_id.strip():
            raise ValueError("Inquiry context id must not be empty.")
        if self.inquiry_version < 1:
            raise ValueError("Inquiry context version must be positive.")
        if any(not item.strip() for item in self.missing_fields):
            raise ValueError("Missing requirement field names must not be empty.")
        if any(not item.strip() for item in self.manual_reason_codes):
            raise ValueError("Manual reason codes must not be empty.")


@dataclass(frozen=True, slots=True)
class SkillDecision:
    action: SkillAction
    reason_codes: tuple[str, ...]
    required_fields: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.action not in _SKILL_ACTIONS:
            raise ValueError("Skill decision cannot use an orchestration-only action.")
        if not self.reason_codes or any(not item.strip() for item in self.reason_codes):
            raise ValueError("A skill decision must have non-empty reason codes.")
        if any(not item.strip() for item in self.required_fields):
            raise ValueError("Required field names must not be empty.")
        if self.action is AgentAction.REQUEST_INFORMATION and not self.required_fields:
            raise ValueError("Request-information decisions must name required fields.")
        if self.action is AgentAction.HANDOFF_TO_HUMAN and self.required_fields:
            raise ValueError("Human-handoff decisions cannot request requirement fields.")


@dataclass(frozen=True, slots=True)
class AgentOutcome:
    trigger_id: str
    inquiry_id: str
    inquiry_version: int
    skill_id: str
    action: AgentAction
    reason_codes: tuple[str, ...]
    required_fields: tuple[str, ...] = ()


class InquiryContextReader(Protocol):
    def load(self, inquiry_id: str) -> InquiryContext: ...


class AgentSkill(Protocol):
    @property
    def skill_id(self) -> str: ...

    def evaluate(self, context: InquiryContext) -> SkillDecision: ...


class AgentApplication(Protocol):
    def handle(self, trigger: AgentTrigger) -> AgentOutcome: ...
