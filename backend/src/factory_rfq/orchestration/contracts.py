"""Small orchestration seam shared by current and future graph runtimes."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from factory_rfq.agent.contracts import ConversationOutcome, ConversationTurn
from factory_rfq.trial.contracts import ProcessedTrialWork
from factory_rfq.trial.inquiry_case import InquiryCaseSnapshot


class OrchestratorMode(StrEnum):
    CUSTOM = "custom"
    SHADOW = "shadow"
    LANGGRAPH = "langgraph"


class InquiryOrchestrator(Protocol):
    """Claims and processes at most one queued inquiry work item."""

    def run_once(self) -> ProcessedTrialWork | None: ...


class InquiryWorkRunner(Protocol):
    def run_once(self) -> ProcessedTrialWork | None: ...


class OrchestratorUnavailableError(RuntimeError):
    """The requested runtime has not been configured and cannot be substituted."""


class ShadowExecutionStatus(StrEnum):
    COMPLETED = "completed"
    PAUSED = "paused"
    STALE = "stale"


@dataclass(frozen=True, slots=True)
class InquiryShadowRequest:
    """Ephemeral bounded input for one no-side-effect graph comparison."""

    graph_run_id: str
    work_item_id: str
    agent_run_id: str
    conversation_id: str
    message_id: str
    inquiry_id: str
    inquiry_version: int
    case_snapshot: InquiryCaseSnapshot
    turn: ConversationTurn
    primary_outcome: ConversationOutcome
    analysis_revision_id: str | None
    drawing_processing: bool

    def __post_init__(self) -> None:
        for name, value in (
            ("graph_run_id", self.graph_run_id),
            ("work_item_id", self.work_item_id),
            ("agent_run_id", self.agent_run_id),
            ("conversation_id", self.conversation_id),
            ("message_id", self.message_id),
            ("inquiry_id", self.inquiry_id),
        ):
            if not value.strip():
                raise ValueError(f"{name} must not be empty")
        if self.inquiry_version < 1:
            raise ValueError("inquiry_version must be positive")
        if self.case_snapshot.input_fingerprint == "":
            raise ValueError("case snapshot fingerprint must not be empty")
        identities = (
            self.turn.run_id == self.agent_run_id,
            self.turn.inquiry_id == self.inquiry_id,
            self.turn.message_id == self.message_id,
            self.primary_outcome.run_id == self.agent_run_id,
            self.primary_outcome.inquiry_id == self.inquiry_id,
            self.primary_outcome.message_id == self.message_id,
        )
        if not all(identities):
            raise ValueError("shadow request identities must match")


@dataclass(frozen=True, slots=True)
class InquiryShadowResult:
    graph_run_id: str
    status: ShadowExecutionStatus
    action_matches: bool
    send_policy_matches: bool
    candidate_fields_match: bool
    requested_question_count_matches: bool
    manufacturing_quote_status: str
    primary_model_calls: int
    shadow_model_calls: int
    primary_input_tokens: int
    shadow_input_tokens: int
    reason_codes: tuple[str, ...] = ()
    completed_nodes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class InquiryShadowResume:
    """Current authoritative versions supplied after one owner decision."""

    graph_run_id: str
    approved_by: str
    decision_reference: str
    current_inquiry_version: int
    current_case_snapshot: InquiryCaseSnapshot

    def __post_init__(self) -> None:
        for name, value in (
            ("graph_run_id", self.graph_run_id),
            ("approved_by", self.approved_by),
            ("decision_reference", self.decision_reference),
        ):
            if not value.strip():
                raise ValueError(f"{name} must not be empty")
        if self.current_inquiry_version < 1:
            raise ValueError("current inquiry version must be positive")


class InquiryShadowExecution(Protocol):
    def run(self, request: InquiryShadowRequest) -> InquiryShadowResult: ...

    def resume(
        self,
        command: InquiryShadowResume,
    ) -> InquiryShadowResult | None: ...
