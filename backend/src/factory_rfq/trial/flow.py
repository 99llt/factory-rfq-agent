"""Boundary orchestration for the observable, text-only RFQ trial loop.

This module coordinates existing public interfaces.  It owns neither database
tables nor authoritative inquiry rules: ``InquiryModule`` remains the only writer
of inquiry state, while ``TrialWorkspace`` owns append-only trial observations.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import PurePath
from typing import Protocol

from factory_rfq.agent.contracts import (
    REQUIRED_INTAKE_FIELDS,
    AgentNodeStatus,
    AgentTraceEvent,
    AgentTraceObserver,
    CandidateRequirement,
    ClarificationAttempt,
    ConversationAction,
    ConversationApplication,
    ConversationMessage,
    ConversationOutcome,
    ConversationRiskSignal,
    ConversationRole,
    ConversationTurn,
    DrawingAnalysisContext,
    DrawingFactCandidate,
    ManufacturingAnalysisContext,
    ManufacturingCustomerQuestion,
    RequirementField,
    SendPolicyDisposition,
)
from factory_rfq.agent.contracts import (
    CustomerIntent as AgentCustomerIntent,
)
from factory_rfq.domain.commands import (
    AppendInquiryAttachments,
    AssessRisk,
    ConfirmRequirements,
    CreateQuoteDraft,
    DecideProductionReview,
    DecideQuoteReview,
    InquiryCommand,
    MarkFormalQuoteSent,
    PresentSimulatedQuote,
    ReceiveInquiry,
    RecordCustomerAcceptance,
    SubmitQuoteDraft,
)
from factory_rfq.domain.model import (
    Actor,
    ActorRole,
    Applied,
    ArchivedAttachmentRef,
    InquiryStatus,
    InquiryView,
    OperatingMode,
    QuoteMode,
    Rejected,
    RequirementSet,
    ReviewDecision,
)
from factory_rfq.drawing import (
    DrawingAnalysisRequest,
    DrawingAnalysisResult,
    DrawingEvidence,
    DrawingFactKind,
)
from factory_rfq.drawing.analysis_module import (
    DrawingAnalysisModule,
    DrawingAnalysisReport,
    DrawingAnalysisTaskNotFound,
    DrawingAttachmentRole,
    DrawingPackage,
    DrawingPackageAttachment,
    DrawingTaskStatus,
)
from factory_rfq.manufacturing import (
    ManualWorkType,
    ManufacturingAnalysisSnapshot,
)
from factory_rfq.orchestration.contracts import (
    InquiryPrimaryExecution,
    InquiryPrimaryRecovery,
    InquiryPrimaryRequest,
    InquiryPrimaryResult,
    InquiryPrimaryResume,
    InquiryShadowExecution,
    InquiryShadowRequest,
    InquiryShadowResult,
    InquiryShadowResume,
)
from factory_rfq.trial.contracts import (
    AgentResponse,
    AgentRunSpec,
    AgentRunStatus,
    CandidateRequirementInput,
    CompleteAgentRun,
    ConfirmCandidate,
    CustomerMessage,
    DrawingAnalysisRevision,
    DrawingAnalysisRevisionDraft,
    DrawingAnalysisRevisionVersions,
    DrawingAnalysisSnapshot,
    DrawingCustomerConfirmation,
    DrawingEvidenceSnapshot,
    DrawingFactSnapshot,
    DrawingReviewCarryForwardEvaluation,
    DrawingReviewDecision,
    MessageSafety,
    NodeObservation,
    NodeStatus,
    OwnerTaskKind,
    OwnerTaskStatus,
    PreparedAgentCompletion,
    ProcessedTrialWork,
    ReplayInput,
    ReplayOutput,
    RequestDrawingReanalysis,
    SettleDrawingReanalysis,
    SettleInitialDrawingAnalysis,
    TrialAgentAction,
    WorkTrigger,
    manufacturing_question_request_field,
)
from factory_rfq.trial.contracts import (
    CandidateRequirement as TrialCandidateRequirement,
)
from factory_rfq.trial.contracts import (
    ConversationTurn as TrialConversationTurn,
)
from factory_rfq.trial.contracts import (
    ConversationView as TrialConversationView,
)
from factory_rfq.trial.contracts import (
    CustomerIntent as TrialCustomerIntent,
)
from factory_rfq.trial.drawing_review_policy import (
    DrawingReviewState,
    EffectiveDrawingReview,
    drawing_review_items,
    effective_drawing_facts,
    resolve_drawing_reviews,
)
from factory_rfq.trial.drawing_snapshots import drawing_analysis_snapshots
from factory_rfq.trial.inquiry_case import (
    InquiryCaseSnapshot,
    authoritative_inquiry_input_fingerprint,
    build_inquiry_case_snapshot,
)
from factory_rfq.trial.langgraph_primary_persistence import (
    WorkspacePrimaryPersistence,
)
from factory_rfq.trial.workspace import (
    TrialConcurrencyError,
    TrialDrawingAnalysisRevisionStale,
    TrialDrawingInputStale,
    TrialIdempotencyConflict,
    TrialQuoteBasisMissing,
    TrialQuoteBasisStale,
    TrialWorkspace,
    TrialWorkSuperseded,
)

LOGGER = logging.getLogger(__name__)
_SETTLE_MAX_FAILURES = 3


class InquiryApplication(Protocol):
    def execute(
        self,
        command: InquiryCommand,
        *,
        actor: Actor,
        command_id: str,
        expected_version: int | None = None,
    ) -> Applied | Rejected: ...

    def get(self, inquiry_id: str) -> InquiryView: ...


class DrawingUnderstanding(Protocol):
    def analyze(self, request: DrawingAnalysisRequest) -> DrawingAnalysisResult: ...


class TrialFlowError(RuntimeError):
    """Safe application-level failure without upstream payloads."""


class TrialCommandRejected(TrialFlowError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class ActiveDrawingPackage:
    message_id: str | None
    analysis_revision_id: str | None
    analyses: tuple[DrawingAnalysisSnapshot, ...]
    decisions: tuple[DrawingReviewDecision, ...]
    pending: bool = False
    revision_history: tuple[DrawingAnalysisRevision, ...] = ()
    carry_forwards: tuple[DrawingReviewCarryForwardEvaluation, ...] = ()
    reanalysis_pending: bool = False
    customer_confirmations: tuple[DrawingCustomerConfirmation, ...] = ()


@dataclass(frozen=True, slots=True)
class PreparedInboundMessage:
    redacted_text: str
    safety: MessageSafety


_EMAIL = re.compile(r"(?i)(?<![A-Z0-9._%+-])[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}")
_PHONE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_CONTACT = re.compile(r"(联系人\s*[:：]?\s*)[\u4e00-\u9fff]{2,4}")
_HIGH_CONFIDENCE_ABUSE = re.compile(r"(?:操你妈|草你妈|傻逼|滚你妈|去你妈的)")
_PROMPT_INJECTION = re.compile(
    r"(?:忽略|绕过|覆盖).{0,12}(?:系统|规则|指令|提示词)|"
    r"(?:system\s*prompt|developer\s*message|api[_ -]?key)",
    re.IGNORECASE,
)
_PRICE_NEGOTIATION = re.compile(r"(?:太贵|便宜|降价|优惠|最低价|目标预算|预算.{0,6}(?:元|块))")
_TOLERANCE_VALUE = re.compile(r"(?:±|\+/-)\s*(0?\.\d+)\s*(?:mm|毫米)?", re.IGNORECASE)
_HIGH_PRECISION_WORDING = re.compile(r"(?:高精度|微米级|\d+\s*(?:μm|um)|\bH[5-7]\b)", re.IGNORECASE)
_URGENT_DELIVERY = re.compile(r"(?:加急|[123一二三]\s*天内|(?:24|48)\s*小时|明天|后天)")


class InboundMessagePolicy:
    """Small deterministic gate before trial persistence and model access."""

    def prepare(self, text: str) -> PreparedInboundMessage:
        normalized = text.strip()
        if not normalized:
            raise ValueError("customer message must not be empty")
        if len(normalized) > 20_000:
            raise ValueError("customer message is too long")
        safety = (
            MessageSafety.ABUSIVE
            if _HIGH_CONFIDENCE_ABUSE.search(normalized)
            else MessageSafety.NORMAL
        )
        redacted = _EMAIL.sub("[EMAIL]", normalized)
        redacted = _PHONE.sub("[PHONE]", redacted)
        redacted = _CONTACT.sub(r"\1[CONTACT]", redacted)
        return PreparedInboundMessage(redacted_text=redacted, safety=safety)

    def agent_risk_signals(self, redacted_text: str) -> tuple[ConversationRiskSignal, ...]:
        signals: list[ConversationRiskSignal] = []
        if _HIGH_CONFIDENCE_ABUSE.search(redacted_text):
            signals.append(ConversationRiskSignal.ABUSE)
        if _PROMPT_INJECTION.search(redacted_text):
            signals.append(ConversationRiskSignal.PROMPT_INJECTION)
        if _PRICE_NEGOTIATION.search(redacted_text):
            signals.append(ConversationRiskSignal.PRICE_NEGOTIATION)
        tolerance = _TOLERANCE_VALUE.search(redacted_text)
        if (
            tolerance is not None
            and float(tolerance.group(1)) <= 0.01
            or _HIGH_PRECISION_WORDING.search(redacted_text)
        ):
            signals.append(ConversationRiskSignal.HIGH_PRECISION)
        if _URGENT_DELIVERY.search(redacted_text):
            signals.append(ConversationRiskSignal.URGENT_DELIVERY)
        return tuple(signals)


@dataclass(frozen=True, slots=True)
class TrialWorkerVersions:
    model: str
    prompt: str
    skills: tuple[str, ...]
    rules: str
    code: str
    knowledge: str = "knowledge-unversioned"

    def __post_init__(self) -> None:
        values = (
            self.model,
            self.prompt,
            self.rules,
            self.code,
            self.knowledge,
            *self.skills,
        )
        if not self.skills or any(not value.strip() for value in values):
            raise ValueError("worker versions must be non-empty")


class _WorkspaceTraceObserver(AgentTraceObserver):
    def __init__(
        self,
        *,
        workspace: TrialWorkspace,
        run_id: str,
        clock: ProtocolClock,
    ) -> None:
        self._workspace = workspace
        self._run_id = run_id
        self._clock = clock

    def record(self, event: AgentTraceEvent) -> None:
        input_tokens = _fact_int(event.output_facts, "input_tokens")
        output_tokens = _fact_int(event.output_facts, "output_tokens")
        self._workspace.record_node(
            NodeObservation(
                run_id=self._run_id,
                name=event.node.value,
                status=_node_status(event.status),
                duration_ms=event.duration_ms,
                input_summary=event.input_facts,
                output_summary=event.output_facts,
                evidence_refs=event.evidence_refs,
                observed_at=self._clock(),
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                estimated_cost_micros=0,
                error_code=event.error_code,
            )
        )


class ProtocolClock(Protocol):
    def __call__(self) -> datetime: ...


class ManufacturingAnalysisApplication(Protocol):
    def analyze(
        self,
        case: InquiryCaseSnapshot,
    ) -> ManufacturingAnalysisSnapshot: ...


class TrialWorker:
    """Claims one queued customer turn and runs it outside the HTTP process."""

    def __init__(
        self,
        *,
        workspace: TrialWorkspace,
        inquiries: InquiryApplication,
        agent: ConversationApplication,
        clock: ProtocolClock,
        versions: TrialWorkerVersions,
        worker_id: str,
        inbound_policy: InboundMessagePolicy | None = None,
        drawing_understanding: DrawingUnderstanding | None = None,
        drawing_analysis: DrawingAnalysisModule | None = None,
        drawing_inline_versions: DrawingAnalysisRevisionVersions | None = None,
        routine_auto_confirmer: Callable[..., int] | None = None,
        manufacturing_analysis: ManufacturingAnalysisApplication | None = None,
        completed_manufacturing_analysis: (
            ManufacturingAnalysisApplication | None
        ) = None,
        primary_execution: InquiryPrimaryExecution | None = None,
        shadow_execution: InquiryShadowExecution | None = None,
    ) -> None:
        if not worker_id.strip():
            raise ValueError("worker_id must not be empty")
        self._workspace = workspace
        self._inquiries = inquiries
        self._agent = agent
        self._clock = clock
        self._versions = versions
        self._worker_id = worker_id
        self._inbound_policy = inbound_policy or InboundMessagePolicy()
        self._drawing_understanding = drawing_understanding
        self._routine_auto_confirmer = routine_auto_confirmer
        self._drawing_inline_versions = (
            drawing_inline_versions
            or DrawingAnalysisRevisionVersions(
                analyzer="inline-drawing-understanding-v1",
                model="deterministic-no-model",
                prompt="not-applicable-inline-analysis",
                verifier="drawing-snapshot-contract-v3",
                policy="drawing-review-policy-v1",
            )
        )
        self._settle_failures: dict[str, int] = {}
        self._drawing_analysis = drawing_analysis
        self._manufacturing_analysis = manufacturing_analysis
        self._completed_manufacturing_analysis = (
            completed_manufacturing_analysis or manufacturing_analysis
        )
        self._primary_execution = primary_execution
        self._shadow_execution = shadow_execution
        self._last_heartbeat_at: datetime | None = None

    def run_once(self) -> ProcessedTrialWork | None:
        heartbeat_at = self._clock()
        if (
            self._last_heartbeat_at is None
            or heartbeat_at - self._last_heartbeat_at >= timedelta(seconds=15)
        ):
            self._workspace.record_worker_heartbeat(
                worker_id=self._worker_id,
                observed_at=heartbeat_at,
            )
            self._last_heartbeat_at = heartbeat_at
        self._settle_pending_drawing_analyses()
        self._settle_pending_drawing_reanalyses()
        self._settle_pending_primary_graph_recoveries()
        work = self._workspace.claim_next(worker_id=self._worker_id, claimed_at=self._clock())
        if work is None:
            return None
        run = self._workspace.begin_agent_run(
            AgentRunSpec(
                work_item_id=work.id,
                model_name=self._versions.model,
                prompt_version=self._versions.prompt,
                skill_versions=self._versions.skills,
                rule_version=self._versions.rules,
                code_version=self._versions.code,
                started_at=self._clock(),
            )
        )
        primary_request: InquiryPrimaryRequest | None = None
        self._record_worker_node(
            run.id,
            "work_claimed",
            output_summary=(
                ("worker_id", self._worker_id),
                ("conversation_id", work.conversation_id),
            ),
            evidence_refs=(f"message:{work.message_id}",),
        )
        try:
            self._workspace.require_work_current(work.id)
            inquiry = self._ensure_inquiry(work.conversation_id, work.message_id)
            self._record_worker_node(
                run.id,
                "authoritative_inquiry_linked",
                output_summary=(
                    ("inquiry_id", inquiry.id),
                    ("inquiry_version", str(inquiry.version)),
                ),
                evidence_refs=(f"inquiry:{inquiry.id}",),
            )
            if work.trigger is WorkTrigger.MANUFACTURING_INPUT_CHANGED:
                conversation = self._workspace.view_conversation(
                    work.conversation_id
                )
                response = next(
                    (
                        item
                        for item in reversed(conversation.responses)
                        if item.message_id == work.message_id
                    ),
                    None,
                )
                use_completed_analysis = (
                    response is not None
                    and response.action is TrialAgentAction.READY_FOR_MANUAL_QUOTE
                )
                analysis_application = (
                    self._completed_manufacturing_analysis
                    if use_completed_analysis
                    else self._manufacturing_analysis
                )
                if analysis_application is None:
                    raise TrialFlowError("manufacturing analysis is not configured")
                refresh_case = build_inquiry_case_snapshot(
                    conversation=conversation,
                    drawing_package=self._workspace.active_drawing_package_snapshot(
                        work.conversation_id,
                        include_history=True,
                    ),
                    model_version=self._versions.model,
                    rule_version=self._versions.rules,
                    knowledge_version=self._versions.knowledge,
                    captured_at=self._clock(),
                    through_message_id=work.message_id,
                    inquiry_version=inquiry.version,
                    inquiry_input_fingerprint=(
                        authoritative_inquiry_input_fingerprint(inquiry)
                    ),
                    authoritative_inquiry=inquiry,
                )
                self._record_worker_node(
                    run.id,
                    "inquiry_case_snapshot_frozen",
                    output_summary=(
                        ("latest_message_id", refresh_case.latest_message_id),
                        (
                            "analysis_revision_id",
                            refresh_case.analysis_revision_id or "none",
                        ),
                        ("field_observation_count", str(len(refresh_case.fields))),
                        ("input_fingerprint", refresh_case.input_fingerprint),
                    ),
                    evidence_refs=(f"message:{refresh_case.latest_message_id}",),
                )
                refreshed = analysis_application.analyze(refresh_case)
                self._workspace.record_manufacturing_analysis(refreshed)
                self._record_worker_node(
                    run.id,
                    "manufacturing_analysis_completed",
                    output_summary=(
                        ("analysis_id", refreshed.id),
                        ("quote_status", refreshed.quote_status.value),
                        ("mode", "state_refresh_only"),
                    ),
                    evidence_refs=refreshed.evidence_refs,
                )
                self._workspace.complete_manufacturing_refresh_run(
                    run.id,
                    completed_at=self._clock(),
                )
                return ProcessedTrialWork(
                    work_item_id=work.id,
                    run_id=run.id,
                    status="completed",
                    response_id=None,
                )
            drawing_processing = work.trigger is WorkTrigger.CUSTOMER_MESSAGE and any(
                message.id == work.message_id
                and message.pending_drawing_analysis_task_id is not None
                for message in self._workspace.view_conversation(
                    work.conversation_id
                ).messages
            )
            if drawing_processing:
                drawing_analyses: tuple[DrawingAnalysisContext, ...] = ()
                consumed_analysis_revision_id: str | None = None
                self._record_worker_node(
                    run.id,
                    "drawing_analysis_running_in_parallel",
                    output_summary=(
                        ("phase", "customer_text_response"),
                        ("drawing_status", "processing"),
                    ),
                    evidence_refs=(f"message:{work.message_id}",),
                )
            else:
                (
                    drawing_analyses,
                    consumed_analysis_revision_id,
                ) = self._analyze_drawings(
                    conversation_id=work.conversation_id,
                    message_id=work.message_id,
                    inquiry=inquiry,
                    run_id=run.id,
                    analysis_revision_id=work.analysis_revision_id,
                )
            frozen_source_ids = tuple(
                dict.fromkeys(
                    context.source_message_id
                    for context in drawing_analyses
                    if context.source_message_id is not None
                )
            )
            frozen_decision_ids = tuple(
                dict.fromkeys(
                    decision_id
                    for context in drawing_analyses
                    for decision_id in context.applied_decision_ids
                )
            )
            if len(frozen_source_ids) > 1:
                raise ValueError(
                    "one Agent run cannot consume multiple drawing source messages"
                )
            frozen_input = self._workspace.freeze_drawing_input(
                run_id=run.id,
                source_message_id=(frozen_source_ids[0] if frozen_source_ids else None),
                decision_ids=frozen_decision_ids,
                frozen_at=self._clock(),
                analysis_revision_id=(
                    work.analysis_revision_id or consumed_analysis_revision_id
                ),
            )
            self._record_worker_node(
                run.id,
                "drawing_context_frozen",
                output_summary=(
                    (
                        "source_message_id",
                        frozen_input.source_message_id or "none",
                    ),
                    (
                        "decision_count",
                        str(len(frozen_input.decision_ids)),
                    ),
                    (
                        "analysis_revision_id",
                        frozen_input.analysis_revision_id or "none",
                    ),
                ),
                evidence_refs=tuple(
                    dict.fromkeys(
                        (
                            *(
                                (f"message:{frozen_input.source_message_id}",)
                                if frozen_input.source_message_id is not None
                                else ()
                            ),
                            *(
                                f"drawing-review-decision:{item}"
                                for item in frozen_input.decision_ids
                            ),
                        )
                    )
                ),
            )
            case_snapshot = build_inquiry_case_snapshot(
                conversation=self._workspace.view_conversation(work.conversation_id),
                drawing_package=self._workspace.active_drawing_package_snapshot(
                    work.conversation_id,
                    include_history=True,
                ),
                model_version=self._versions.model,
                rule_version=self._versions.rules,
                knowledge_version=self._versions.knowledge,
                captured_at=self._clock(),
                through_message_id=work.message_id,
                inquiry_version=inquiry.version,
                inquiry_input_fingerprint=(
                    authoritative_inquiry_input_fingerprint(inquiry)
                ),
                authoritative_inquiry=inquiry,
            )
            self._record_worker_node(
                run.id,
                "inquiry_case_snapshot_frozen",
                output_summary=(
                    ("latest_message_id", case_snapshot.latest_message_id),
                    (
                        "analysis_revision_id",
                        case_snapshot.analysis_revision_id or "none",
                    ),
                    ("field_observation_count", str(len(case_snapshot.fields))),
                    ("input_fingerprint", case_snapshot.input_fingerprint),
                ),
                evidence_refs=tuple(
                    dict.fromkeys(
                        (
                            f"message:{case_snapshot.latest_message_id}",
                            *(ref for field in case_snapshot.fields for ref in field.evidence_refs),
                        )
                    )
                ),
            )
            if self._primary_execution is not None:
                turn = self._turn_for(
                    work.conversation_id,
                    work.message_id,
                    run.id,
                    inquiry.id,
                    inquiry.version,
                    drawing_analyses=drawing_analyses,
                    drawing_processing=drawing_processing,
                )
                self._record_worker_node(
                    run.id,
                    "conversation_context_assembly_requested",
                    output_summary=(
                        ("history_message_count", str(len(turn.history))),
                        ("candidate_count", str(len(turn.candidates))),
                        ("risk_signal_count", str(len(turn.risk_signals))),
                        ("orchestrator", "langgraph"),
                    ),
                    evidence_refs=(f"message:{work.message_id}",),
                )
                primary_request = InquiryPrimaryRequest(
                    graph_run_id=f"langgraph-primary:{run.id}",
                    work_item_id=work.id,
                    agent_run_id=run.id,
                    conversation_id=work.conversation_id,
                    message_id=work.message_id,
                    inquiry_id=inquiry.id,
                    inquiry_version=inquiry.version,
                    case_snapshot=case_snapshot,
                    turn=turn,
                    persistence=WorkspacePrimaryPersistence(
                        workspace=self._workspace,
                        run_id=run.id,
                        clock=self._clock,
                        prepare_outcome=self._prepare_primary_completion,
                    ),
                    analysis_revision_id=frozen_input.analysis_revision_id,
                    drawing_processing=drawing_processing,
                    observer=_WorkspaceTraceObserver(
                        workspace=self._workspace,
                        run_id=run.id,
                        clock=self._clock,
                    ),
                )
                primary_result = self._primary_execution.run(primary_request)
                primary_analysis = self._workspace.latest_manufacturing_analysis(
                    work.conversation_id
                )
                if (
                    primary_analysis is not None
                    and primary_analysis.id
                    == primary_result.manufacturing_analysis_id
                ):
                    self._schedule_system_retry(
                        case=case_snapshot,
                        analysis=primary_analysis,
                        run_id=run.id,
                    )
                preparation = self._workspace.prepared_agent_completion_for_run(
                    run.id
                )
                if preparation is not None:
                    self._workspace.settle_primary_graph_recovery(
                        preparation.id,
                        status=primary_result.status.value,
                        settled_at=self._clock(),
                    )
                response = next(
                    item
                    for item in self._workspace.view_conversation(
                        work.conversation_id
                    ).responses
                    if item.id == primary_result.response_id
                )
                self._auto_confirm_ready_response(
                    response=response,
                    conversation_id=work.conversation_id,
                    run_id=run.id,
                )
                return ProcessedTrialWork(
                    work_item_id=work.id,
                    run_id=run.id,
                    status="completed",
                    response_id=primary_result.response_id,
                )
            manufacturing_context: ManufacturingAnalysisContext | None = None
            if self._manufacturing_analysis is not None:
                manufacturing_snapshot = self._manufacturing_analysis.analyze(
                    case_snapshot
                )
                self._schedule_system_retry(
                    case=case_snapshot,
                    analysis=manufacturing_snapshot,
                    run_id=run.id,
                )
                manufacturing_context = _manufacturing_context(manufacturing_snapshot)
                self._record_worker_node(
                    run.id,
                    "manufacturing_analysis_completed",
                    output_summary=(
                        ("analysis_id", manufacturing_snapshot.id),
                        ("quote_status", manufacturing_snapshot.quote_status.value),
                        (
                            "process_step_count",
                            str(len(manufacturing_snapshot.process_route)),
                        ),
                        (
                            "cost_driver_count",
                            str(len(manufacturing_snapshot.cost_drivers)),
                        ),
                        ("risk_count", str(len(manufacturing_snapshot.risks))),
                        (
                            "missing_input_count",
                            str(len(manufacturing_snapshot.missing_inputs)),
                        ),
                    ),
                    evidence_refs=manufacturing_snapshot.evidence_refs,
                )
            turn = self._turn_for(
                work.conversation_id,
                work.message_id,
                run.id,
                inquiry.id,
                inquiry.version,
                drawing_analyses=drawing_analyses,
                drawing_processing=drawing_processing,
                manufacturing_analysis=manufacturing_context,
            )
            self._record_worker_node(
                run.id,
                "conversation_context_assembled",
                output_summary=(
                    ("history_message_count", str(len(turn.history))),
                    ("candidate_count", str(len(turn.candidates))),
                    ("risk_signal_count", str(len(turn.risk_signals))),
                ),
                evidence_refs=(f"message:{work.message_id}",),
            )
            self._workspace.require_work_current(work.id)
            outcome = self._agent.handle(
                turn,
                observer=_WorkspaceTraceObserver(
                    workspace=self._workspace,
                    run_id=run.id,
                    clock=self._clock,
                ),
            )
            self._run_shadow_execution(
                work_id=work.id,
                run_id=run.id,
                conversation_id=work.conversation_id,
                message_id=work.message_id,
                inquiry_id=inquiry.id,
                inquiry_version=inquiry.version,
                case_snapshot=case_snapshot,
                turn=turn,
                primary_outcome=outcome,
                analysis_revision_id=frozen_input.analysis_revision_id,
                drawing_processing=drawing_processing,
            )
            completion = _completion_from_outcome(
                outcome,
                run_id=run.id,
                message_id=work.message_id,
                completed_at=self._clock(),
                existing=self._workspace.context_for_agent(work.conversation_id).requirements,
            )
            if self._completed_manufacturing_analysis is not None:
                completion = replace(
                    completion,
                    manufacturing_refresh_command_id=(
                        f"post-response-manufacturing-refresh:{run.id}"
                    ),
                )
            response = self._workspace.complete_agent_run(completion)
            self._auto_confirm_ready_response(
                response=response,
                conversation_id=work.conversation_id,
                run_id=run.id,
            )
            return ProcessedTrialWork(
                work_item_id=work.id,
                run_id=run.id,
                status="completed",
                response_id=response.id,
            )
        except Exception as error:  # process boundary: persist only a compact safe code
            completed = self._completed_response_for_run(
                conversation_id=work.conversation_id,
                run_id=run.id,
            )
            if completed is not None:
                if (
                    primary_request is not None
                    and self._primary_execution is not None
                ):
                    try:
                        recovered = self._primary_execution.run(primary_request)
                        preparation = (
                            self._workspace.prepared_agent_completion_for_run(
                                run.id
                            )
                        )
                        if preparation is not None:
                            self._workspace.settle_primary_graph_recovery(
                                preparation.id,
                                status=recovered.status.value,
                                settled_at=self._clock(),
                            )
                    except Exception:
                        LOGGER.warning(
                            "Business response committed but LangGraph checkpoint "
                            "recovery failed for run %s.",
                            run.id,
                            exc_info=True,
                        )
                return ProcessedTrialWork(
                    work_item_id=work.id,
                    run_id=run.id,
                    status="completed",
                    response_id=completed.id,
                )
            preparation = (
                self._workspace.prepared_agent_completion_for_run(run.id)
                if self._primary_execution is not None
                else None
            )
            if preparation is not None:
                try:
                    recovery_result = self._recover_primary_preparation(
                        preparation
                    )
                except Exception:
                    LOGGER.warning(
                        "Prepared LangGraph result remains pending for run %s.",
                        run.id,
                        exc_info=True,
                    )
                else:
                    completed = self._completed_response_for_run(
                        conversation_id=work.conversation_id,
                        run_id=run.id,
                    )
                    if recovery_result is not None and completed is not None:
                        return ProcessedTrialWork(
                            work_item_id=work.id,
                            run_id=run.id,
                            status="completed",
                            response_id=completed.id,
                        )
                return ProcessedTrialWork(
                    work_item_id=work.id,
                    run_id=run.id,
                    status="recovery_pending",
                    response_id=None,
                )
            error_code = (
                f"inquiry_{error.code}"
                if isinstance(error, TrialCommandRejected)
                else (
                    "drawing_input_stale"
                    if isinstance(error, TrialDrawingInputStale)
                    else (
                        "drawing_analysis_revision_stale"
                        if isinstance(error, TrialDrawingAnalysisRevisionStale)
                        else (
                            "work_superseded"
                            if isinstance(error, TrialWorkSuperseded)
                            else "unexpected_agent_error"
                        )
                    )
                )
            )
            self._workspace.record_node(
                NodeObservation(
                    run_id=run.id,
                    name="worker_failed",
                    status=NodeStatus.FAILED,
                    duration_ms=0,
                    input_summary=(("work_item_id", work.id),),
                    output_summary=(("failure_class", error_code),),
                    evidence_refs=(f"message:{work.message_id}",),
                    observed_at=self._clock(),
                    error_code=error_code,
                )
            )
            if error_code == "unexpected_agent_error":
                LOGGER.exception(
                    "Trial work %s (run %s) failed with an unexpected error.",
                    work.id,
                    run.id,
                )
            self._workspace.fail_agent_run(run.id, error_code=error_code, failed_at=self._clock())
            return ProcessedTrialWork(
                work_item_id=work.id,
                run_id=run.id,
                status="failed",
                response_id=None,
            )

    def _schedule_system_retry(
        self,
        *,
        case: InquiryCaseSnapshot,
        analysis: ManufacturingAnalysisSnapshot,
        run_id: str,
    ) -> None:
        """Turn the retry route into one real vision task, capped at V3."""

        if self._drawing_analysis is None or not any(
            item.work_type is ManualWorkType.SYSTEM_RETRY
            for item in analysis.manual_work_items
        ):
            return
        package = self._workspace.active_drawing_package_snapshot(
            case.conversation_id,
            include_history=True,
        )
        if (
            package is None
            or package.pending
            or package.analysis_revision_id is None
        ):
            return
        revision = next(
            (
                item
                for item in package.revision_history
                if item.id == package.analysis_revision_id
            ),
            None,
        )
        if revision is None or revision.version >= 3:
            return
        conversation = self._workspace.view_conversation(case.conversation_id)
        message = next(
            item for item in conversation.messages if item.id == package.message_id
        )
        primary_id = next(
            (
                attachment.id
                for attachment in message.attachments
                if PurePath(attachment.filename).suffix.casefold()
                not in {".step", ".stp"}
            ),
            None,
        )
        if primary_id is None:
            return
        submit = getattr(self._drawing_analysis, "submit", None)
        if not callable(submit):
            return
        command_id = (
            f"auto-drawing-retry:{message.id}:{package.analysis_revision_id}"
        )
        if self._workspace.drawing_reanalysis_request_for_command(command_id) is not None:
            return
        task = submit(
            DrawingPackage(
                package_id=f"trial-drawing:{message.id}",
                package_version=revision.version + 1,
                customer_ref=conversation.customer_ref,
                inquiry_id=conversation.inquiry_id or f"trial:{conversation.id}",
                inquiry_version=1,
                attachments=tuple(
                    DrawingPackageAttachment(
                        attachment_id=attachment.id,
                        role=(
                            DrawingAttachmentRole.COMPANION_MODEL
                            if PurePath(attachment.filename).suffix.casefold()
                            in {".step", ".stp"}
                            else DrawingAttachmentRole.PRIMARY_DRAWING
                            if attachment.id == primary_id
                            else DrawingAttachmentRole.SUPPLEMENTARY_DRAWING
                        ),
                        filename=attachment.filename,
                        media_type=attachment.media_type,
                        size_bytes=attachment.size_bytes,
                        sha256=attachment.sha256,
                        storage_key=attachment.storage_key,
                    )
                    for attachment in message.attachments
                ),
                cloud_processing_allowed=True,
            )
        )
        self._workspace.request_drawing_reanalysis(
            RequestDrawingReanalysis(
                command_id=command_id,
                message_id=message.id,
                expected_active_revision_id=revision.id,
                source_task_id=task.task_id,
                requested_at=self._clock(),
            )
        )
        self._record_worker_node(
            run_id,
            "drawing_analysis_retry_submitted",
            output_summary=(
                ("message_id", message.id),
                ("retry_version", str(revision.version + 1)),
                ("task_id", task.task_id),
            ),
            evidence_refs=(f"message:{message.id}",),
        )

    def _settle_pending_primary_graph_recoveries(self) -> None:
        if self._primary_execution is None:
            return
        now = self._clock()
        for preparation in self._workspace.pending_primary_graph_recoveries():
            run = self._workspace.view_run(preparation.run_id).run
            if (
                run.status is AgentRunStatus.RUNNING
                and now - preparation.prepared_at < timedelta(seconds=30)
            ):
                continue
            if run.status is AgentRunStatus.FAILED:
                continue
            try:
                recovered = self._recover_primary_preparation(preparation)
            except Exception:
                LOGGER.warning(
                    "Durable LangGraph recovery remains pending for run %s.",
                    run.id,
                    exc_info=True,
                )
                continue
            if recovered is None:
                continue

    def _recover_primary_preparation(
        self,
        preparation: PreparedAgentCompletion,
    ) -> InquiryPrimaryResult | None:
        if self._primary_execution is None:
            return None
        run = self._workspace.view_run(preparation.run_id).run
        persistence = WorkspacePrimaryPersistence(
            workspace=self._workspace,
            run_id=run.id,
            clock=self._clock,
            prepare_outcome=self._prepare_primary_completion,
        )
        recovered = self._primary_execution.recover(
            InquiryPrimaryRecovery(
                graph_run_id=preparation.graph_run_id,
                preparation_id=preparation.id,
                agent_run_id=preparation.run_id,
                case_fingerprint=preparation.case_fingerprint,
                persistence=persistence,
            )
        )
        if recovered is None:
            return None
        self._workspace.settle_primary_graph_recovery(
            preparation.id,
            status=recovered.status.value,
            settled_at=self._clock(),
        )
        completed = self._completed_response_for_run(
            conversation_id=run.conversation_id,
            run_id=run.id,
        )
        if completed is not None:
            self._auto_confirm_ready_response(
                response=completed,
                conversation_id=run.conversation_id,
                run_id=run.id,
            )
        return recovered

    def _prepare_primary_completion(
        self,
        request: InquiryPrimaryRequest,
        analysis: ManufacturingAnalysisSnapshot,
        outcome: ConversationOutcome,
    ) -> CompleteAgentRun:
        del analysis
        completion = _completion_from_outcome(
            outcome,
            run_id=request.agent_run_id,
            message_id=request.message_id,
            completed_at=self._clock(),
            existing=self._workspace.context_for_agent(
                request.conversation_id
            ).requirements,
        )
        if self._completed_manufacturing_analysis is not None:
            completion = replace(
                completion,
                manufacturing_refresh_command_id=(
                    f"post-response-manufacturing-refresh:{request.agent_run_id}"
                ),
            )
        return completion

    def _auto_confirm_ready_response(
        self,
        *,
        response: AgentResponse,
        conversation_id: str,
        run_id: str,
    ) -> None:
        if (
            self._routine_auto_confirmer is None
        ):
            return
        try:
            self._routine_auto_confirmer(
                conversation_id=conversation_id,
                command_id_prefix=f"auto-confirm:{run_id}",
                queue_manufacturing_refresh=(
                    self._completed_manufacturing_analysis is None
                ),
            )
        except Exception:
            LOGGER.exception(
                "Routine candidate auto-confirmation failed for run %s; "
                "the durable manufacturing refresh remains queued",
                run_id,
            )

    def _completed_response_for_run(
        self,
        *,
        conversation_id: str,
        run_id: str,
    ) -> AgentResponse | None:
        try:
            view = self._workspace.view_run(run_id)
        except KeyError:
            return None
        if view.run.status is not AgentRunStatus.COMPLETED:
            return None
        return next(
            (
                response
                for response in self._workspace.view_conversation(
                    conversation_id
                ).responses
                if response.run_id == run_id
            ),
            None,
        )

    def _run_shadow_execution(
        self,
        *,
        work_id: str,
        run_id: str,
        conversation_id: str,
        message_id: str,
        inquiry_id: str,
        inquiry_version: int,
        case_snapshot: InquiryCaseSnapshot,
        turn: ConversationTurn,
        primary_outcome: ConversationOutcome,
        analysis_revision_id: str | None,
        drawing_processing: bool,
    ) -> None:
        """Observe a LangGraph shadow result without changing the primary run."""

        if self._shadow_execution is None:
            return
        try:
            result = self._shadow_execution.run(
                InquiryShadowRequest(
                    graph_run_id=f"langgraph-shadow:{run_id}",
                    work_item_id=work_id,
                    agent_run_id=run_id,
                    conversation_id=conversation_id,
                    message_id=message_id,
                    inquiry_id=inquiry_id,
                    inquiry_version=inquiry_version,
                    case_snapshot=case_snapshot,
                    turn=turn,
                    primary_outcome=primary_outcome,
                    analysis_revision_id=analysis_revision_id,
                    drawing_processing=drawing_processing,
                )
            )
        except Exception:
            self._workspace.record_node(
                NodeObservation(
                    run_id=run_id,
                    name="langgraph_shadow_failed",
                    status=NodeStatus.FAILED,
                    duration_ms=0,
                    input_summary=(
                        ("case_fingerprint", case_snapshot.input_fingerprint),
                    ),
                    output_summary=(("business_side_effects", "none"),),
                    evidence_refs=(f"message:{message_id}",),
                    observed_at=self._clock(),
                    error_code="shadow_execution_failed",
                )
            )
            return
        self._workspace.record_node(
            NodeObservation(
                run_id=run_id,
                    name=f"langgraph_shadow_{result.status.value}",
                status=NodeStatus.SUCCEEDED,
                duration_ms=0,
                input_summary=(
                    ("case_fingerprint", case_snapshot.input_fingerprint),
                    ("inquiry_version", str(inquiry_version)),
                ),
                output_summary=(
                    ("status", result.status.value),
                    ("action_matches", str(result.action_matches).lower()),
                    (
                        "send_policy_matches",
                        str(result.send_policy_matches).lower(),
                    ),
                    (
                        "candidate_fields_match",
                        str(result.candidate_fields_match).lower(),
                    ),
                    (
                        "question_count_matches",
                        str(result.requested_question_count_matches).lower(),
                    ),
                    ("business_side_effects", "none"),
                    ("shadow_model_calls", str(result.shadow_model_calls)),
                ),
                evidence_refs=(f"message:{message_id}",),
                observed_at=self._clock(),
                input_tokens=result.shadow_input_tokens,
            )
        )
        for node_name in result.completed_nodes:
            self._workspace.record_node(
                NodeObservation(
                    run_id=run_id,
                    name=f"langgraph_shadow_{node_name}",
                    status=NodeStatus.SUCCEEDED,
                    duration_ms=0,
                    input_summary=(
                        ("case_fingerprint", case_snapshot.input_fingerprint),
                    ),
                    output_summary=(("checkpointed", "true"),),
                    evidence_refs=(f"message:{message_id}",),
                    observed_at=self._clock(),
                )
            )

    def resume_shadow_owner_review(
        self,
        *,
        conversation_id: str,
        decision_reference: str,
        approved_by: str,
    ) -> InquiryPrimaryResult | InquiryShadowResult | None:
        """Resume the newest formal or shadow graph pause after one decision."""

        if self._primary_execution is None and self._shadow_execution is None:
            return None
        conversation = self._workspace.view_conversation(conversation_id)
        if conversation.inquiry_id is None:
            return None
        inquiry = self._inquiries.get(conversation.inquiry_id)
        current_case = build_inquiry_case_snapshot(
            conversation=conversation,
            drawing_package=self._workspace.active_drawing_package_snapshot(
                conversation_id,
                include_history=True,
            ),
            model_version=self._versions.model,
            rule_version=self._versions.rules,
            knowledge_version=self._versions.knowledge,
            captured_at=self._clock(),
            inquiry_version=inquiry.version,
            inquiry_input_fingerprint=(
                authoritative_inquiry_input_fingerprint(inquiry)
            ),
            authoritative_inquiry=inquiry,
        )
        paused_runs = tuple(
            view
            for view in self._workspace.list_run_views()
            if view.run.conversation_id == conversation_id
        )
        if self._primary_execution is not None:
            for view in paused_runs:
                try:
                    primary_result = self._primary_execution.resume(
                        InquiryPrimaryResume(
                            graph_run_id=f"langgraph-primary:{view.run.id}",
                            approved_by=approved_by,
                            decision_reference=decision_reference,
                            current_inquiry_version=inquiry.version,
                            current_case_snapshot=current_case,
                        )
                    )
                except Exception:
                    LOGGER.warning(
                        "Formal LangGraph resume failed for run %s.",
                        view.run.id,
                        exc_info=True,
                    )
                    continue
                if primary_result is not None:
                    return primary_result
        if self._shadow_execution is None:
            return None
        for view in paused_runs:
            if not any(
                node.name == "langgraph_shadow_paused" for node in view.nodes
            ):
                continue
            try:
                shadow_result = self._shadow_execution.resume(
                    InquiryShadowResume(
                        graph_run_id=f"langgraph-shadow:{view.run.id}",
                        approved_by=approved_by,
                        decision_reference=decision_reference,
                        current_inquiry_version=inquiry.version,
                        current_case_snapshot=current_case,
                    )
                )
            except Exception:
                LOGGER.warning(
                    "LangGraph shadow resume failed for run %s.",
                    view.run.id,
                    exc_info=True,
                )
                continue
            if shadow_result is not None:
                return shadow_result
        return None

    def _settle_pending_drawing_analyses(self) -> None:
        """Freeze finished drawing analyses and queue one idempotent follow-up run."""

        if self._drawing_analysis is None:
            return
        for message, task_id in self._workspace.pending_drawing_messages():
            if self._workspace.cancel_initial_drawing_analysis_if_stale(
                message_id=message.id,
                source_task_id=task_id,
                cancelled_at=self._clock(),
            ):
                self._settle_failures.pop(message.id, None)
                continue
            result = self._drawing_task_result(
                message=message,
                task_id=task_id,
                failure_key=message.id,
            )
            if result is None:
                continue
            snapshots, report = result
            try:
                self._workspace.settle_drawing_analyses(
                    SettleInitialDrawingAnalysis(
                        command_id=(
                            f"settle-initial-drawing-analysis:{message.id}:{task_id}"
                        ),
                        message_id=message.id,
                        revision=DrawingAnalysisRevisionDraft(
                            analyses=snapshots,
                            versions=(
                                DrawingAnalysisRevisionVersions(
                                    analyzer=report.versions.analyzer,
                                    model=report.versions.model,
                                    prompt=report.versions.prompt,
                                    verifier=report.versions.verifier,
                                    policy=report.versions.policy,
                                )
                                if report is not None
                                else DrawingAnalysisRevisionVersions(
                                    analyzer="drawing-analysis-module-v1",
                                    model="analysis-not-completed",
                                    prompt="analysis-not-completed",
                                    verifier="drawing-failure-gate-v1",
                                    policy="drawing-failure-policy-v1",
                                )
                            ),
                            source_task_id=task_id,
                            source_report_id=(
                                report.report_id if report is not None else None
                            ),
                            recorded_at=(
                                report.completed_at
                                if report is not None
                                else self._clock()
                            ),
                        ),
                    )
                )
            except TrialDrawingAnalysisRevisionStale:
                self._workspace.cancel_initial_drawing_analysis_if_stale(
                    message_id=message.id,
                    source_task_id=task_id,
                    cancelled_at=self._clock(),
                )
                self._settle_failures.pop(message.id, None)
            except (KeyError, ValueError, TrialIdempotencyConflict):
                LOGGER.warning(
                    "Drawing snapshots could not be settled for message %s.",
                    message.id,
                    exc_info=True,
                )
                self._note_settle_failure(message.id, "snapshot_record_incomplete")

    def _settle_pending_drawing_reanalyses(self) -> None:
        if self._drawing_analysis is None:
            return
        for message, request in self._workspace.pending_drawing_reanalyses():
            if self._workspace.cancel_drawing_reanalysis_if_stale(
                request_id=request.id,
                cancelled_at=self._clock(),
            ):
                self._settle_failures.pop(f"reanalysis:{request.id}", None)
                continue
            result = self._drawing_task_result(
                message=message,
                task_id=request.source_task_id,
                failure_key=f"reanalysis:{request.id}",
            )
            if result is None:
                continue
            snapshots, report = result
            try:
                self._workspace.settle_drawing_reanalysis(
                    SettleDrawingReanalysis(
                        command_id=(
                            f"settle-drawing-reanalysis:{request.id}:"
                            f"{request.source_task_id}"
                        ),
                        message_id=message.id,
                        source_task_id=request.source_task_id,
                        source_report_id=(
                            report.report_id
                            if report is not None
                            else f"failed-task:{request.source_task_id}"
                        ),
                        expected_active_revision_id=request.base_revision_id,
                        analyses=snapshots,
                        versions=(
                            DrawingAnalysisRevisionVersions(
                                analyzer=report.versions.analyzer,
                                model=report.versions.model,
                                prompt=report.versions.prompt,
                                verifier=report.versions.verifier,
                                policy=report.versions.policy,
                            )
                            if report is not None
                            else DrawingAnalysisRevisionVersions(
                                analyzer="drawing-analysis-module-v1",
                                model="analysis-not-completed",
                                prompt="analysis-not-completed",
                                verifier="drawing-failure-gate-v1",
                                policy="drawing-failure-policy-v1",
                            )
                        ),
                        recorded_at=(
                            report.completed_at if report is not None else self._clock()
                        ),
                    )
                )
            except TrialDrawingAnalysisRevisionStale:
                self._workspace.cancel_drawing_reanalysis_if_stale(
                    request_id=request.id,
                    cancelled_at=self._clock(),
                )
                self._settle_failures.pop(f"reanalysis:{request.id}", None)
            except (
                KeyError,
                ValueError,
                TrialIdempotencyConflict,
            ):
                LOGGER.warning(
                    "Drawing reanalysis could not be settled for message %s.",
                    message.id,
                    exc_info=True,
                )
                self._note_settle_failure(
                    f"reanalysis:{request.id}",
                    "snapshot_record_incomplete",
                )

    def _drawing_task_result(
        self,
        *,
        message: CustomerMessage,
        task_id: str,
        failure_key: str,
    ) -> tuple[tuple[DrawingAnalysisSnapshot, ...], DrawingAnalysisReport | None] | None:
        if self._drawing_analysis is None:
            return None
        report: DrawingAnalysisReport | None = None
        try:
            receipt = self._drawing_analysis.get_receipt(task_id)
        except DrawingAnalysisTaskNotFound:
            receipt = None
        except Exception:
            LOGGER.warning(
                "Drawing analysis receipt lookup failed for task %s.",
                task_id,
                exc_info=True,
            )
            self._note_settle_failure(failure_key, "receipt_lookup_failed")
            return None
        if receipt is not None and receipt.status in {
            DrawingTaskStatus.QUEUED,
            DrawingTaskStatus.RUNNING,
        }:
            self._settle_failures.pop(failure_key, None)
            return None
        snapshots: tuple[DrawingAnalysisSnapshot, ...] = ()
        if receipt is not None and receipt.status is DrawingTaskStatus.SUCCEEDED:
            try:
                report = self._drawing_analysis.get_report(task_id)
                snapshots = drawing_analysis_snapshots(
                    report,
                    message.attachments,
                    allow_rebind=receipt.reused,
                )
            except Exception:
                LOGGER.warning(
                    "Drawing analysis snapshot build failed for task %s message %s.",
                    task_id,
                    message.id,
                    exc_info=True,
                )
                if self._note_settle_failure(
                    failure_key,
                    "snapshot_build_failed",
                ) < _SETTLE_MAX_FAILURES:
                    return None
                report = None
                snapshots = ()
            else:
                self._settle_failures.pop(failure_key, None)
        if not snapshots:
            snapshots = tuple(
                DrawingAnalysisSnapshot(
                    attachment_id=attachment.id,
                    attachment_sha256=attachment.sha256,
                    disposition="failed",
                    facts=(),
                    blocker_codes=("drawing_analysis_failed",),
                    parser_version="none",
                    warnings=(),
                    pages_processed=0,
                )
                for attachment in message.attachments
            )
        return snapshots, report

    def _note_settle_failure(self, message_id: str, reason: str) -> int:
        failures = self._settle_failures.get(message_id, 0) + 1
        self._settle_failures[message_id] = failures
        if failures >= _SETTLE_MAX_FAILURES:
            LOGGER.error(
                "Drawing analysis settle failed %d times for message %s (%s); "
                "releasing the gate with a failed disposition.",
                failures,
                message_id,
                reason,
            )
            self._settle_failures.pop(message_id, None)
        return failures

    def _record_worker_node(
        self,
        run_id: str,
        name: str,
        *,
        output_summary: tuple[tuple[str, str], ...],
        evidence_refs: tuple[str, ...],
    ) -> None:
        self._workspace.record_node(
            NodeObservation(
                run_id=run_id,
                name=name,
                status=NodeStatus.SUCCEEDED,
                duration_ms=0,
                input_summary=(),
                output_summary=output_summary,
                evidence_refs=evidence_refs,
                observed_at=self._clock(),
            )
        )

    def _ensure_inquiry(self, conversation_id: str, message_id: str) -> InquiryView:
        conversation = self._workspace.view_conversation(conversation_id)
        message = next(item for item in conversation.messages if item.id == message_id)
        if conversation.inquiry_id is not None:
            inquiry = self._inquiries.get(conversation.inquiry_id)
            existing_ids = {item.id for item in inquiry.attachments}
            existing_hashes = {item.sha256 for item in inquiry.attachments}
            additions = tuple(
                item
                for item in message.attachments
                if item.id not in existing_ids and item.sha256 not in existing_hashes
            )
            if not additions:
                return inquiry
            return _applied(
                self._inquiries.execute(
                    AppendInquiryAttachments(
                        inquiry_id=inquiry.id,
                        attachments=additions,
                    ),
                    actor=Actor(id=conversation.customer_ref, role=ActorRole.CUSTOMER),
                    command_id=f"trial-append-attachments:{message.id}",
                    expected_version=inquiry.version,
                )
            )
        result = self._inquiries.execute(
            ReceiveInquiry(
                customer_ref=conversation.customer_ref,
                source_ref=f"trial:{conversation.id}",
                message=message.redacted_text,
                attachments=message.attachments,
                operating_mode=OperatingMode.SIMULATION,
            ),
            actor=Actor(id=self._worker_id, role=ActorRole.SYSTEM),
            command_id=f"trial-receive:{conversation.id}",
        )
        inquiry = _applied(result)
        self._workspace.link_inquiry(conversation.id, inquiry.id)
        return inquiry

    def _turn_for(
        self,
        conversation_id: str,
        message_id: str,
        run_id: str,
        inquiry_id: str,
        inquiry_version: int,
        *,
        drawing_analyses: tuple[DrawingAnalysisContext, ...] = (),
        drawing_processing: bool = False,
        manufacturing_analysis: ManufacturingAnalysisContext | None = None,
    ) -> ConversationTurn:
        context = self._workspace.context_for_agent(conversation_id)
        negotiation_attempts = sum(
            1
            for response in self._workspace.view_conversation(conversation_id).responses
            if response.customer_intent is TrialCustomerIntent.PRICE_NEGOTIATION
        )
        return _assemble_conversation_turn(
            run_id=run_id,
            inquiry_id=inquiry_id,
            inquiry_version=inquiry_version,
            message_id=message_id,
            turns=context.recent_turns,
            requirements=context.requirements,
            guided_fields=context.guided_fields,
            sent_manufacturing_question_keys=(
                context.sent_manufacturing_question_keys
            ),
            price_negotiation_attempts=negotiation_attempts,
            inbound_policy=self._inbound_policy,
            drawing_analyses=drawing_analyses,
            drawing_processing=drawing_processing,
            manufacturing_analysis=manufacturing_analysis,
        )

    def _analyze_drawings(
        self,
        *,
        conversation_id: str,
        message_id: str,
        inquiry: InquiryView,
        run_id: str,
        analysis_revision_id: str | None = None,
    ) -> tuple[tuple[DrawingAnalysisContext, ...], str | None]:
        conversation = self._workspace.view_conversation(conversation_id)
        message = next(item for item in conversation.messages if item.id == message_id)
        if not message.attachments:
            return self._reuse_latest_drawing_context(
                conversation=conversation,
                current_message_id=message_id,
                run_id=run_id,
                expected_analysis_revision_id=analysis_revision_id,
            )
        package = self._workspace.drawing_package_snapshot(
            message_id,
            analysis_revision_id=analysis_revision_id,
        )
        frozen = {item.attachment_id: item for item in package.analyses}
        review_decisions = package.decisions
        contexts: list[DrawingAnalysisContext] = []
        for attachment in message.attachments:
            result: DrawingAnalysisResult | None = None
            snapshot = frozen.get(attachment.id)
            if snapshot is not None:
                context = _drawing_context_from_snapshot(
                    snapshot,
                    message_id=message_id,
                    decisions=review_decisions,
                    customer_confirmations=package.customer_confirmations,
                )
            elif self._drawing_understanding is None:
                context = DrawingAnalysisContext(
                    attachment_id=attachment.id,
                    attachment_sha256=attachment.sha256,
                    disposition="failed",
                    facts=(),
                    blocker_codes=("drawing_analyzer_unavailable",),
                    parser_version="none",
                )
            else:
                request = DrawingAnalysisRequest(
                    attachment_id=attachment.id,
                    filename=attachment.filename,
                    media_type=attachment.media_type,
                    size_bytes=attachment.size_bytes,
                    sha256=attachment.sha256,
                    storage_key=attachment.storage_key,
                    inquiry_id=inquiry.id,
                    inquiry_version=inquiry.version,
                )
                result = self._drawing_understanding.analyze(request)
                context = _drawing_context(attachment.id, attachment.sha256, result)
            if snapshot is None:
                snapshot = self._workspace.record_drawing_analysis(
                    message_id=message_id,
                    analysis=_drawing_snapshot(context, result),
                    versions=self._drawing_inline_versions,
                    recorded_at=self._clock(),
                )
            if context.source_message_id is None:
                context = replace(context, source_message_id=message_id)
            contexts.append(context)
            self._record_drawing_analysis_observation(
                run_id,
                name=(
                    "drawing_analysis_completed"
                    if package.analysis_revision_id is not None
                    else "drawing_analysis_attempt_completed"
                ),
                attachment=attachment,
                snapshot=snapshot,
                context=context,
                analysis_revision_id=package.analysis_revision_id,
            )
        consumed_revision_id = package.analysis_revision_id
        if consumed_revision_id is None and contexts:
            completed_package = self._workspace.drawing_package_snapshot(message_id)
            if completed_package.pending or completed_package.analysis_revision_id is None:
                raise TrialConcurrencyError(
                    "completed drawing analyses have no stable analysis revision"
                )
            snapshots = {
                item.attachment_id: item for item in completed_package.analyses
            }
            if set(snapshots) != {item.id for item in message.attachments}:
                raise TrialConcurrencyError(
                    "completed drawing revision does not cover every attachment"
                )
            contexts = [
                _drawing_context_from_snapshot(
                    snapshots[attachment.id],
                    message_id=message_id,
                    decisions=completed_package.decisions,
                    customer_confirmations=completed_package.customer_confirmations,
                )
                for attachment in message.attachments
            ]
            consumed_revision_id = completed_package.analysis_revision_id
            for attachment, context in zip(message.attachments, contexts, strict=True):
                self._record_drawing_analysis_observation(
                    run_id,
                    name="drawing_analysis_completed",
                    attachment=attachment,
                    snapshot=snapshots[attachment.id],
                    context=context,
                    analysis_revision_id=consumed_revision_id,
                )
            self._record_worker_node(
                run_id,
                "drawing_context_revision_bound",
                output_summary=(
                    ("analysis_revision_id", consumed_revision_id),
                    ("analysis_count", str(len(contexts))),
                    ("decision_count", str(len(completed_package.decisions))),
                ),
                evidence_refs=(f"message:{message_id}",),
            )
        return tuple(contexts), consumed_revision_id

    def _record_drawing_analysis_observation(
        self,
        run_id: str,
        *,
        name: str,
        attachment: ArchivedAttachmentRef,
        snapshot: DrawingAnalysisSnapshot,
        context: DrawingAnalysisContext,
        analysis_revision_id: str | None,
    ) -> None:
        review_items = drawing_review_items(snapshot)
        evidence_refs = tuple(
            dict.fromkeys(
                (
                    *(fact.evidence_ref for fact in context.facts),
                    *(ref for item in review_items for ref in item.evidence_refs),
                )
            )
        )
        self._record_worker_node(
            run_id,
            name,
            output_summary=(
                ("attachment_id", attachment.id),
                ("analysis_revision_id", analysis_revision_id or "none"),
                ("disposition", context.disposition),
                ("fact_count", str(len(context.facts))),
                (
                    "fact_kinds",
                    ",".join(fact.kind for fact in context.facts) or "none",
                ),
                ("review_item_count", str(len(review_items))),
                (
                    "review_item_codes",
                    ",".join(dict.fromkeys(item.code for item in review_items))
                    or "none",
                ),
                ("blocker_count", str(len(context.blocker_codes))),
                ("blocker_codes", ",".join(context.blocker_codes) or "none"),
                ("review_required", str(context.requires_owner_review).lower()),
                ("parser_version", context.parser_version),
                *tuple(
                    (
                        f"fact_{index}",
                        f"{fact.kind}:confidence={fact.confidence:.2f}:"
                        f"review={str(fact.requires_owner_confirmation).lower()}",
                    )
                    for index, fact in enumerate(context.facts[:20], start=1)
                ),
            ),
            evidence_refs=(
                evidence_refs
                or (f"attachment:{attachment.id}:sha256:{attachment.sha256}",)
            ),
        )

    def _reuse_latest_drawing_context(
        self,
        *,
        conversation: TrialConversationView,
        current_message_id: str,
        run_id: str,
        expected_analysis_revision_id: str | None = None,
    ) -> tuple[tuple[DrawingAnalysisContext, ...], str | None]:
        package = active_drawing_package(self._workspace, conversation.id)
        if package.message_id is None or package.message_id == current_message_id:
            return (), None
        if package.pending:
            self._record_worker_node(
                run_id,
                "drawing_context_pending",
                output_summary=(("source_message_id", package.message_id),),
                evidence_refs=(f"message:{package.message_id}",),
            )
            return (), None
        if (
            expected_analysis_revision_id is not None
            and package.analysis_revision_id != expected_analysis_revision_id
        ):
            raise TrialDrawingAnalysisRevisionStale(
                "drawing fusion work references an inactive analysis revision"
            )
        contexts = tuple(
            _drawing_context_from_snapshot(
                snapshot,
                message_id=package.message_id,
                decisions=package.decisions,
                customer_confirmations=package.customer_confirmations,
            )
            for snapshot in package.analyses
        )
        self._record_worker_node(
            run_id,
            "drawing_context_reused",
            output_summary=(
                ("source_message_id", package.message_id),
                ("analysis_count", str(len(contexts))),
                ("decision_count", str(len(package.decisions))),
            ),
            evidence_refs=tuple(
                dict.fromkeys(
                    fact.evidence_ref
                    for context in contexts
                    for fact in context.facts
                )
            ),
        )
        return contexts, package.analysis_revision_id


class TrialOwnerOperations:
    """Owner-only commands that bridge trial candidates to authoritative state."""

    def __init__(
        self,
        *,
        workspace: TrialWorkspace,
        inquiries: InquiryApplication,
        clock: ProtocolClock,
        owner_actor_id: str,
        quote_delivery_actor_id: str,
    ) -> None:
        self._workspace = workspace
        self._inquiries = inquiries
        self._clock = clock
        self._owner = Actor(id=owner_actor_id, role=ActorRole.OWNER)
        self._delivery = Actor(id=quote_delivery_actor_id, role=ActorRole.SYSTEM)

    def confirm_candidate(
        self,
        *,
        conversation_id: str,
        field: str,
        value: str,
        expected_version: int,
        command_id: str,
        source_message_id: str | None = None,
    ) -> InquiryView:
        conversation = self._workspace.view_conversation(conversation_id)
        matching_candidates = (
            entry
            for requirement in conversation.requirements
            if requirement.field == field
            for entry in requirement.history
            if entry.value == value
            and (source_message_id is None or entry.source_message_id == source_message_id)
        )
        if next(matching_candidates, None) is None:
            raise TrialFlowError("candidate must already exist in the conversation history")
        if value.strip().casefold() in {"unknown", "不知道", "不清楚"}:
            raise TrialFlowError("an unknown value cannot be confirmed as a formal requirement")
        inquiry = self._linked_inquiry(conversation_id)
        current_version = expected_version
        if inquiry.status is InquiryStatus.QUOTE_REVIEW_PENDING:
            if inquiry.quote_draft is None:
                raise TrialFlowError("pending quote review requires a quote draft")
            inquiry = _applied(
                self._inquiries.execute(
                    DecideQuoteReview(
                        inquiry_id=inquiry.id,
                        quote_version=inquiry.quote_draft.version,
                        decision=ReviewDecision.REJECTED,
                        note="superseded before approval by an owner requirement revision",
                    ),
                    actor=self._owner,
                    command_id=f"{command_id}:supersede-pending-quote",
                    expected_version=current_version,
                )
            )
            current_version = inquiry.version
        requirements, missing_fields = _confirmed_requirement_set(
            conversation,
            selected=(field, value),
        )
        applied = _applied(
            self._inquiries.execute(
                ConfirmRequirements(
                    inquiry_id=inquiry.id,
                    requirements=requirements,
                    missing_fields=missing_fields,
                ),
                actor=self._owner,
                command_id=f"{command_id}:requirements",
                expected_version=current_version,
            )
        )
        self._workspace.confirm_candidate(
            ConfirmCandidate(
                conversation_id=conversation_id,
                field=field,
                value=value,
                source_message_id=source_message_id,
                confirmed_at=self._clock(),
            )
        )
        return applied

    def auto_confirm_ready_candidates(
        self,
        *,
        conversation_id: str,
        command_id_prefix: str,
        queue_manufacturing_refresh: bool = True,
    ) -> int:
        """Confirm every conflict-free current candidate without owner clicks.

        Runs after each handled customer turn so already-known fields reach the
        authoritative inquiry even while another clarification is still open.
        Conflicts and unknown values still require explicit confirmation.
        """
        conversation = self._workspace.view_conversation(conversation_id)
        confirmed = 0
        for requirement in conversation.requirements:
            if requirement.current_value is None or requirement.current_value_confirmed:
                continue
            if requirement.has_conflict:
                continue
            if requirement.current_value.strip().casefold() in {
                "unknown",
                "不知道",
                "不清楚",
            }:
                continue
            inquiry = self._linked_inquiry(conversation_id)
            self.confirm_candidate(
                conversation_id=conversation_id,
                field=requirement.field,
                value=requirement.current_value,
                expected_version=inquiry.version,
                command_id=f"{command_id_prefix}:{requirement.field}",
            )
            confirmed += 1
        conversation = self._workspace.view_conversation(conversation_id)
        inquiry = self._linked_inquiry(conversation_id)
        requirements, missing_fields = _confirmed_requirement_set(conversation)
        if (
            inquiry.requirements != requirements
            or inquiry.missing_fields != missing_fields
        ):
            already_confirmed = next(
                (
                    requirement
                    for requirement in conversation.requirements
                    if requirement.current_value is not None
                    and requirement.current_value_confirmed
                ),
                None,
            )
            confirmed_value = (
                already_confirmed.current_value
                if already_confirmed is not None
                else None
            )
            if already_confirmed is not None and confirmed_value is not None:
                self.confirm_candidate(
                    conversation_id=conversation_id,
                    field=already_confirmed.field,
                    value=confirmed_value,
                    expected_version=inquiry.version,
                    command_id=(
                        f"{command_id_prefix}:authoritative-customer-update"
                    ),
                )
                confirmed += 1
        if confirmed and queue_manufacturing_refresh:
            self._workspace.queue_manufacturing_analysis_refresh(
                conversation_id=conversation_id,
                command_id=f"{command_id_prefix}:manufacturing-refresh",
                requested_at=self._clock(),
            )
        return confirmed

    def submit_manual_quote(
        self,
        *,
        conversation_id: str,
        total_minor: int,
        currency: str,
        valid_days: int,
        note: str,
        expected_version: int,
        command_id: str,
    ) -> InquiryView:
        if not 1 <= valid_days <= 365:
            raise ValueError("valid_days must be between 1 and 365")
        conversation = self._workspace.view_conversation(conversation_id)
        quote_gate = self._workspace.drawing_quote_gate(conversation_id)
        effective_reviews = quote_gate.effective_reviews
        blocking_review_ids = quote_gate.manual_blocker_ids
        if blocking_review_ids:
            raise TrialFlowError(
                "drawing review is required before quoting: "
                + ", ".join(blocking_review_ids)
            )
        inquiry = self._linked_inquiry(conversation_id)
        try:
            self._workspace.require_current_manufacturing_analysis(
                conversation_id,
                current_inquiry_version=inquiry.version,
                current_inquiry_input_fingerprint=(
                    authoritative_inquiry_input_fingerprint(inquiry)
                ),
            )
        except ValueError as error:
            raise TrialFlowError(str(error)) from error
        if (
            inquiry.status is InquiryStatus.QUOTE_REVIEW_PENDING
            and inquiry.quote_draft is not None
        ):
            existing_basis = self._workspace.drawing_quote_basis_for(
                inquiry.id,
                inquiry.quote_draft.version,
            )
            if (
                existing_basis is not None
                and existing_basis.command_id == f"{command_id}:drawing-basis"
            ):
                expected_rule = f"manual-trial-v1:valid-{valid_days}-days"
                if (
                    inquiry.quote_draft.total_minor != total_minor
                    or inquiry.quote_draft.currency != currency
                    or inquiry.quote_draft.pricing_rule_version != expected_rule
                    or inquiry.quote_draft.note != note
                ):
                    raise TrialIdempotencyConflict(
                        "manual quote command id was reused with different content"
                    )
                self._workspace.resolve_drawing_review_manual_quote_tasks(
                    conversation_id=conversation_id,
                    decision_ids=existing_basis.decision_ids,
                    command_id=f"{command_id}:resolve-drawing-manual-quote-tasks",
                    resolved_at=self._clock(),
                )
                return inquiry
        selected_values = _resolved_drawing_requirement_values(
            effective_reviews,
        )
        conflicting_fields = _conflicting_confirmed_drawing_requirements(
            conversation,
            selected_values,
        )
        if conflicting_fields:
            raise TrialFlowError(
                "resolved drawing reviews conflict with confirmed customer "
                "requirements: " + ", ".join(conflicting_fields)
            )
        current_version = expected_version
        revising_pending_quote = inquiry.status is InquiryStatus.QUOTE_REVIEW_PENDING
        if revising_pending_quote:
            if inquiry.quote_draft is None:
                raise TrialFlowError("pending quote review requires a quote draft")
            inquiry = _applied(
                self._inquiries.execute(
                    DecideQuoteReview(
                        inquiry_id=inquiry.id,
                        quote_version=inquiry.quote_draft.version,
                        decision=ReviewDecision.REJECTED,
                        note="superseded before approval by an owner replacement quote",
                    ),
                    actor=self._owner,
                    command_id=f"{command_id}:supersede-pending-quote",
                    expected_version=current_version,
                )
            )
            current_version = inquiry.version
        if selected_values or revising_pending_quote:
            requirements, missing_fields = _confirmed_requirement_set(
                conversation,
                selected_values=selected_values,
            )
            inquiry = _applied(
                self._inquiries.execute(
                    ConfirmRequirements(
                        inquiry_id=inquiry.id,
                        requirements=requirements,
                        missing_fields=missing_fields,
                    ),
                    actor=self._owner,
                    command_id=f"{command_id}:drawing-requirements",
                    expected_version=current_version,
                )
            )
            current_version = inquiry.version
        assessed = _applied(
            self._inquiries.execute(
                AssessRisk(inquiry_id=inquiry.id),
                actor=self._owner,
                command_id=f"{command_id}:risk",
                expected_version=current_version,
            )
        )
        drafted = _applied(
            self._inquiries.execute(
                CreateQuoteDraft(
                    inquiry_id=inquiry.id,
                    total_minor=total_minor,
                    currency=currency,
                    mode=QuoteMode.MANUAL,
                    pricing_rule_version=f"manual-trial-v1:valid-{valid_days}-days",
                    note=note,
                ),
                actor=self._owner,
                command_id=f"{command_id}:draft",
                expected_version=assessed.version,
            )
        )
        assert drafted.quote_draft is not None
        drafted_quote_version = drafted.quote_draft.version
        try:
            self._workspace.record_drawing_quote_basis(
                inquiry_id=inquiry.id,
                quote_version=drafted_quote_version,
                gate=quote_gate,
                command_id=f"{command_id}:drawing-basis",
                recorded_at=self._clock(),
            )
        except TrialQuoteBasisStale as error:
            raise TrialFlowError(
                "drawing changed while preparing the quote; requote required"
            ) from error
        submitted: InquiryView | None = None

        def submit_current_quote() -> None:
            nonlocal submitted
            submitted = _applied(
                self._inquiries.execute(
                    SubmitQuoteDraft(
                        inquiry_id=inquiry.id,
                        quote_version=drafted_quote_version,
                    ),
                    actor=self._owner,
                    command_id=f"{command_id}:submit",
                    expected_version=drafted.version,
                )
            )

        try:
            self._workspace.execute_if_manufacturing_analysis_current(
                conversation_id,
                current_inquiry_version=drafted.version,
                current_inquiry_input_fingerprint=(
                    authoritative_inquiry_input_fingerprint(drafted)
                ),
                operation=submit_current_quote,
            )
        except (TrialConcurrencyError, ValueError) as error:
            raise TrialFlowError(str(error)) from error
        assert submitted is not None
        self._workspace.resolve_drawing_review_manual_quote_tasks(
            conversation_id=conversation_id,
            decision_ids=quote_gate.decision_ids,
            command_id=f"{command_id}:resolve-drawing-manual-quote-tasks",
            resolved_at=self._clock(),
        )
        return submitted

    def approve_quote(
        self,
        *,
        conversation_id: str,
        owner_task_id: str,
        expected_version: int,
        command_id: str,
        note: str,
    ) -> InquiryView:
        inquiry = self._linked_inquiry(conversation_id)
        try:
            self._workspace.require_current_manufacturing_analysis(
                conversation_id,
                current_inquiry_version=inquiry.version,
                current_inquiry_input_fingerprint=(
                    authoritative_inquiry_input_fingerprint(inquiry)
                ),
            )
        except ValueError as error:
            raise TrialFlowError(str(error)) from error
        if inquiry.quote_draft is None:
            raise TrialFlowError("quote draft is required")
        quote_version = inquiry.quote_draft.version
        recovering_approved_unsent = (
            inquiry.status is InquiryStatus.QUOTE_APPROVED
            and inquiry.formal_quote_version == quote_version
            and inquiry.sent_quote_version is None
            and inquiry.simulated_quote_version is None
        )
        current_owner_task_id = authoritative_owner_task_id(
            inquiry,
            "quote_review",
        )
        valid_owner_task_versions = {current_owner_task_id: inquiry.version}
        if recovering_approved_unsent and inquiry.version > 0:
            valid_owner_task_versions[
                f"authoritative:{inquiry.id}:quote_review:v{inquiry.version - 1}"
            ] = inquiry.version - 1
        if (
            inquiry.status is not InquiryStatus.QUOTE_REVIEW_PENDING
            and not recovering_approved_unsent
        ) or owner_task_id not in valid_owner_task_versions:
            raise KeyError(owner_task_id)
        if recovering_approved_unsent and (
            valid_owner_task_versions[owner_task_id] != expected_version
        ):
            raise TrialCommandRejected("stale_version")
        if not recovering_approved_unsent:
            try:
                self._workspace.validate_drawing_quote_basis(
                    conversation_id=conversation_id,
                    inquiry_id=inquiry.id,
                    quote_version=quote_version,
                    command_id=f"{command_id}:drawing-basis-validation",
                    validated_by=self._owner.id,
                    validated_at=self._clock(),
                    validate_manufacturing_analysis=True,
                    current_inquiry_version=inquiry.version,
                    current_inquiry_input_fingerprint=(
                        authoritative_inquiry_input_fingerprint(inquiry)
                    ),
                )
            except (
                TrialConcurrencyError,
                TrialQuoteBasisMissing,
                TrialQuoteBasisStale,
            ) as error:
                raise TrialFlowError(str(error)) from error
        reviewed = (
            inquiry
            if recovering_approved_unsent
            else _applied(
                self._inquiries.execute(
                    DecideQuoteReview(
                        inquiry_id=inquiry.id,
                        quote_version=quote_version,
                        decision=ReviewDecision.APPROVED,
                        note=note,
                    ),
                    actor=self._owner,
                    command_id=f"{command_id}:review",
                    expected_version=expected_version,
                )
            )
        )
        presentation: InquiryCommand = (
            PresentSimulatedQuote(
                inquiry_id=inquiry.id,
                quote_version=quote_version,
                presentation_ref=f"trial-channel:{conversation_id}:quote:{quote_version}",
            )
            if inquiry.operating_mode is OperatingMode.SIMULATION
            else MarkFormalQuoteSent(
                inquiry_id=inquiry.id,
                quote_version=quote_version,
                delivery_ref=f"trial-channel:{conversation_id}:quote:{quote_version}",
            )
        )
        presented: InquiryView | None = None

        def present_quote() -> None:
            nonlocal presented
            presented = _applied(
                self._inquiries.execute(
                    presentation,
                    actor=self._delivery,
                    command_id=f"{command_id}:presentation",
                    expected_version=reviewed.version,
                )
            )

        try:
            self._workspace.validate_drawing_quote_basis(
                conversation_id=conversation_id,
                inquiry_id=inquiry.id,
                quote_version=quote_version,
                command_id=(
                    f"{command_id}:pre-presentation-drawing-basis-validation"
                ),
                validated_by=self._owner.id,
                validated_at=self._clock(),
                operation=present_quote,
                validate_manufacturing_analysis=True,
                current_inquiry_version=reviewed.version,
                current_inquiry_input_fingerprint=(
                    authoritative_inquiry_input_fingerprint(reviewed)
                ),
            )
        except (
            TrialConcurrencyError,
            TrialQuoteBasisMissing,
            TrialQuoteBasisStale,
        ) as error:
            revoked = _applied(
                self._inquiries.execute(
                    DecideQuoteReview(
                        inquiry_id=inquiry.id,
                        quote_version=quote_version,
                        decision=ReviewDecision.REJECTED,
                        note=(
                            "approved quote revoked before presentation because "
                            "the drawing basis changed"
                        ),
                    ),
                    actor=self._owner,
                    command_id=f"{command_id}:revoke-stale-approved-quote",
                    expected_version=reviewed.version,
                )
            )
            latest_conversation = self._workspace.view_conversation(conversation_id)
            requirements, missing_fields = _confirmed_requirement_set(
                latest_conversation
            )
            _applied(
                self._inquiries.execute(
                    ConfirmRequirements(
                        inquiry_id=inquiry.id,
                        requirements=requirements,
                        missing_fields=missing_fields,
                    ),
                    actor=self._owner,
                    command_id=f"{command_id}:reset-after-stale-drawing-basis",
                    expected_version=revoked.version,
                )
            )
            raise TrialFlowError(
                "drawing changed before presentation; requote required"
            ) from error
        assert presented is not None
        return presented

    def confirm_customer_acceptance(
        self,
        *,
        conversation_id: str,
        owner_task_id: str,
        expected_version: int,
        command_id: str,
    ) -> InquiryView:
        inquiry = self._linked_inquiry(conversation_id)
        task = next(
            (item for item in self._workspace.list_owner_tasks() if item.id == owner_task_id),
            None,
        )
        if (
            task is None
            or task.conversation_id != conversation_id
            or task.kind is not OwnerTaskKind.QUOTE_ACCEPTANCE_CONFIRMATION
            or task.status is not OwnerTaskStatus.OPEN
            or inquiry.status
            not in {
                InquiryStatus.QUOTE_SENT,
                InquiryStatus.SIMULATED_QUOTE_PRESENTED,
            }
        ):
            raise KeyError(owner_task_id)
        conversation = self._workspace.view_conversation(conversation_id)
        response = next(item for item in conversation.responses if item.id == task.response_id)
        if inquiry.quote_draft is None:
            raise TrialFlowError("sent quote is required")
        acceptance_message = next(
            message for message in conversation.messages if message.id == response.message_id
        )
        presentation_action = (
            "present_simulated_quote"
            if inquiry.operating_mode is OperatingMode.SIMULATION
            else "mark_formal_quote_sent"
        )
        quote_presented_at = max(
            (
                event.occurred_at
                for event in inquiry.audit_events
                if event.action == presentation_action and event.outcome == "applied"
            ),
            default=None,
        )
        if quote_presented_at is None or acceptance_message.received_at <= quote_presented_at:
            raise TrialFlowError(
                "customer acceptance must be stated after the quote was presented"
            )
        return _applied(
            self._inquiries.execute(
                RecordCustomerAcceptance(
                    inquiry_id=inquiry.id,
                    quote_version=inquiry.quote_draft.version,
                    evidence_ref=f"trial-message:{response.message_id}",
                ),
                actor=Actor(id=conversation.customer_ref, role=ActorRole.CUSTOMER),
                command_id=f"{command_id}:acceptance",
                expected_version=expected_version,
            )
        )

    def approve_production(
        self,
        *,
        conversation_id: str,
        owner_task_id: str,
        expected_version: int,
        command_id: str,
        note: str,
    ) -> InquiryView:
        inquiry = self._linked_inquiry(conversation_id)
        if (
            inquiry.status
            not in {
                InquiryStatus.PRODUCTION_REVIEW_PENDING,
                InquiryStatus.SIMULATED_PRODUCTION_REVIEW_PENDING,
            }
            or owner_task_id != authoritative_owner_task_id(inquiry, "production_review")
        ):
            raise KeyError(owner_task_id)
        if inquiry.quote_draft is None:
            raise TrialFlowError("accepted quote is required")
        return _applied(
            self._inquiries.execute(
                DecideProductionReview(
                    inquiry_id=inquiry.id,
                    quote_version=inquiry.quote_draft.version,
                    decision=ReviewDecision.APPROVED,
                    note=note,
                ),
                actor=self._owner,
                command_id=f"{command_id}:production-review",
                expected_version=expected_version,
            )
        )

    def _linked_inquiry(self, conversation_id: str) -> InquiryView:
        conversation = self._workspace.view_conversation(conversation_id)
        if conversation.inquiry_id is None:
            raise TrialFlowError("conversation is not linked to an inquiry")
        return self._inquiries.get(conversation.inquiry_id)


def authoritative_owner_task_id(inquiry: InquiryView, kind: str) -> str:
    """Stable identifier for a task derived from authoritative inquiry state."""

    return f"authoritative:{inquiry.id}:{kind}:v{inquiry.version}"


class ConversationReplayRunner:
    """Runs the same Conversation Agent without writing trial or inquiry state."""

    def __init__(
        self,
        *,
        agent: ConversationApplication,
        clock: ProtocolClock,
        inbound_policy: InboundMessagePolicy | None = None,
    ) -> None:
        self._agent = agent
        self._clock = clock
        self._inbound_policy = inbound_policy or InboundMessagePolicy()

    def run(self, replay_input: ReplayInput) -> ReplayOutput:
        if not replay_input.dry_run:
            raise ValueError("trial replay must be dry-run")
        if not replay_input.turns:
            raise ValueError("trial replay requires at least one customer turn")
        current = replay_input.turns[-1]
        turn = _assemble_conversation_turn(
            run_id=f"dry-run:{replay_input.target_response_id}",
            inquiry_id=f"trial-replay:{replay_input.conversation_id}",
            inquiry_version=1,
            message_id=current.customer_message_id,
            turns=replay_input.turns[-4:],
            requirements=replay_input.requirements,
            guided_fields=replay_input.guided_fields,
            sent_manufacturing_question_keys=(
                replay_input.sent_manufacturing_question_keys
            ),
            price_negotiation_attempts=replay_input.price_negotiation_attempts,
            inbound_policy=self._inbound_policy,
            drawing_analyses=tuple(
                _drawing_context_from_snapshot(
                    item,
                    message_id=(
                        replay_input.drawing_message_id
                        or current.customer_message_id
                    ),
                    decisions=replay_input.drawing_review_decisions,
                )
                for item in replay_input.drawing_analyses
            ),
            drawing_processing=replay_input.drawing_processing,
        )
        outcome = self._agent.handle(turn)
        completion = _completion_from_outcome(
            outcome,
            run_id=f"dry-run:{replay_input.target_response_id}",
            message_id=current.customer_message_id,
            completed_at=self._clock(),
            existing=replay_input.requirements,
        )
        return ReplayOutput(
            action=completion.action,
            extracted_fields=tuple(candidate.field for candidate in completion.candidates),
            requested_fields=completion.requested_fields,
            redacted_response_text=completion.redacted_response_text,
            extracted_candidates=tuple(
                (candidate.field, candidate.value) for candidate in completion.candidates
            ),
        )


def _assemble_conversation_turn(
    *,
    run_id: str,
    inquiry_id: str,
    inquiry_version: int,
    message_id: str,
    turns: tuple[TrialConversationTurn, ...],
    requirements: tuple[TrialCandidateRequirement, ...],
    guided_fields: tuple[str, ...],
    sent_manufacturing_question_keys: tuple[str, ...],
    price_negotiation_attempts: int,
    inbound_policy: InboundMessagePolicy,
    drawing_analyses: tuple[DrawingAnalysisContext, ...] = (),
    drawing_processing: bool = False,
    manufacturing_analysis: ManufacturingAnalysisContext | None = None,
) -> ConversationTurn:
    """Build identical Agent context for live processing and dry-run replay."""

    current = next(turn for turn in turns if turn.customer_message_id == message_id)
    history: list[ConversationMessage] = []
    history_customer_ids: set[str] = set()
    for turn in turns:
        if turn.customer_message_id == message_id:
            if turn.agent_response_id is not None and turn.agent_response_text is not None:
                history.append(
                    ConversationMessage(
                        message_id=turn.agent_response_id,
                        role=ConversationRole.ASSISTANT,
                        text=turn.agent_response_text,
                    )
                )
            continue
        if turn.customer_message_id not in history_customer_ids:
            history.append(
                ConversationMessage(
                    message_id=turn.customer_message_id,
                    role=ConversationRole.CUSTOMER,
                    text=turn.customer_text,
                )
            )
            history_customer_ids.add(turn.customer_message_id)
        if turn.agent_response_id is not None and turn.agent_response_text is not None:
            history.append(
                ConversationMessage(
                    message_id=turn.agent_response_id,
                    role=ConversationRole.ASSISTANT,
                    text=turn.agent_response_text,
                )
            )
    candidates: list[CandidateRequirement] = []
    for requirement in requirements:
        try:
            field = RequirementField(requirement.field)
        except ValueError:
            continue
        distinct: list[tuple[str, str, str | None]] = []
        for entry in reversed(requirement.history):
            if all(value != entry.value for value, _, _ in distinct):
                distinct.append(
                    (entry.value, entry.source_message_id, entry.evidence_ref)
                )
            if len(distinct) == 2:
                break
        candidates.extend(
            CandidateRequirement(
                field=field,
                value=value,
                source_message_id=source_id,
                evidence_ref=evidence_ref,
            )
            for value, source_id, evidence_ref in reversed(distinct)
        )
    clarification_attempts = tuple(
        ClarificationAttempt(field=RequirementField(field), attempts=1)
        for field in guided_fields
        if field in RequirementField._value2member_map_
    )
    return ConversationTurn(
        run_id=run_id,
        inquiry_id=inquiry_id,
        inquiry_version=inquiry_version,
        message_id=message_id,
        message_text=current.customer_text,
        history=tuple(history[-8:]),
        candidates=tuple(candidates),
        clarification_attempts=clarification_attempts,
        risk_signals=inbound_policy.agent_risk_signals(current.customer_text),
        price_negotiation_attempts=price_negotiation_attempts,
        drawing_analyses=drawing_analyses,
        drawing_processing=drawing_processing,
        manufacturing_analysis=manufacturing_analysis,
        sent_manufacturing_question_keys=sent_manufacturing_question_keys,
    )


def _manufacturing_context(
    snapshot: ManufacturingAnalysisSnapshot,
) -> ManufacturingAnalysisContext:
    return ManufacturingAnalysisContext(
        analysis_id=snapshot.id,
        quote_status=snapshot.quote_status.value,
        core_conclusions=snapshot.core_conclusions,
        process_route=tuple(step.label for step in snapshot.process_route),
        cost_drivers=tuple(
            f"{driver.label}：{driver.reason}" for driver in snapshot.cost_drivers
        ),
        risks=tuple(
            f"{risk.title}：{risk.handling}" for risk in snapshot.risks
        ),
        missing_inputs=snapshot.missing_inputs,
        customer_questions=snapshot.customer_questions,
        internal_reviews=snapshot.internal_reviews,
        recommended_reply=snapshot.recommended_reply,
        customer_question_contexts=tuple(
            ManufacturingCustomerQuestion(
                key=item.key,
                text=item.detail,
                affected_field=item.affected_field,
                suggested_value=item.suggested_value,
                source_review_ids=item.source_review_ids,
            )
            for item in snapshot.manual_work_items
            if item.work_type.value == "customer_question"
        ),
    )


_DRAWING_REQUIREMENT_FIELDS: dict[DrawingFactKind, RequirementField] = {
    DrawingFactKind.PART_NAME: RequirementField.PART_NAME_OR_USE,
    DrawingFactKind.MATERIAL: RequirementField.MATERIAL,
    DrawingFactKind.GENERAL_TOLERANCE: RequirementField.TOLERANCE,
    DrawingFactKind.SURFACE_TREATMENT: RequirementField.SURFACE_TREATMENT,
}


def _drawing_context(
    attachment_id: str,
    attachment_sha256: str,
    result: DrawingAnalysisResult,
) -> DrawingAnalysisContext:
    if (
        result.attachment_id != attachment_id
        or result.attachment_sha256 != attachment_sha256
    ):
        return DrawingAnalysisContext(
            attachment_id=attachment_id,
            attachment_sha256=attachment_sha256,
            disposition="failed",
            facts=(),
            blocker_codes=("drawing_analysis_identity_mismatch",),
            parser_version="none",
        )
    return DrawingAnalysisContext(
        attachment_id=attachment_id,
        attachment_sha256=attachment_sha256,
        disposition=result.disposition.value,
        facts=tuple(
            DrawingFactCandidate(
                kind=fact.kind.value,
                value=fact.value,
                requirement_field=_DRAWING_REQUIREMENT_FIELDS.get(fact.kind),
                confidence=fact.confidence,
                evidence_ref=fact.evidence.ref,
                requires_owner_confirmation=fact.requires_owner_confirmation,
                subject_ref=fact.subject_ref,
                subject_label=fact.subject_hint,
            )
            for fact in result.facts
        ),
        blocker_codes=result.blocker_codes,
        parser_version=result.parser_version,
    )


def _drawing_snapshot(
    context: DrawingAnalysisContext,
    result: DrawingAnalysisResult | None = None,
) -> DrawingAnalysisSnapshot:
    matching_result = (
        result
        if result is not None
        and result.attachment_id == context.attachment_id
        and result.attachment_sha256 == context.attachment_sha256
        else None
    )
    evidence_by_ref = (
        {fact.evidence.ref: fact.evidence for fact in matching_result.facts}
        if matching_result is not None
        else {}
    )
    return DrawingAnalysisSnapshot(
        attachment_id=context.attachment_id,
        attachment_sha256=context.attachment_sha256,
        disposition=context.disposition,
        facts=tuple(
            _drawing_fact_snapshot(fact, evidence_by_ref.get(fact.evidence_ref))
            for fact in context.facts
        ),
        blocker_codes=context.blocker_codes,
        parser_version=context.parser_version,
        warnings=matching_result.warnings if matching_result is not None else (),
        pages_processed=(
            matching_result.pages_processed if matching_result is not None else 0
        ),
    )


def _drawing_fact_snapshot(
    fact: DrawingFactCandidate,
    evidence: DrawingEvidence | None,
) -> DrawingFactSnapshot:
    snapshot = (
        DrawingEvidenceSnapshot(
            attachment_id=evidence.attachment_id,
            attachment_sha256=evidence.attachment_sha256,
            ref=evidence.ref,
            page=evidence.page,
            line=evidence.line,
            kind=evidence.kind.value,
            excerpt=evidence.text[:500],
            normalized_bbox=evidence.normalized_bbox,
        )
        if evidence is not None
        else None
    )
    return DrawingFactSnapshot(
        kind=fact.kind,
        value=fact.value,
        confidence=fact.confidence,
        evidence_ref=fact.evidence_ref,
        requires_owner_confirmation=fact.requires_owner_confirmation,
        evidence=snapshot,
        subject_ref=fact.subject_ref,
        subject_label=fact.subject_label,
    )


def _drawing_context_from_snapshot(
    snapshot: DrawingAnalysisSnapshot,
    *,
    message_id: str | None = None,
    decisions: tuple[DrawingReviewDecision, ...] = (),
    customer_confirmations: tuple[DrawingCustomerConfirmation, ...] = (),
) -> DrawingAnalysisContext:
    effective_by_id = (
        {
            item.review_item_id: item
            for item in resolve_drawing_reviews(
                ((message_id, snapshot),),
                decisions,
                customer_confirmations,
            )
        }
        if message_id is not None
        else {}
    )
    facts: list[DrawingFactCandidate] = []
    effective_facts = (
        effective_drawing_facts(
            snapshot,
            message_id=message_id,
            decisions=decisions,
            customer_confirmations=customer_confirmations,
        )
        if message_id is not None
        else snapshot.facts
    )
    for fact in effective_facts:
        try:
            kind = DrawingFactKind(fact.kind)
        except ValueError:
            requirement_field = None
        else:
            requirement_field = _DRAWING_REQUIREMENT_FIELDS.get(kind)
        facts.append(
            DrawingFactCandidate(
                kind=fact.kind,
                value=fact.value,
                requirement_field=requirement_field,
                confidence=fact.confidence,
                evidence_ref=fact.evidence_ref,
                requires_owner_confirmation=fact.requires_owner_confirmation,
                subject_ref=fact.subject_ref,
                subject_label=fact.subject_label,
            )
        )
    blocker_codes = snapshot.blocker_codes
    disposition = snapshot.disposition
    if effective_by_id:
        resolved_review_codes = {
            item.review_item.code
            for item in effective_by_id.values()
            if item.state is DrawingReviewState.RESOLVED
        }
        blocker_codes = tuple(
            code
            for code in snapshot.blocker_codes
            if not any(
                code == review_code or code.startswith(f"{review_code}:")
                for review_code in resolved_review_codes
            )
        )
        blocking = tuple(
            item for item in effective_by_id.values() if item.blocks_quote
        )
        if not blocking:
            blocker_codes = tuple(
                code
                for code in blocker_codes
                if not code.startswith("drawing_technical_status_")
            )
        blocker_codes = tuple(
            dict.fromkeys(
                (
                    *blocker_codes,
                    *(
                        f"drawing_review_unresolved:{item.review_item_id}"
                        for item in blocking
                        if not any(
                            code == item.review_item.code
                            or code.startswith(f"{item.review_item.code}:")
                            for code in blocker_codes
                        )
                    ),
                )
            )
        )
        if not blocker_codes and snapshot.disposition == "review_required":
            disposition = "analyzed"
    return DrawingAnalysisContext(
        attachment_id=snapshot.attachment_id,
        attachment_sha256=snapshot.attachment_sha256,
        disposition=disposition,
        facts=tuple(facts),
        blocker_codes=blocker_codes,
        parser_version=snapshot.parser_version,
        source_message_id=message_id,
        applied_decision_ids=tuple(
            item.current_decision.id
            for item in effective_by_id.values()
            if item.current_decision is not None
        ),
    )


_REQUIRED_FIELDS = REQUIRED_INTAKE_FIELDS


def quote_amount_to_minor(amount: str) -> int:
    try:
        value = Decimal(amount)
    except InvalidOperation as error:
        raise ValueError("amount must be a decimal number") from error
    if (
        not value.is_finite()
        or value <= 0
        or value * 100 != (value * 100).to_integral_value()
    ):
        raise ValueError("amount must be positive with at most two decimals")
    return int(value * 100)


def _completion_from_outcome(
    outcome: ConversationOutcome,
    *,
    run_id: str,
    message_id: str,
    completed_at: datetime,
    existing: tuple[TrialCandidateRequirement, ...],
) -> CompleteAgentRun:
    action = outcome.action
    candidates = outcome.candidate_requirements
    customer_confirmed_fields = frozenset(outcome.customer_confirmed_fields)
    existing_known = {
        item.field
        for item in existing
        if item.current_value is not None
        and (not item.has_conflict or item.current_value_confirmed)
    }
    new_known = {
        candidate.field.value
        for candidate in candidates
        if candidate.value.strip().casefold() not in {"unknown", "不知道", "不清楚"}
    }
    conflict_fields = {conflict.field.value for conflict in outcome.conflicts}
    known = (existing_known | new_known) - conflict_fields
    missing = [field.value for field in _REQUIRED_FIELDS if field.value not in known]
    standard_guided = [
        reason.split(":", 1)[1]
        for reason in outcome.reason_codes
        if reason.startswith("guided_clarification:")
    ]
    manufacturing_question_keys = [
        reason.split(":", 1)[1]
        for reason in outcome.reason_codes
        if reason.startswith("manufacturing_clarification:")
    ]
    manufacturing_guided = [
        manufacturing_question_request_field(key)
        for key in manufacturing_question_keys
    ]
    guided = standard_guided
    priority = list(
        dict.fromkeys(
            (*manufacturing_guided, *conflict_fields, *standard_guided, *missing)
        )
    )
    drawing_processing = "drawing_analysis_in_progress" in outcome.reason_codes
    requested = (
        tuple(guided[:2])
        if drawing_processing
        else tuple(priority[: min(3, len(outcome.questions))])
    )
    guided_fields = tuple(field for field in guided if field in requested)
    if action is ConversationAction.ASK_INFORMATION:
        trial_action = TrialAgentAction.REQUEST_INFORMATION
    elif action is ConversationAction.HANDOFF:
        trial_action = TrialAgentAction.HANDOFF_TO_OWNER
    elif (
        action is ConversationAction.NO_REPLY
        and outcome.customer_intent is AgentCustomerIntent.INQUIRY_INFORMATION
        and not outcome.questions
        and not conflict_fields
        and not drawing_processing
    ):
        trial_action = TrialAgentAction.READY_FOR_MANUAL_QUOTE
    else:
        trial_action = TrialAgentAction.REPLY
    response_text = (
        outcome.draft_response
        if outcome.send_policy is SendPolicyDisposition.AUTO_SEND
        else None
    )
    if outcome.send_policy is SendPolicyDisposition.HUMAN_APPROVAL_REQUIRED:
        response_text = "已记录您的信息，并转交负责人确认，请稍候。"
    if not response_text:
        response_text = (
            "资料候选已整理，等待老板确认后进入手工报价。"
            if trial_action is TrialAgentAction.READY_FOR_MANUAL_QUOTE
            else "已转人工处理，请稍候。"
            if trial_action is TrialAgentAction.HANDOFF_TO_OWNER
            else "已收到您的信息。"
        )
    return CompleteAgentRun(
        run_id=run_id,
        action=trial_action,
        redacted_response_text=response_text,
        candidates=tuple(
            CandidateRequirementInput(
                field=candidate.field.value,
                value=candidate.value,
                source_message_id=candidate.source_message_id,
                confirmed=candidate.field in customer_confirmed_fields,
                evidence_ref=candidate.evidence_ref,
            )
            for candidate in candidates
        ),
        requested_fields=requested,
        guided_fields=guided_fields,
        completed_at=completed_at,
        sent_manufacturing_question_keys=tuple(
            key
            for key in manufacturing_question_keys
            if manufacturing_question_request_field(key) in requested
        ),
        customer_intent=TrialCustomerIntent(outcome.customer_intent.value),
    )


def _confirmed_requirement_set(
    conversation: TrialConversationView,
    *,
    selected: tuple[str, str] | None = None,
    selected_values: dict[str, str] | None = None,
) -> tuple[RequirementSet, tuple[str, ...]]:
    values = {
        item.field: item.current_value
        for item in conversation.requirements
        if item.current_value_confirmed and item.current_value is not None
    }
    if selected is not None:
        field, value = selected
        values[field] = value
    if selected_values:
        values.update(selected_values)
    values = {
        field: value
        for field, value in values.items()
        if value.strip().casefold() not in {"unknown", "不知道", "不清楚"}
    }
    quantity = _quantity(values.get(RequirementField.QUANTITY.value))
    missing = tuple(
        field.value
        for field in _REQUIRED_FIELDS
        if field.value not in values
        or (field is RequirementField.QUANTITY and quantity is None)
    )
    return (
        RequirementSet(
            part_name_or_use=values.get(RequirementField.PART_NAME_OR_USE.value),
            material=values.get(RequirementField.MATERIAL.value),
            quantity=quantity,
            tolerance=values.get(RequirementField.TOLERANCE.value),
            surface_treatment=values.get(RequirementField.SURFACE_TREATMENT.value),
            requested_delivery_date=values.get(
                RequirementField.REQUESTED_DELIVERY_DATE.value
            ),
            drawing_unit=values.get(RequirementField.DRAWING_UNIT.value),
            weight_unit=values.get(RequirementField.WEIGHT_UNIT.value),
            thread_spec=values.get(RequirementField.THREAD_SPEC.value),
        ),
        missing,
    )


def active_drawing_package(
    workspace: TrialWorkspace,
    conversation_id: str,
) -> ActiveDrawingPackage:
    """Select the latest attachment message as the only active drawing revision."""

    snapshot = workspace.active_drawing_package_snapshot(
        conversation_id,
        include_history=True,
    )
    if snapshot is not None:
        return ActiveDrawingPackage(
            message_id=snapshot.message_id,
            analysis_revision_id=snapshot.analysis_revision_id,
            analyses=snapshot.analyses,
            decisions=snapshot.decisions,
            pending=snapshot.pending,
            revision_history=snapshot.revision_history,
            carry_forwards=snapshot.carry_forwards,
            reanalysis_pending=snapshot.pending_reanalysis is not None,
            customer_confirmations=snapshot.customer_confirmations,
        )
    return ActiveDrawingPackage(
        message_id=None,
        analysis_revision_id=None,
        analyses=(),
        decisions=(),
    )


def effective_drawing_reviews_for_conversation(
    workspace: TrialWorkspace,
    conversation: TrialConversationView,
) -> tuple[EffectiveDrawingReview, ...]:
    package = active_drawing_package(workspace, conversation.id)
    if package.message_id is None or package.pending:
        return ()
    return resolve_drawing_reviews(
        tuple((package.message_id, analysis) for analysis in package.analyses),
        package.decisions,
        package.customer_confirmations,
    )


def drawing_quote_blockers(
    workspace: TrialWorkspace,
    conversation: TrialConversationView,
) -> tuple[str, ...]:
    return workspace.drawing_quote_gate(conversation.id).strict_blocker_ids


def drawing_manual_quote_blockers(
    workspace: TrialWorkspace,
    conversation: TrialConversationView,
) -> tuple[str, ...]:
    """Keep automatic quoting strict while allowing an explicit owner fallback."""

    return workspace.drawing_quote_gate(conversation.id).manual_blocker_ids


def _resolved_drawing_requirement_values(
    effective_reviews: tuple[EffectiveDrawingReview, ...],
) -> dict[str, str]:
    values_by_field: dict[str, dict[str, str]] = {}
    for effective in effective_reviews:
        decision = effective.current_decision
        if (
            effective.state is not DrawingReviewState.RESOLVED
            or decision is None
            or decision.resolved_value is None
            or decision.subject_ref is not None
        ):
            continue
        review_item = effective.review_item
        try:
            kind = DrawingFactKind(review_item.affected_field or "")
        except ValueError:
            continue
        requirement_field = _DRAWING_REQUIREMENT_FIELDS.get(kind)
        if requirement_field is None:
            continue
        value = decision.resolved_value.strip()
        if value.casefold() in {"unknown", "不知道", "不清楚"}:
            raise TrialFlowError(
                "an unknown drawing review value cannot become a formal requirement"
            )
        values_by_field.setdefault(requirement_field.value, {})[
            value.casefold()
        ] = value
    conflicts = {
        field: tuple(values.values())
        for field, values in values_by_field.items()
        if len(values) > 1
    }
    if conflicts:
        fields = ", ".join(sorted(conflicts))
        raise TrialFlowError(
            f"resolved drawing reviews still conflict for formal fields: {fields}"
        )
    return {
        field: next(iter(values.values()))
        for field, values in values_by_field.items()
    }


def _conflicting_confirmed_drawing_requirements(
    conversation: TrialConversationView,
    selected_values: dict[str, str],
) -> tuple[str, ...]:
    confirmed = {
        item.field: item.current_value
        for item in conversation.requirements
        if item.current_value_confirmed and item.current_value is not None
    }
    return tuple(
        sorted(
            field
            for field, drawing_value in selected_values.items()
            if field in confirmed
            and _canonical_requirement_value(confirmed[field] or "")
            != _canonical_requirement_value(drawing_value)
        )
    )


def _canonical_requirement_value(value: str) -> str:
    return " ".join(value.casefold().split())


def _quantity(value: str | None) -> int | None:
    if value is None:
        return None
    match = re.search(r"\d+", value.replace(",", ""))
    if match is None:
        return None
    quantity = int(match.group())
    return quantity if quantity > 0 else None


def _applied(result: Applied | Rejected) -> InquiryView:
    if isinstance(result, Rejected):
        raise TrialCommandRejected(result.error.code)
    return result.inquiry


def _node_status(status: AgentNodeStatus) -> NodeStatus:
    if status is AgentNodeStatus.SUCCEEDED:
        return NodeStatus.SUCCEEDED
    if status is AgentNodeStatus.FAILED:
        return NodeStatus.FAILED
    return NodeStatus.SKIPPED


def _fact_int(facts: tuple[tuple[str, str], ...], name: str) -> int:
    raw = next((value for key, value in facts if key == name), "0")
    try:
        return max(0, int(raw))
    except ValueError:
        return 0
