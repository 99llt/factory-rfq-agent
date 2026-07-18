"""Boundary orchestration for the observable, text-only RFQ trial loop.

This module coordinates existing public interfaces.  It owns neither database
tables nor authoritative inquiry rules: ``InquiryModule`` remains the only writer
of inquiry state, while ``TrialWorkspace`` owns append-only trial observations.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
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
    RequirementField,
    SendPolicyDisposition,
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
    DrawingAnalysisTaskNotFound,
    DrawingTaskStatus,
)
from factory_rfq.trial.contracts import (
    AgentRunSpec,
    CandidateRequirementInput,
    CompleteAgentRun,
    ConfirmCandidate,
    DrawingAnalysisSnapshot,
    DrawingEvidenceSnapshot,
    DrawingFactSnapshot,
    MessageSafety,
    NodeObservation,
    NodeStatus,
    OwnerTaskKind,
    OwnerTaskStatus,
    ReplayInput,
    ReplayOutput,
    TrialAgentAction,
    WorkTrigger,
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
from factory_rfq.trial.drawing_snapshots import drawing_analysis_snapshots
from factory_rfq.trial.workspace import TrialIdempotencyConflict, TrialWorkspace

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

    def __post_init__(self) -> None:
        values = (self.model, self.prompt, self.rules, self.code, *self.skills)
        if not self.skills or any(not value.strip() for value in values):
            raise ValueError("worker versions must be non-empty")


@dataclass(frozen=True, slots=True)
class ProcessedTrialWork:
    work_item_id: str
    run_id: str
    status: str
    response_id: str | None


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
        self._settle_failures: dict[str, int] = {}
        self._drawing_analysis = drawing_analysis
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
            drawing_processing = work.trigger is WorkTrigger.CUSTOMER_MESSAGE and any(
                message.id == work.message_id
                and message.pending_drawing_analysis_task_id is not None
                for message in self._workspace.view_conversation(
                    work.conversation_id
                ).messages
            )
            if drawing_processing:
                drawing_analyses: tuple[DrawingAnalysisContext, ...] = ()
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
                drawing_analyses = self._analyze_drawings(
                    conversation_id=work.conversation_id,
                    message_id=work.message_id,
                    inquiry=inquiry,
                    run_id=run.id,
                )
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
                "conversation_context_assembled",
                output_summary=(
                    ("history_message_count", str(len(turn.history))),
                    ("candidate_count", str(len(turn.candidates))),
                    ("risk_signal_count", str(len(turn.risk_signals))),
                ),
                evidence_refs=(f"message:{work.message_id}",),
            )
            outcome = self._agent.handle(
                turn,
                observer=_WorkspaceTraceObserver(
                    workspace=self._workspace,
                    run_id=run.id,
                    clock=self._clock,
                ),
            )
            response = self._workspace.complete_agent_run(
                _completion_from_outcome(
                    outcome,
                    run_id=run.id,
                    message_id=work.message_id,
                    completed_at=self._clock(),
                    existing=self._workspace.context_for_agent(work.conversation_id).requirements,
                )
            )
            return ProcessedTrialWork(
                work_item_id=work.id,
                run_id=run.id,
                status="completed",
                response_id=response.id,
            )
        except Exception as error:  # process boundary: persist only a compact safe code
            error_code = (
                f"inquiry_{error.code}"
                if isinstance(error, TrialCommandRejected)
                else "unexpected_agent_error"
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
            self._workspace.fail_agent_run(run.id, error_code=error_code, failed_at=self._clock())
            return ProcessedTrialWork(
                work_item_id=work.id,
                run_id=run.id,
                status="failed",
                response_id=None,
            )

    def _settle_pending_drawing_analyses(self) -> None:
        """Freeze finished drawing analyses and queue one idempotent follow-up run."""

        if self._drawing_analysis is None:
            return
        for message, task_id in self._workspace.pending_drawing_messages():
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
                self._note_settle_failure(message.id, "receipt_lookup_failed")
                continue
            if receipt is not None and receipt.status in {
                DrawingTaskStatus.QUEUED,
                DrawingTaskStatus.RUNNING,
            }:
                self._settle_failures.pop(message.id, None)
                continue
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
                    if self._note_settle_failure(message.id, "snapshot_build_failed") < (
                        _SETTLE_MAX_FAILURES
                    ):
                        continue
                    snapshots = ()
                else:
                    self._settle_failures.pop(message.id, None)
            else:
                # FAILED or vanished task: continue with a safe failed snapshot per
                # attachment so the follow-up Agent run can explain the failure.
                snapshots = ()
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
            try:
                self._workspace.settle_drawing_analyses(
                    message_id=message.id,
                    analyses=snapshots,
                    recorded_at=self._clock(),
                )
            except (KeyError, ValueError, TrialIdempotencyConflict):
                LOGGER.warning(
                    "Drawing snapshots could not be settled for message %s.",
                    message.id,
                    exc_info=True,
                )
                self._note_settle_failure(message.id, "snapshot_record_incomplete")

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
            price_negotiation_attempts=negotiation_attempts,
            inbound_policy=self._inbound_policy,
            drawing_analyses=drawing_analyses,
            drawing_processing=drawing_processing,
        )

    def _analyze_drawings(
        self,
        *,
        conversation_id: str,
        message_id: str,
        inquiry: InquiryView,
        run_id: str,
    ) -> tuple[DrawingAnalysisContext, ...]:
        conversation = self._workspace.view_conversation(conversation_id)
        message = next(item for item in conversation.messages if item.id == message_id)
        frozen = {
            item.attachment_id: item
            for item in self._workspace.drawing_analyses_for_message(message_id)
        }
        contexts: list[DrawingAnalysisContext] = []
        for attachment in message.attachments:
            result: DrawingAnalysisResult | None = None
            snapshot = frozen.get(attachment.id)
            if snapshot is not None:
                context = _drawing_context_from_snapshot(snapshot)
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
                    recorded_at=self._clock(),
                )
            contexts.append(context)
            self._record_worker_node(
                run_id,
                "drawing_analysis_completed",
                output_summary=(
                    ("attachment_id", attachment.id),
                    ("disposition", context.disposition),
                    ("fact_count", str(len(context.facts))),
                    (
                        "fact_kinds",
                        ",".join(fact.kind for fact in context.facts) or "none",
                    ),
                    ("blocker_count", str(len(context.blocker_codes))),
                    (
                        "blocker_codes",
                        ",".join(context.blocker_codes) or "none",
                    ),
                    (
                        "review_required",
                        str(context.requires_owner_review).lower(),
                    ),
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
                    tuple(fact.evidence_ref for fact in context.facts)
                    or (f"attachment:{attachment.id}:sha256:{attachment.sha256}",)
                ),
            )
        return tuple(contexts)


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
                expected_version=expected_version,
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
        del note  # The existing QuoteDraft contract intentionally has no free-text field.
        if not 1 <= valid_days <= 365:
            raise ValueError("valid_days must be between 1 and 365")
        inquiry = self._linked_inquiry(conversation_id)
        assessed = _applied(
            self._inquiries.execute(
                AssessRisk(inquiry_id=inquiry.id),
                actor=self._owner,
                command_id=f"{command_id}:risk",
                expected_version=expected_version,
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
                ),
                actor=self._owner,
                command_id=f"{command_id}:draft",
                expected_version=assessed.version,
            )
        )
        assert drafted.quote_draft is not None
        return _applied(
            self._inquiries.execute(
                SubmitQuoteDraft(
                    inquiry_id=inquiry.id,
                    quote_version=drafted.quote_draft.version,
                ),
                actor=self._owner,
                command_id=f"{command_id}:submit",
                expected_version=drafted.version,
            )
        )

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
        if (
            inquiry.status is not InquiryStatus.QUOTE_REVIEW_PENDING
            or owner_task_id != authoritative_owner_task_id(inquiry, "quote_review")
        ):
            raise KeyError(owner_task_id)
        if inquiry.quote_draft is None:
            raise TrialFlowError("quote draft is required")
        quote_version = inquiry.quote_draft.version
        reviewed = _applied(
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
        return _applied(
            self._inquiries.execute(
                presentation,
                actor=self._delivery,
                command_id=f"{command_id}:presentation",
                expected_version=reviewed.version,
            )
        )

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
            price_negotiation_attempts=replay_input.price_negotiation_attempts,
            inbound_policy=self._inbound_policy,
            drawing_analyses=tuple(
                _drawing_context_from_snapshot(item)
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
    price_negotiation_attempts: int,
    inbound_policy: InboundMessagePolicy,
    drawing_analyses: tuple[DrawingAnalysisContext, ...] = (),
    drawing_processing: bool = False,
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
    )


def _drawing_context_from_snapshot(
    snapshot: DrawingAnalysisSnapshot,
) -> DrawingAnalysisContext:
    facts: list[DrawingFactCandidate] = []
    for fact in snapshot.facts:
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
            )
        )
    return DrawingAnalysisContext(
        attachment_id=snapshot.attachment_id,
        attachment_sha256=snapshot.attachment_sha256,
        disposition=snapshot.disposition,
        facts=tuple(facts),
        blocker_codes=snapshot.blocker_codes,
        parser_version=snapshot.parser_version,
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
    guided = [
        reason.split(":", 1)[1]
        for reason in outcome.reason_codes
        if reason.startswith("guided_clarification:")
    ]
    priority = list(dict.fromkeys((*conflict_fields, *guided, *missing)))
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
    elif action is ConversationAction.NO_REPLY and not missing and not conflict_fields:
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
                evidence_ref=candidate.evidence_ref,
            )
            for candidate in candidates
        ),
        requested_fields=requested,
        guided_fields=guided_fields,
        completed_at=completed_at,
        customer_intent=TrialCustomerIntent(outcome.customer_intent.value),
    )


def _confirmed_requirement_set(
    conversation: TrialConversationView,
    *,
    selected: tuple[str, str] | None = None,
) -> tuple[RequirementSet, tuple[str, ...]]:
    values = {
        item.field: item.current_value
        for item in conversation.requirements
        if item.current_value_confirmed and item.current_value is not None
    }
    if selected is not None:
        field, value = selected
        values[field] = value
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
        ),
        missing,
    )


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
