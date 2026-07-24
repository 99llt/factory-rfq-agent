"""Small orchestration seam shared by current and future graph runtimes."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from factory_rfq.agent.contracts import (
    AgentTraceObserver,
    ConversationOutcome,
    ConversationTurn,
)
from factory_rfq.manufacturing import ManufacturingAnalysisSnapshot
from factory_rfq.trial.contracts import ProcessedTrialWork
from factory_rfq.trial.inquiry_case import InquiryCaseSnapshot

from .context_management import ContextManifest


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


class PrimaryExecutionStatus(StrEnum):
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


@dataclass(frozen=True, slots=True)
class InquiryPrimaryRequest:
    """Ephemeral authority and bounded input for one formal graph run."""

    graph_run_id: str
    work_item_id: str
    agent_run_id: str
    conversation_id: str
    message_id: str
    inquiry_id: str
    inquiry_version: int
    case_snapshot: InquiryCaseSnapshot
    turn: ConversationTurn
    persistence: InquiryPrimaryPersistence
    analysis_revision_id: str | None
    drawing_processing: bool
    observer: AgentTraceObserver | None = None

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
            self.case_snapshot.conversation_id == self.conversation_id,
            self.case_snapshot.inquiry_id == self.inquiry_id,
            self.case_snapshot.latest_message_id == self.message_id,
            self.turn.run_id == self.agent_run_id,
            self.turn.inquiry_id == self.inquiry_id,
            self.turn.message_id == self.message_id,
            self.turn.inquiry_version == self.inquiry_version,
        )
        if not all(identities):
            raise ValueError("primary request identities must match")


class InquiryPrimaryPersistence(Protocol):
    """Idempotent business command port used only by the formal graph."""

    def completed_response_id(
        self,
        request: InquiryPrimaryRequest,
    ) -> str | None: ...

    def record_manufacturing(
        self,
        request: InquiryPrimaryRequest,
        analysis: ManufacturingAnalysisSnapshot,
        manifest: ContextManifest,
    ) -> ManufacturingAnalysisSnapshot: ...

    def load_manufacturing(
        self,
        manufacturing_analysis_id: str,
    ) -> ManufacturingAnalysisSnapshot: ...

    def prepared(
        self,
        request: InquiryPrimaryRequest,
    ) -> PrimaryPreparedOutcome | None: ...

    def prepare(
        self,
        request: InquiryPrimaryRequest,
        analysis: ManufacturingAnalysisSnapshot,
        outcome: ConversationOutcome,
        manifest: ContextManifest,
    ) -> PrimaryPreparedOutcome: ...

    def commit_prepared(
        self,
        request: InquiryPrimaryRequest,
        preparation_id: str,
    ) -> str: ...

    def recover_prepared(
        self,
        *,
        preparation_id: str,
        graph_run_id: str,
        case_fingerprint: str,
    ) -> PrimaryPreparedOutcome: ...

    def commit_recovered(
        self,
        *,
        preparation_id: str,
        graph_run_id: str,
        case_fingerprint: str,
    ) -> str: ...


@dataclass(frozen=True, slots=True)
class PrimaryPreparedOutcome:
    preparation_id: str
    response_id: str | None
    outcome_action: str
    outcome_send_policy: str
    model_call_count: int
    input_tokens: int
    output_tokens: int
    context_manifest_id: str
    context_input_fingerprint: str
    context_policy_version: str
    context_estimated_tokens: int
    context_omitted_history: int
    context_omitted_drawing_facts: int

    def __post_init__(self) -> None:
        for name, value in (
            ("preparation_id", self.preparation_id),
            ("outcome_action", self.outcome_action),
            ("outcome_send_policy", self.outcome_send_policy),
            ("context_manifest_id", self.context_manifest_id),
            ("context_input_fingerprint", self.context_input_fingerprint),
            ("context_policy_version", self.context_policy_version),
        ):
            if not value.strip():
                raise ValueError(f"{name} must not be empty")
        if self.response_id is not None and not self.response_id.strip():
            raise ValueError("response_id must not be empty")
        if min(
            self.model_call_count,
            self.input_tokens,
            self.output_tokens,
            self.context_estimated_tokens,
            self.context_omitted_history,
            self.context_omitted_drawing_facts,
        ) < 0:
            raise ValueError("prepared outcome usage values must not be negative")


@dataclass(frozen=True, slots=True)
class InquiryPrimaryResult:
    graph_run_id: str
    status: PrimaryExecutionStatus
    response_id: str
    manufacturing_analysis_id: str
    completed_nodes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class InquiryPrimaryRecovery:
    """Durable identity needed to finish a Graph after process restart."""

    graph_run_id: str
    preparation_id: str
    agent_run_id: str
    case_fingerprint: str
    persistence: InquiryPrimaryPersistence

    def __post_init__(self) -> None:
        for name, value in (
            ("graph_run_id", self.graph_run_id),
            ("preparation_id", self.preparation_id),
            ("agent_run_id", self.agent_run_id),
        ):
            if not value.strip():
                raise ValueError(f"{name} must not be empty")
        if len(self.case_fingerprint) != 64 or any(
            char not in "0123456789abcdef" for char in self.case_fingerprint
        ):
            raise ValueError("case_fingerprint must be lowercase sha256")


@dataclass(frozen=True, slots=True)
class InquiryPrimaryResume:
    """Authoritative versions supplied after a formal owner decision."""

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


class InquiryPrimaryExecution(Protocol):
    def run(self, request: InquiryPrimaryRequest) -> InquiryPrimaryResult: ...

    def recover(
        self,
        command: InquiryPrimaryRecovery,
    ) -> InquiryPrimaryResult | None: ...

    def resume(
        self,
        command: InquiryPrimaryResume,
    ) -> InquiryPrimaryResult | None: ...
