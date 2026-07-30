"""Deep application facade for a local, observable RFQ text-channel trial."""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from hashlib import sha256
from math import isfinite
from threading import RLock
from typing import cast
from uuid import uuid4

from factory_rfq.domain.model import ArchivedAttachmentRef, InquiryView
from factory_rfq.drawing.fact_coordination import canonical_fact_value
from factory_rfq.drawing.model import DrawingFactKind
from factory_rfq.manufacturing.contracts import (
    ManualWorkItem,
    ManualWorkState,
    ManualWorkType,
    ManufacturingAnalysisSnapshot,
    manufacturing_analysis_from_payload,
    manufacturing_analysis_payload,
)
from factory_rfq.trial.contracts import (
    AcceptedDrawingReviewCandidate,
    AgentNode,
    AgentResponse,
    AgentRun,
    AgentRunSpec,
    AgentRunStatus,
    AgentRunView,
    AgentTrialContext,
    CandidateHistoryEntry,
    CandidateRequirement,
    CandidateRequirementInput,
    CompleteAgentRun,
    ConfirmCandidate,
    ConversationClosureReason,
    ConversationStatus,
    ConversationTurn,
    ConversationView,
    CustomerIntent,
    CustomerMessage,
    DrawingAnalysisRevision,
    DrawingAnalysisRevisionDraft,
    DrawingAnalysisRevisionVersions,
    DrawingAnalysisSnapshot,
    DrawingCustomerConfirmation,
    DrawingEvidenceSnapshot,
    DrawingFactSnapshot,
    DrawingPackageSnapshot,
    DrawingQuoteBasis,
    DrawingQuoteBasisValidation,
    DrawingQuoteSnapshot,
    DrawingReanalysisRequest,
    DrawingReviewCandidateSnapshot,
    DrawingReviewCarryForwardEvaluation,
    DrawingReviewCarryForwardStatus,
    DrawingReviewDecision,
    DrawingReviewDecisionAction,
    DrawingReviewDecisionInput,
    DrawingReviewItemSnapshot,
    DrawingReviewType,
    EvaluationVerdict,
    FrozenDrawingInput,
    InboundChannel,
    ManufacturingWorkResolution,
    MessageReceipt,
    MessageSafety,
    NodeObservation,
    NodeStatus,
    OwnerTask,
    OwnerTaskKind,
    OwnerTaskStatus,
    PreparedAgentCompletion,
    ReceiveCustomerMessage,
    ReplayInput,
    ReplayReport,
    ReplayRunner,
    RequestDrawingReanalysis,
    ResolveManufacturingWork,
    ResponseEvaluation,
    ResponseEvaluationInput,
    ResponseOrigin,
    SendOwnerReply,
    SettleDrawingReanalysis,
    SettleInitialDrawingAnalysis,
    StoredTrialEvent,
    TrialAgentAction,
    TrialEventStore,
    WorkerHeartbeat,
    WorkItem,
    WorkStatus,
    WorkTrigger,
    manufacturing_question_key_from_request_field,
    validate_sent_manufacturing_question_keys,
)
from factory_rfq.trial.drawing_review_policy import (
    DrawingQuoteGate,
    DrawingReviewCarryForwardDisposition,
    DrawingReviewState,
    contextual_unit_confirmations,
    drawing_field_affects_quote,
    drawing_quote_basis_matches,
    drawing_review_accepts_candidates,
    drawing_review_items,
    evaluate_drawing_quote_snapshot,
    plan_drawing_review_carry_forward,
    resolve_drawing_reviews,
)
from factory_rfq.trial.inquiry_case import authoritative_inquiry_input_fingerprint
from factory_rfq.trial.owner_reply_policy import OwnerReplyPolicy


class TrialConcurrencyError(RuntimeError):
    """Raised when concurrent local writers cannot commit after bounded retries."""


class TrialIdempotencyConflict(RuntimeError):
    """Raised when one persistent command id is reused with different content."""


class TrialQuoteBasisMissing(RuntimeError):
    """Raised when a quote reached review without a frozen drawing basis."""


class TrialQuoteBasisStale(RuntimeError):
    """Raised when current drawing facts no longer match a quote's frozen basis."""


class TrialDrawingAnalysisRevisionStale(RuntimeError):
    """Raised when an owner or worker writes against an inactive drawing revision."""


class TrialDrawingInputStale(TrialDrawingAnalysisRevisionStale):
    """Raised when a run's frozen drawing revision or owner decisions changed."""


class TrialWorkSuperseded(RuntimeError):
    """Raised when a newer customer message makes a drawing follow-up redundant."""


_DRAWING_REVIEW_MANUAL_QUOTE_REASON = (
    "drawing_review_unable_requires_manual_quote"
)
@dataclass(frozen=True, slots=True)
class DrawingEvidenceSource:
    """One immutable revision-owned evidence item and its archived source file."""

    message_id: str
    analysis_revision_id: str
    attachment: ArchivedAttachmentRef
    evidence: DrawingEvidenceSnapshot


def _drawing_page_map_evidence(
    revision: DrawingAnalysisRevision,
    evidence_ref: str,
) -> DrawingEvidenceSnapshot | None:
    """Resolve a revision-owned whole-page or region reference without a fact."""

    parts = evidence_ref.split(":")
    if (
        len(parts) not in {4, 6}
        or parts[0] != "drawing"
        or parts[2] != "page"
        or not parts[3].isascii()
        or not parts[3].isdigit()
        or (len(parts) == 6 and parts[4] != "region")
    ):
        return None
    page = int(parts[3])
    if page < 1:
        return None
    matches = tuple(
        analysis
        for analysis in revision.analyses
        if analysis.attachment_sha256 == parts[1]
        and analysis.pages_processed >= page
    )
    if len(matches) != 1:
        return None
    analysis = matches[0]
    normalized_bbox: tuple[float, float, float, float] | None = None
    kind = "drawing_page_map"
    excerpt = f"第 {page} 页整页分区图"
    if len(parts) == 6:
        raw_bbox = parts[5].split(",")
        if len(raw_bbox) != 4:
            return None
        try:
            values = tuple(float(item) for item in raw_bbox)
        except ValueError:
            return None
        if (
            len(values) != 4
            or not all(isfinite(item) and 0 <= item <= 1 for item in values)
            or values[2] <= 0
            or values[3] <= 0
            or values[0] + values[2] > 1
            or values[1] + values[3] > 1
        ):
            return None
        normalized_bbox = values
        kind = "vision_region"
        excerpt = f"第 {page} 页 M2 区域子块"
    return DrawingEvidenceSnapshot(
        attachment_id=analysis.attachment_id,
        attachment_sha256=analysis.attachment_sha256,
        ref=evidence_ref,
        page=page,
        kind=kind,
        excerpt=excerpt,
        normalized_bbox=normalized_bbox,
    )


@dataclass(slots=True)
class _Conversation:
    id: str
    customer_ref: str
    opened_at: datetime
    reopened_from: str | None
    channel: InboundChannel = InboundChannel.INTERNAL_TRIAL
    inquiry_id: str | None = None
    status: ConversationStatus = ConversationStatus.OPEN
    closure_reason: ConversationClosureReason | None = None
    message_ids: list[str] = field(default_factory=list)
    response_ids: list[str] = field(default_factory=list)
    guided_fields: set[str] = field(default_factory=set)
    sent_manufacturing_question_keys: set[str] = field(default_factory=set)
    owner_task_ids: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class _CandidateRecord:
    entry: CandidateHistoryEntry
    ordinal: int


@dataclass(slots=True)
class _State:
    revision: int = 0
    conversations: dict[str, _Conversation] = field(default_factory=dict)
    current_conversation_by_customer: dict[str, str] = field(default_factory=dict)
    messages: dict[str, CustomerMessage] = field(default_factory=dict)
    message_id_by_source: dict[str, str] = field(default_factory=dict)
    work_items: dict[str, WorkItem] = field(default_factory=dict)
    work_id_by_message: dict[str, str] = field(default_factory=dict)
    drawing_followup_work_id_by_message: dict[str, str] = field(default_factory=dict)
    runs: dict[str, AgentRun] = field(default_factory=dict)
    run_ids_in_order: list[str] = field(default_factory=list)
    nodes_by_run: dict[str, list[AgentNode]] = field(default_factory=dict)
    responses: dict[str, AgentResponse] = field(default_factory=dict)
    response_ordinal_by_id: dict[str, int] = field(default_factory=dict)
    response_ids_by_message: dict[str, list[str]] = field(default_factory=dict)
    candidate_records: dict[str, dict[str, list[_CandidateRecord]]] = field(default_factory=dict)
    confirmed_candidate_by_field: dict[tuple[str, str], tuple[str, int]] = field(
        default_factory=dict
    )
    evaluations: dict[str, ResponseEvaluation] = field(default_factory=dict)
    evaluation_ids_in_order: list[str] = field(default_factory=list)
    evaluation_id_by_command: dict[str, str] = field(default_factory=dict)
    owner_tasks: dict[str, OwnerTask] = field(default_factory=dict)
    worker_heartbeats: dict[str, WorkerHeartbeat] = field(default_factory=dict)
    drawing_analyses_by_message: dict[
        str, dict[str, DrawingAnalysisSnapshot]
    ] = field(default_factory=dict)
    drawing_analysis_revisions: dict[str, DrawingAnalysisRevision] = field(
        default_factory=dict
    )
    drawing_analysis_revision_ids_by_message: dict[str, list[str]] = field(
        default_factory=dict
    )
    drawing_analysis_revision_id_by_command: dict[str, str] = field(
        default_factory=dict
    )
    drawing_reanalysis_followup_work_id_by_revision: dict[str, str] = field(
        default_factory=dict
    )
    drawing_reanalysis_requests: dict[str, DrawingReanalysisRequest] = field(
        default_factory=dict
    )
    drawing_reanalysis_request_id_by_command: dict[str, str] = field(
        default_factory=dict
    )
    pending_drawing_reanalysis_request_id_by_message: dict[str, str] = field(
        default_factory=dict
    )
    drawing_review_carry_forwards: dict[
        str, DrawingReviewCarryForwardEvaluation
    ] = field(default_factory=dict)
    drawing_review_carry_forward_ids_by_revision: dict[str, list[str]] = field(
        default_factory=dict
    )
    drawing_review_decisions: dict[str, DrawingReviewDecision] = field(
        default_factory=dict
    )
    drawing_review_decision_ids_by_item: dict[tuple[str, str], list[str]] = field(
        default_factory=dict
    )
    drawing_review_decision_id_by_command: dict[str, str] = field(
        default_factory=dict
    )
    drawing_review_decision_ordinal_by_id: dict[str, int] = field(
        default_factory=dict
    )
    frozen_drawing_input_by_run: dict[str, FrozenDrawingInput] = field(
        default_factory=dict
    )
    drawing_quote_bases: dict[tuple[str, int], DrawingQuoteBasis] = field(
        default_factory=dict
    )
    drawing_quote_basis_id_by_command: dict[str, str] = field(default_factory=dict)
    drawing_quote_basis_validations: dict[str, DrawingQuoteBasisValidation] = field(
        default_factory=dict
    )
    drawing_quote_basis_validation_ids_by_quote: dict[
        tuple[str, int], list[str]
    ] = field(default_factory=dict)
    drawing_quote_basis_validation_id_by_command: dict[str, str] = field(
        default_factory=dict
    )
    manufacturing_analyses: dict[str, ManufacturingAnalysisSnapshot] = field(
        default_factory=dict
    )
    manufacturing_analysis_ids_by_conversation: dict[str, list[str]] = field(
        default_factory=dict
    )
    manufacturing_refresh_work_id_by_command: dict[str, str] = field(
        default_factory=dict
    )
    manufacturing_work_resolutions: dict[str, ManufacturingWorkResolution] = field(
        default_factory=dict
    )
    manufacturing_work_resolution_ids_by_analysis: dict[str, list[str]] = field(
        default_factory=dict
    )
    manufacturing_work_resolution_id_by_command: dict[str, str] = field(
        default_factory=dict
    )
    prepared_agent_completions: dict[str, PreparedAgentCompletion] = field(
        default_factory=dict
    )
    prepared_agent_completion_id_by_run: dict[str, str] = field(
        default_factory=dict
    )
    settled_primary_graph_recovery_ids: set[str] = field(default_factory=set)
    owner_reply_response_id_by_command: dict[str, str] = field(default_factory=dict)

    def snapshot(self) -> _State:
        """Container-level copy; values are frozen contracts safe to share."""
        return _State(
            revision=self.revision,
            conversations={
                key: replace(
                    value,
                    message_ids=list(value.message_ids),
                    response_ids=list(value.response_ids),
                    guided_fields=set(value.guided_fields),
                    sent_manufacturing_question_keys=set(
                        value.sent_manufacturing_question_keys
                    ),
                    owner_task_ids=list(value.owner_task_ids),
                )
                for key, value in self.conversations.items()
            },
            current_conversation_by_customer=dict(self.current_conversation_by_customer),
            messages=dict(self.messages),
            message_id_by_source=dict(self.message_id_by_source),
            work_items=dict(self.work_items),
            work_id_by_message=dict(self.work_id_by_message),
            drawing_followup_work_id_by_message=dict(
                self.drawing_followup_work_id_by_message
            ),
            runs=dict(self.runs),
            run_ids_in_order=list(self.run_ids_in_order),
            nodes_by_run={key: list(value) for key, value in self.nodes_by_run.items()},
            responses=dict(self.responses),
            response_ordinal_by_id=dict(self.response_ordinal_by_id),
            response_ids_by_message={
                key: list(value) for key, value in self.response_ids_by_message.items()
            },
            candidate_records={
                key: {field: list(records) for field, records in value.items()}
                for key, value in self.candidate_records.items()
            },
            confirmed_candidate_by_field=dict(self.confirmed_candidate_by_field),
            evaluations=dict(self.evaluations),
            evaluation_ids_in_order=list(self.evaluation_ids_in_order),
            evaluation_id_by_command=dict(self.evaluation_id_by_command),
            owner_tasks=dict(self.owner_tasks),
            worker_heartbeats=dict(self.worker_heartbeats),
            drawing_analyses_by_message={
                key: dict(value) for key, value in self.drawing_analyses_by_message.items()
            },
            drawing_analysis_revisions=dict(self.drawing_analysis_revisions),
            drawing_analysis_revision_ids_by_message={
                key: list(value)
                for key, value in self.drawing_analysis_revision_ids_by_message.items()
            },
            drawing_analysis_revision_id_by_command=dict(
                self.drawing_analysis_revision_id_by_command
            ),
            drawing_reanalysis_followup_work_id_by_revision=dict(
                self.drawing_reanalysis_followup_work_id_by_revision
            ),
            drawing_reanalysis_requests=dict(self.drawing_reanalysis_requests),
            drawing_reanalysis_request_id_by_command=dict(
                self.drawing_reanalysis_request_id_by_command
            ),
            pending_drawing_reanalysis_request_id_by_message=dict(
                self.pending_drawing_reanalysis_request_id_by_message
            ),
            drawing_review_carry_forwards=dict(self.drawing_review_carry_forwards),
            drawing_review_carry_forward_ids_by_revision={
                key: list(value)
                for key, value in self.drawing_review_carry_forward_ids_by_revision.items()
            },
            drawing_review_decisions=dict(self.drawing_review_decisions),
            drawing_review_decision_ids_by_item={
                key: list(value)
                for key, value in self.drawing_review_decision_ids_by_item.items()
            },
            drawing_review_decision_id_by_command=dict(
                self.drawing_review_decision_id_by_command
            ),
            drawing_review_decision_ordinal_by_id=dict(
                self.drawing_review_decision_ordinal_by_id
            ),
            frozen_drawing_input_by_run=dict(self.frozen_drawing_input_by_run),
            drawing_quote_bases=dict(self.drawing_quote_bases),
            drawing_quote_basis_id_by_command=dict(
                self.drawing_quote_basis_id_by_command
            ),
            drawing_quote_basis_validations=dict(self.drawing_quote_basis_validations),
            drawing_quote_basis_validation_ids_by_quote={
                key: list(value)
                for key, value in self.drawing_quote_basis_validation_ids_by_quote.items()
            },
            drawing_quote_basis_validation_id_by_command=dict(
                self.drawing_quote_basis_validation_id_by_command
            ),
            manufacturing_analyses=dict(self.manufacturing_analyses),
            manufacturing_analysis_ids_by_conversation={
                key: list(value)
                for key, value in self.manufacturing_analysis_ids_by_conversation.items()
            },
            manufacturing_refresh_work_id_by_command=dict(
                self.manufacturing_refresh_work_id_by_command
            ),
            manufacturing_work_resolutions=dict(
                self.manufacturing_work_resolutions
            ),
            manufacturing_work_resolution_ids_by_analysis={
                key: list(value)
                for key, value in (
                    self.manufacturing_work_resolution_ids_by_analysis.items()
                )
            },
            manufacturing_work_resolution_id_by_command=dict(
                self.manufacturing_work_resolution_id_by_command
            ),
            prepared_agent_completions=dict(self.prepared_agent_completions),
            prepared_agent_completion_id_by_run=dict(
                self.prepared_agent_completion_id_by_run
            ),
            settled_primary_graph_recovery_ids=set(
                self.settled_primary_graph_recovery_ids
            ),
            owner_reply_response_id_by_command=dict(
                self.owner_reply_response_id_by_command
            ),
        )


_WORK_CLAIM_PRIORITY = {
    WorkTrigger.CUSTOMER_MESSAGE: 0,
    WorkTrigger.DRAWING_ANALYSIS_COMPLETED: 1,
    WorkTrigger.MANUFACTURING_INPUT_CHANGED: 2,
}


def _work_claim_order(item: WorkItem) -> tuple[int, datetime, str]:
    # Customer turns always preempt maintenance work; reanalysis and refreshes
    # drain whenever no customer is waiting.
    return (
        _WORK_CLAIM_PRIORITY.get(item.trigger, len(_WORK_CLAIM_PRIORITY)),
        item.created_at,
        item.id,
    )


class TrialWorkspace:
    """Runs the observable Demo queue without touching authoritative inquiry state.

    Every mutation is one or more append-only events.  The facade rebuilds state
    before each command so an API process and one Worker process can share the same
    local JSONL adapter.  CAS appends prevent two workers from claiming one item.
    """

    def __init__(
        self,
        *,
        event_store: TrialEventStore,
        id_factory: Callable[[], str] | None = None,
        spam_repeat_limit: int = 3,
        spam_window: timedelta = timedelta(seconds=60),
    ) -> None:
        if spam_repeat_limit < 2:
            raise ValueError("spam_repeat_limit must be at least two")
        if spam_window <= timedelta(0):
            raise ValueError("spam_window must be positive")
        self._event_store = event_store
        self._new_id = id_factory or (lambda: str(uuid4()))
        self._spam_repeat_limit = spam_repeat_limit
        self._spam_window = spam_window
        self._state_lock = RLock()
        self._cached_state: _State | None = None

    def record_worker_heartbeat(
        self,
        *,
        worker_id: str,
        observed_at: datetime,
    ) -> WorkerHeartbeat:
        heartbeat = WorkerHeartbeat(worker_id=worker_id, observed_at=observed_at)
        for _ in range(20):
            state = self._load()
            if self._commit(
                state,
                (_event("worker_heartbeat", observed_at, {"worker_id": worker_id}),),
            ):
                return heartbeat
        raise TrialConcurrencyError("Could not record Worker heartbeat after 20 retries.")

    def latest_worker_heartbeat(self) -> WorkerHeartbeat | None:
        state = self._load()
        return max(
            state.worker_heartbeats.values(),
            key=lambda item: item.observed_at,
            default=None,
        )

    def receive_customer_message(self, command: ReceiveCustomerMessage) -> MessageReceipt:
        initial_revision_draft = _drawing_revision_draft_for_receive(command)
        for _ in range(20):
            state = self._load()
            duplicate = self._receipt_for_source(state, command.source_message_id)
            if duplicate is not None:
                original = state.messages[duplicate.message_id]
                original_conversation = state.conversations[original.conversation_id]
                original_revisions = _drawing_analysis_revisions(state, original.id)
                original_analyses = (
                    original_revisions[0].analyses
                    if original_revisions
                    else tuple(
                        state.drawing_analyses_by_message.get(original.id, {}).get(
                            attachment.id
                        )
                        for attachment in original.attachments
                        if attachment.id
                        in state.drawing_analyses_by_message.get(original.id, {})
                    )
                )
                if (
                    original.redacted_text != command.redacted_text
                    or original_conversation.customer_ref != command.customer_ref
                    or original.attachments != command.attachments
                    or (
                        initial_revision_draft is not None
                        and original_analyses != initial_revision_draft.analyses
                    )
                    or (
                        initial_revision_draft is not None
                        and bool(original_revisions)
                        and not original_revisions[0].command_id.startswith(
                            "legacy-drawing-analysis:"
                        )
                        and not _drawing_revision_matches_draft(
                            original_revisions[0],
                            initial_revision_draft,
                        )
                    )
                    or original_conversation.channel is not command.channel
                ):
                    raise TrialIdempotencyConflict(
                        "source_message_id was already used with different content"
                    )
                return duplicate

            existing_id = state.current_conversation_by_customer.get(command.customer_ref)
            existing = state.conversations.get(existing_id) if existing_id else None
            reopen_from: str | None = None
            events: list[StoredTrialEvent] = []
            conversation: _Conversation

            if existing is None:
                conversation = self._new_conversation(command, reopened_from=None)
                events.append(self._conversation_opened_event(conversation))
            elif existing.status is ConversationStatus.CLOSED:
                if command.safety is MessageSafety.ABUSIVE:
                    conversation = existing
                else:
                    reopen_from = existing.id
                    conversation = self._new_conversation(command, reopened_from=reopen_from)
                    events.append(self._conversation_opened_event(conversation))
            else:
                conversation = existing

            is_spam = (
                conversation.status is ConversationStatus.OPEN
                and command.safety is MessageSafety.NORMAL
                and self._is_spam(state, conversation, command)
            )
            close_reason: ConversationClosureReason | None = None
            if command.safety is MessageSafety.ABUSIVE:
                close_reason = ConversationClosureReason.ABUSE
            elif is_spam:
                close_reason = ConversationClosureReason.SPAM
            elif conversation.status is ConversationStatus.CLOSED:
                close_reason = conversation.closure_reason

            accepted = close_reason is None
            message_id = self._new_id()
            events.append(
                _event(
                    "message_received",
                    command.received_at,
                    {
                        "id": message_id,
                        "conversation_id": conversation.id,
                        "source_message_id": command.source_message_id,
                        "redacted_text": command.redacted_text,
                        "accepted": accepted,
                        "attachments": [
                            {
                                "id": attachment.id,
                                "filename": attachment.filename,
                                "media_type": attachment.media_type,
                                "size_bytes": attachment.size_bytes,
                                "sha256": attachment.sha256,
                                "storage_key": attachment.storage_key,
                            }
                            for attachment in command.attachments
                        ],
                        "pending_drawing_analysis_task_id": (
                            command.pending_drawing_analysis_task_id
                        ),
                    },
                )
            )
            if initial_revision_draft is not None:
                events.append(
                    _drawing_analysis_revision_event(
                        DrawingAnalysisRevision(
                            id=self._new_id(),
                            command_id=(
                                "receive-initial-drawing-analysis:"
                                f"{command.source_message_id}"
                            ),
                            message_id=message_id,
                            version=1,
                            analyses=initial_revision_draft.analyses,
                            versions=initial_revision_draft.versions,
                            recorded_at=initial_revision_draft.recorded_at,
                            source_task_id=initial_revision_draft.source_task_id,
                            source_report_id=initial_revision_draft.source_report_id,
                            supersedes_revision_id=None,
                        )
                    )
                )
            work_item_id: str | None = None
            if accepted:
                if command.attachments:
                    for prior_message_id in conversation.message_ids:
                        prior_message = state.messages[prior_message_id]
                        drawing_content_changed = _drawing_content_changed(
                            prior_message.attachments,
                            command.attachments,
                        )
                        prior_task_id = (
                            prior_message.pending_drawing_analysis_task_id
                        )
                        recorded = state.drawing_analyses_by_message.get(
                            prior_message.id,
                            {},
                        )
                        if (
                            drawing_content_changed
                            and prior_task_id is not None
                            and not all(
                                attachment.id in recorded
                                for attachment in prior_message.attachments
                            )
                        ):
                            events.append(
                                _drawing_analysis_cancelled_event(
                                    message_id=prior_message.id,
                                    source_task_id=prior_task_id,
                                    superseded_by_message_id=message_id,
                                    cancelled_at=command.received_at,
                                )
                            )
                        request_id = (
                            state.pending_drawing_reanalysis_request_id_by_message.get(
                                prior_message.id
                            )
                        )
                        if drawing_content_changed and request_id is not None:
                            events.append(
                                _drawing_reanalysis_cancelled_event(
                                    request=state.drawing_reanalysis_requests[
                                        request_id
                                    ],
                                    superseded_by_message_id=message_id,
                                    cancelled_at=command.received_at,
                                )
                            )
                pending_fusion_revision_ids: list[str] = []
                for work in state.work_items.values():
                    if (
                        work.conversation_id == conversation.id
                        and work.trigger
                        in {
                            WorkTrigger.DRAWING_ANALYSIS_COMPLETED,
                            WorkTrigger.MANUFACTURING_INPUT_CHANGED,
                        }
                        and work.status is WorkStatus.PENDING
                    ):
                        events.append(
                            _event(
                                "work_cancelled",
                                command.received_at,
                                {"work_item_id": work.id},
                            )
                        )
                        if (
                            work.trigger is WorkTrigger.DRAWING_ANALYSIS_COMPLETED
                            and work.analysis_revision_id is not None
                        ):
                            pending_fusion_revision_ids.append(work.analysis_revision_id)
                work_item_id = self._new_id()
                fusion_revision_id = (
                    pending_fusion_revision_ids[-1]
                    if pending_fusion_revision_ids and not command.attachments
                    else None
                )
                events.append(
                    _event(
                        "work_queued",
                        command.received_at,
                        {
                            "id": work_item_id,
                            "conversation_id": conversation.id,
                            "message_id": message_id,
                            "trigger": (
                                WorkTrigger.DRAWING_ANALYSIS_COMPLETED.value
                                if fusion_revision_id is not None
                                else WorkTrigger.CUSTOMER_MESSAGE.value
                            ),
                            "analysis_revision_id": fusion_revision_id,
                        },
                    )
                )
            elif conversation.status is ConversationStatus.OPEN and close_reason is not None:
                events.append(
                    _event(
                        "conversation_closed",
                        command.received_at,
                        {"conversation_id": conversation.id, "reason": close_reason.value},
                    )
                )
                for work in state.work_items.values():
                    if work.conversation_id == conversation.id and work.status in {
                        WorkStatus.PENDING,
                        WorkStatus.CLAIMED,
                    }:
                        events.append(
                            _event(
                                "work_cancelled",
                                command.received_at,
                                {"work_item_id": work.id},
                            )
                        )

            if self._commit(state, tuple(events)):
                return MessageReceipt(
                    conversation_id=conversation.id,
                    message_id=message_id,
                    work_item_id=work_item_id,
                    accepted_for_processing=accepted,
                    closed_reason=close_reason.value if close_reason else None,
                    reopened_from_conversation_id=reopen_from,
                )
        raise TrialConcurrencyError("Could not receive a customer message after 20 retries.")

    def cancel_initial_drawing_analysis_if_stale(
        self,
        *,
        message_id: str,
        source_task_id: str,
        cancelled_at: datetime,
    ) -> bool:
        """Append a terminal cancellation when an unfinished V1 is inactive."""

        if not message_id.strip() or not source_task_id.strip():
            raise ValueError("drawing analysis cancellation identity must not be empty")
        _require_aware("cancelled_at", cancelled_at)
        for _ in range(20):
            state = self._load()
            message = state.messages.get(message_id)
            if message is None:
                raise KeyError(message_id)
            pending_task_id = message.pending_drawing_analysis_task_id
            if pending_task_id is None:
                return False
            if pending_task_id != source_task_id:
                raise TrialIdempotencyConflict(
                    "drawing analysis cancellation task identity changed"
                )
            conversation = state.conversations[message.conversation_id]
            superseding_message_id = _superseding_drawing_message_id(
                state,
                conversation,
                message.id,
            )
            if superseding_message_id is None:
                return False
            event = _drawing_analysis_cancelled_event(
                message_id=message.id,
                source_task_id=source_task_id,
                superseded_by_message_id=superseding_message_id,
                cancelled_at=cancelled_at,
            )
            if self._commit(state, (event,)):
                return True
        raise TrialConcurrencyError(
            "Could not cancel stale initial drawing analysis after 20 retries."
        )

    def cancel_drawing_reanalysis_if_stale(
        self,
        *,
        request_id: str,
        cancelled_at: datetime,
    ) -> bool:
        """Append a terminal cancellation when a registered V2+ task is inactive."""

        if not request_id.strip():
            raise ValueError("drawing reanalysis cancellation identity must not be empty")
        _require_aware("cancelled_at", cancelled_at)
        for _ in range(20):
            state = self._load()
            request = state.drawing_reanalysis_requests.get(request_id)
            if request is None:
                raise KeyError(request_id)
            pending_request_id = (
                state.pending_drawing_reanalysis_request_id_by_message.get(
                    request.message_id
                )
            )
            if pending_request_id is None:
                return False
            if pending_request_id != request.id:
                raise TrialIdempotencyConflict(
                    "drawing reanalysis cancellation request identity changed"
                )
            message = state.messages[request.message_id]
            conversation = state.conversations[message.conversation_id]
            superseding_message_id = _superseding_drawing_message_id(
                state,
                conversation,
                message.id,
            )
            active_revision = _active_drawing_analysis_revision(
                state,
                request.message_id,
            )
            if (
                superseding_message_id is None
                and active_revision is not None
                and active_revision.id == request.base_revision_id
            ):
                return False
            event = _drawing_reanalysis_cancelled_event(
                request=request,
                superseded_by_message_id=(
                    superseding_message_id or request.message_id
                ),
                cancelled_at=cancelled_at,
            )
            if self._commit(state, (event,)):
                return True
        raise TrialConcurrencyError(
            "Could not cancel stale drawing reanalysis after 20 retries."
        )

    def link_inquiry(self, conversation_id: str, inquiry_id: str) -> ConversationView:
        if not inquiry_id.strip():
            raise ValueError("inquiry_id must not be empty")
        for _ in range(20):
            state = self._load()
            conversation = self._conversation(state, conversation_id)
            if conversation.inquiry_id == inquiry_id:
                return self._conversation_view(state, conversation)
            if conversation.inquiry_id is not None:
                raise ValueError("a trial conversation cannot be rebound to another inquiry")
            event = _event(
                "inquiry_linked",
                conversation.opened_at,
                {"conversation_id": conversation_id, "inquiry_id": inquiry_id},
            )
            if self._commit(state, (event,)):
                return self.view_conversation(conversation_id)
        raise TrialConcurrencyError("Could not link the inquiry after 20 retries.")

    def record_drawing_analysis(
        self,
        *,
        message_id: str,
        analysis: DrawingAnalysisSnapshot,
        versions: DrawingAnalysisRevisionVersions,
        recorded_at: datetime,
        source_task_id: str | None = None,
        source_report_id: str | None = None,
    ) -> DrawingAnalysisSnapshot:
        """Stage a partial package or persist a complete explicit inline V1."""

        _require_aware("recorded_at", recorded_at)
        for name, value in (
            ("source_task_id", source_task_id),
            ("source_report_id", source_report_id),
        ):
            if value is not None and not value.strip():
                raise ValueError(f"drawing analysis {name} must not be empty")
        for _ in range(20):
            state = self._load()
            message = state.messages.get(message_id)
            if message is None:
                raise KeyError(message_id)
            attachment = next(
                (item for item in message.attachments if item.id == analysis.attachment_id),
                None,
            )
            if attachment is None or attachment.sha256 != analysis.attachment_sha256:
                raise ValueError("drawing analysis must match an attachment on its message")
            revisions = _drawing_analysis_revisions(state, message_id)
            initial_by_attachment = (
                {
                    item.attachment_id: item
                    for item in revisions[0].analyses
                }
                if revisions
                else state.drawing_analyses_by_message.get(message_id, {})
            )
            existing = initial_by_attachment.get(analysis.attachment_id)
            if existing is not None:
                if existing == analysis:
                    return existing
                raise TrialIdempotencyConflict(
                    "a frozen drawing analysis cannot be replaced with different content"
                )
            prospective = {**initial_by_attachment, analysis.attachment_id: analysis}
            if len(prospective) == len(message.attachments):
                ordered = tuple(
                    prospective[item.id] for item in message.attachments
                )
                revision = DrawingAnalysisRevision(
                    id=self._new_id(),
                    command_id=f"record-initial-drawing-analysis:{message_id}",
                    message_id=message_id,
                    version=1,
                    analyses=ordered,
                    versions=versions,
                    recorded_at=recorded_at,
                    source_task_id=source_task_id,
                    source_report_id=source_report_id,
                    supersedes_revision_id=None,
                )
                events = (_drawing_analysis_revision_event(revision),)
            else:
                events = (
                    _drawing_analysis_event(
                        message_id=message_id,
                        analysis=analysis,
                        recorded_at=recorded_at,
                    ),
                )
            if self._commit(state, events):
                return analysis
        raise TrialConcurrencyError("Could not record drawing analysis after 20 retries.")

    def settle_drawing_analyses(
        self,
        command: SettleInitialDrawingAnalysis,
    ) -> WorkItem:
        """Persist a complete explicit V1 and queue its revision-bound follow-up."""

        for _ in range(20):
            state = self._load()
            message = state.messages.get(command.message_id)
            if message is None:
                raise KeyError(command.message_id)
            if message.pending_drawing_analysis_task_id is None:
                conversation = state.conversations[message.conversation_id]
                if (
                    _superseding_drawing_message_id(
                        state,
                        conversation,
                        message.id,
                    )
                    is not None
                ):
                    raise TrialDrawingAnalysisRevisionStale(
                        "initial drawing analysis requires the active drawing message"
                    )
                raise ValueError("only a pending drawing message can be settled")
            if (
                command.revision.source_task_id
                != message.pending_drawing_analysis_task_id
            ):
                raise ValueError(
                    "initial drawing analysis must preserve its pending task identity"
                )
            attachments = {item.id: item for item in message.attachments}
            by_attachment = {
                item.attachment_id: item for item in command.revision.analyses
            }
            if set(by_attachment) != set(attachments):
                raise ValueError("settled analyses must cover every message attachment once")
            if any(
                attachments[attachment_id].sha256 != analysis.attachment_sha256
                for attachment_id, analysis in by_attachment.items()
            ):
                raise ValueError("settled drawing analyses must match attachment hashes")
            ordered_incoming = tuple(
                by_attachment[attachment.id] for attachment in message.attachments
            )

            existing_revision_id = state.drawing_analysis_revision_id_by_command.get(
                command.command_id
            )
            if existing_revision_id is not None:
                existing_revision = state.drawing_analysis_revisions[
                    existing_revision_id
                ]
                if not _same_initial_drawing_analysis(existing_revision, command):
                    raise TrialIdempotencyConflict(
                        "initial drawing analysis command id was reused with different content"
                    )
                work_id = state.drawing_followup_work_id_by_message.get(message.id)
                if work_id is None:
                    work_id = state.drawing_reanalysis_followup_work_id_by_revision.get(
                        existing_revision.id
                    )
                if work_id is None:
                    raise ValueError("initial drawing analysis has no follow-up work")
                return state.work_items[work_id]

            conversation = state.conversations[message.conversation_id]
            if (
                _superseding_drawing_message_id(
                    state,
                    conversation,
                    message.id,
                )
                is not None
            ):
                raise TrialDrawingAnalysisRevisionStale(
                    "initial drawing analysis requires the active drawing message"
                )
            revisions = _drawing_analysis_revisions(state, message.id)
            initial_analyses = revisions[0].analyses if revisions else ()
            initial_by_attachment = (
                {item.attachment_id: item for item in initial_analyses}
                if revisions
                else state.drawing_analyses_by_message.get(message.id, {})
            )
            existing_work_id = state.drawing_followup_work_id_by_message.get(message.id)
            if existing_work_id is not None:
                if initial_analyses != ordered_incoming:
                    raise TrialIdempotencyConflict(
                        "a frozen drawing analysis cannot be replaced with different content"
                    )
                return state.work_items[existing_work_id]
            if state.drawing_analysis_revision_ids_by_message.get(message.id):
                raise TrialIdempotencyConflict(
                    "an initial drawing analysis revision already exists"
                )

            recorded = initial_by_attachment
            for attachment_id, existing in recorded.items():
                incoming = by_attachment.get(attachment_id)
                if incoming is None or incoming != existing:
                    raise TrialIdempotencyConflict(
                        "a frozen drawing analysis cannot be replaced with different content"
                    )
            revision = DrawingAnalysisRevision(
                id=self._new_id(),
                command_id=command.command_id,
                message_id=message.id,
                version=1,
                analyses=ordered_incoming,
                versions=command.revision.versions,
                recorded_at=command.revision.recorded_at,
                source_task_id=command.revision.source_task_id,
                source_report_id=command.revision.source_report_id,
                supersedes_revision_id=None,
            )
            work_item_id = self._new_id()
            target_message_id = _latest_fusion_message_id(
                state,
                conversation,
                message.id,
            )
            events = (
                _drawing_analysis_revision_event(revision),
                _event(
                    "work_queued",
                    command.revision.recorded_at,
                    {
                        "id": work_item_id,
                        "conversation_id": message.conversation_id,
                        "message_id": target_message_id,
                        "trigger": WorkTrigger.DRAWING_ANALYSIS_COMPLETED.value,
                        "analysis_revision_id": revision.id,
                    },
                ),
            )
            if self._commit(state, events):
                return WorkItem(
                    id=work_item_id,
                    conversation_id=message.conversation_id,
                    message_id=target_message_id,
                    status=WorkStatus.PENDING,
                    created_at=command.revision.recorded_at,
                    trigger=WorkTrigger.DRAWING_ANALYSIS_COMPLETED,
                    analysis_revision_id=revision.id,
                )
        raise TrialConcurrencyError("Could not settle drawing analyses after 20 retries.")

    def drawing_analyses_for_message(
        self,
        message_id: str,
        *,
        analysis_revision_id: str | None = None,
    ) -> tuple[DrawingAnalysisSnapshot, ...]:
        state = self._load()
        message = state.messages.get(message_id)
        if message is None:
            raise KeyError(message_id)
        if analysis_revision_id is not None:
            return _drawing_analysis_revision_by_id(
                state,
                message_id,
                analysis_revision_id,
            ).analyses
        by_attachment = state.drawing_analyses_by_message.get(message_id, {})
        return tuple(
            by_attachment[attachment.id]
            for attachment in message.attachments
            if attachment.id in by_attachment
        )

    def drawing_package_snapshot(
        self,
        message_id: str,
        *,
        analysis_revision_id: str | None = None,
        include_history: bool = False,
    ) -> DrawingPackageSnapshot:
        """Read analyses, decisions and revision identity from one state load."""

        state = self._load()
        if message_id not in state.messages:
            raise KeyError(message_id)
        return _drawing_package_snapshot_from_state(
            state,
            message_id,
            analysis_revision_id=analysis_revision_id,
            include_history=include_history,
        )

    def drawing_evidence_source(
        self,
        message_id: str,
        analysis_revision_id: str,
        evidence_ref: str,
    ) -> DrawingEvidenceSource:
        """Resolve only evidence persisted on the requested immutable revision."""

        if not evidence_ref.strip():
            raise ValueError("drawing evidence ref must not be empty")
        state = self._load()
        message = state.messages.get(message_id)
        if message is None:
            raise KeyError(message_id)
        revision = _drawing_analysis_revision_by_id(
            state,
            message_id,
            analysis_revision_id,
        )
        matches = {
            evidence
            for analysis in revision.analyses
            for evidence in (
                *(
                    fact.evidence
                    for fact in analysis.facts
                    if fact.evidence is not None and fact.evidence.ref == evidence_ref
                ),
                *(
                    candidate_evidence
                    for item in drawing_review_items(analysis)
                    for candidate in item.candidates
                    for candidate_evidence in candidate.evidence
                    if candidate_evidence.ref == evidence_ref
                ),
            )
        }
        if not matches:
            page_evidence = _drawing_page_map_evidence(
                revision,
                evidence_ref,
            )
            if page_evidence is None:
                raise KeyError(evidence_ref)
            matches = {page_evidence}
        if len(matches) != 1:
            raise ValueError("drawing evidence ref is ambiguous on the requested revision")
        evidence = next(iter(matches))
        attachment = next(
            (
                item
                for item in message.attachments
                if item.id == evidence.attachment_id
                and item.sha256 == evidence.attachment_sha256
            ),
            None,
        )
        if attachment is None:
            raise ValueError("drawing evidence does not match the message attachments")
        return DrawingEvidenceSource(
            message_id=message.id,
            analysis_revision_id=revision.id,
            attachment=attachment,
            evidence=evidence,
        )

    def active_drawing_package_snapshot(
        self,
        conversation_id: str,
        *,
        include_history: bool = False,
    ) -> DrawingPackageSnapshot | None:
        """Read the latest drawing message and its package from one state load."""

        state = self._load()
        conversation = self._conversation(state, conversation_id)
        message_id = _active_drawing_message_id(state, conversation)
        if message_id is None:
            return None
        return _drawing_package_snapshot_from_state(
            state,
            message_id,
            include_history=include_history,
        )

    def drawing_analysis_revisions_for_message(
        self,
        message_id: str,
    ) -> tuple[DrawingAnalysisRevision, ...]:
        state = self._load()
        if message_id not in state.messages:
            raise KeyError(message_id)
        return _drawing_analysis_revisions(state, message_id)

    def drawing_review_carry_forwards_for_revision(
        self,
        revision_id: str,
    ) -> tuple[DrawingReviewCarryForwardEvaluation, ...]:
        """Return the append-only carry-forward audit for one analysis revision."""

        if not revision_id.strip():
            raise ValueError("drawing analysis revision id must not be empty")
        state = self._load()
        if not any(
            revision.id == revision_id
            for message_id in state.messages
            for revision in _drawing_analysis_revisions(state, message_id)
        ):
            raise KeyError(revision_id)
        return tuple(
            state.drawing_review_carry_forwards[item]
            for item in state.drawing_review_carry_forward_ids_by_revision.get(
                revision_id,
                (),
            )
        )

    def request_drawing_reanalysis(
        self,
        command: RequestDrawingReanalysis,
    ) -> DrawingReanalysisRequest:
        """Register one in-flight vision task before it can replace active facts."""

        for _ in range(20):
            state = self._load()
            message = state.messages.get(command.message_id)
            if message is None:
                raise KeyError(command.message_id)
            existing_id = state.drawing_reanalysis_request_id_by_command.get(
                command.command_id
            )
            if existing_id is not None:
                existing = state.drawing_reanalysis_requests[existing_id]
                if _same_drawing_reanalysis_request(existing, command):
                    return existing
                raise TrialIdempotencyConflict(
                    "drawing reanalysis request command id was reused"
                )
            current = _active_drawing_analysis_revision(state, command.message_id)
            if current is None:
                raise ValueError("drawing reanalysis requires an existing analysis")
            if current.id != command.expected_active_revision_id:
                raise TrialDrawingAnalysisRevisionStale(
                    "drawing reanalysis was requested for an inactive revision"
                )
            conversation = state.conversations[message.conversation_id]
            if (
                _superseding_drawing_message_id(
                    state,
                    conversation,
                    message.id,
                )
                is not None
            ):
                raise TrialDrawingAnalysisRevisionStale(
                    "drawing reanalysis requires the active drawing message"
                )
            if message.id in state.pending_drawing_reanalysis_request_id_by_message:
                raise ValueError("drawing reanalysis is already pending for this message")
            request = DrawingReanalysisRequest(
                id=self._new_id(),
                command_id=command.command_id,
                message_id=message.id,
                base_revision_id=current.id,
                source_task_id=command.source_task_id,
                attachment_sha256s=tuple(
                    attachment.sha256 for attachment in message.attachments
                ),
                requested_at=command.requested_at,
            )
            event = _event(
                "drawing_reanalysis_requested",
                command.requested_at,
                {
                    "id": request.id,
                    "command_id": request.command_id,
                    "message_id": request.message_id,
                    "base_revision_id": request.base_revision_id,
                    "source_task_id": request.source_task_id,
                    "attachment_sha256s": list(request.attachment_sha256s),
                },
            )
            if self._commit(state, (event,)):
                return request
        raise TrialConcurrencyError(
            "Could not request drawing reanalysis after 20 retries."
        )

    def drawing_reanalysis_request_for_command(
        self,
        command_id: str,
    ) -> DrawingReanalysisRequest | None:
        if not command_id.strip():
            raise ValueError("drawing reanalysis request command id must not be empty")
        state = self._load()
        request_id = state.drawing_reanalysis_request_id_by_command.get(command_id)
        return (
            state.drawing_reanalysis_requests[request_id]
            if request_id is not None
            else None
        )

    def settle_drawing_reanalysis(
        self,
        command: SettleDrawingReanalysis,
    ) -> WorkItem:
        """Append a complete drawing revision and queue its follow-up Agent run."""

        for _ in range(20):
            state = self._load()
            message = state.messages.get(command.message_id)
            if message is None:
                raise KeyError(command.message_id)
            existing_revision_id = state.drawing_analysis_revision_id_by_command.get(
                command.command_id
            )
            if existing_revision_id is not None:
                existing = state.drawing_analysis_revisions[existing_revision_id]
                if not _same_drawing_reanalysis(existing, command):
                    raise TrialIdempotencyConflict(
                        "drawing reanalysis command id was reused with different content"
                    )
                work_id = state.drawing_reanalysis_followup_work_id_by_revision.get(
                    existing.id
                )
                if work_id is None:
                    raise ValueError("drawing reanalysis revision has no follow-up work")
                return state.work_items[work_id]

            conversation = state.conversations[message.conversation_id]
            if (
                _superseding_drawing_message_id(
                    state,
                    conversation,
                    message.id,
                )
                is not None
            ):
                raise TrialDrawingAnalysisRevisionStale(
                    "drawing reanalysis requires the active drawing message"
                )
            current = _active_drawing_analysis_revision(state, command.message_id)
            if current is None:
                raise ValueError("drawing reanalysis requires an existing analysis")
            if current.id != command.expected_active_revision_id:
                raise TrialDrawingAnalysisRevisionStale(
                    "drawing reanalysis was completed against an inactive revision"
                )
            pending_request_id = (
                state.pending_drawing_reanalysis_request_id_by_message.get(
                    command.message_id
                )
            )
            if pending_request_id is not None:
                pending_request = state.drawing_reanalysis_requests[
                    pending_request_id
                ]
                if (
                    pending_request.base_revision_id
                    != command.expected_active_revision_id
                    or pending_request.source_task_id != command.source_task_id
                ):
                    raise ValueError(
                        "drawing reanalysis settlement does not match its pending task"
                    )
            attachments = {item.id: item for item in message.attachments}
            by_attachment = {item.attachment_id: item for item in command.analyses}
            if len(by_attachment) != len(command.analyses) or set(by_attachment) != set(
                attachments
            ):
                raise ValueError(
                    "drawing reanalysis must cover every message attachment once"
                )
            if any(
                attachments[attachment_id].sha256 != analysis.attachment_sha256
                for attachment_id, analysis in by_attachment.items()
            ):
                raise ValueError("drawing reanalysis must match attachment hashes")

            revision = DrawingAnalysisRevision(
                id=self._new_id(),
                command_id=command.command_id,
                message_id=command.message_id,
                version=current.version + 1,
                analyses=tuple(
                    by_attachment[attachment.id] for attachment in message.attachments
                ),
                versions=command.versions,
                recorded_at=command.recorded_at,
                source_task_id=command.source_task_id,
                source_report_id=command.source_report_id,
                supersedes_revision_id=current.id,
            )
            work_item_id = self._new_id()
            carry_forward_events = _drawing_review_carry_forward_events(
                state,
                source_revision=current,
                target_revision=revision,
                evaluated_at=command.recorded_at,
                new_id=self._new_id,
            )
            superseded_work_events = tuple(
                _event(
                    "work_cancelled",
                    command.recorded_at,
                    {"work_item_id": work.id},
                )
                for work in state.work_items.values()
                if work.analysis_revision_id == current.id
                and work.status is WorkStatus.PENDING
            )
            superseded_manual_quote_task_events = tuple(
                _event(
                    "owner_task_resolved",
                    command.recorded_at,
                    {"id": task.id},
                )
                for task in _drawing_review_manual_quote_tasks_for_revision(
                    state,
                    current,
                )
            )
            conversation = state.conversations[message.conversation_id]
            target_message_id = _latest_fusion_message_id(
                state,
                conversation,
                message.id,
            )
            events = (
                _drawing_analysis_revision_event(revision),
                *carry_forward_events,
                *superseded_work_events,
                *superseded_manual_quote_task_events,
                _event(
                    "work_queued",
                    command.recorded_at,
                    {
                        "id": work_item_id,
                        "conversation_id": message.conversation_id,
                        "message_id": target_message_id,
                        "trigger": WorkTrigger.DRAWING_ANALYSIS_COMPLETED.value,
                        "analysis_revision_id": revision.id,
                    },
                ),
            )
            if self._commit(state, events):
                return WorkItem(
                    id=work_item_id,
                    conversation_id=message.conversation_id,
                    message_id=target_message_id,
                    status=WorkStatus.PENDING,
                    created_at=command.recorded_at,
                    trigger=WorkTrigger.DRAWING_ANALYSIS_COMPLETED,
                    analysis_revision_id=revision.id,
                )
        raise TrialConcurrencyError(
            "Could not settle drawing reanalysis after 20 retries."
        )

    def decide_drawing_review(
        self,
        command: DrawingReviewDecisionInput,
    ) -> DrawingReviewDecision:
        """Append an owner decision without mutating the frozen drawing report."""

        for _ in range(20):
            state = self._load()
            if command.message_id not in state.messages:
                raise KeyError(command.message_id)
            active_revision = _active_drawing_analysis_revision(
                state,
                command.message_id,
            )
            if active_revision is None:
                raise ValueError("drawing review requires an existing analysis")
            existing_id = state.drawing_review_decision_id_by_command.get(
                command.command_id
            )
            if existing_id is not None:
                existing = state.drawing_review_decisions[existing_id]
                existing_revision_id = existing.analysis_revision_id
                if existing_revision_id is None:
                    raise ValueError("drawing review decision has no analysis revision")
                review_item = _find_drawing_review_item(
                    state,
                    message_id=command.message_id,
                    review_item_id=command.review_item_id,
                    revision_id=existing_revision_id,
                    candidate_ids=_drawing_review_command_candidate_ids(command),
                )
                if _same_drawing_review_decision(existing, command, review_item):
                    return existing
                raise TrialIdempotencyConflict(
                    "drawing review command id was reused with different content"
                )
            if (
                command.message_id
                in state.pending_drawing_reanalysis_request_id_by_message
            ):
                raise TrialDrawingAnalysisRevisionStale(
                    "drawing review is unavailable while reanalysis is pending"
                )
            if (
                command.expected_analysis_revision_id is not None
                and command.expected_analysis_revision_id != active_revision.id
            ):
                raise TrialDrawingAnalysisRevisionStale(
                    "drawing review was submitted for an inactive analysis revision"
                )
            review_item = _find_drawing_review_item(
                state,
                message_id=command.message_id,
                review_item_id=command.review_item_id,
                revision_id=active_revision.id,
                candidate_ids=_drawing_review_command_candidate_ids(command),
            )

            candidates = {item.id: item for item in review_item.candidates}
            candidate = (
                candidates.get(command.candidate_id)
                if command.candidate_id is not None
                else None
            )
            if command.candidate_id is not None and candidate is None:
                raise ValueError("drawing review candidate does not belong to the item")
            accepted_candidates = (
                _normalize_accepted_drawing_review_candidates(
                    review_item,
                    command.accepted_candidates,
                )
                if command.action is DrawingReviewDecisionAction.ACCEPT_CANDIDATES
                else ()
            )
            resolved_value = (
                command.manual_value
                if command.action is DrawingReviewDecisionAction.MANUAL_VALUE
                else (candidate.value if candidate is not None else None)
            )
            history_key = (active_revision.id, command.review_item_id)
            history = state.drawing_review_decision_ids_by_item.get(
                history_key,
                [],
            )
            decision = DrawingReviewDecision(
                id=self._new_id(),
                command_id=command.command_id,
                message_id=command.message_id,
                review_item_id=command.review_item_id,
                action=command.action,
                decided_by=command.decided_by,
                decided_at=command.decided_at,
                candidate_id=command.candidate_id,
                resolved_value=resolved_value,
                subject_ref=command.subject_ref,
                accepted_candidates=accepted_candidates,
                note=command.note,
                supersedes_decision_id=(history[-1] if history else None),
                analysis_revision_id=active_revision.id,
            )
            events = [_drawing_review_decision_event(decision)]
            existing_manual_quote_task = _drawing_review_manual_quote_task(
                state,
                history,
            )
            requires_manual_quote = _drawing_review_requires_manual_quote(
                state,
                revision=active_revision,
                review_item=review_item,
                decision=decision,
            )
            if existing_manual_quote_task is not None:
                events.append(
                    _event(
                        "owner_task_resolved",
                        command.decided_at,
                        {
                            "id": existing_manual_quote_task.id,
                            "resolution": (
                                "superseded_by_drawing_review_decision"
                                if requires_manual_quote
                                else "drawing_review_resolved"
                            ),
                            "superseded_by_decision_id": (
                                decision.id if requires_manual_quote else None
                            ),
                        },
                    )
                )
            if requires_manual_quote:
                events.append(
                    _event(
                        "owner_task_opened",
                        command.decided_at,
                        {
                            "id": self._new_id(),
                            "conversation_id": state.messages[
                                command.message_id
                            ].conversation_id,
                            "response_id": (
                                f"drawing-review-decision:{decision.id}"
                            ),
                            "kind": OwnerTaskKind.HUMAN_HANDOFF.value,
                            "reason_code": _DRAWING_REVIEW_MANUAL_QUOTE_REASON,
                        },
                    )
                )
            conversation = state.conversations[
                state.messages[command.message_id].conversation_id
            ]
            target_message_id = _latest_fusion_message_id(
                state,
                conversation,
                command.message_id,
            )
            if _drawing_review_decision_needs_followup(
                state,
                revision=active_revision,
                review_item=review_item,
                decision=decision,
            ):
                events.append(
                    _event(
                        "work_queued",
                        command.decided_at,
                        {
                            "id": self._new_id(),
                            "conversation_id": state.messages[
                                command.message_id
                            ].conversation_id,
                            "message_id": target_message_id,
                            "trigger": WorkTrigger.DRAWING_ANALYSIS_COMPLETED.value,
                            "analysis_revision_id": active_revision.id,
                        },
                    )
                )
            elif not any(
                work.conversation_id == conversation.id
                and work.status is WorkStatus.PENDING
                for work in state.work_items.values()
            ):
                events.append(
                    _event(
                        "work_queued",
                        command.decided_at,
                        {
                            "id": self._new_id(),
                            "conversation_id": conversation.id,
                            "message_id": target_message_id,
                            "trigger": WorkTrigger.MANUFACTURING_INPUT_CHANGED.value,
                            "refresh_command_id": (
                                f"drawing-review:{decision.id}:manufacturing-refresh"
                            ),
                        },
                    )
                )
            if self._commit(state, tuple(events)):
                return decision
        raise TrialConcurrencyError(
            "Could not record the drawing review decision after 20 retries."
        )

    def drawing_review_decisions(
        self,
        review_item_id: str,
        *,
        message_id: str | None = None,
    ) -> tuple[DrawingReviewDecision, ...]:
        if not review_item_id.strip():
            raise ValueError("drawing review item id must not be empty")
        state = self._load()
        active_revision_id: str | None = None
        if message_id is not None:
            if message_id not in state.messages:
                raise KeyError(message_id)
            active_revision = _active_drawing_analysis_revision(state, message_id)
            active_revision_id = active_revision.id if active_revision is not None else None
        return tuple(
            decision
            for decision in sorted(
                state.drawing_review_decisions.values(),
                key=lambda item: state.drawing_review_decision_ordinal_by_id[item.id],
            )
            if decision.review_item_id == review_item_id
            and (message_id is None or decision.message_id == message_id)
            and (
                message_id is None
                or decision.analysis_revision_id == active_revision_id
            )
        )

    def drawing_review_decisions_for_message(
        self,
        message_id: str,
        *,
        analysis_revision_id: str | None = None,
    ) -> tuple[DrawingReviewDecision, ...]:
        """Return one message's decision history with a single event-log replay."""

        state = self._load()
        if message_id not in state.messages:
            raise KeyError(message_id)
        active_revision = (
            _drawing_analysis_revision_by_id(
                state,
                message_id,
                analysis_revision_id,
            )
            if analysis_revision_id is not None
            else _active_drawing_analysis_revision(state, message_id)
        )
        if active_revision is None:
            return ()
        return _drawing_review_decisions_for_revision(state, active_revision)

    def claim_next(self, *, worker_id: str, claimed_at: datetime) -> WorkItem | None:
        if not worker_id.strip():
            raise ValueError("worker_id must not be empty")
        _require_aware("claimed_at", claimed_at)
        for _ in range(20):
            state = self._load()
            pending = sorted(
                (work for work in state.work_items.values() if work.status is WorkStatus.PENDING),
                key=_work_claim_order,
            )
            if not pending:
                return None
            work = pending[0]
            event = _event(
                "work_claimed",
                claimed_at,
                {"work_item_id": work.id, "worker_id": worker_id},
            )
            if self._commit(state, (event,)):
                return replace(
                    work,
                    status=WorkStatus.CLAIMED,
                    worker_id=worker_id,
                    claimed_at=claimed_at,
                )
        raise TrialConcurrencyError("Could not claim a trial work item after 20 retries.")

    def work_items_for_message(self, message_id: str) -> tuple[WorkItem, ...]:
        state = self._load()
        if message_id not in state.messages:
            raise KeyError(message_id)
        return tuple(
            sorted(
                (item for item in state.work_items.values() if item.message_id == message_id),
                key=lambda item: (item.created_at, item.id),
            )
        )

    def pending_drawing_messages(self) -> tuple[tuple[CustomerMessage, str], ...]:
        """Messages still awaiting a frozen analysis and follow-up Agent run."""

        state = self._load()
        pending: list[tuple[CustomerMessage, str]] = []
        for message in state.messages.values():
            task_id = message.pending_drawing_analysis_task_id
            if task_id is None:
                continue
            recorded = state.drawing_analyses_by_message.get(message.id, {})
            if all(attachment.id in recorded for attachment in message.attachments):
                continue
            pending.append((message, task_id))
        return tuple(pending)

    def pending_drawing_reanalyses(
        self,
    ) -> tuple[tuple[CustomerMessage, DrawingReanalysisRequest], ...]:
        """Registered V2+ tasks that have not yet produced an immutable revision."""

        state = self._load()
        return tuple(
            (
                state.messages[message_id],
                state.drawing_reanalysis_requests[request_id],
            )
            for message_id, request_id in sorted(
                state.pending_drawing_reanalysis_request_id_by_message.items()
            )
        )

    def begin_agent_run(self, spec: AgentRunSpec) -> AgentRun:
        for _ in range(20):
            state = self._load()
            work = self._work_item(state, spec.work_item_id)
            if work.status is not WorkStatus.CLAIMED:
                raise ValueError("an Agent run requires a claimed work item")
            if any(
                run.work_item_id == work.id and run.status is AgentRunStatus.RUNNING
                for run in state.runs.values()
            ):
                raise ValueError("the claimed work item already has a running Agent run")
            run_id = self._new_id()
            event = _event(
                "run_started",
                spec.started_at,
                {
                    "id": run_id,
                    "work_item_id": work.id,
                    "conversation_id": work.conversation_id,
                    "message_id": work.message_id,
                    "model_name": spec.model_name,
                    "prompt_version": spec.prompt_version,
                    "skill_versions": list(spec.skill_versions),
                    "rule_version": spec.rule_version,
                    "code_version": spec.code_version,
                },
            )
            if self._commit(state, (event,)):
                return AgentRun(
                    id=run_id,
                    work_item_id=work.id,
                    conversation_id=work.conversation_id,
                    message_id=work.message_id,
                    model_name=spec.model_name,
                    prompt_version=spec.prompt_version,
                    skill_versions=spec.skill_versions,
                    rule_version=spec.rule_version,
                    code_version=spec.code_version,
                    status=AgentRunStatus.RUNNING,
                    started_at=spec.started_at,
                )
        raise TrialConcurrencyError("Could not begin the Agent run after 20 retries.")

    def freeze_drawing_input(
        self,
        *,
        run_id: str,
        source_message_id: str | None,
        decision_ids: tuple[str, ...],
        frozen_at: datetime,
        analysis_revision_id: str | None = None,
    ) -> FrozenDrawingInput:
        """Append the exact drawing input once before the run enters the model."""

        for _ in range(20):
            state = self._load()
            run = self._run(state, run_id)
            resolved_revision_id = analysis_revision_id
            if source_message_id is not None and resolved_revision_id is None:
                active_revision = _active_drawing_analysis_revision(
                    state,
                    source_message_id,
                )
                resolved_revision_id = (
                    active_revision.id if active_revision is not None else None
                )
            requested = FrozenDrawingInput(
                run_id=run_id,
                source_message_id=source_message_id,
                decision_ids=decision_ids,
                frozen_at=frozen_at,
                analysis_revision_id=resolved_revision_id,
            )
            existing = state.frozen_drawing_input_by_run.get(run_id)
            if existing is not None:
                if (
                    existing.source_message_id == requested.source_message_id
                    and existing.decision_ids == requested.decision_ids
                    and existing.analysis_revision_id
                    == requested.analysis_revision_id
                ):
                    return existing
                raise TrialIdempotencyConflict(
                    "an Agent run cannot replace its frozen drawing input"
                )
            if run.status is not AgentRunStatus.RUNNING:
                raise ValueError("drawing input can only be frozen for a running Agent run")
            _validate_frozen_drawing_input(state, requested)
            event = _event(
                "drawing_input_frozen",
                frozen_at,
                {
                    "run_id": run_id,
                    "source_message_id": source_message_id,
                    "decision_ids": list(decision_ids),
                    "analysis_revision_id": resolved_revision_id,
                },
            )
            if self._commit(state, (event,)):
                return requested
        raise TrialConcurrencyError(
            "Could not freeze the Agent drawing input after 20 retries."
        )

    def frozen_drawing_input_for_run(
        self,
        run_id: str,
    ) -> FrozenDrawingInput | None:
        state = self._load()
        self._run(state, run_id)
        return state.frozen_drawing_input_by_run.get(run_id)

    def require_work_current(self, work_item_id: str) -> None:
        """Reject obsolete drawing fusion work before an external model call."""

        state = self._load()
        work = self._work_item(state, work_item_id)
        if work.status not in {WorkStatus.PENDING, WorkStatus.CLAIMED}:
            raise ValueError("only pending or claimed work can be checked for freshness")
        _require_work_not_superseded(state, work)

    def drawing_quote_gate(self, conversation_id: str) -> DrawingQuoteGate:
        """Read the active package, reviews, and quote facts from one state revision."""

        state = self._load()
        return evaluate_drawing_quote_snapshot(
            _drawing_quote_snapshot(state, conversation_id)
        )

    def record_drawing_quote_basis(
        self,
        *,
        inquiry_id: str,
        quote_version: int,
        gate: DrawingQuoteGate,
        command_id: str,
        recorded_at: datetime,
    ) -> DrawingQuoteBasis:
        """Bind one quote version to immutable drawing identity using an append-only event."""

        _require_aware("drawing quote basis time", recorded_at)
        if quote_version < 1:
            raise ValueError("drawing quote version must be positive")
        if not inquiry_id.strip() or not command_id.strip():
            raise ValueError("drawing quote basis identity must not be empty")
        key = (inquiry_id, quote_version)
        for _ in range(20):
            state = self._load()
            conversation = self._conversation(state, gate.snapshot.conversation_id)
            if conversation.inquiry_id != inquiry_id:
                raise ValueError("drawing quote basis does not match its inquiry")
            existing_by_command = _drawing_quote_basis_by_id(
                state,
                state.drawing_quote_basis_id_by_command.get(command_id),
            )
            if existing_by_command is not None:
                if existing_by_command.inquiry_id == inquiry_id and (
                    existing_by_command.quote_version == quote_version
                ):
                    return existing_by_command
                raise TrialIdempotencyConflict(
                    "drawing quote basis command id was reused with different content"
                )
            existing = state.drawing_quote_bases.get(key)
            if existing is not None:
                if _drawing_quote_gate_matches_basis(gate, existing):
                    return existing
                raise TrialIdempotencyConflict(
                    "a quote version cannot replace its frozen drawing basis"
                )
            current_gate = evaluate_drawing_quote_snapshot(
                _drawing_quote_snapshot(state, gate.snapshot.conversation_id)
            )
            if current_gate.manual_blocker_ids or not _same_drawing_quote_gate(
                gate,
                current_gate,
            ):
                raise TrialQuoteBasisStale(
                    "drawing changed while the quote basis was being recorded"
                )
            basis = DrawingQuoteBasis(
                id=self._new_id(),
                command_id=command_id,
                conversation_id=gate.snapshot.conversation_id,
                inquiry_id=inquiry_id,
                quote_version=quote_version,
                active_drawing_message_id=gate.snapshot.active_message_id,
                active_analysis_revision_id=(
                    gate.snapshot.active_analysis_revision_id
                ),
                attachment_fingerprint=gate.attachment_fingerprint,
                fact_digest=gate.fact_digest,
                decision_ids=gate.decision_ids,
                workspace_revision=state.revision,
                recorded_at=recorded_at,
            )
            event = _event(
                "drawing_quote_basis_recorded",
                recorded_at,
                _drawing_quote_basis_payload(basis),
            )
            if self._commit(state, (event,)):
                return basis
        raise TrialConcurrencyError(
            "Could not record the drawing quote basis after 20 retries."
        )

    def drawing_quote_basis_for(
        self,
        inquiry_id: str,
        quote_version: int,
    ) -> DrawingQuoteBasis | None:
        state = self._load()
        return state.drawing_quote_bases.get((inquiry_id, quote_version))

    def validate_drawing_quote_basis(
        self,
        *,
        conversation_id: str,
        inquiry_id: str,
        quote_version: int,
        command_id: str,
        validated_by: str,
        validated_at: datetime,
        operation: Callable[[], None] | None = None,
        validate_manufacturing_analysis: bool = False,
        current_inquiry_version: int | None = None,
        current_inquiry_input_fingerprint: str | None = None,
    ) -> DrawingQuoteBasisValidation:
        """CAS-linearize a drawing-basis check and optional local side effect.

        When supplied, ``operation`` runs while the event-store revision lock is
        held after the validation permit is appended.  It must not call back into
        this workspace.  This is the single-machine presentation boundary, not a
        replacement for a database Unit of Work.
        """

        _require_aware("drawing quote basis validation time", validated_at)
        if quote_version < 1:
            raise ValueError("drawing quote basis validation version must be positive")
        if any(
            not value.strip()
            for value in (conversation_id, inquiry_id, command_id, validated_by)
        ):
            raise ValueError("drawing quote basis validation identity must not be empty")
        key = (inquiry_id, quote_version)
        for _ in range(20):
            state = self._load()
            conversation = self._conversation(state, conversation_id)
            if conversation.inquiry_id != inquiry_id:
                raise ValueError(
                    "drawing quote basis validation does not match its inquiry"
                )
            if validate_manufacturing_analysis:
                _require_current_manufacturing_analysis_state(
                    state,
                    conversation_id=conversation_id,
                    current_inquiry_version=current_inquiry_version,
                    current_inquiry_input_fingerprint=(
                        current_inquiry_input_fingerprint
                    ),
                )
            basis = state.drawing_quote_bases.get(key)
            if basis is None:
                raise TrialQuoteBasisMissing(
                    "manual quote has no frozen drawing basis and requires requote"
                )
            current_gate = evaluate_drawing_quote_snapshot(
                _drawing_quote_snapshot(state, conversation_id)
            )
            if current_gate.manual_blocker_ids:
                raise TrialQuoteBasisStale(
                    "drawing review is required before approval; requote required"
                )
            if not drawing_quote_basis_matches(current_gate, basis):
                raise TrialQuoteBasisStale(
                    "drawing quote basis is stale; requote required before approval"
                )
            existing_by_command = _drawing_quote_basis_validation_by_id(
                state,
                state.drawing_quote_basis_validation_id_by_command.get(command_id),
            )
            if existing_by_command is not None:
                if existing_by_command.inquiry_id == inquiry_id and (
                    existing_by_command.quote_version == quote_version
                ):
                    if operation is None:
                        return existing_by_command
                    if self._event_store.append_and_execute_if_revision(
                        (),
                        expected_revision=state.revision,
                        operation=operation,
                    ):
                        return existing_by_command
                    continue
                raise TrialIdempotencyConflict(
                    "drawing quote basis validation command id was reused"
                )
            validation = DrawingQuoteBasisValidation(
                id=self._new_id(),
                command_id=command_id,
                basis_id=basis.id,
                conversation_id=conversation_id,
                inquiry_id=inquiry_id,
                quote_version=quote_version,
                validated_by=validated_by,
                workspace_revision=state.revision,
                validated_at=validated_at,
            )
            event = _event(
                "drawing_quote_basis_validated",
                validated_at,
                _drawing_quote_basis_validation_payload(validation),
            )
            committed = (
                self._commit(state, (event,))
                if operation is None
                else self._event_store.append_and_execute_if_revision(
                    (event,),
                    expected_revision=state.revision,
                    operation=operation,
                )
            )
            if committed:
                return validation
        raise TrialConcurrencyError(
            "Could not validate the drawing quote basis after 20 retries."
        )

    def drawing_quote_basis_validation_for(
        self,
        inquiry_id: str,
        quote_version: int,
    ) -> DrawingQuoteBasisValidation | None:
        state = self._load()
        validation_ids = state.drawing_quote_basis_validation_ids_by_quote.get(
            (inquiry_id, quote_version),
            (),
        )
        if not validation_ids:
            return None
        return state.drawing_quote_basis_validations[validation_ids[-1]]

    def record_node(self, observation: NodeObservation) -> AgentNode:
        for _ in range(20):
            state = self._load()
            run = self._run(state, observation.run_id)
            if run.status is not AgentRunStatus.RUNNING:
                raise ValueError("nodes can only be recorded for a running Agent run")
            sequence = len(state.nodes_by_run.get(run.id, ())) + 1
            event = _event(
                "node_recorded",
                observation.observed_at,
                {
                    "run_id": run.id,
                    "sequence": sequence,
                    "name": observation.name,
                    "status": observation.status.value,
                    "duration_ms": observation.duration_ms,
                    "input_summary": [list(item) for item in observation.input_summary],
                    "output_summary": [list(item) for item in observation.output_summary],
                    "evidence_refs": list(observation.evidence_refs),
                    "input_tokens": observation.input_tokens,
                    "output_tokens": observation.output_tokens,
                    "estimated_cost_micros": observation.estimated_cost_micros,
                    "error_code": observation.error_code,
                },
            )
            if self._commit(state, (event,)):
                return AgentNode(
                    sequence=sequence,
                    name=observation.name,
                    status=observation.status,
                    duration_ms=observation.duration_ms,
                    input_summary=observation.input_summary,
                    output_summary=observation.output_summary,
                    evidence_refs=observation.evidence_refs,
                    observed_at=observation.observed_at,
                    input_tokens=observation.input_tokens,
                    output_tokens=observation.output_tokens,
                    estimated_cost_micros=observation.estimated_cost_micros,
                    error_code=observation.error_code,
                )
        raise TrialConcurrencyError("Could not record an Agent node after 20 retries.")

    def prepare_agent_completion(
        self,
        preparation: PreparedAgentCompletion,
    ) -> PreparedAgentCompletion:
        """Durably freeze one redacted Graph result before its business commit."""

        for _ in range(20):
            state = self._load()
            run = self._run(state, preparation.run_id)
            if run.status is not AgentRunStatus.RUNNING:
                raise ValueError(
                    "only a running Agent run can prepare a completion"
                )
            existing_id = state.prepared_agent_completion_id_by_run.get(
                preparation.run_id
            )
            if existing_id is not None:
                existing = state.prepared_agent_completions[existing_id]
                normalized = replace(
                    preparation,
                    prepared_at=existing.prepared_at,
                    command=replace(
                        preparation.command,
                        completed_at=existing.command.completed_at,
                    ),
                )
                if existing == normalized:
                    return existing
                raise TrialIdempotencyConflict(
                    "Agent run already has a different prepared completion"
                )
            event = _event(
                "agent_completion_prepared",
                preparation.prepared_at,
                _prepared_agent_completion_payload(preparation),
            )
            if self._commit(state, (event,)):
                return preparation
        raise TrialConcurrencyError(
            "Could not prepare an Agent completion after 20 retries."
        )

    def prepared_agent_completion_for_run(
        self,
        run_id: str,
    ) -> PreparedAgentCompletion | None:
        state = self._load()
        self._run(state, run_id)
        preparation_id = state.prepared_agent_completion_id_by_run.get(run_id)
        return (
            state.prepared_agent_completions[preparation_id]
            if preparation_id is not None
            else None
        )

    def prepared_agent_completion(
        self,
        preparation_id: str,
    ) -> PreparedAgentCompletion:
        state = self._load()
        preparation = state.prepared_agent_completions.get(preparation_id)
        if preparation is None:
            raise KeyError(preparation_id)
        return preparation

    def pending_primary_graph_recoveries(
        self,
    ) -> tuple[PreparedAgentCompletion, ...]:
        """Return durable preparations whose Graph has not reached pause/terminal."""

        state = self._load()
        return tuple(
            preparation
            for preparation in sorted(
                state.prepared_agent_completions.values(),
                key=lambda item: (item.prepared_at, item.id),
            )
            if preparation.id not in state.settled_primary_graph_recovery_ids
        )

    def settle_primary_graph_recovery(
        self,
        preparation_id: str,
        *,
        status: str,
        settled_at: datetime,
    ) -> None:
        if status not in {"completed", "paused", "stale"}:
            raise ValueError("primary Graph recovery status is invalid")
        for _ in range(20):
            state = self._load()
            if preparation_id not in state.prepared_agent_completions:
                raise KeyError(preparation_id)
            if preparation_id in state.settled_primary_graph_recovery_ids:
                return
            event = _event(
                "primary_graph_recovery_settled",
                settled_at,
                {
                    "preparation_id": preparation_id,
                    "status": status,
                },
            )
            if self._commit(state, (event,)):
                return
        raise TrialConcurrencyError(
            "Could not settle primary Graph recovery after 20 retries."
        )

    def complete_agent_run(self, command: CompleteAgentRun) -> AgentResponse:
        if len(command.requested_fields) > 3:
            raise ValueError("an Agent response may ask at most three requirement questions")
        if not set(command.guided_fields).issubset(command.requested_fields):
            raise ValueError("guided fields must also be present in requested_fields")
        for _ in range(20):
            state = self._load()
            run = self._run(state, command.run_id)
            if run.status is not AgentRunStatus.RUNNING:
                raise ValueError("only a running Agent run can be completed")
            work = self._work_item(state, run.work_item_id)
            if work.status is not WorkStatus.CLAIMED:
                raise ValueError("the Agent work item is no longer claimed")
            if work.trigger is WorkTrigger.MANUFACTURING_INPUT_CHANGED:
                raise ValueError(
                    "manufacturing refresh work cannot create a customer response"
                )
            _require_work_not_superseded(state, work)
            _require_current_frozen_drawing_input(state, run.id)
            if work.analysis_revision_id is not None:
                frozen = _frozen_drawing_input(
                    state,
                    run.id,
                    expected_conversation_id=run.conversation_id,
                )
                drawing_message_id = (
                    frozen[0]
                    if frozen is not None and frozen[0] is not None
                    else work.message_id
                )
                active_revision = _active_drawing_analysis_revision(
                    state,
                    drawing_message_id,
                )
                if (
                    active_revision is None
                    or active_revision.id != work.analysis_revision_id
                ):
                    raise TrialDrawingAnalysisRevisionStale(
                        "Agent response belongs to an inactive drawing revision"
                    )
            conversation = self._conversation(state, run.conversation_id)
            repeated = sorted(set(command.guided_fields) & conversation.guided_fields)
            if repeated:
                raise ValueError(f"fields have already been guided once: {', '.join(repeated)}")
            repeated_questions = sorted(
                set(command.sent_manufacturing_question_keys)
                & conversation.sent_manufacturing_question_keys
            )
            if repeated_questions:
                raise ValueError(
                    "manufacturing questions have already been sent: "
                    + ", ".join(repeated_questions)
                )
            for candidate in command.candidates:
                message = state.messages.get(candidate.source_message_id)
                if message is None or message.conversation_id != conversation.id:
                    raise ValueError(
                        "candidate source_message_id must identify a message in this conversation"
                    )
            response_id = self._new_id()
            owner_task_kind = _owner_task_kind(command.action, command.customer_intent)
            owner_task_id = self._new_id() if owner_task_kind is not None else None
            candidates = [
                {
                    "id": self._new_id(),
                    "field": candidate.field,
                    "value": candidate.value,
                    "source_message_id": candidate.source_message_id,
                    "confirmed": candidate.confirmed,
                    "evidence_ref": candidate.evidence_ref,
                }
                for candidate in command.candidates
            ]
            events = [
                _event(
                    "node_recorded",
                    command.completed_at,
                    {
                        "run_id": run.id,
                        "sequence": len(state.nodes_by_run.get(run.id, ())) + 1,
                        "name": "test_channel_response_committed",
                        "status": NodeStatus.SUCCEEDED.value,
                        "duration_ms": 0,
                        "input_summary": [["action", command.action.value]],
                        "output_summary": [
                            ["response_id", response_id],
                            ["delivery_state", "visible_in_trial_channel"],
                        ],
                        "evidence_refs": [
                            f"message:{run.message_id}",
                            f"response:{response_id}",
                        ],
                        "input_tokens": 0,
                        "output_tokens": 0,
                        "estimated_cost_micros": 0,
                        "error_code": None,
                    },
                ),
                _event(
                    "run_completed",
                    command.completed_at,
                    {
                        "run_id": run.id,
                        "response_id": response_id,
                        "action": command.action.value,
                        "redacted_text": command.redacted_response_text,
                        "requested_fields": list(command.requested_fields),
                        "guided_fields": list(command.guided_fields),
                        "sent_manufacturing_question_keys": list(
                            command.sent_manufacturing_question_keys
                        ),
                        "customer_intent": (
                            command.customer_intent.value if command.customer_intent else None
                        ),
                        "candidates": candidates,
                    },
                ),
                _event(
                    "work_completed",
                    command.completed_at,
                    {"work_item_id": work.id},
                ),
            ]
            if command.manufacturing_refresh_command_id is not None:
                existing_refresh_id = (
                    state.manufacturing_refresh_work_id_by_command.get(
                        command.manufacturing_refresh_command_id
                    )
                )
                if existing_refresh_id is not None:
                    existing_refresh = state.work_items[existing_refresh_id]
                    if existing_refresh.conversation_id != conversation.id:
                        raise TrialIdempotencyConflict(
                            "manufacturing refresh command id was reused"
                        )
                else:
                    for pending_work in state.work_items.values():
                        if (
                            pending_work.conversation_id == conversation.id
                            and pending_work.trigger
                            is WorkTrigger.MANUFACTURING_INPUT_CHANGED
                            and pending_work.status is WorkStatus.PENDING
                        ):
                            events.append(
                                _event(
                                    "work_cancelled",
                                    command.completed_at,
                                    {"work_item_id": pending_work.id},
                                )
                            )
                    events.append(
                        _event(
                            "work_queued",
                            command.completed_at,
                            {
                                "id": self._new_id(),
                                "conversation_id": conversation.id,
                                "message_id": work.message_id,
                                "trigger": (
                                    WorkTrigger.MANUFACTURING_INPUT_CHANGED.value
                                ),
                                "refresh_command_id": (
                                    command.manufacturing_refresh_command_id
                                ),
                            },
                        )
                    )
            if owner_task_kind is not None and owner_task_id is not None:
                events.append(
                    _event(
                        "owner_task_opened",
                        command.completed_at,
                        {
                            "id": owner_task_id,
                            "conversation_id": conversation.id,
                            "response_id": response_id,
                            "kind": owner_task_kind.value,
                        },
                    )
                )
            if self._commit(state, tuple(events)):
                return AgentResponse(
                    id=response_id,
                    run_id=run.id,
                    message_id=run.message_id,
                    conversation_id=conversation.id,
                    action=command.action,
                    redacted_text=command.redacted_response_text,
                    requested_fields=command.requested_fields,
                    guided_fields=command.guided_fields,
                    created_at=command.completed_at,
                    customer_intent=command.customer_intent,
                    sent_manufacturing_question_keys=(
                        command.sent_manufacturing_question_keys
                    ),
                )
        raise TrialConcurrencyError("Could not complete the Agent run after 20 retries.")

    def complete_manufacturing_refresh_run(
        self,
        run_id: str,
        *,
        completed_at: datetime,
    ) -> AgentRun:
        """Complete a Worker run that refreshed state without customer output."""

        _require_aware("completed_at", completed_at)
        for _ in range(20):
            state = self._load()
            run = self._run(state, run_id)
            if run.status is not AgentRunStatus.RUNNING:
                raise ValueError("only a running manufacturing refresh can complete")
            work = self._work_item(state, run.work_item_id)
            if work.status is not WorkStatus.CLAIMED:
                raise ValueError("the manufacturing refresh work is no longer claimed")
            if work.trigger is not WorkTrigger.MANUFACTURING_INPUT_CHANGED:
                raise ValueError("work item is not a manufacturing refresh")
            events = (
                _event(
                    "run_completed_without_response",
                    completed_at,
                    {"run_id": run.id},
                ),
                _event(
                    "work_completed",
                    completed_at,
                    {"work_item_id": work.id},
                ),
            )
            if self._commit(state, events):
                return replace(
                    run,
                    status=AgentRunStatus.COMPLETED,
                    completed_at=completed_at,
                )
        raise TrialConcurrencyError(
            "Could not complete the manufacturing refresh after 20 retries."
        )

    def fail_agent_run(
        self,
        run_id: str,
        *,
        error_code: str,
        failed_at: datetime,
    ) -> AgentRun:
        if not error_code.strip():
            raise ValueError("error_code must not be empty")
        if len(error_code) > 200 or any(char.isspace() for char in error_code):
            raise ValueError("error_code must be a compact type/code without an error message")
        _require_aware("failed_at", failed_at)
        for _ in range(20):
            state = self._load()
            run = self._run(state, run_id)
            if run.status is not AgentRunStatus.RUNNING:
                raise ValueError("only a running Agent run can fail")
            work = self._work_item(state, run.work_item_id)
            work_event_kind = (
                "work_cancelled"
                if error_code
                in {"drawing_analysis_revision_stale", "work_superseded"}
                else "work_failed"
            )
            events = (
                _event(
                    "run_failed",
                    failed_at,
                    {"run_id": run.id, "error_code": error_code},
                ),
                _event(
                    work_event_kind,
                    failed_at,
                    {"work_item_id": work.id},
                ),
            )
            if self._commit(state, events):
                return replace(
                    run,
                    status=AgentRunStatus.FAILED,
                    completed_at=failed_at,
                    error_code=error_code,
                )
        raise TrialConcurrencyError("Could not fail the Agent run after 20 retries.")

    def retry_work(self, work_item_id: str, *, requested_at: datetime) -> WorkItem:
        _require_aware("requested_at", requested_at)
        for _ in range(20):
            state = self._load()
            work = self._work_item(state, work_item_id)
            if work.status is not WorkStatus.FAILED:
                raise ValueError("only failed trial work can be retried")
            conversation = self._conversation(state, work.conversation_id)
            if conversation.status is ConversationStatus.CLOSED:
                raise ValueError("work in a closed conversation cannot be retried")
            event = _event(
                "work_retried",
                requested_at,
                {"work_item_id": work.id},
            )
            if self._commit(state, (event,)):
                return replace(
                    work,
                    status=WorkStatus.PENDING,
                    worker_id=None,
                    claimed_at=None,
                )
        raise TrialConcurrencyError("Could not retry the work item after 20 retries.")

    def confirm_candidate(self, command: ConfirmCandidate) -> CandidateRequirement:
        for _ in range(20):
            state = self._load()
            self._conversation(state, command.conversation_id)
            records = state.candidate_records.get(command.conversation_id, {}).get(
                command.field, []
            )
            matches = [
                record
                for record in records
                if record.entry.value == command.value
                and (
                    command.source_message_id is None
                    or record.entry.source_message_id == command.source_message_id
                )
            ]
            if not matches:
                raise ValueError("the confirmed value must already exist in candidate history")
            selected = matches[-1]
            current = state.confirmed_candidate_by_field.get(
                (command.conversation_id, command.field)
            )
            if current is not None and current[0] == selected.entry.id:
                later_contradiction = any(
                    record.ordinal > current[1]
                    and record.entry.value != selected.entry.value
                    for record in records
                )
                if not later_contradiction:
                    return self._requirement_for(
                        state, command.conversation_id, command.field
                    )
            event = _event(
                "candidate_confirmed",
                command.confirmed_at,
                {
                    "conversation_id": command.conversation_id,
                    "field": command.field,
                    "candidate_entry_id": selected.entry.id,
                },
            )
            if self._commit(state, (event,)):
                return self._requirement_for(self._load(), command.conversation_id, command.field)
        raise TrialConcurrencyError("Could not confirm the candidate after 20 retries.")

    def evaluate_response(self, command: ResponseEvaluationInput) -> ResponseEvaluation:
        for _ in range(20):
            state = self._load()
            if command.response_id not in state.responses:
                raise KeyError(command.response_id)
            if state.responses[command.response_id].origin is not ResponseOrigin.AGENT:
                raise ValueError("only Agent responses can be evaluated or replayed")
            existing_id = state.evaluation_id_by_command.get(command.command_id)
            if existing_id is not None:
                existing = state.evaluations[existing_id]
                if _same_evaluation(existing, command):
                    return existing
                raise TrialIdempotencyConflict(
                    "evaluation command id was reused with different content"
                )
            evaluation_id = self._new_id()
            event = _event(
                "response_evaluated",
                command.evaluated_at,
                {
                    "id": evaluation_id,
                    "command_id": command.command_id,
                    "response_id": command.response_id,
                    "verdict": command.verdict.value,
                    "expected_action": (
                        command.expected_action.value if command.expected_action else None
                    ),
                    "expected_fields": list(command.expected_fields),
                    "expected_candidates": [list(item) for item in command.expected_candidates],
                    "issue_tags": list(command.issue_tags),
                    "note": command.note,
                },
            )
            if self._commit(state, (event,)):
                return ResponseEvaluation(
                    id=evaluation_id,
                    response_id=command.response_id,
                    verdict=command.verdict,
                    expected_action=command.expected_action,
                    expected_fields=command.expected_fields,
                    expected_candidates=command.expected_candidates,
                    issue_tags=command.issue_tags,
                    note=command.note,
                    evaluated_at=command.evaluated_at,
                )
        raise TrialConcurrencyError("Could not record the evaluation after 20 retries.")

    def context_for_agent(self, conversation_id: str) -> AgentTrialContext:
        state = self._load()
        conversation = self._conversation(state, conversation_id)
        turns = self._turns(state, conversation)
        return AgentTrialContext(
            conversation_id=conversation.id,
            inquiry_id=conversation.inquiry_id,
            recent_turns=turns[-4:],
            requirements=self._requirements(state, conversation.id),
            guided_fields=tuple(sorted(conversation.guided_fields)),
            sent_manufacturing_question_keys=tuple(
                sorted(conversation.sent_manufacturing_question_keys)
            ),
        )

    def queue_manufacturing_analysis_refresh(
        self,
        *,
        conversation_id: str,
        command_id: str,
        requested_at: datetime,
    ) -> WorkItem:
        """Queue one idempotent, response-free manufacturing refresh.

        Owner edits invalidate the persisted quote projection immediately.  The
        existing Worker consumes this work without invoking the conversational
        model or sending a customer message.
        """

        if not command_id.strip():
            raise ValueError("manufacturing refresh command id must not be empty")
        _require_aware("requested_at", requested_at)
        for _ in range(20):
            state = self._load()
            conversation = self._conversation(state, conversation_id)
            existing_id = state.manufacturing_refresh_work_id_by_command.get(
                command_id
            )
            if existing_id is not None:
                existing = state.work_items[existing_id]
                if existing.conversation_id != conversation_id:
                    raise TrialIdempotencyConflict(
                        "manufacturing refresh command id was reused"
                    )
                return existing
            message_id = next(
                (
                    message_id
                    for message_id in reversed(conversation.message_ids)
                    if state.messages[message_id].accepted_for_processing
                ),
                None,
            )
            if message_id is None:
                raise ValueError("manufacturing refresh requires a customer message")
            events: list[StoredTrialEvent] = []
            for work in state.work_items.values():
                if (
                    work.conversation_id == conversation_id
                    and work.trigger is WorkTrigger.MANUFACTURING_INPUT_CHANGED
                    and work.status is WorkStatus.PENDING
                ):
                    events.append(
                        _event(
                            "work_cancelled",
                            requested_at,
                            {"work_item_id": work.id},
                        )
                    )
            work_id = self._new_id()
            events.append(
                _event(
                    "work_queued",
                    requested_at,
                    {
                        "id": work_id,
                        "conversation_id": conversation_id,
                        "message_id": message_id,
                        "trigger": WorkTrigger.MANUFACTURING_INPUT_CHANGED.value,
                        "refresh_command_id": command_id,
                    },
                )
            )
            if self._commit(state, tuple(events)):
                return WorkItem(
                    id=work_id,
                    conversation_id=conversation_id,
                    message_id=message_id,
                    status=WorkStatus.PENDING,
                    created_at=requested_at,
                    trigger=WorkTrigger.MANUFACTURING_INPUT_CHANGED,
                )
        raise TrialConcurrencyError(
            "Could not queue a manufacturing analysis refresh after 20 retries."
        )

    def record_manufacturing_analysis(
        self,
        analysis: ManufacturingAnalysisSnapshot,
    ) -> ManufacturingAnalysisSnapshot:
        """Append one versioned manufacturing brief; identical inputs are idempotent."""

        for _ in range(20):
            state = self._load()
            self._conversation(state, analysis.conversation_id)
            existing = state.manufacturing_analyses.get(analysis.id)
            if existing is not None:
                if manufacturing_analysis_payload(existing) == (
                    manufacturing_analysis_payload(analysis)
                ):
                    return existing
                raise TrialIdempotencyConflict(
                    "manufacturing analysis id was reused with different content"
                )
            event = _event(
                "manufacturing_analysis_recorded",
                analysis.created_at,
                manufacturing_analysis_payload(analysis),
            )
            if self._commit(state, (event,)):
                return analysis
        raise TrialConcurrencyError(
            "Could not record manufacturing analysis after 20 retries."
        )

    def latest_manufacturing_analysis(
        self,
        conversation_id: str,
    ) -> ManufacturingAnalysisSnapshot | None:
        state = self._load()
        self._conversation(state, conversation_id)
        ids = state.manufacturing_analysis_ids_by_conversation.get(conversation_id, ())
        return state.manufacturing_analyses[ids[-1]] if ids else None

    def manufacturing_analysis(
        self,
        manufacturing_analysis_id: str,
    ) -> ManufacturingAnalysisSnapshot:
        state = self._load()
        analysis = state.manufacturing_analyses.get(manufacturing_analysis_id)
        if analysis is None:
            raise KeyError(manufacturing_analysis_id)
        return analysis

    def manufacturing_analysis_history(
        self,
        conversation_id: str,
    ) -> tuple[ManufacturingAnalysisSnapshot, ...]:
        state = self._load()
        self._conversation(state, conversation_id)
        return tuple(
            state.manufacturing_analyses[item]
            for item in state.manufacturing_analysis_ids_by_conversation.get(
                conversation_id,
                (),
            )
        )

    def resolve_manufacturing_work(
        self,
        command: ResolveManufacturingWork,
    ) -> ManufacturingWorkResolution:
        """Resolve typed internal-engineering work without mutating its analysis."""

        for _ in range(20):
            state = self._load()
            self._conversation(state, command.conversation_id)
            existing_id = state.manufacturing_work_resolution_id_by_command.get(
                command.command_id
            )
            if existing_id is not None:
                existing = state.manufacturing_work_resolutions[existing_id]
                if _same_manufacturing_work_resolution(existing, command):
                    return existing
                raise TrialIdempotencyConflict(
                    "manufacturing work resolution command id was reused "
                    "with different content"
                )
            analysis = state.manufacturing_analyses.get(
                command.manufacturing_analysis_id
            )
            if (
                analysis is None
                or analysis.conversation_id != command.conversation_id
            ):
                raise KeyError(command.manufacturing_analysis_id)
            analysis_ids = state.manufacturing_analysis_ids_by_conversation.get(
                command.conversation_id,
                (),
            )
            if not analysis_ids or analysis_ids[-1] != analysis.id:
                raise ValueError(
                    "manufacturing work belongs to an outdated analysis"
                )
            if analysis.case_fingerprint != command.expected_case_fingerprint:
                raise ValueError("manufacturing analysis fingerprint changed")
            work_by_key = {item.key: item for item in analysis.manual_work_items}
            for key in command.work_item_keys:
                item = work_by_key.get(key)
                if (
                    item is None
                    or item.work_type is not ManualWorkType.INTERNAL_ENGINEERING
                    or item.state is not ManualWorkState.OPEN
                    or not item.owner_action_required
                ):
                    raise ValueError(
                        "only open internal-engineering work can be resolved"
                    )
            resolved_keys = _resolved_manufacturing_work_keys(state, analysis.id)
            if any(key in resolved_keys for key in command.work_item_keys):
                raise ValueError("manufacturing work item is already resolved")
            resolution = ManufacturingWorkResolution(
                id=self._new_id(),
                command_id=command.command_id,
                conversation_id=command.conversation_id,
                manufacturing_analysis_id=command.manufacturing_analysis_id,
                expected_case_fingerprint=command.expected_case_fingerprint,
                work_item_keys=command.work_item_keys,
                note=command.note,
                resolved_by=command.resolved_by,
                resolved_at=command.resolved_at,
            )
            event = _event(
                "manufacturing_work_resolved",
                command.resolved_at,
                {
                    "id": resolution.id,
                    "command_id": resolution.command_id,
                    "conversation_id": resolution.conversation_id,
                    "manufacturing_analysis_id": (
                        resolution.manufacturing_analysis_id
                    ),
                    "expected_case_fingerprint": (
                        resolution.expected_case_fingerprint
                    ),
                    "work_item_keys": list(resolution.work_item_keys),
                    "note": resolution.note,
                    "resolved_by": resolution.resolved_by,
                },
            )
            if self._commit(state, (event,)):
                return resolution
        raise TrialConcurrencyError(
            "Could not resolve manufacturing work after 20 retries."
        )

    def resolved_manufacturing_work_keys(
        self,
        manufacturing_analysis_id: str,
    ) -> tuple[str, ...]:
        state = self._load()
        if manufacturing_analysis_id not in state.manufacturing_analyses:
            raise KeyError(manufacturing_analysis_id)
        return _resolved_manufacturing_work_keys(
            state,
            manufacturing_analysis_id,
        )

    def require_current_manufacturing_analysis(
        self,
        conversation_id: str,
        *,
        current_inquiry_version: int | None,
        current_inquiry_input_fingerprint: str | None,
    ) -> ManufacturingAnalysisSnapshot | None:
        """Reject quote mutations while a persisted manufacturing brief is stale.

        Older trial conversations that predate manufacturing projections remain
        usable. Once a projection exists, all quote mutations must bind to its
        current message, drawing, decisions, and authoritative RFQ inputs.
        """

        return _require_current_manufacturing_analysis_state(
            self._load(),
            conversation_id=conversation_id,
            current_inquiry_version=current_inquiry_version,
            current_inquiry_input_fingerprint=current_inquiry_input_fingerprint,
        )

    def execute_if_manufacturing_analysis_current(
        self,
        conversation_id: str,
        *,
        current_inquiry_version: int | None,
        current_inquiry_input_fingerprint: str | None,
        operation: Callable[[], None],
    ) -> ManufacturingAnalysisSnapshot | None:
        """Linearize a quote mutation with the exact persisted RFQ input state."""

        for _ in range(20):
            state = self._load()
            latest = _require_current_manufacturing_analysis_state(
                state,
                conversation_id=conversation_id,
                current_inquiry_version=current_inquiry_version,
                current_inquiry_input_fingerprint=(
                    current_inquiry_input_fingerprint
                ),
            )
            if self._event_store.append_and_execute_if_revision(
                (),
                expected_revision=state.revision,
                operation=operation,
            ):
                return latest
        raise TrialConcurrencyError(
            "Could not linearize the quote mutation with manufacturing state."
        )

    def send_owner_reply(
        self,
        command: SendOwnerReply,
        *,
        authoritative_inquiry_reader: Callable[[str], InquiryView] | None = None,
    ) -> AgentResponse:
        """Append an owner-approved customer reply bound to one persisted brief."""

        for _ in range(20):
            state = self._load()
            existing_id = state.owner_reply_response_id_by_command.get(
                command.command_id
            )
            if existing_id is not None:
                existing = state.responses[existing_id]
                if _same_owner_reply(existing, command):
                    return existing
                raise TrialIdempotencyConflict(
                    "owner reply command id was reused with different content"
                )
            if not command.owner_confirmed:
                raise ValueError("owner reply requires explicit final confirmation")
            reply_policy = OwnerReplyPolicy().evaluate(command.redacted_text)
            if reply_policy.requires_formal_quote:
                raise ValueError(
                    "owner reply contains commercial commitments; "
                    "use the formal quote workflow"
                )
            conversation = self._conversation(state, command.conversation_id)
            if conversation.status is not ConversationStatus.OPEN:
                raise ValueError("owner reply requires an open conversation")
            analysis_ids = state.manufacturing_analysis_ids_by_conversation.get(
                conversation.id,
                (),
            )
            if not analysis_ids:
                raise ValueError("owner reply requires a persisted manufacturing analysis")
            latest = state.manufacturing_analyses[analysis_ids[-1]]
            if (
                latest.id != command.manufacturing_analysis_id
                or latest.case_fingerprint != command.expected_case_fingerprint
            ):
                raise ValueError("manufacturing analysis changed; refresh before sending")
            _require_owner_reply_inquiry_freshness(
                latest,
                current_inquiry_version=command.current_inquiry_version,
                current_inquiry_input_fingerprint=(
                    command.current_inquiry_input_fingerprint
                ),
            )
            latest_accepted_message_id = next(
                (
                    message_id
                    for message_id in reversed(conversation.message_ids)
                    if state.messages[message_id].accepted_for_processing
                ),
                None,
            )
            drawing_snapshot = _drawing_quote_snapshot(state, conversation.id)
            if drawing_snapshot.pending:
                raise ValueError(
                    "drawing analysis is pending; wait for recomputation before sending"
                )
            current_decision_ids = tuple(
                decision.id for decision in drawing_snapshot.decisions
            )
            if (
                latest.source_message_id != latest_accepted_message_id
                or latest.source_analysis_revision_id
                != drawing_snapshot.active_analysis_revision_id
                or latest.source_decision_ids != current_decision_ids
            ):
                raise ValueError(
                    "manufacturing analysis is stale; wait for recomputation before sending"
                )
            if not conversation.message_ids:
                raise ValueError("owner reply requires a customer message")
            available_question_keys = {
                item.key
                for item in latest.manual_work_items
                if item.work_type is ManualWorkType.CUSTOMER_QUESTION
            }
            unknown_question_keys = sorted(
                set(command.manufacturing_question_keys)
                - available_question_keys
            )
            if unknown_question_keys:
                raise ValueError(
                    "unknown manufacturing question keys: "
                    + ", ".join(unknown_question_keys)
                )
            normalized_reply = unicodedata.normalize(
                "NFKC", command.redacted_text
            ).casefold()
            question_by_key = {
                item.key: item
                for item in latest.manual_work_items
                if item.work_type is ManualWorkType.CUSTOMER_QUESTION
            }
            omitted_question_keys = tuple(
                key
                for key in command.manufacturing_question_keys
                if unicodedata.normalize(
                    "NFKC", question_by_key[key].detail
                ).casefold()
                not in normalized_reply
            )
            if omitted_question_keys:
                raise ValueError(
                    "selected manufacturing question is missing from owner reply: "
                    + ", ".join(omitted_question_keys)
                )
            if (
                not command.manufacturing_question_keys
                and _manufacturing_question_keys_mentioned_in_owner_reply(
                    latest,
                    command.redacted_text,
                )
            ):
                raise ValueError(
                    "owner reply must include manufacturing question keys"
                )
            sent_manufacturing_question_keys = (
                command.manufacturing_question_keys
            )
            repeated_questions = sorted(
                set(sent_manufacturing_question_keys)
                & conversation.sent_manufacturing_question_keys
            )
            if repeated_questions:
                raise ValueError(
                    "manufacturing questions have already been sent: "
                    + ", ".join(repeated_questions)
                )
            response_id = self._new_id()
            event = _event(
                "owner_reply_sent",
                command.sent_at,
                {
                    "id": response_id,
                    "command_id": command.command_id,
                    "conversation_id": conversation.id,
                    "message_id": conversation.message_ids[-1],
                    "redacted_text": command.redacted_text,
                    "manufacturing_analysis_id": command.manufacturing_analysis_id,
                    "sent_by": command.sent_by,
                    "owner_confirmed": True,
                    "sent_manufacturing_question_keys": list(
                        sent_manufacturing_question_keys
                    ),
                },
            )
            def validate_authoritative_inquiry(
                analysis: ManufacturingAnalysisSnapshot = latest,
                reader: Callable[[str], InquiryView] | None = (
                    authoritative_inquiry_reader
                ),
            ) -> None:
                current_inquiry_version = command.current_inquiry_version
                current_inquiry_input_fingerprint = (
                    command.current_inquiry_input_fingerprint
                )
                if analysis.inquiry_id is not None and reader:
                    current_inquiry = reader(analysis.inquiry_id)
                    current_inquiry_version = current_inquiry.version
                    current_inquiry_input_fingerprint = (
                        authoritative_inquiry_input_fingerprint(current_inquiry)
                    )
                _require_owner_reply_inquiry_freshness(
                    analysis,
                    current_inquiry_version=current_inquiry_version,
                    current_inquiry_input_fingerprint=(
                        current_inquiry_input_fingerprint
                    ),
                )

            if self._event_store.validate_and_append_if_revision(
                (event,),
                expected_revision=state.revision,
                validation=validate_authoritative_inquiry,
            ):
                return AgentResponse(
                    id=response_id,
                    run_id=f"owner-reply:{response_id}",
                    message_id=conversation.message_ids[-1],
                    conversation_id=conversation.id,
                    action=TrialAgentAction.REPLY,
                    redacted_text=command.redacted_text,
                    requested_fields=(),
                    guided_fields=(),
                    created_at=command.sent_at,
                    customer_intent=None,
                    sent_manufacturing_question_keys=(
                        sent_manufacturing_question_keys
                    ),
                    origin=ResponseOrigin.OWNER,
                    manufacturing_analysis_id=command.manufacturing_analysis_id,
                    sent_by=command.sent_by,
                )
        raise TrialConcurrencyError("Could not send owner reply after 20 retries.")

    def replay(
        self,
        conversation_id: str,
        *,
        runner: ReplayRunner,
        target_response_id: str | None = None,
    ) -> ReplayReport:
        state = self._load()
        conversation = self._conversation(state, conversation_id)
        latest_evaluation_by_response: dict[str, ResponseEvaluation] = {}
        for evaluation_id in state.evaluation_ids_in_order:
            evaluation = state.evaluations[evaluation_id]
            if state.responses[evaluation.response_id].conversation_id == conversation.id:
                latest_evaluation_by_response[evaluation.response_id] = evaluation
        evaluations = [
            latest_evaluation_by_response[response_id]
            for response_id in conversation.response_ids
            if response_id in latest_evaluation_by_response
            and (target_response_id is None or response_id == target_response_id)
        ]
        if target_response_id is not None and not evaluations:
            raise KeyError(target_response_id)
        action_evaluated = 0
        action_matches = 0
        fields_evaluated = 0
        field_matches = 0
        candidates_evaluated = 0
        candidate_matches = 0
        conversation_message_ids = frozenset(conversation.message_ids)
        for evaluation in evaluations:
            response = state.responses[evaluation.response_id]
            response_ordinal = state.response_ordinal_by_id[response.id]
            turns = self._turns_for_replay(state, conversation, response.id)
            drawing_processing = _response_was_sent_while_drawing_processing(
                state, response
            )
            frozen_drawing_input = _frozen_drawing_input(
                state,
                response.run_id,
                expected_conversation_id=conversation.id,
            )
            if frozen_drawing_input is not None:
                (
                    drawing_message_id,
                    frozen_analysis_revision_id,
                    frozen_decision_ids,
                ) = frozen_drawing_input
                drawing_analyses = (
                    ()
                    if drawing_processing or drawing_message_id is None
                    else _drawing_analysis_revision_by_id(
                        state,
                        drawing_message_id,
                        frozen_analysis_revision_id,
                    )
                    .analyses
                )
                drawing_review_decisions = tuple(
                    state.drawing_review_decisions[decision_id]
                    for decision_id in frozen_decision_ids
                )
            else:
                drawing_message_id = response.message_id
                drawing_analyses = (
                    ()
                    if drawing_processing
                    else tuple(
                        state.drawing_analyses_by_message.get(
                            response.message_id, {}
                        ).values()
                    )
                )
                drawing_review_decisions = tuple(
                    decision
                    for decision in sorted(
                        state.drawing_review_decisions.values(),
                        key=lambda item: state.drawing_review_decision_ordinal_by_id[
                            item.id
                        ],
                    )
                    if decision.message_id in conversation_message_ids
                    and state.drawing_review_decision_ordinal_by_id[decision.id]
                    < response_ordinal
                )
            preceding_response_ids = tuple(
                turn.agent_response_id for turn in turns[:-1] if turn.agent_response_id is not None
            )
            replay_input = ReplayInput(
                conversation_id=conversation.id,
                target_response_id=response.id,
                turns=turns,
                requirements=self._requirements(
                    state,
                    conversation.id,
                    allowed_response_ids=frozenset(preceding_response_ids),
                ),
                reference_evaluation=evaluation,
                drawing_analyses=drawing_analyses,
                drawing_review_decisions=drawing_review_decisions,
                drawing_message_id=drawing_message_id,
                drawing_processing=drawing_processing,
                guided_fields=tuple(
                    sorted(
                        {
                            field
                            for response_id in preceding_response_ids
                            for field in state.responses[response_id].guided_fields
                        }
                    )
                ),
                sent_manufacturing_question_keys=tuple(
                    sorted(
                        {
                            key
                            for response_id in preceding_response_ids
                            for key in state.responses[
                                response_id
                            ].sent_manufacturing_question_keys
                        }
                    )
                ),
                price_negotiation_attempts=sum(
                    state.responses[response_id].customer_intent
                    is CustomerIntent.PRICE_NEGOTIATION
                    for response_id in preceding_response_ids
                ),
                dry_run=True,
            )
            output = runner.run(replay_input)
            if evaluation.expected_action is not None:
                action_evaluated += 1
                if output.action is evaluation.expected_action:
                    action_matches += 1
            fields_evaluated += 1
            if set(output.requested_fields) == set(evaluation.expected_fields):
                field_matches += 1
            if evaluation.expected_candidates:
                candidates_evaluated += 1
                if set(output.extracted_candidates) == set(evaluation.expected_candidates):
                    candidate_matches += 1
        return ReplayReport(
            conversation_id=conversation.id,
            evaluated_responses=len(evaluations),
            action_evaluated=action_evaluated,
            action_matches=action_matches,
            requested_fields_evaluated=fields_evaluated,
            requested_fields_matches=field_matches,
            candidates_evaluated=candidates_evaluated,
            candidate_matches=candidate_matches,
        )

    def view_conversation(self, conversation_id: str) -> ConversationView:
        state = self._load()
        return self._conversation_view(state, self._conversation(state, conversation_id))

    def list_conversations(self) -> tuple[ConversationView, ...]:
        state = self._load()
        conversations = sorted(
            state.conversations.values(),
            key=lambda item: (item.opened_at, item.id),
            reverse=True,
        )
        return tuple(self._conversation_view(state, item) for item in conversations)

    def view_run(self, run_id: str) -> AgentRunView:
        state = self._load()
        return self._run_view(state, self._run(state, run_id))

    def list_runs(self) -> tuple[AgentRun, ...]:
        state = self._load()
        return tuple(state.runs[run_id] for run_id in reversed(state.run_ids_in_order))

    def list_run_views(self) -> tuple[AgentRunView, ...]:
        """Load the append-only log once for cross-run diagnostics and accounting."""

        state = self._load()
        return tuple(
            self._run_view(state, state.runs[run_id])
            for run_id in reversed(state.run_ids_in_order)
        )

    def list_owner_tasks(self) -> tuple[OwnerTask, ...]:
        state = self._load()
        return tuple(reversed(tuple(state.owner_tasks.values())))

    def resolve_drawing_review_manual_quote_tasks(
        self,
        *,
        conversation_id: str,
        decision_ids: tuple[str, ...],
        command_id: str,
        resolved_at: datetime,
    ) -> tuple[str, ...]:
        """Close only the review handoffs covered by one submitted manual quote."""

        _require_aware("owner task resolution time", resolved_at)
        if not conversation_id.strip() or not command_id.strip():
            raise ValueError("owner task resolution identity must not be empty")
        source_refs = {
            f"drawing-review-decision:{decision_id}"
            for decision_id in decision_ids
        }
        if not source_refs:
            return ()
        for _ in range(20):
            state = self._load()
            conversation = self._conversation(state, conversation_id)
            tasks = tuple(
                state.owner_tasks[task_id]
                for task_id in conversation.owner_task_ids
                if state.owner_tasks[task_id].status is OwnerTaskStatus.OPEN
                and state.owner_tasks[task_id].reason_code
                == _DRAWING_REVIEW_MANUAL_QUOTE_REASON
                and state.owner_tasks[task_id].response_id in source_refs
            )
            if not tasks:
                return ()
            events = tuple(
                _event(
                    "owner_task_resolved",
                    resolved_at,
                    {
                        "id": task.id,
                        "command_id": command_id,
                        "resolution": "manual_quote_submitted",
                    },
                )
                for task in tasks
            )
            if self._commit(state, events):
                return tuple(task.id for task in tasks)
        raise TrialConcurrencyError(
            "Could not resolve drawing review manual quote tasks after 20 retries."
        )

    def _load(self) -> _State:
        """Replay only new events over a cached state and hand out a stable copy.

        The JSONL log is append-only, so a cached state plus its event-count
        revision is a valid checkpoint; full replays are reserved for startup.
        """
        with self._state_lock:
            events = self._event_store.read_all()
            state = self._cached_state
            if state is None:
                state = _State(revision=0)
                self._cached_state = state
            if state.revision != len(events):
                for ordinal in range(state.revision, len(events)):
                    self._apply(state, events[ordinal], ordinal + 1)
                state.revision = len(events)
            return state.snapshot()

    def _commit(self, state: _State, events: tuple[StoredTrialEvent, ...]) -> bool:
        return self._event_store.append_if_revision(
            events,
            expected_revision=state.revision,
        )

    def _apply(self, state: _State, event: StoredTrialEvent, ordinal: int) -> None:
        payload = _payload(event)
        if event.kind == "worker_heartbeat":
            heartbeat = WorkerHeartbeat(
                worker_id=_text(payload, "worker_id"),
                observed_at=event.occurred_at,
            )
            state.worker_heartbeats[heartbeat.worker_id] = heartbeat
        elif event.kind == "conversation_opened":
            conversation = _Conversation(
                id=_text(payload, "id"),
                customer_ref=_text(payload, "customer_ref"),
                opened_at=event.occurred_at,
                reopened_from=_optional_text(payload, "reopened_from"),
                channel=InboundChannel(
                    str(payload.get("channel", InboundChannel.INTERNAL_TRIAL.value))
                ),
            )
            state.conversations[conversation.id] = conversation
            state.current_conversation_by_customer[conversation.customer_ref] = conversation.id
        elif event.kind == "inquiry_linked":
            state.conversations[_text(payload, "conversation_id")].inquiry_id = _text(
                payload, "inquiry_id"
            )
        elif event.kind == "message_received":
            message = CustomerMessage(
                id=_text(payload, "id"),
                conversation_id=_text(payload, "conversation_id"),
                source_message_id=_text(payload, "source_message_id"),
                redacted_text=_text(payload, "redacted_text"),
                received_at=event.occurred_at,
                accepted_for_processing=_boolean(payload, "accepted"),
                attachments=_attachments(payload),
                pending_drawing_analysis_task_id=_optional_text(
                    payload, "pending_drawing_analysis_task_id"
                ),
            )
            state.messages[message.id] = message
            state.message_id_by_source[message.source_message_id] = message.id
            state.conversations[message.conversation_id].message_ids.append(message.id)
        elif event.kind == "drawing_analysis_cancelled":
            message_id = _text(payload, "message_id")
            source_task_id = _text(payload, "source_task_id")
            superseded_by_message_id = _text(
                payload,
                "superseded_by_message_id",
            )
            cancelled_message = state.messages.get(message_id)
            superseding_message = state.messages.get(superseded_by_message_id)
            if cancelled_message is None or superseding_message is None:
                raise ValueError("drawing analysis cancellation message is missing")
            if (
                cancelled_message.conversation_id
                != superseding_message.conversation_id
            ):
                raise ValueError(
                    "drawing analysis cancellation must stay in one conversation"
                )
            if cancelled_message.pending_drawing_analysis_task_id != source_task_id:
                raise ValueError(
                    "drawing analysis cancellation does not match its pending task"
                )
            state.messages[cancelled_message.id] = replace(
                cancelled_message,
                pending_drawing_analysis_task_id=None,
            )
        elif event.kind == "drawing_analysis_recorded":
            analysis = _drawing_analysis(payload)
            message_id = _text(payload, "message_id")
            state.drawing_analyses_by_message.setdefault(message_id, {})[
                analysis.attachment_id
            ] = analysis
        elif event.kind == "drawing_reanalysis_requested":
            request = DrawingReanalysisRequest(
                id=_text(payload, "id"),
                command_id=_text(payload, "command_id"),
                message_id=_text(payload, "message_id"),
                base_revision_id=_text(payload, "base_revision_id"),
                source_task_id=_text(payload, "source_task_id"),
                attachment_sha256s=_strings(payload, "attachment_sha256s"),
                requested_at=event.occurred_at,
            )
            if request.id in state.drawing_reanalysis_requests:
                raise ValueError("duplicate drawing reanalysis request id")
            if request.command_id in state.drawing_reanalysis_request_id_by_command:
                raise ValueError("duplicate drawing reanalysis request command id")
            if request.message_id in (
                state.pending_drawing_reanalysis_request_id_by_message
            ):
                raise ValueError("drawing reanalysis request is already pending")
            active = _active_drawing_analysis_revision(state, request.message_id)
            if active is None or active.id != request.base_revision_id:
                raise ValueError("drawing reanalysis request base revision is inactive")
            request_message = state.messages.get(request.message_id)
            if request_message is None or request.attachment_sha256s != tuple(
                attachment.sha256 for attachment in request_message.attachments
            ):
                raise ValueError("drawing reanalysis request attachment hashes changed")
            state.drawing_reanalysis_requests[request.id] = request
            state.drawing_reanalysis_request_id_by_command[
                request.command_id
            ] = request.id
            state.pending_drawing_reanalysis_request_id_by_message[
                request.message_id
            ] = request.id
        elif event.kind == "drawing_reanalysis_cancelled":
            request_id = _text(payload, "request_id")
            message_id = _text(payload, "message_id")
            source_task_id = _text(payload, "source_task_id")
            superseded_by_message_id = _text(
                payload,
                "superseded_by_message_id",
            )
            cancelled_request = state.drawing_reanalysis_requests.get(request_id)
            superseding_message = state.messages.get(superseded_by_message_id)
            if cancelled_request is None or superseding_message is None:
                raise ValueError("drawing reanalysis cancellation source is missing")
            request_message = state.messages[cancelled_request.message_id]
            if (
                cancelled_request.message_id != message_id
                or cancelled_request.source_task_id != source_task_id
                or request_message.conversation_id
                != superseding_message.conversation_id
            ):
                raise ValueError(
                    "drawing reanalysis cancellation does not match its request"
                )
            if (
                state.pending_drawing_reanalysis_request_id_by_message.get(
                    cancelled_request.message_id
                )
                != cancelled_request.id
            ):
                raise ValueError("drawing reanalysis cancellation is not pending")
            state.pending_drawing_reanalysis_request_id_by_message.pop(
                cancelled_request.message_id
            )
        elif event.kind == "drawing_analysis_revision_recorded":
            revision = _drawing_analysis_revision(payload, event.occurred_at)
            if revision.id in state.drawing_analysis_revisions:
                raise ValueError("duplicate drawing analysis revision id")
            if revision.command_id in state.drawing_analysis_revision_id_by_command:
                raise ValueError("duplicate drawing analysis revision command id")
            explicit_revision_ids = state.drawing_analysis_revision_ids_by_message.get(
                revision.message_id
            )
            current = _active_drawing_analysis_revision(state, revision.message_id)
            if revision.version == 1:
                if explicit_revision_ids or revision.supersedes_revision_id is not None:
                    raise ValueError("initial drawing analysis revision must be first")
                if current is not None and current.analyses != revision.analyses:
                    raise ValueError(
                        "initial drawing analysis revision must match staged snapshots"
                    )
            else:
                if current is None:
                    raise ValueError("drawing reanalysis requires an existing revision")
                if not explicit_revision_ids:
                    _store_drawing_analysis_revision(
                        state,
                        current,
                        track_command=False,
                    )
                if (
                    revision.version != current.version + 1
                    or revision.supersedes_revision_id != current.id
                ):
                    raise ValueError(
                        "drawing analysis revision history is not append-only"
                    )
                pending_request_id = (
                    state.pending_drawing_reanalysis_request_id_by_message.get(
                        revision.message_id
                    )
                )
                if pending_request_id is not None:
                    pending_request = state.drawing_reanalysis_requests[
                        pending_request_id
                    ]
                    if (
                        pending_request.base_revision_id
                        != revision.supersedes_revision_id
                        or pending_request.source_task_id
                        != revision.source_task_id
                    ):
                        raise ValueError(
                            "drawing reanalysis revision does not match its request"
                        )
            revision_message = state.messages.get(revision.message_id)
            if revision_message is None:
                raise ValueError("drawing analysis revision message is missing")
            attachment_by_id = {
                item.id: item for item in revision_message.attachments
            }
            revision_by_attachment = {
                item.attachment_id: item for item in revision.analyses
            }
            if set(revision_by_attachment) != set(attachment_by_id) or any(
                attachment_by_id[attachment_id].sha256
                != analysis.attachment_sha256
                for attachment_id, analysis in revision_by_attachment.items()
            ):
                raise ValueError(
                    "drawing analysis revision must cover its message attachments"
                )
            _store_drawing_analysis_revision(state, revision)
            state.drawing_analyses_by_message[revision.message_id] = {
                analysis.attachment_id: analysis for analysis in revision.analyses
            }
            if revision.version > 1:
                state.pending_drawing_reanalysis_request_id_by_message.pop(
                    revision.message_id,
                    None,
                )
        elif event.kind == "drawing_review_decided":
            message_id = _text(payload, "message_id")
            analysis_revision_id = _optional_text(payload, "analysis_revision_id")
            if analysis_revision_id is None:
                active_revision = _active_drawing_analysis_revision(state, message_id)
                if active_revision is None:
                    raise ValueError("drawing review decision requires an analysis revision")
                analysis_revision_id = active_revision.id
            decision = DrawingReviewDecision(
                id=_text(payload, "id"),
                command_id=_text(payload, "command_id"),
                message_id=message_id,
                review_item_id=_text(payload, "review_item_id"),
                action=DrawingReviewDecisionAction(_text(payload, "action")),
                decided_by=_text(payload, "decided_by"),
                decided_at=event.occurred_at,
                candidate_id=_optional_text(payload, "candidate_id"),
                resolved_value=_optional_text(payload, "resolved_value"),
                subject_ref=_optional_text(payload, "subject_ref"),
                accepted_candidates=_accepted_drawing_review_candidates(payload),
                note=_text_allow_empty(payload, "note"),
                supersedes_decision_id=_optional_text(
                    payload,
                    "supersedes_decision_id",
                ),
                analysis_revision_id=analysis_revision_id,
                inherited_from_decision_id=_optional_text(
                    payload,
                    "inherited_from_decision_id",
                ),
            )
            if decision.id in state.drawing_review_decisions:
                raise ValueError("duplicate drawing review decision id")
            if decision.command_id in state.drawing_review_decision_id_by_command:
                raise ValueError("duplicate drawing review decision command id")
            review_item = _find_drawing_review_item(
                state,
                message_id=decision.message_id,
                review_item_id=decision.review_item_id,
                revision_id=analysis_revision_id,
                candidate_ids=_drawing_review_decision_candidate_ids(decision),
            )
            if decision.action is DrawingReviewDecisionAction.ACCEPT_CANDIDATES:
                normalized_assignments = _normalize_accepted_drawing_review_candidates(
                    review_item,
                    decision.accepted_candidates,
                )
                if not _drawing_review_assignments_match(
                    review_item,
                    decision.accepted_candidates,
                    normalized_assignments,
                ):
                    raise ValueError(
                        "drawing review accepted candidates are not normalized"
                    )
            if decision.candidate_id is not None:
                candidate = next(
                    (
                        item
                        for item in review_item.candidates
                        if item.id == decision.candidate_id
                    ),
                    None,
                )
                if candidate is None:
                    raise ValueError(
                        "drawing review candidate does not belong to the item"
                    )
                if not _drawing_review_candidate_values_match(
                    review_item.affected_field,
                    decision.resolved_value,
                    candidate.value,
                ):
                    raise ValueError(
                        "drawing review resolved value does not match its candidate"
                    )
            if decision.inherited_from_decision_id is not None:
                source = state.drawing_review_decisions.get(
                    decision.inherited_from_decision_id
                )
                if source is None or source.message_id != decision.message_id:
                    raise ValueError("inherited drawing review source is invalid")
                target_revision = _drawing_analysis_revision_by_id(
                    state,
                    decision.message_id,
                    analysis_revision_id,
                )
                if (
                    source.analysis_revision_id
                    != target_revision.supersedes_revision_id
                    or source.review_item_id != decision.review_item_id
                ):
                    raise ValueError(
                        "inherited drawing review must come from the prior revision item"
                    )
            history = state.drawing_review_decision_ids_by_item.setdefault(
                (analysis_revision_id, decision.review_item_id),
                [],
            )
            expected_supersedes = history[-1] if history else None
            if decision.supersedes_decision_id != expected_supersedes:
                raise ValueError("drawing review decision history is not append-only")
            state.drawing_review_decisions[decision.id] = decision
            state.drawing_review_decision_ordinal_by_id[decision.id] = ordinal
            history.append(decision.id)
            state.drawing_review_decision_id_by_command[decision.command_id] = decision.id
        elif event.kind == "drawing_review_carry_forward_evaluated":
            carry_forward = DrawingReviewCarryForwardEvaluation(
                id=_text(payload, "id"),
                source_revision_id=_text(payload, "source_revision_id"),
                target_revision_id=_text(payload, "target_revision_id"),
                source_decision_id=_text(payload, "source_decision_id"),
                source_review_item_id=_text(payload, "source_review_item_id"),
                status=DrawingReviewCarryForwardStatus(_text(payload, "status")),
                reason_code=_text(payload, "reason_code"),
                evaluated_at=event.occurred_at,
                target_review_item_id=_optional_text(
                    payload,
                    "target_review_item_id",
                ),
                target_decision_id=_optional_text(payload, "target_decision_id"),
            )
            if carry_forward.id in state.drawing_review_carry_forwards:
                raise ValueError("duplicate drawing review carry-forward id")
            source_revision = state.drawing_analysis_revisions.get(
                carry_forward.source_revision_id
            )
            carry_target_revision = state.drawing_analysis_revisions.get(
                carry_forward.target_revision_id
            )
            if source_revision is None or carry_target_revision is None:
                raise ValueError("drawing review carry-forward revision is missing")
            if carry_target_revision.supersedes_revision_id != source_revision.id:
                raise ValueError("drawing review carry-forward must target the next revision")
            source_decision = state.drawing_review_decisions.get(
                carry_forward.source_decision_id
            )
            if source_decision is None:
                raise ValueError("drawing review carry-forward source decision is missing")
            if (
                source_decision.analysis_revision_id != source_revision.id
                or source_decision.review_item_id
                != carry_forward.source_review_item_id
            ):
                raise ValueError("drawing review carry-forward source linkage is invalid")
            target_decision = (
                state.drawing_review_decisions.get(carry_forward.target_decision_id)
                if carry_forward.target_decision_id is not None
                else None
            )
            if (
                carry_forward.target_decision_id is not None
                and target_decision is None
            ):
                raise ValueError("drawing review carry-forward target decision is missing")
            if target_decision is not None and (
                target_decision.analysis_revision_id != carry_target_revision.id
                or target_decision.review_item_id
                != carry_forward.target_review_item_id
                or target_decision.inherited_from_decision_id != source_decision.id
            ):
                raise ValueError("drawing review carry-forward target linkage is invalid")
            if carry_forward.target_review_item_id is not None:
                _find_drawing_review_item(
                    state,
                    message_id=carry_target_revision.message_id,
                    review_item_id=carry_forward.target_review_item_id,
                    revision_id=carry_target_revision.id,
                )
            state.drawing_review_carry_forwards[carry_forward.id] = carry_forward
            state.drawing_review_carry_forward_ids_by_revision.setdefault(
                carry_forward.target_revision_id,
                [],
            ).append(carry_forward.id)
        elif event.kind == "drawing_quote_basis_recorded":
            active_drawing_message_id = _optional_text(
                payload,
                "active_drawing_message_id",
            )
            active_analysis_revision_id = _optional_text(
                payload,
                "active_analysis_revision_id",
            )
            if (
                active_analysis_revision_id is None
                and active_drawing_message_id is not None
            ):
                active_revision = _active_drawing_analysis_revision(
                    state,
                    active_drawing_message_id,
                )
                active_analysis_revision_id = (
                    active_revision.id if active_revision is not None else None
                )
            basis = DrawingQuoteBasis(
                id=_text(payload, "id"),
                command_id=_text(payload, "command_id"),
                conversation_id=_text(payload, "conversation_id"),
                inquiry_id=_text(payload, "inquiry_id"),
                quote_version=_integer(payload, "quote_version"),
                active_drawing_message_id=active_drawing_message_id,
                active_analysis_revision_id=active_analysis_revision_id,
                attachment_fingerprint=_text(payload, "attachment_fingerprint"),
                fact_digest=_text(payload, "fact_digest"),
                decision_ids=_strings(payload, "decision_ids"),
                workspace_revision=_integer(payload, "workspace_revision"),
                recorded_at=event.occurred_at,
            )
            conversation = self._conversation(state, basis.conversation_id)
            if conversation.inquiry_id != basis.inquiry_id:
                raise ValueError("drawing quote basis does not match its inquiry")
            key = (basis.inquiry_id, basis.quote_version)
            if key in state.drawing_quote_bases:
                raise ValueError("duplicate drawing quote basis")
            if basis.command_id in state.drawing_quote_basis_id_by_command:
                raise ValueError("duplicate drawing quote basis command id")
            state.drawing_quote_bases[key] = basis
            state.drawing_quote_basis_id_by_command[basis.command_id] = basis.id
        elif event.kind == "drawing_quote_basis_validated":
            validation = DrawingQuoteBasisValidation(
                id=_text(payload, "id"),
                command_id=_text(payload, "command_id"),
                basis_id=_text(payload, "basis_id"),
                conversation_id=_text(payload, "conversation_id"),
                inquiry_id=_text(payload, "inquiry_id"),
                quote_version=_integer(payload, "quote_version"),
                validated_by=_text(payload, "validated_by"),
                workspace_revision=_integer(payload, "workspace_revision"),
                validated_at=event.occurred_at,
            )
            quote_key = (validation.inquiry_id, validation.quote_version)
            frozen_basis = state.drawing_quote_bases.get(quote_key)
            if frozen_basis is None or frozen_basis.id != validation.basis_id:
                raise ValueError(
                    "drawing quote basis validation requires its frozen basis"
                )
            if validation.conversation_id != frozen_basis.conversation_id:
                raise ValueError(
                    "drawing quote basis validation conversation does not match"
                )
            if validation.id in state.drawing_quote_basis_validations:
                raise ValueError("duplicate drawing quote basis validation")
            if (
                validation.command_id
                in state.drawing_quote_basis_validation_id_by_command
            ):
                raise ValueError(
                    "duplicate drawing quote basis validation command id"
                )
            state.drawing_quote_basis_validations[validation.id] = validation
            state.drawing_quote_basis_validation_ids_by_quote.setdefault(
                quote_key,
                [],
            ).append(validation.id)
            state.drawing_quote_basis_validation_id_by_command[
                validation.command_id
            ] = validation.id
        elif event.kind == "manufacturing_analysis_recorded":
            manufacturing_analysis = manufacturing_analysis_from_payload(
                dict(payload),
                created_at=event.occurred_at,
            )
            if manufacturing_analysis.conversation_id not in state.conversations:
                raise ValueError(
                    "manufacturing analysis references an unknown conversation"
                )
            existing = state.manufacturing_analyses.get(manufacturing_analysis.id)
            if existing is not None and existing != manufacturing_analysis:
                raise ValueError("manufacturing analysis identity is not immutable")
            if existing is None:
                state.manufacturing_analyses[
                    manufacturing_analysis.id
                ] = manufacturing_analysis
                state.manufacturing_analysis_ids_by_conversation.setdefault(
                    manufacturing_analysis.conversation_id,
                    [],
                ).append(manufacturing_analysis.id)
        elif event.kind == "manufacturing_work_resolved":
            resolution = ManufacturingWorkResolution(
                id=_text(payload, "id"),
                command_id=_text(payload, "command_id"),
                conversation_id=_text(payload, "conversation_id"),
                manufacturing_analysis_id=_text(
                    payload,
                    "manufacturing_analysis_id",
                ),
                expected_case_fingerprint=_text(
                    payload,
                    "expected_case_fingerprint",
                ),
                work_item_keys=_strings(payload, "work_item_keys"),
                note=_text_allow_empty(payload, "note"),
                resolved_by=_text(payload, "resolved_by"),
                resolved_at=event.occurred_at,
            )
            resolved_analysis = state.manufacturing_analyses.get(
                resolution.manufacturing_analysis_id
            )
            if (
                resolved_analysis is None
                or resolved_analysis.conversation_id != resolution.conversation_id
            ):
                raise ValueError(
                    "manufacturing work resolution references an invalid analysis"
                )
            if (
                resolved_analysis.case_fingerprint
                != resolution.expected_case_fingerprint
            ):
                raise ValueError(
                    "manufacturing work resolution fingerprint changed"
                )
            resolved_items = {
                item.key: item for item in resolved_analysis.manual_work_items
            }
            if any(
                key not in resolved_items
                or resolved_items[key].work_type
                is not ManualWorkType.INTERNAL_ENGINEERING
                or resolved_items[key].state is not ManualWorkState.OPEN
                or not resolved_items[key].owner_action_required
                for key in resolution.work_item_keys
            ):
                raise ValueError(
                    "manufacturing work resolution references invalid work"
                )
            if any(
                key in _resolved_manufacturing_work_keys(
                    state,
                    resolution.manufacturing_analysis_id,
                )
                for key in resolution.work_item_keys
            ):
                raise ValueError("manufacturing work item is already resolved")
            if (
                resolution.id in state.manufacturing_work_resolutions
                or resolution.command_id
                in state.manufacturing_work_resolution_id_by_command
            ):
                raise ValueError("duplicate manufacturing work resolution")
            state.manufacturing_work_resolutions[resolution.id] = resolution
            state.manufacturing_work_resolution_ids_by_analysis.setdefault(
                resolution.manufacturing_analysis_id,
                [],
            ).append(resolution.id)
            state.manufacturing_work_resolution_id_by_command[
                resolution.command_id
            ] = resolution.id
        elif event.kind == "owner_reply_sent":
            conversation_id = _text(payload, "conversation_id")
            message_id = _text(payload, "message_id")
            if conversation_id not in state.conversations:
                raise ValueError("owner reply references an unknown conversation")
            if message_id not in state.messages:
                raise ValueError("owner reply references an unknown message")
            if state.messages[message_id].conversation_id != conversation_id:
                raise ValueError("owner reply message belongs to another conversation")
            analysis_id = _text(payload, "manufacturing_analysis_id")
            manufacturing_analysis_ref = state.manufacturing_analyses.get(analysis_id)
            if (
                manufacturing_analysis_ref is None
                or manufacturing_analysis_ref.conversation_id != conversation_id
            ):
                raise ValueError("owner reply references an invalid manufacturing analysis")
            owner_reply_command_id = _text(payload, "command_id")
            if owner_reply_command_id in state.owner_reply_response_id_by_command:
                raise ValueError("duplicate owner reply command id")
            guided_fields, sent_manufacturing_question_keys = (
                _guided_and_manufacturing_question_keys(payload)
            )
            available_question_keys = {
                item.key
                for item in manufacturing_analysis_ref.manual_work_items
                if item.work_type is ManualWorkType.CUSTOMER_QUESTION
            }
            unknown_question_keys = sorted(
                set(sent_manufacturing_question_keys)
                - available_question_keys
            )
            if unknown_question_keys:
                raise ValueError(
                    "owner reply references unknown manufacturing question keys"
                )
            response = AgentResponse(
                id=_text(payload, "id"),
                run_id=f"owner-reply:{_text(payload, 'id')}",
                message_id=message_id,
                conversation_id=conversation_id,
                action=TrialAgentAction.REPLY,
                redacted_text=_text(payload, "redacted_text"),
                requested_fields=(),
                guided_fields=guided_fields,
                created_at=event.occurred_at,
                customer_intent=None,
                sent_manufacturing_question_keys=(
                    sent_manufacturing_question_keys
                ),
                origin=ResponseOrigin.OWNER,
                manufacturing_analysis_id=analysis_id,
                sent_by=_text(payload, "sent_by"),
            )
            if response.id in state.responses:
                raise ValueError("duplicate owner reply response id")
            state.responses[response.id] = response
            state.response_ordinal_by_id[response.id] = ordinal
            state.response_ids_by_message.setdefault(message_id, []).append(response.id)
            state.conversations[conversation_id].response_ids.append(response.id)
            state.conversations[conversation_id].guided_fields.update(
                response.guided_fields
            )
            state.conversations[
                conversation_id
            ].sent_manufacturing_question_keys.update(
                response.sent_manufacturing_question_keys
            )
            state.owner_reply_response_id_by_command[
                owner_reply_command_id
            ] = response.id
        elif event.kind == "conversation_closed":
            conversation = state.conversations[_text(payload, "conversation_id")]
            conversation.status = ConversationStatus.CLOSED
            conversation.closure_reason = ConversationClosureReason(_text(payload, "reason"))
        elif event.kind == "work_queued":
            work = WorkItem(
                id=_text(payload, "id"),
                conversation_id=_text(payload, "conversation_id"),
                message_id=_text(payload, "message_id"),
                status=WorkStatus.PENDING,
                created_at=event.occurred_at,
                trigger=WorkTrigger(
                    str(payload.get("trigger", WorkTrigger.CUSTOMER_MESSAGE.value))
                ),
                analysis_revision_id=_optional_text(
                    payload,
                    "analysis_revision_id",
                ),
            )
            state.work_items[work.id] = work
            if work.trigger is WorkTrigger.DRAWING_ANALYSIS_COMPLETED:
                if work.analysis_revision_id is None:
                    state.drawing_followup_work_id_by_message[work.message_id] = work.id
                else:
                    if work.analysis_revision_id not in state.drawing_analysis_revisions:
                        raise ValueError(
                            "drawing follow-up work requires its analysis revision"
                        )
                    revision = state.drawing_analysis_revisions[
                        work.analysis_revision_id
                    ]
                    state.drawing_reanalysis_followup_work_id_by_revision[
                        work.analysis_revision_id
                    ] = work.id
                    if revision.version == 1:
                        state.drawing_followup_work_id_by_message[
                            revision.message_id
                        ] = work.id
            elif work.trigger is WorkTrigger.MANUFACTURING_INPUT_CHANGED:
                refresh_command_id = _text(payload, "refresh_command_id")
                if refresh_command_id in state.manufacturing_refresh_work_id_by_command:
                    raise ValueError("duplicate manufacturing refresh command id")
                state.manufacturing_refresh_work_id_by_command[
                    refresh_command_id
                ] = work.id
            else:
                state.work_id_by_message[work.message_id] = work.id
        elif event.kind == "work_claimed":
            work_id = _text(payload, "work_item_id")
            state.work_items[work_id] = replace(
                state.work_items[work_id],
                status=WorkStatus.CLAIMED,
                worker_id=_text(payload, "worker_id"),
                claimed_at=event.occurred_at,
            )
        elif event.kind == "work_completed":
            self._set_work_status(state, _text(payload, "work_item_id"), WorkStatus.COMPLETED)
        elif event.kind == "work_failed":
            self._set_work_status(state, _text(payload, "work_item_id"), WorkStatus.FAILED)
        elif event.kind == "work_cancelled":
            self._set_work_status(state, _text(payload, "work_item_id"), WorkStatus.CANCELLED)
        elif event.kind == "work_retried":
            work_id = _text(payload, "work_item_id")
            state.work_items[work_id] = replace(
                state.work_items[work_id],
                status=WorkStatus.PENDING,
                worker_id=None,
                claimed_at=None,
            )
        elif event.kind == "run_started":
            run = AgentRun(
                id=_text(payload, "id"),
                work_item_id=_text(payload, "work_item_id"),
                conversation_id=_text(payload, "conversation_id"),
                message_id=_text(payload, "message_id"),
                model_name=_text(payload, "model_name"),
                prompt_version=_text(payload, "prompt_version"),
                skill_versions=_strings(payload, "skill_versions"),
                rule_version=_text(payload, "rule_version"),
                code_version=_text(payload, "code_version"),
                status=AgentRunStatus.RUNNING,
                started_at=event.occurred_at,
            )
            state.runs[run.id] = run
            state.run_ids_in_order.append(run.id)
            state.nodes_by_run[run.id] = []
        elif event.kind == "drawing_input_frozen":
            source_message_id = _optional_text(payload, "source_message_id")
            analysis_revision_id = _optional_text(
                payload,
                "analysis_revision_id",
            )
            if source_message_id is not None and analysis_revision_id is None:
                active_revision = _active_drawing_analysis_revision(
                    state,
                    source_message_id,
                )
                analysis_revision_id = (
                    active_revision.id if active_revision is not None else None
                )
            frozen = FrozenDrawingInput(
                run_id=_text(payload, "run_id"),
                source_message_id=source_message_id,
                decision_ids=_strings(payload, "decision_ids"),
                frozen_at=event.occurred_at,
                analysis_revision_id=analysis_revision_id,
            )
            frozen_run = state.runs.get(frozen.run_id)
            if frozen_run is None:
                raise ValueError("frozen drawing input references an unknown Agent run")
            if frozen_run.status is not AgentRunStatus.RUNNING:
                raise ValueError(
                    "drawing input can only be frozen for a running Agent run"
                )
            if frozen.run_id in state.frozen_drawing_input_by_run:
                raise ValueError("duplicate frozen drawing input for Agent run")
            _validate_frozen_drawing_input(state, frozen)
            state.frozen_drawing_input_by_run[frozen.run_id] = frozen
        elif event.kind == "agent_completion_prepared":
            preparation = _prepared_agent_completion_from_payload(
                payload,
                prepared_at=event.occurred_at,
            )
            prepared_run = state.runs.get(preparation.run_id)
            if prepared_run is None:
                raise ValueError(
                    "prepared completion references an unknown Agent run"
                )
            if prepared_run.status is not AgentRunStatus.RUNNING:
                raise ValueError(
                    "prepared completion references a finished Agent run"
                )
            if preparation.run_id in state.prepared_agent_completion_id_by_run:
                raise ValueError("duplicate prepared completion for Agent run")
            state.prepared_agent_completions[preparation.id] = preparation
            state.prepared_agent_completion_id_by_run[
                preparation.run_id
            ] = preparation.id
        elif event.kind == "primary_graph_recovery_settled":
            preparation_id = _text(payload, "preparation_id")
            if preparation_id not in state.prepared_agent_completions:
                raise ValueError(
                    "primary Graph recovery references an unknown preparation"
                )
            status = _text(payload, "status")
            if status not in {"completed", "paused", "stale"}:
                raise ValueError("primary Graph recovery status is invalid")
            if preparation_id in state.settled_primary_graph_recovery_ids:
                raise ValueError("duplicate primary Graph recovery settlement")
            state.settled_primary_graph_recovery_ids.add(preparation_id)
        elif event.kind == "node_recorded":
            node = AgentNode(
                sequence=_integer(payload, "sequence"),
                name=_text(payload, "name"),
                status=NodeStatus(_text(payload, "status")),
                duration_ms=_integer(payload, "duration_ms"),
                input_summary=_summary(payload, "input_summary"),
                output_summary=_summary(payload, "output_summary"),
                evidence_refs=_strings(payload, "evidence_refs"),
                observed_at=event.occurred_at,
                input_tokens=_integer(payload, "input_tokens"),
                output_tokens=_integer(payload, "output_tokens"),
                estimated_cost_micros=_integer(payload, "estimated_cost_micros"),
                error_code=_optional_text(payload, "error_code"),
            )
            state.nodes_by_run[_text(payload, "run_id")].append(node)
        elif event.kind == "run_completed":
            run_id = _text(payload, "run_id")
            run = state.runs[run_id]
            state.runs[run_id] = replace(
                run,
                status=AgentRunStatus.COMPLETED,
                completed_at=event.occurred_at,
            )
            guided_fields, sent_manufacturing_question_keys = (
                _guided_and_manufacturing_question_keys(payload)
            )
            requested_fields = _strings(payload, "requested_fields")
            validate_sent_manufacturing_question_keys(
                requested_fields=requested_fields,
                question_keys=sent_manufacturing_question_keys,
            )
            response = AgentResponse(
                id=_text(payload, "response_id"),
                run_id=run_id,
                message_id=run.message_id,
                conversation_id=run.conversation_id,
                action=TrialAgentAction(_text(payload, "action")),
                redacted_text=_text(payload, "redacted_text"),
                requested_fields=requested_fields,
                guided_fields=guided_fields,
                created_at=event.occurred_at,
                customer_intent=_optional_enum(payload, "customer_intent", CustomerIntent),
                sent_manufacturing_question_keys=(
                    sent_manufacturing_question_keys
                ),
            )
            state.responses[response.id] = response
            state.response_ordinal_by_id[response.id] = ordinal
            state.response_ids_by_message.setdefault(response.message_id, []).append(
                response.id
            )
            conversation = state.conversations[response.conversation_id]
            conversation.response_ids.append(response.id)
            conversation.guided_fields.update(response.guided_fields)
            conversation.sent_manufacturing_question_keys.update(
                response.sent_manufacturing_question_keys
            )
            for item in _object_list(payload, "candidates"):
                entry = CandidateHistoryEntry(
                    id=_text(item, "id"),
                    value=_text(item, "value"),
                    source_message_id=_text(item, "source_message_id"),
                    response_id=response.id,
                    confirmed=_boolean(item, "confirmed"),
                    recorded_at=event.occurred_at,
                    evidence_ref=_optional_text(item, "evidence_ref"),
                )
                field_name = _text(item, "field")
                state.candidate_records.setdefault(response.conversation_id, {}).setdefault(
                    field_name, []
                ).append(_CandidateRecord(entry=entry, ordinal=ordinal))
                if entry.confirmed:
                    state.confirmed_candidate_by_field[(response.conversation_id, field_name)] = (
                        entry.id,
                        ordinal,
                    )
        elif event.kind == "run_completed_without_response":
            run_id = _text(payload, "run_id")
            run = state.runs[run_id]
            state.runs[run_id] = replace(
                run,
                status=AgentRunStatus.COMPLETED,
                completed_at=event.occurred_at,
            )
        elif event.kind == "run_failed":
            run_id = _text(payload, "run_id")
            state.runs[run_id] = replace(
                state.runs[run_id],
                status=AgentRunStatus.FAILED,
                completed_at=event.occurred_at,
                error_code=_text(payload, "error_code"),
            )
        elif event.kind == "candidate_confirmed":
            candidate_key = (
                _text(payload, "conversation_id"),
                _text(payload, "field"),
            )
            state.confirmed_candidate_by_field[candidate_key] = (
                _text(payload, "candidate_entry_id"),
                ordinal,
            )
        elif event.kind == "response_evaluated":
            expected = _optional_text(payload, "expected_action")
            evaluation = ResponseEvaluation(
                id=_text(payload, "id"),
                response_id=_text(payload, "response_id"),
                verdict=EvaluationVerdict(_text(payload, "verdict")),
                expected_action=TrialAgentAction(expected) if expected else None,
                expected_fields=_strings(payload, "expected_fields"),
                expected_candidates=_summary(payload, "expected_candidates"),
                issue_tags=_strings(payload, "issue_tags"),
                note=_text_allow_empty(payload, "note"),
                evaluated_at=event.occurred_at,
            )
            state.evaluations[evaluation.id] = evaluation
            state.evaluation_ids_in_order.append(evaluation.id)
            command_id = _optional_text(payload, "command_id")
            if command_id is not None:
                state.evaluation_id_by_command[command_id] = evaluation.id
        elif event.kind == "owner_task_opened":
            task = OwnerTask(
                id=_text(payload, "id"),
                conversation_id=_text(payload, "conversation_id"),
                response_id=_text(payload, "response_id"),
                kind=OwnerTaskKind(_text(payload, "kind")),
                status=OwnerTaskStatus.OPEN,
                created_at=event.occurred_at,
                reason_code=_optional_text(payload, "reason_code"),
            )
            state.owner_tasks[task.id] = task
            state.conversations[task.conversation_id].owner_task_ids.append(task.id)
        elif event.kind == "owner_task_resolved":
            task_id = _text(payload, "id")
            resolved_task = state.owner_tasks.get(task_id)
            if resolved_task is None:
                raise ValueError("owner task resolution references an unknown task")
            if resolved_task.status is not OwnerTaskStatus.OPEN:
                raise ValueError("only an open owner task can be resolved")
            state.owner_tasks[task_id] = replace(
                resolved_task,
                status=OwnerTaskStatus.RESOLVED,
            )
        elif event.kind == "customer_confirmation_backfilled":
            # This was a one-off repair event emitted by a retired local script.
            # Keep historical logs replayable without reviving that deleted
            # projection or weakening rejection of any other unknown event.
            pass
        else:
            raise ValueError(f"unknown trial event kind: {event.kind}")

    @staticmethod
    def _set_work_status(state: _State, work_id: str, status: WorkStatus) -> None:
        state.work_items[work_id] = replace(state.work_items[work_id], status=status)

    def _new_conversation(
        self,
        command: ReceiveCustomerMessage,
        *,
        reopened_from: str | None,
    ) -> _Conversation:
        return _Conversation(
            id=self._new_id(),
            customer_ref=command.customer_ref,
            opened_at=command.received_at,
            reopened_from=reopened_from,
            channel=command.channel,
        )

    @staticmethod
    def _conversation_opened_event(conversation: _Conversation) -> StoredTrialEvent:
        return _event(
            "conversation_opened",
            conversation.opened_at,
            {
                "id": conversation.id,
                "customer_ref": conversation.customer_ref,
                "reopened_from": conversation.reopened_from,
                "channel": conversation.channel.value,
            },
        )

    def _is_spam(
        self,
        state: _State,
        conversation: _Conversation,
        command: ReceiveCustomerMessage,
    ) -> bool:
        normalized = " ".join(command.redacted_text.casefold().split())
        start = command.received_at - self._spam_window
        repeated = 1
        for message_id in conversation.message_ids:
            message = state.messages[message_id]
            if message.received_at < start or message.received_at > command.received_at:
                continue
            previous = " ".join(message.redacted_text.casefold().split())
            if previous == normalized:
                repeated += 1
        return repeated >= self._spam_repeat_limit

    def _receipt_for_source(self, state: _State, source_id: str) -> MessageReceipt | None:
        message_id = state.message_id_by_source.get(source_id)
        if message_id is None:
            return None
        message = state.messages[message_id]
        conversation = state.conversations[message.conversation_id]
        return MessageReceipt(
            conversation_id=conversation.id,
            message_id=message.id,
            work_item_id=state.work_id_by_message.get(message.id),
            accepted_for_processing=message.accepted_for_processing,
            closed_reason=(
                conversation.closure_reason.value
                if not message.accepted_for_processing and conversation.closure_reason
                else None
            ),
            reopened_from_conversation_id=conversation.reopened_from,
        )

    @staticmethod
    def _conversation(state: _State, conversation_id: str) -> _Conversation:
        try:
            return state.conversations[conversation_id]
        except KeyError as error:
            raise KeyError(conversation_id) from error

    @staticmethod
    def _work_item(state: _State, work_item_id: str) -> WorkItem:
        try:
            return state.work_items[work_item_id]
        except KeyError as error:
            raise KeyError(work_item_id) from error

    @staticmethod
    def _run(state: _State, run_id: str) -> AgentRun:
        try:
            return state.runs[run_id]
        except KeyError as error:
            raise KeyError(run_id) from error

    def _conversation_view(
        self,
        state: _State,
        conversation: _Conversation,
    ) -> ConversationView:
        evaluations = tuple(
            state.evaluations[evaluation_id]
            for evaluation_id in state.evaluation_ids_in_order
            if state.responses[state.evaluations[evaluation_id].response_id].conversation_id
            == conversation.id
        )
        return ConversationView(
            id=conversation.id,
            inquiry_id=conversation.inquiry_id,
            customer_ref=conversation.customer_ref,
            status=conversation.status,
            closure_reason=conversation.closure_reason,
            reopened_from_conversation_id=conversation.reopened_from,
            messages=tuple(state.messages[item] for item in conversation.message_ids),
            responses=tuple(state.responses[item] for item in conversation.response_ids),
            requirements=self._requirements(state, conversation.id),
            evaluations=evaluations,
            guided_fields=tuple(sorted(conversation.guided_fields)),
            owner_tasks=tuple(state.owner_tasks[item] for item in conversation.owner_task_ids),
            sent_manufacturing_question_keys=tuple(
                sorted(conversation.sent_manufacturing_question_keys)
            ),
            channel=conversation.channel,
        )

    @staticmethod
    def _turns(state: _State, conversation: _Conversation) -> tuple[ConversationTurn, ...]:
        turns: list[ConversationTurn] = []
        for message_id in conversation.message_ids:
            message = state.messages[message_id]
            if not message.accepted_for_processing:
                continue
            response_ids = state.response_ids_by_message.get(message.id, ())
            if not response_ids:
                turns.append(
                    ConversationTurn(
                        customer_message_id=message.id,
                        customer_text=message.redacted_text,
                        customer_received_at=message.received_at,
                        agent_response_id=None,
                        agent_response_text=None,
                        agent_action=None,
                    )
                )
                continue
            turns.extend(
                ConversationTurn(
                    customer_message_id=message.id,
                    customer_text=message.redacted_text,
                    customer_received_at=message.received_at,
                    agent_response_id=response.id,
                    agent_response_text=response.redacted_text,
                    agent_action=response.action,
                )
                for response in (state.responses[item] for item in response_ids)
            )
        return tuple(turns)

    def _turns_for_replay(
        self,
        state: _State,
        conversation: _Conversation,
        target_response_id: str,
    ) -> tuple[ConversationTurn, ...]:
        turns: list[ConversationTurn] = []
        for turn in self._turns(state, conversation):
            if turn.agent_response_id == target_response_id:
                turns.append(
                    replace(
                        turn,
                        agent_response_id=None,
                        agent_response_text=None,
                        agent_action=None,
                    )
                )
                break
            turns.append(turn)
        return tuple(turns)

    def _requirements(
        self,
        state: _State,
        conversation_id: str,
        *,
        allowed_response_ids: frozenset[str] | None = None,
    ) -> tuple[CandidateRequirement, ...]:
        by_field = state.candidate_records.get(conversation_id, {})
        requirements = []
        for field_name in sorted(by_field):
            if allowed_response_ids is None:
                requirements.append(self._requirement_for(state, conversation_id, field_name))
            else:
                records = tuple(
                    record
                    for record in by_field[field_name]
                    if record.entry.response_id in allowed_response_ids
                )
                if records:
                    requirements.append(
                        self._resolve_requirement(
                            field_name,
                            records,
                            confirmed=None,
                        )
                    )
        return tuple(requirements)

    def _requirement_for(
        self,
        state: _State,
        conversation_id: str,
        field_name: str,
    ) -> CandidateRequirement:
        records = tuple(state.candidate_records.get(conversation_id, {}).get(field_name, ()))
        if not records:
            raise KeyError(field_name)
        confirmed = state.confirmed_candidate_by_field.get((conversation_id, field_name))
        return self._resolve_requirement(field_name, records, confirmed)

    @staticmethod
    def _resolve_requirement(
        field_name: str,
        records: tuple[_CandidateRecord, ...],
        confirmed: tuple[str, int] | None,
    ) -> CandidateRequirement:
        entries = tuple(record.entry for record in records)
        selected: _CandidateRecord | None = None
        confirmation_ordinal = -1
        if confirmed is not None:
            selected_id, confirmation_ordinal = confirmed
            selected = next(
                (record for record in records if record.entry.id == selected_id),
                None,
            )
        if selected is None:
            distinct: list[str] = []
            for entry in entries:
                if not any(
                    _candidate_values_equivalent(
                        field_name,
                        existing,
                        entry.value,
                    )
                    for existing in distinct
                ):
                    distinct.append(entry.value)
            return CandidateRequirement(
                field=field_name,
                current_value=entries[-1].value if len(distinct) == 1 else None,
                current_value_confirmed=False,
                has_conflict=len(distinct) > 1,
                history=entries,
            )
        contradictory_later = any(
            record.ordinal > confirmation_ordinal
            and not _candidate_values_equivalent(
                field_name,
                record.entry.value,
                selected.entry.value,
            )
            for record in records
        )
        return CandidateRequirement(
            field=field_name,
            current_value=None if contradictory_later else selected.entry.value,
            current_value_confirmed=not contradictory_later,
            has_conflict=contradictory_later,
            history=tuple(
                replace(entry, confirmed=entry.id == selected.entry.id) for entry in entries
            ),
        )

    @staticmethod
    def _run_view(state: _State, run: AgentRun) -> AgentRunView:
        nodes = tuple(state.nodes_by_run.get(run.id, ()))
        return AgentRunView(
            run=run,
            nodes=nodes,
            total_input_tokens=sum(item.input_tokens for item in nodes),
            total_output_tokens=sum(item.output_tokens for item in nodes),
            estimated_cost_micros=sum(item.estimated_cost_micros for item in nodes),
        )


def _candidate_values_equivalent(
    field_name: str,
    left: str,
    right: str,
) -> bool:
    if left == right:
        return True
    if field_name != "surface_treatment":
        return False
    canonical_left = canonical_fact_value(
        DrawingFactKind.SURFACE_TREATMENT,
        left,
    )
    canonical_right = canonical_fact_value(
        DrawingFactKind.SURFACE_TREATMENT,
        right,
    )
    return (
        canonical_left == canonical_right
        or canonical_left.startswith(canonical_right)
        or canonical_right.startswith(canonical_left)
    )


def _owner_task_kind(
    action: TrialAgentAction,
    intent: CustomerIntent | None,
) -> OwnerTaskKind | None:
    if intent is CustomerIntent.QUOTE_ACCEPTANCE:
        return OwnerTaskKind.QUOTE_ACCEPTANCE_CONFIRMATION
    if intent is CustomerIntent.PRICE_NEGOTIATION:
        return OwnerTaskKind.PRICE_NEGOTIATION
    if intent is CustomerIntent.QUOTE_REJECTION:
        return OwnerTaskKind.QUOTE_REJECTION_REVIEW
    if action is TrialAgentAction.HANDOFF_TO_OWNER:
        return OwnerTaskKind.HUMAN_HANDOFF
    return None


def _frozen_drawing_input(
    state: _State,
    run_id: str,
    *,
    expected_conversation_id: str,
) -> tuple[str | None, str | None, tuple[str, ...]] | None:
    frozen = state.frozen_drawing_input_by_run.get(run_id)
    if frozen is not None:
        _validate_frozen_drawing_input(
            state,
            frozen,
            expected_conversation_id=expected_conversation_id,
        )
        return (
            frozen.source_message_id,
            frozen.analysis_revision_id,
            frozen.decision_ids,
        )

    return _legacy_frozen_drawing_input(
        state,
        run_id,
        expected_conversation_id=expected_conversation_id,
    )


def _legacy_frozen_drawing_input(
    state: _State,
    run_id: str,
    *,
    expected_conversation_id: str,
) -> tuple[str | None, str | None, tuple[str, ...]] | None:
    """Read the transitional trace-node format written before the typed event."""

    node = next(
        (
            item
            for item in reversed(state.nodes_by_run.get(run_id, ()))
            if item.name == "drawing_context_frozen"
        ),
        None,
    )
    if node is None:
        return None
    summary = dict(node.output_summary)
    raw_source_message_id = summary.get("source_message_id")
    raw_decision_ids = summary.get("decision_ids")
    if raw_source_message_id is None or raw_decision_ids is None:
        raise ValueError("frozen drawing context node is incomplete")
    source_message_id = (
        None if raw_source_message_id == "none" else raw_source_message_id
    )
    if source_message_id is not None and source_message_id not in state.messages:
        raise ValueError("frozen drawing context references an unknown message")
    decision_ids = (
        ()
        if raw_decision_ids == "none"
        else tuple(item for item in raw_decision_ids.split(",") if item)
    )
    analysis_revision_id: str | None = None
    if source_message_id is not None:
        revisions = _drawing_analysis_revisions(state, source_message_id)
        if revisions:
            # This fallback only reads trace nodes written before typed drawing
            # input events existed. Those nodes always consumed the original V1;
            # wall-clock timestamps cannot safely order later reanalysis events.
            analysis_revision_id = revisions[0].id
    legacy = FrozenDrawingInput(
        run_id=run_id,
        source_message_id=source_message_id,
        decision_ids=decision_ids,
        frozen_at=node.observed_at,
        analysis_revision_id=analysis_revision_id,
    )
    _validate_frozen_drawing_input(
        state,
        legacy,
        expected_conversation_id=expected_conversation_id,
    )
    return source_message_id, analysis_revision_id, decision_ids


def _validate_frozen_drawing_input(
    state: _State,
    frozen: FrozenDrawingInput,
    *,
    expected_conversation_id: str | None = None,
) -> None:
    run = state.runs.get(frozen.run_id)
    if run is None:
        raise ValueError("frozen drawing input references an unknown Agent run")
    conversation_id = expected_conversation_id or run.conversation_id
    if run.conversation_id != conversation_id:
        raise ValueError("frozen drawing input does not match the replay conversation")
    if frozen.source_message_id is None:
        return
    source_message = state.messages.get(frozen.source_message_id)
    if source_message is None:
        raise ValueError("frozen drawing input references an unknown message")
    if source_message.conversation_id != conversation_id:
        raise ValueError("frozen drawing message does not belong to the Agent conversation")
    if frozen.analysis_revision_id is None:
        raise ValueError("frozen drawing message requires an analysis revision")
    _drawing_analysis_revision_by_id(
        state,
        frozen.source_message_id,
        frozen.analysis_revision_id,
    )
    decisions: list[DrawingReviewDecision] = []
    for decision_id in frozen.decision_ids:
        decision = state.drawing_review_decisions.get(decision_id)
        if decision is None:
            raise ValueError("frozen drawing input references an unknown decision")
        decisions.append(decision)
    if any(
        decision.message_id != frozen.source_message_id for decision in decisions
    ):
        raise ValueError("frozen drawing decision does not match its source message")
    if any(
        decision.analysis_revision_id != frozen.analysis_revision_id
        for decision in decisions
    ):
        raise ValueError("frozen drawing decision does not match its analysis revision")


def _require_current_frozen_drawing_input(state: _State, run_id: str) -> None:
    frozen = state.frozen_drawing_input_by_run.get(run_id)
    if frozen is None or frozen.source_message_id is None:
        return
    run = state.runs[run_id]
    conversation = state.conversations[run.conversation_id]
    active_message_id = _active_drawing_message_id(state, conversation)
    if active_message_id != frozen.source_message_id:
        raise TrialDrawingInputStale(
            "Agent response used a drawing message that is no longer active"
        )
    active_revision = _active_drawing_analysis_revision(
        state,
        frozen.source_message_id,
    )
    if (
        active_revision is None
        or active_revision.id != frozen.analysis_revision_id
    ):
        raise TrialDrawingInputStale(
            "Agent response used an inactive drawing analysis revision"
        )
    current_decision_ids = {
        decision.id
        for decision in _effective_drawing_review_decisions(
            state,
            active_revision.id,
        )
    }
    if current_decision_ids != set(frozen.decision_ids):
        raise TrialDrawingInputStale(
            "Agent response used drawing review decisions that have changed"
        )


def _require_work_not_superseded(state: _State, work: WorkItem) -> None:
    if work.trigger is not WorkTrigger.DRAWING_ANALYSIS_COMPLETED:
        return
    conversation = state.conversations[work.conversation_id]
    message_index = conversation.message_ids.index(work.message_id)
    if any(
        state.messages[message_id].accepted_for_processing
        for message_id in conversation.message_ids[message_index + 1 :]
    ):
        raise TrialWorkSuperseded(
            "drawing follow-up was superseded by a newer customer message"
        )


def _response_was_sent_while_drawing_processing(
    state: _State,
    response: AgentResponse,
) -> bool:
    run = state.runs[response.run_id]
    work = state.work_items[run.work_item_id]
    message = state.messages[response.message_id]
    return (
        work.trigger is WorkTrigger.CUSTOMER_MESSAGE
        and message.pending_drawing_analysis_task_id is not None
    )


def _same_evaluation(
    existing: ResponseEvaluation,
    command: ResponseEvaluationInput,
) -> bool:
    return (
        existing.response_id == command.response_id
        and existing.verdict is command.verdict
        and existing.expected_action is command.expected_action
        and existing.expected_fields == command.expected_fields
        and existing.expected_candidates == command.expected_candidates
        and existing.issue_tags == command.issue_tags
        and existing.note == command.note
    )


def _same_owner_reply(existing: AgentResponse, command: SendOwnerReply) -> bool:
    return (
        existing.origin is ResponseOrigin.OWNER
        and existing.conversation_id == command.conversation_id
        and existing.manufacturing_analysis_id == command.manufacturing_analysis_id
        and existing.redacted_text == command.redacted_text
        and existing.sent_by == command.sent_by
        and (
            not command.manufacturing_question_keys
            or existing.sent_manufacturing_question_keys
            == command.manufacturing_question_keys
        )
    )


def _manufacturing_question_keys_mentioned_in_owner_reply(
    analysis: ManufacturingAnalysisSnapshot,
    reply_text: str,
) -> tuple[str, ...]:
    normalized_reply = unicodedata.normalize("NFKC", reply_text).casefold()
    return tuple(
        item.key
        for item in analysis.manual_work_items
        if item.work_type is ManualWorkType.CUSTOMER_QUESTION
        and unicodedata.normalize("NFKC", item.detail).casefold() in normalized_reply
    )


def _active_drawing_message_id(
    state: _State,
    conversation: _Conversation,
) -> str | None:
    return next(
        (
            message_id
            for message_id in reversed(conversation.message_ids)
            if state.messages[message_id].attachments
        ),
        None,
    )


def _latest_fusion_message_id(
    state: _State,
    conversation: _Conversation,
    drawing_message_id: str,
) -> str:
    drawing_index = conversation.message_ids.index(drawing_message_id)
    return next(
        (
            message_id
            for message_id in reversed(conversation.message_ids[drawing_index + 1 :])
            if state.messages[message_id].accepted_for_processing
            and not state.messages[message_id].attachments
        ),
        drawing_message_id,
    )


def _drawing_attachment_fingerprint(
    attachments: tuple[ArchivedAttachmentRef, ...],
) -> tuple[str, ...]:
    """Identify drawing content without coupling lifecycle to upload IDs."""

    return tuple(sorted(attachment.sha256 for attachment in attachments))


def _drawing_content_changed(
    source: tuple[ArchivedAttachmentRef, ...],
    candidate: tuple[ArchivedAttachmentRef, ...],
) -> bool:
    return _drawing_attachment_fingerprint(source) != _drawing_attachment_fingerprint(
        candidate
    )


def _superseding_drawing_message_id(
    state: _State,
    conversation: _Conversation,
    message_id: str,
) -> str | None:
    """Return the first later accepted drawing whose content actually changed."""

    message = state.messages[message_id]
    message_index = conversation.message_ids.index(message_id)
    return next(
        (
            later_message.id
            for later_message_id in conversation.message_ids[message_index + 1 :]
            for later_message in (state.messages[later_message_id],)
            if later_message.accepted_for_processing
            and later_message.attachments
            and _drawing_content_changed(
                message.attachments,
                later_message.attachments,
            )
        ),
        None,
    )


def _require_current_manufacturing_analysis_state(
    state: _State,
    *,
    conversation_id: str,
    current_inquiry_version: int | None,
    current_inquiry_input_fingerprint: str | None,
) -> ManufacturingAnalysisSnapshot | None:
    conversation = state.conversations.get(conversation_id)
    if conversation is None:
        raise KeyError(conversation_id)
    analysis_ids = state.manufacturing_analysis_ids_by_conversation.get(
        conversation_id,
        (),
    )
    if not analysis_ids:
        return None
    latest = state.manufacturing_analyses[analysis_ids[-1]]
    if any(
        work.conversation_id == conversation_id
        and work.trigger is WorkTrigger.MANUFACTURING_INPUT_CHANGED
        and work.status in {WorkStatus.PENDING, WorkStatus.CLAIMED}
        for work in state.work_items.values()
    ):
        raise ValueError("manufacturing analysis is recomputing; wait before quoting")
    drawing_snapshot = _drawing_quote_snapshot(state, conversation_id)
    if drawing_snapshot.pending:
        raise ValueError("drawing analysis is pending; wait before quoting")
    latest_message_id = next(
        (
            message_id
            for message_id in reversed(conversation.message_ids)
            if state.messages[message_id].accepted_for_processing
        ),
        None,
    )
    if (
        latest.source_message_id != latest_message_id
        or latest.source_analysis_revision_id
        != drawing_snapshot.active_analysis_revision_id
        or latest.source_decision_ids
        != tuple(decision.id for decision in drawing_snapshot.decisions)
    ):
        raise ValueError("manufacturing analysis is stale; refresh before quoting")
    if latest.inquiry_id is not None:
        if latest.source_inquiry_input_fingerprint is not None:
            if (
                latest.source_inquiry_input_fingerprint
                != current_inquiry_input_fingerprint
            ):
                raise ValueError(
                    "manufacturing analysis inquiry inputs are stale; refresh before quoting"
                )
        elif latest.source_inquiry_version != current_inquiry_version:
            raise ValueError(
                "manufacturing analysis inquiry version is stale; refresh before quoting"
            )
    return latest


def _require_owner_reply_inquiry_freshness(
    analysis: ManufacturingAnalysisSnapshot,
    *,
    current_inquiry_version: int | None,
    current_inquiry_input_fingerprint: str | None,
) -> None:
    if analysis.inquiry_id is None:
        return
    if analysis.source_inquiry_input_fingerprint is not None:
        if analysis.source_inquiry_input_fingerprint != current_inquiry_input_fingerprint:
            raise ValueError(
                "manufacturing analysis inquiry inputs are stale; refresh before sending"
            )
        return
    if analysis.source_inquiry_version != current_inquiry_version:
        raise ValueError(
            "manufacturing analysis inquiry version is stale; refresh before sending"
        )


def _drawing_quote_snapshot(
    state: _State,
    conversation_id: str,
) -> DrawingQuoteSnapshot:
    conversation = state.conversations.get(conversation_id)
    if conversation is None:
        raise KeyError(conversation_id)
    message_id = _active_drawing_message_id(state, conversation)
    if message_id is not None:
        message = state.messages[message_id]
        active_revision = _active_drawing_analysis_revision(state, message_id)
        analyses = active_revision.analyses if active_revision is not None else ()
        active_revision_id = (
            active_revision.id if active_revision is not None else None
        )
        decisions = tuple(
            decision
            for decision in sorted(
                state.drawing_review_decisions.values(),
                key=lambda item: state.drawing_review_decision_ordinal_by_id[item.id],
            )
            if decision.message_id == message_id
            and decision.analysis_revision_id == active_revision_id
        )
        return DrawingQuoteSnapshot(
            conversation_id=conversation_id,
            workspace_revision=state.revision,
            active_message_id=message_id,
            active_analysis_revision_id=active_revision_id,
            attachment_sha256s=tuple(
                sorted(attachment.sha256 for attachment in message.attachments)
            ),
            analyses=analyses,
            decisions=decisions,
            pending=(
                len(analyses) != len(message.attachments)
                or message_id
                in state.pending_drawing_reanalysis_request_id_by_message
            ),
            customer_confirmations=_drawing_customer_confirmations(
                state,
                conversation_id,
            ),
        )
    return DrawingQuoteSnapshot(
        conversation_id=conversation_id,
        workspace_revision=state.revision,
        active_message_id=None,
        active_analysis_revision_id=None,
        attachment_sha256s=(),
        analyses=(),
        decisions=(),
        customer_confirmations=(),
    )


def _same_manufacturing_work_resolution(
    existing: ManufacturingWorkResolution,
    command: ResolveManufacturingWork,
) -> bool:
    return (
        existing.conversation_id == command.conversation_id
        and existing.manufacturing_analysis_id
        == command.manufacturing_analysis_id
        and existing.expected_case_fingerprint
        == command.expected_case_fingerprint
        and existing.work_item_keys == command.work_item_keys
        and existing.note == command.note
        and existing.resolved_by == command.resolved_by
    )


def _resolved_manufacturing_work_keys(
    state: _State,
    manufacturing_analysis_id: str,
) -> tuple[str, ...]:
    target = state.manufacturing_analyses.get(manufacturing_analysis_id)
    if target is None:
        return ()
    analysis_ids = state.manufacturing_analysis_ids_by_conversation.get(
        target.conversation_id,
        (),
    )
    try:
        target_index = analysis_ids.index(manufacturing_analysis_id)
    except ValueError:
        return ()
    resolved_signatures: set[tuple[str, str, str]] = set()
    for source_analysis_id in analysis_ids[: target_index + 1]:
        source = state.manufacturing_analyses[source_analysis_id]
        source_items = {item.key: item for item in source.manual_work_items}
        for resolution_id in (
            state.manufacturing_work_resolution_ids_by_analysis.get(
                source_analysis_id,
                (),
            )
        ):
            resolution = state.manufacturing_work_resolutions[resolution_id]
            resolved_signatures.update(
                _manufacturing_work_signature(source_items[key])
                for key in resolution.work_item_keys
                if key in source_items
            )
    return tuple(
        item.key
        for item in target.manual_work_items
        if item.work_type is ManualWorkType.INTERNAL_ENGINEERING
        and _manufacturing_work_signature(item) in resolved_signatures
    )


def _manufacturing_work_signature(
    item: ManualWorkItem,
) -> tuple[str, str, str]:
    def normalized(value: str | None) -> str:
        return " ".join(
            unicodedata.normalize("NFKC", value or "").casefold().split()
        )

    return (
        normalized(item.detail),
        normalized(item.affected_field),
        normalized(item.subject_ref),
    )


def _same_drawing_quote_gate(
    left: DrawingQuoteGate,
    right: DrawingQuoteGate,
) -> bool:
    return (
        left.snapshot.conversation_id == right.snapshot.conversation_id
        and left.snapshot.active_message_id == right.snapshot.active_message_id
        and left.snapshot.active_analysis_revision_id
        == right.snapshot.active_analysis_revision_id
        and left.attachment_fingerprint == right.attachment_fingerprint
        and left.fact_digest == right.fact_digest
        and left.decision_ids == right.decision_ids
    )


def _drawing_quote_gate_matches_basis(
    gate: DrawingQuoteGate,
    basis: DrawingQuoteBasis,
) -> bool:
    return drawing_quote_basis_matches(gate, basis)


def _drawing_quote_basis_by_id(
    state: _State,
    basis_id: str | None,
) -> DrawingQuoteBasis | None:
    if basis_id is None:
        return None
    return next(
        (item for item in state.drawing_quote_bases.values() if item.id == basis_id),
        None,
    )


def _drawing_quote_basis_validation_by_id(
    state: _State,
    validation_id: str | None,
) -> DrawingQuoteBasisValidation | None:
    if validation_id is None:
        return None
    return next(
        (
            item
            for item in state.drawing_quote_basis_validations.values()
            if item.id == validation_id
        ),
        None,
    )


def _prepared_agent_completion_payload(
    preparation: PreparedAgentCompletion,
) -> dict[str, object]:
    command = preparation.command
    return {
        "id": preparation.id,
        "graph_run_id": preparation.graph_run_id,
        "run_id": preparation.run_id,
        "case_fingerprint": preparation.case_fingerprint,
        "context_manifest_id": preparation.context_manifest_id,
        "context_summary": [list(item) for item in preparation.context_summary],
        "context_source_refs": list(preparation.context_source_refs),
        "action": command.action.value,
        "redacted_response_text": command.redacted_response_text,
        "candidates": [
            {
                "field": candidate.field,
                "value": candidate.value,
                "source_message_id": candidate.source_message_id,
                "confirmed": candidate.confirmed,
                "evidence_ref": candidate.evidence_ref,
            }
            for candidate in command.candidates
        ],
        "requested_fields": list(command.requested_fields),
        "guided_fields": list(command.guided_fields),
        "sent_manufacturing_question_keys": list(
            command.sent_manufacturing_question_keys
        ),
        "customer_intent": (
            command.customer_intent.value
            if command.customer_intent is not None
            else None
        ),
        "manufacturing_refresh_command_id": (
            command.manufacturing_refresh_command_id
        ),
        "outcome_action": preparation.outcome_action,
        "outcome_send_policy": preparation.outcome_send_policy,
        "model_call_count": preparation.model_call_count,
        "input_tokens": preparation.input_tokens,
        "output_tokens": preparation.output_tokens,
    }


def _prepared_agent_completion_from_payload(
    payload: dict[str, object],
    *,
    prepared_at: datetime,
) -> PreparedAgentCompletion:
    guided_fields, sent_manufacturing_question_keys = (
        _guided_and_manufacturing_question_keys(payload)
    )
    command = CompleteAgentRun(
        run_id=_text(payload, "run_id"),
        action=TrialAgentAction(_text(payload, "action")),
        redacted_response_text=_text(payload, "redacted_response_text"),
        candidates=tuple(
            CandidateRequirementInput(
                field=_text(candidate, "field"),
                value=_text(candidate, "value"),
                source_message_id=_text(candidate, "source_message_id"),
                confirmed=_boolean(candidate, "confirmed"),
                evidence_ref=_optional_text(candidate, "evidence_ref"),
            )
            for candidate in _object_list(payload, "candidates")
        ),
        requested_fields=_strings(payload, "requested_fields"),
        guided_fields=guided_fields,
        completed_at=prepared_at,
        sent_manufacturing_question_keys=sent_manufacturing_question_keys,
        customer_intent=_optional_enum(
            payload,
            "customer_intent",
            CustomerIntent,
        ),
        manufacturing_refresh_command_id=_optional_text(
            payload,
            "manufacturing_refresh_command_id",
        ),
    )
    return PreparedAgentCompletion(
        id=_text(payload, "id"),
        graph_run_id=_text(payload, "graph_run_id"),
        run_id=command.run_id,
        case_fingerprint=_text(payload, "case_fingerprint"),
        context_manifest_id=_text(payload, "context_manifest_id"),
        context_summary=_summary(payload, "context_summary"),
        context_source_refs=_strings(payload, "context_source_refs"),
        command=command,
        outcome_action=_text(payload, "outcome_action"),
        outcome_send_policy=_text(payload, "outcome_send_policy"),
        model_call_count=_integer(payload, "model_call_count"),
        input_tokens=_integer(payload, "input_tokens"),
        output_tokens=_integer(payload, "output_tokens"),
        prepared_at=prepared_at,
    )


def _drawing_quote_basis_payload(basis: DrawingQuoteBasis) -> dict[str, object]:
    return {
        "id": basis.id,
        "command_id": basis.command_id,
        "conversation_id": basis.conversation_id,
        "inquiry_id": basis.inquiry_id,
        "quote_version": basis.quote_version,
        "active_drawing_message_id": basis.active_drawing_message_id,
        "active_analysis_revision_id": basis.active_analysis_revision_id,
        "attachment_fingerprint": basis.attachment_fingerprint,
        "fact_digest": basis.fact_digest,
        "decision_ids": list(basis.decision_ids),
        "workspace_revision": basis.workspace_revision,
    }


def _drawing_quote_basis_validation_payload(
    validation: DrawingQuoteBasisValidation,
) -> dict[str, object]:
    return {
        "id": validation.id,
        "command_id": validation.command_id,
        "basis_id": validation.basis_id,
        "conversation_id": validation.conversation_id,
        "inquiry_id": validation.inquiry_id,
        "quote_version": validation.quote_version,
        "validated_by": validation.validated_by,
        "workspace_revision": validation.workspace_revision,
    }


def _find_drawing_review_item(
    state: _State,
    *,
    message_id: str,
    review_item_id: str,
    revision_id: str,
    candidate_ids: frozenset[str] = frozenset(),
) -> DrawingReviewItemSnapshot:
    revision = _drawing_analysis_revision_by_id(state, message_id, revision_id)
    matches = tuple(
        item
        for analysis in revision.analyses
        for item in drawing_review_items(analysis)
        if item.id == review_item_id
    )
    if not matches:
        if (
            review_item_id.startswith("drawing-review-item-grouped:legacy-")
            and candidate_ids
        ):
            containing = tuple(
                item
                for analysis in revision.analyses
                for item in drawing_review_items(analysis)
                if candidate_ids <= {candidate.id for candidate in item.candidates}
            )
            if len(containing) == 1:
                selected = containing[0]
                return replace(
                    selected,
                    id=review_item_id,
                    affected_field="dimensional_tolerance",
                    relation="scope_uncertain",
                    resolution_mode="accept_candidates",
                    candidates=tuple(
                        candidate
                        for candidate in selected.candidates
                        if candidate.id in candidate_ids
                    ),
                )
        raise KeyError(review_item_id)
    if len(matches) > 1:
        raise ValueError("drawing review item identity is not unique on the message")
    selected = matches[0]
    if not candidate_ids:
        return selected
    raw_matches = tuple(
        item
        for analysis in revision.analyses
        for item in analysis.review_items
        if item.id == review_item_id
        and candidate_ids <= {candidate.id for candidate in item.candidates}
    )
    if len(raw_matches) == 1:
        return raw_matches[0]
    return selected


def _drawing_analysis_revisions(
    state: _State,
    message_id: str,
) -> tuple[DrawingAnalysisRevision, ...]:
    revision_ids = state.drawing_analysis_revision_ids_by_message.get(message_id, ())
    if revision_ids:
        return tuple(state.drawing_analysis_revisions[item] for item in revision_ids)
    legacy = _legacy_drawing_analysis_revision(state, message_id)
    return (legacy,) if legacy is not None else ()


def _active_drawing_analysis_revision(
    state: _State,
    message_id: str,
) -> DrawingAnalysisRevision | None:
    revisions = _drawing_analysis_revisions(state, message_id)
    return revisions[-1] if revisions else None


def _drawing_package_snapshot_from_state(
    state: _State,
    message_id: str,
    *,
    analysis_revision_id: str | None = None,
    include_history: bool = False,
) -> DrawingPackageSnapshot:
    message = state.messages[message_id]
    revisions = _drawing_analysis_revisions(state, message_id)
    revision = (
        _drawing_analysis_revision_by_id(
            state,
            message_id,
            analysis_revision_id,
        )
        if analysis_revision_id is not None
        else (revisions[-1] if revisions else None)
    )
    if revision is not None:
        analyses = revision.analyses
        decisions = _drawing_review_decisions_for_revision(state, revision)
    else:
        by_attachment = state.drawing_analyses_by_message.get(message_id, {})
        analyses = tuple(
            by_attachment[attachment.id]
            for attachment in message.attachments
            if attachment.id in by_attachment
        )
        decisions = ()
    history = revisions if include_history else ()
    revision_ids = {item.id for item in history}
    carry_forwards = (
        tuple(
            evaluation
            for revision_id in revision_ids
            for evaluation in (
                state.drawing_review_carry_forwards[item]
                for item in state.drawing_review_carry_forward_ids_by_revision.get(
                    revision_id,
                    (),
                )
            )
        )
        if include_history
        else ()
    )
    pending_request_id = state.pending_drawing_reanalysis_request_id_by_message.get(
        message_id
    )
    pending_reanalysis = (
        state.drawing_reanalysis_requests[pending_request_id]
        if pending_request_id is not None
        else None
    )
    return DrawingPackageSnapshot(
        message_id=message_id,
        analysis_revision_id=(revision.id if revision is not None else None),
        analyses=analyses,
        decisions=decisions,
        pending=(
            len(analyses) != len(message.attachments)
            or pending_reanalysis is not None
        ),
        revision_history=history,
        carry_forwards=carry_forwards,
        pending_reanalysis=pending_reanalysis,
        customer_confirmations=_drawing_customer_confirmations(
            state,
            message.conversation_id,
        ),
    )


_CUSTOMER_DRAWING_CONFIRMATION_FIELDS = frozenset(
    {"drawing_unit", "weight_unit", "thread_spec"}
)


def _drawing_customer_confirmations(
    state: _State,
    conversation_id: str,
) -> tuple[DrawingCustomerConfirmation, ...]:
    confirmations: list[DrawingCustomerConfirmation] = []
    by_field = state.candidate_records.get(conversation_id, {})
    for field_name, records in sorted(by_field.items()):
        requirement = TrialWorkspace._resolve_requirement(
            field_name,
            tuple(records),
            state.confirmed_candidate_by_field.get(
                (conversation_id, field_name)
            ),
        )
        if (
            field_name not in _CUSTOMER_DRAWING_CONFIRMATION_FIELDS
            or requirement.current_value is None
            or not requirement.current_value_confirmed
            or requirement.has_conflict
        ):
            continue
        source = next(
            (
                item
                for item in reversed(requirement.history)
                if item.value == requirement.current_value
            ),
            None,
        )
        if source is None:
            continue
        confirmations.append(
            DrawingCustomerConfirmation(
                field=field_name,
                value=source.value,
                source_message_id=source.source_message_id,
                response_id=source.response_id,
            )
        )
    durable_fields = {item.field for item in confirmations}
    conversation = state.conversations.get(conversation_id)
    if conversation is not None:
        legacy_confirmations = contextual_unit_confirmations(
            messages=tuple(
                state.messages[message_id]
                for message_id in conversation.message_ids
                if message_id in state.messages
            ),
            responses=tuple(
                state.responses[response_id]
                for response_id in conversation.response_ids
                if response_id in state.responses
            ),
        )
        confirmations.extend(
            item
            for item in legacy_confirmations
            if item.field not in durable_fields
        )
    return tuple(confirmations)


def _drawing_analysis_revision_by_id(
    state: _State,
    message_id: str,
    revision_id: str | None,
) -> DrawingAnalysisRevision:
    if revision_id is None:
        raise ValueError("drawing analysis revision id is required")
    revision = next(
        (
            item
            for item in _drawing_analysis_revisions(state, message_id)
            if item.id == revision_id
        ),
        None,
    )
    if revision is None:
        raise ValueError("drawing analysis revision does not belong to the message")
    return revision


def _legacy_drawing_analysis_revision(
    state: _State,
    message_id: str,
) -> DrawingAnalysisRevision | None:
    message = state.messages.get(message_id)
    if message is None:
        raise KeyError(message_id)
    by_attachment = state.drawing_analyses_by_message.get(message_id, {})
    analyses = tuple(
        by_attachment[attachment.id]
        for attachment in message.attachments
        if attachment.id in by_attachment
    )
    if not analyses or len(analyses) != len(message.attachments):
        return None
    fingerprint_payload = [
        _payload(
            _drawing_analysis_event(
                message_id=message_id,
                analysis=analysis,
                recorded_at=message.received_at,
            )
        )
        for analysis in analyses
    ]
    digest = sha256(
        json.dumps(
            fingerprint_payload,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()
    return DrawingAnalysisRevision(
        id=f"drawing-analysis-revision:{digest}",
        command_id=f"legacy-drawing-analysis:{message_id}",
        message_id=message_id,
        version=1,
        analyses=analyses,
        versions=DrawingAnalysisRevisionVersions(
            analyzer="legacy-snapshot",
            model="legacy-unknown",
            prompt="legacy-unknown",
            verifier="legacy-unknown",
            policy="legacy-unknown",
        ),
        recorded_at=message.received_at,
        source_task_id=message.pending_drawing_analysis_task_id,
        source_report_id=None,
        supersedes_revision_id=None,
    )


def _drawing_revision_draft_for_receive(
    command: ReceiveCustomerMessage,
) -> DrawingAnalysisRevisionDraft | None:
    if command.initial_drawing_revision is not None:
        return command.initial_drawing_revision
    if not command.drawing_analyses:
        return None
    parser_versions = tuple(
        dict.fromkeys(item.parser_version for item in command.drawing_analyses)
    )
    vision_models = tuple(
        dict.fromkeys(
            parser_version.rsplit("vision:", maxsplit=1)[1]
            for parser_version in parser_versions
            if "vision:" in parser_version
        )
    )
    return DrawingAnalysisRevisionDraft(
        analyses=command.drawing_analyses,
        versions=DrawingAnalysisRevisionVersions(
            analyzer="inline:" + "+".join(parser_versions),
            model=("+".join(vision_models) if vision_models else "deterministic-no-model"),
            prompt="not-applicable-inline-analysis",
            verifier="drawing-snapshot-contract-v3",
            policy="drawing-review-policy-v1",
        ),
        recorded_at=command.received_at,
    )


def _drawing_revision_matches_draft(
    revision: DrawingAnalysisRevision,
    draft: DrawingAnalysisRevisionDraft,
) -> bool:
    return (
        revision.version == 1
        and revision.supersedes_revision_id is None
        and revision.analyses == draft.analyses
        and revision.versions == draft.versions
        and revision.source_task_id == draft.source_task_id
        and revision.source_report_id == draft.source_report_id
        and revision.recorded_at == draft.recorded_at
    )


def _store_drawing_analysis_revision(
    state: _State,
    revision: DrawingAnalysisRevision,
    *,
    track_command: bool = True,
) -> None:
    state.drawing_analysis_revisions[revision.id] = revision
    state.drawing_analysis_revision_ids_by_message.setdefault(
        revision.message_id,
        [],
    ).append(revision.id)
    if track_command:
        state.drawing_analysis_revision_id_by_command[revision.command_id] = revision.id


def _same_drawing_reanalysis(
    revision: DrawingAnalysisRevision,
    command: SettleDrawingReanalysis,
) -> bool:
    return (
        revision.command_id == command.command_id
        and revision.message_id == command.message_id
        and revision.source_task_id == command.source_task_id
        and revision.source_report_id == command.source_report_id
        and revision.supersedes_revision_id == command.expected_active_revision_id
        and revision.analyses == command.analyses
        and revision.versions == command.versions
    )


def _same_drawing_reanalysis_request(
    request: DrawingReanalysisRequest,
    command: RequestDrawingReanalysis,
) -> bool:
    return (
        request.command_id == command.command_id
        and request.message_id == command.message_id
        and request.base_revision_id == command.expected_active_revision_id
        and request.source_task_id == command.source_task_id
    )


def _same_initial_drawing_analysis(
    revision: DrawingAnalysisRevision,
    command: SettleInitialDrawingAnalysis,
) -> bool:
    return (
        revision.command_id == command.command_id
        and revision.message_id == command.message_id
        and revision.version == 1
        and revision.supersedes_revision_id is None
        and revision.analyses == command.revision.analyses
        and revision.versions == command.revision.versions
        and revision.source_task_id == command.revision.source_task_id
        and revision.source_report_id == command.revision.source_report_id
    )


def _same_drawing_review_decision(
    decision: DrawingReviewDecision,
    command: DrawingReviewDecisionInput,
    review_item: DrawingReviewItemSnapshot,
) -> bool:
    candidate = next(
        (
            item
            for item in review_item.candidates
            if item.id == command.candidate_id
        ),
        None,
    )
    resolved_value = (
        command.manual_value
        if command.action is DrawingReviewDecisionAction.MANUAL_VALUE
        else (candidate.value if candidate is not None else None)
    )
    accepted_candidates = (
        _normalize_accepted_drawing_review_candidates(
            review_item,
            command.accepted_candidates,
        )
        if command.action is DrawingReviewDecisionAction.ACCEPT_CANDIDATES
        else ()
    )
    return (
        decision.command_id == command.command_id
        and decision.message_id == command.message_id
        and decision.review_item_id == command.review_item_id
        and decision.action is command.action
        and decision.decided_by == command.decided_by
        and decision.candidate_id == command.candidate_id
        and decision.resolved_value == resolved_value
        and decision.subject_ref == command.subject_ref
        and decision.accepted_candidates == accepted_candidates
        and decision.note == command.note
        and (
            command.expected_analysis_revision_id is None
            or decision.analysis_revision_id == command.expected_analysis_revision_id
        )
    )


def _drawing_review_command_candidate_ids(
    command: DrawingReviewDecisionInput,
) -> frozenset[str]:
    return frozenset(
        candidate_id
        for candidate_id in (
            command.candidate_id,
            *(item.candidate_id for item in command.accepted_candidates),
        )
        if candidate_id is not None
    )


def _drawing_review_decision_candidate_ids(
    decision: DrawingReviewDecision,
) -> frozenset[str]:
    return frozenset(
        candidate_id
        for candidate_id in (
            decision.candidate_id,
            *(item.candidate_id for item in decision.accepted_candidates),
        )
        if candidate_id is not None
    )


def _normalize_accepted_drawing_review_candidates(
    review_item: DrawingReviewItemSnapshot,
    assignments: tuple[AcceptedDrawingReviewCandidate, ...],
) -> tuple[AcceptedDrawingReviewCandidate, ...]:
    if not drawing_review_accepts_candidates(review_item):
        raise ValueError(
            "drawing review candidates can only be accepted for multi-instance scope uncertainty"
        )
    candidates = {item.id: item for item in review_item.candidates}
    assignment_by_id = {item.candidate_id: item for item in assignments}
    if set(assignment_by_id) != set(candidates):
        raise ValueError("accepted candidates must cover every candidate on the review item")
    normalized: list[AcceptedDrawingReviewCandidate] = []
    for candidate_id in sorted(candidates):
        assignment = assignment_by_id[candidate_id]
        candidate = candidates[candidate_id]
        subject_ref = (
            assignment.subject_ref
            or (
                candidate.subject_ref
                if candidate.subject_status == "confirmed"
                else None
            )
            or _stable_drawing_review_subject_ref(review_item.id, candidate_id)
        )
        normalized.append(
            AcceptedDrawingReviewCandidate(
                candidate_id=candidate_id,
                subject_ref=subject_ref,
                subject_label=assignment.subject_label or candidate.subject_label,
                candidate_value=candidate.value,
            )
        )
    subject_refs = tuple(item.subject_ref for item in normalized)
    if len(set(subject_refs)) != len(subject_refs):
        raise ValueError("accepted candidates must identify different subjects")
    return tuple(normalized)


def _drawing_review_assignments_match(
    review_item: DrawingReviewItemSnapshot,
    persisted: tuple[AcceptedDrawingReviewCandidate, ...],
    normalized: tuple[AcceptedDrawingReviewCandidate, ...],
) -> bool:
    if len(persisted) != len(normalized):
        return False
    for actual, expected in zip(persisted, normalized, strict=True):
        if (
            actual.candidate_id != expected.candidate_id
            or actual.subject_ref != expected.subject_ref
            or actual.subject_label != expected.subject_label
        ):
            return False
        if actual.candidate_value is not None and not (
            _drawing_review_candidate_values_match(
                review_item.affected_field,
                actual.candidate_value,
                expected.candidate_value,
            )
        ):
            return False
    return True


def _drawing_review_candidate_values_match(
    affected_field: str | None,
    left: str | None,
    right: str | None,
) -> bool:
    if left == right:
        return True
    if (
        left is None
        or right is None
        or affected_field != DrawingFactKind.THREAD.value
    ):
        return False
    return canonical_fact_value(
        DrawingFactKind.THREAD,
        left,
    ) == canonical_fact_value(
        DrawingFactKind.THREAD,
        right,
    )


def _stable_drawing_review_subject_ref(
    review_item_id: str,
    candidate_id: str,
) -> str:
    digest = sha256(f"{review_item_id}\0{candidate_id}".encode()).hexdigest()
    return f"drawing-review-subject:{digest[:40]}"


def _accepted_drawing_review_candidates(
    payload: dict[str, object],
) -> tuple[AcceptedDrawingReviewCandidate, ...]:
    if "accepted_candidates" not in payload:  # backward-compatible JSONL replay
        return ()
    return tuple(
        AcceptedDrawingReviewCandidate(
            candidate_id=_text(item, "candidate_id"),
            subject_ref=_optional_text(item, "subject_ref"),
            subject_label=_optional_text(item, "subject_label"),
            candidate_value=_optional_text(item, "candidate_value"),
        )
        for item in _object_list(payload, "accepted_candidates")
    )


def _drawing_review_carry_forward_events(
    state: _State,
    *,
    source_revision: DrawingAnalysisRevision,
    target_revision: DrawingAnalysisRevision,
    evaluated_at: datetime,
    new_id: Callable[[], str],
) -> tuple[StoredTrialEvent, ...]:
    """Conservatively carry only exact, still-valid owner decisions to one revision."""

    target_items = _drawing_review_items_by_id(target_revision)
    events: list[StoredTrialEvent] = []
    plans = plan_drawing_review_carry_forward(
        _effective_drawing_review_decisions(state, source_revision.id),
        tuple(target_items.values()),
    )
    for plan in plans:
        source_decision = plan.source_decision
        target_item = plan.target_review_item
        target_decision: DrawingReviewDecision | None = None
        if (
            plan.disposition is DrawingReviewCarryForwardDisposition.INHERIT
            and target_item is not None
        ):
            target_decision = DrawingReviewDecision(
                id=new_id(),
                command_id=f"carry-forward:{target_revision.id}:{source_decision.id}",
                message_id=target_revision.message_id,
                review_item_id=target_item.id,
                action=source_decision.action,
                decided_by=source_decision.decided_by,
                decided_at=evaluated_at,
                candidate_id=plan.candidate_id,
                resolved_value=plan.resolved_value,
                subject_ref=source_decision.subject_ref,
                accepted_candidates=(
                    plan.accepted_candidates
                    if source_decision.action
                    is DrawingReviewDecisionAction.ACCEPT_CANDIDATES
                    else source_decision.accepted_candidates
                ),
                note=source_decision.note,
                supersedes_decision_id=None,
                analysis_revision_id=target_revision.id,
                inherited_from_decision_id=source_decision.id,
            )
            events.append(_drawing_review_decision_event(target_decision))

        evaluation = DrawingReviewCarryForwardEvaluation(
            id=new_id(),
            source_revision_id=source_revision.id,
            target_revision_id=target_revision.id,
            source_decision_id=source_decision.id,
            source_review_item_id=source_decision.review_item_id,
            status=(
                DrawingReviewCarryForwardStatus.INHERITED
                if target_decision is not None
                else DrawingReviewCarryForwardStatus.INVALIDATED
            ),
            reason_code=plan.reason_code,
            evaluated_at=evaluated_at,
            target_review_item_id=(target_item.id if target_item is not None else None),
            target_decision_id=(
                target_decision.id if target_decision is not None else None
            ),
        )
        events.append(_drawing_review_carry_forward_event(evaluation))
    return tuple(events)


def _drawing_review_items_by_id(
    revision: DrawingAnalysisRevision,
) -> dict[str, DrawingReviewItemSnapshot]:
    items: dict[str, DrawingReviewItemSnapshot] = {}
    for analysis in revision.analyses:
        for item in drawing_review_items(analysis):
            if item.id in items:
                raise ValueError(
                    "drawing review item identity is not unique on the revision"
                )
            items[item.id] = item
    return items


def _effective_drawing_review_decisions(
    state: _State,
    revision_id: str,
) -> tuple[DrawingReviewDecision, ...]:
    decisions = tuple(
        state.drawing_review_decisions[history[-1]]
        for (candidate_revision_id, _), history in (
            state.drawing_review_decision_ids_by_item.items()
        )
        if candidate_revision_id == revision_id and history
    )
    return tuple(
        sorted(
            decisions,
            key=lambda item: state.drawing_review_decision_ordinal_by_id[item.id],
        )
    )


def _drawing_review_decision_needs_followup(
    state: _State,
    *,
    revision: DrawingAnalysisRevision,
    review_item: DrawingReviewItemSnapshot,
    decision: DrawingReviewDecision,
) -> bool:
    if not drawing_field_affects_quote(
        review_item.affected_field,
        severity=review_item.severity,
    ):
        return False
    effective = resolve_drawing_reviews(
        tuple((revision.message_id, analysis) for analysis in revision.analyses),
        (*_drawing_review_decisions_for_revision(state, revision), decision),
    )
    if any(
        review.affects_quote and review.state is not DrawingReviewState.RESOLVED
        for review in effective
    ):
        return False
    return not any(
        work.message_id == revision.message_id and work.status is WorkStatus.PENDING
        for work in state.work_items.values()
    )


def _drawing_review_requires_manual_quote(
    state: _State,
    *,
    revision: DrawingAnalysisRevision,
    review_item: DrawingReviewItemSnapshot,
    decision: DrawingReviewDecision,
) -> bool:
    if decision.action is not DrawingReviewDecisionAction.UNABLE_TO_DETERMINE:
        return False
    effective = resolve_drawing_reviews(
        tuple((revision.message_id, analysis) for analysis in revision.analyses),
        (*_drawing_review_decisions_for_revision(state, revision), decision),
    )
    current = next(
        item for item in effective if item.review_item_id == review_item.id
    )
    return (
        current.affects_quote
        and current.blocks_quote
        and current.state is DrawingReviewState.UNABLE_TO_DETERMINE
    )


def _drawing_review_manual_quote_task(
    state: _State,
    decision_ids: list[str],
) -> OwnerTask | None:
    source_refs = {
        f"drawing-review-decision:{decision_id}" for decision_id in decision_ids
    }
    return next(
        (
            task
            for task in reversed(tuple(state.owner_tasks.values()))
            if task.status is OwnerTaskStatus.OPEN
            and task.reason_code == _DRAWING_REVIEW_MANUAL_QUOTE_REASON
            and task.response_id in source_refs
        ),
        None,
    )


def _drawing_review_manual_quote_tasks_for_revision(
    state: _State,
    revision: DrawingAnalysisRevision,
) -> tuple[OwnerTask, ...]:
    source_refs = {
        f"drawing-review-decision:{decision.id}"
        for decision in _drawing_review_decisions_for_revision(state, revision)
    }
    return tuple(
        task
        for task in state.owner_tasks.values()
        if task.status is OwnerTaskStatus.OPEN
        and task.reason_code == _DRAWING_REVIEW_MANUAL_QUOTE_REASON
        and task.response_id in source_refs
    )


def _drawing_review_decisions_for_revision(
    state: _State,
    revision: DrawingAnalysisRevision,
) -> tuple[DrawingReviewDecision, ...]:
    review_item_ids = set(_drawing_review_items_by_id(revision))
    return tuple(
        state.drawing_review_decisions[decision_id]
        for review_item_id in sorted(review_item_ids)
        for decision_id in state.drawing_review_decision_ids_by_item.get(
            (revision.id, review_item_id),
            (),
        )
    )

def _drawing_review_decision_event(
    decision: DrawingReviewDecision,
) -> StoredTrialEvent:
    return _event(
        "drawing_review_decided",
        decision.decided_at,
        {
            "id": decision.id,
            "command_id": decision.command_id,
            "message_id": decision.message_id,
            "review_item_id": decision.review_item_id,
            "action": decision.action.value,
            "decided_by": decision.decided_by,
            "candidate_id": decision.candidate_id,
            "resolved_value": decision.resolved_value,
            "subject_ref": decision.subject_ref,
            "accepted_candidates": [
                {
                    "candidate_id": item.candidate_id,
                    "subject_ref": item.subject_ref,
                    "subject_label": item.subject_label,
                    "candidate_value": item.candidate_value,
                }
                for item in decision.accepted_candidates
            ],
            "note": decision.note,
            "supersedes_decision_id": decision.supersedes_decision_id,
            "analysis_revision_id": decision.analysis_revision_id,
            "inherited_from_decision_id": decision.inherited_from_decision_id,
        },
    )


def _drawing_review_carry_forward_event(
    evaluation: DrawingReviewCarryForwardEvaluation,
) -> StoredTrialEvent:
    return _event(
        "drawing_review_carry_forward_evaluated",
        evaluation.evaluated_at,
        {
            "id": evaluation.id,
            "source_revision_id": evaluation.source_revision_id,
            "target_revision_id": evaluation.target_revision_id,
            "source_decision_id": evaluation.source_decision_id,
            "source_review_item_id": evaluation.source_review_item_id,
            "status": evaluation.status.value,
            "reason_code": evaluation.reason_code,
            "target_review_item_id": evaluation.target_review_item_id,
            "target_decision_id": evaluation.target_decision_id,
        },
    )


def _drawing_analysis_cancelled_event(
    *,
    message_id: str,
    source_task_id: str,
    superseded_by_message_id: str,
    cancelled_at: datetime,
) -> StoredTrialEvent:
    return _event(
        "drawing_analysis_cancelled",
        cancelled_at,
        {
            "message_id": message_id,
            "source_task_id": source_task_id,
            "superseded_by_message_id": superseded_by_message_id,
            "reason_code": "newer_drawing_message_accepted",
        },
    )


def _drawing_reanalysis_cancelled_event(
    *,
    request: DrawingReanalysisRequest,
    superseded_by_message_id: str,
    cancelled_at: datetime,
) -> StoredTrialEvent:
    return _event(
        "drawing_reanalysis_cancelled",
        cancelled_at,
        {
            "request_id": request.id,
            "message_id": request.message_id,
            "source_task_id": request.source_task_id,
            "base_revision_id": request.base_revision_id,
            "superseded_by_message_id": superseded_by_message_id,
            "reason_code": (
                "newer_drawing_message_accepted"
                if superseded_by_message_id != request.message_id
                else "analysis_revision_superseded"
            ),
        },
    )


def _drawing_analysis_event(
    *,
    message_id: str,
    analysis: DrawingAnalysisSnapshot,
    recorded_at: datetime,
) -> StoredTrialEvent:
    return _event(
        "drawing_analysis_recorded",
        recorded_at,
        {
            "message_id": message_id,
            "attachment_id": analysis.attachment_id,
            "attachment_sha256": analysis.attachment_sha256,
            "disposition": analysis.disposition,
            "facts": [
                {
                    "kind": fact.kind,
                    "value": fact.value,
                    "confidence": str(fact.confidence),
                    "evidence_ref": fact.evidence_ref,
                    "requires_owner_confirmation": fact.requires_owner_confirmation,
                    "subject_ref": fact.subject_ref,
                    "subject_label": fact.subject_label,
                    "evidence": (
                        {
                            "attachment_id": fact.evidence.attachment_id,
                            "attachment_sha256": fact.evidence.attachment_sha256,
                            "ref": fact.evidence.ref,
                            "page": fact.evidence.page,
                            "line": fact.evidence.line,
                            "kind": fact.evidence.kind,
                            "excerpt": fact.evidence.excerpt,
                            "normalized_bbox": (
                                list(fact.evidence.normalized_bbox)
                                if fact.evidence.normalized_bbox is not None
                                else None
                            ),
                        }
                        if fact.evidence is not None
                        else None
                    ),
                }
                for fact in analysis.facts
            ],
            "review_items": [
                {
                    "id": item.id,
                    "review_type": item.review_type.value,
                    "code": item.code,
                    "severity": item.severity,
                    "affected_field": item.affected_field,
                    "candidates": [
                        {
                            "id": candidate.id,
                            "value": candidate.value,
                            "confidence": (
                                str(candidate.confidence)
                                if candidate.confidence is not None
                                else None
                            ),
                            "evidence": [
                                _drawing_evidence_payload(evidence)
                                for evidence in candidate.evidence
                            ],
                            "subject_ref": candidate.subject_ref,
                            "subject_label": candidate.subject_label,
                            "subject_status": candidate.subject_status,
                        }
                        for candidate in item.candidates
                    ],
                    "evidence_refs": list(item.evidence_refs),
                    "page": item.page,
                    "occurrence_count": item.occurrence_count,
                    "reason_codes": list(item.reason_codes),
                    "relation": item.relation,
                    "resolution_mode": item.resolution_mode,
                }
                for item in analysis.review_items
            ],
            "blocker_codes": list(analysis.blocker_codes),
            "warnings": list(analysis.warnings),
            "parser_version": analysis.parser_version,
            "pages_processed": analysis.pages_processed,
            "schema_version": analysis.schema_version,
        },
    )


def _drawing_analysis_revision_event(
    revision: DrawingAnalysisRevision,
) -> StoredTrialEvent:
    return _event(
        "drawing_analysis_revision_recorded",
        revision.recorded_at,
        {
            "id": revision.id,
            "command_id": revision.command_id,
            "message_id": revision.message_id,
            "version": revision.version,
            "analyses": [
                _payload(
                    _drawing_analysis_event(
                        message_id=revision.message_id,
                        analysis=analysis,
                        recorded_at=revision.recorded_at,
                    )
                )
                for analysis in revision.analyses
            ],
            "versions": {
                "analyzer": revision.versions.analyzer,
                "model": revision.versions.model,
                "prompt": revision.versions.prompt,
                "verifier": revision.versions.verifier,
                "policy": revision.versions.policy,
            },
            "source_task_id": revision.source_task_id,
            "source_report_id": revision.source_report_id,
            "supersedes_revision_id": revision.supersedes_revision_id,
        },
    )


def _drawing_evidence_payload(evidence: DrawingEvidenceSnapshot) -> dict[str, object]:
    return {
        "attachment_id": evidence.attachment_id,
        "attachment_sha256": evidence.attachment_sha256,
        "ref": evidence.ref,
        "page": evidence.page,
        "line": evidence.line,
        "kind": evidence.kind,
        "excerpt": evidence.excerpt,
        "normalized_bbox": (
            list(evidence.normalized_bbox)
            if evidence.normalized_bbox is not None
            else None
        ),
    }


def _event(kind: str, occurred_at: datetime, payload: dict[str, object]) -> StoredTrialEvent:
    _require_aware("event occurred_at", occurred_at)
    return StoredTrialEvent(
        kind=kind,
        occurred_at=occurred_at,
        payload_json=json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ),
    )


def _payload(event: StoredTrialEvent) -> dict[str, object]:
    decoded = json.loads(event.payload_json)
    if not isinstance(decoded, dict):
        raise ValueError(f"trial event payload must be an object: {event.kind}")
    return cast(dict[str, object], decoded)


def _text(payload: dict[str, object], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"trial event field {key} must be a non-empty string")
    return value


def _text_allow_empty(payload: dict[str, object], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str):
        raise ValueError(f"trial event field {key} must be a string")
    return value


def _optional_text(payload: dict[str, object], key: str) -> str | None:
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"trial event field {key} must be null or a non-empty string")
    return value


def _boolean(payload: dict[str, object], key: str) -> bool:
    value = payload.get(key)
    if not isinstance(value, bool):
        raise ValueError(f"trial event field {key} must be a boolean")
    return value


def _integer(payload: dict[str, object], key: str) -> int:
    value = payload.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"trial event field {key} must be an integer")
    return value


def _strings(payload: dict[str, object], key: str) -> tuple[str, ...]:
    value = payload.get(key)
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValueError(f"trial event field {key} must be a string list")
    return tuple(cast(list[str], value))


def _guided_and_manufacturing_question_keys(
    payload: dict[str, object],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Read the new split ledger while migrating legacy guided-field entries."""

    raw_guided = (
        _strings(payload, "guided_fields")
        if "guided_fields" in payload
        else ()
    )
    explicit_question_keys = (
        _strings(payload, "sent_manufacturing_question_keys")
        if "sent_manufacturing_question_keys" in payload
        else ()
    )
    guided_fields: list[str] = []
    legacy_question_keys: list[str] = []
    for requested_field in raw_guided:
        question_key = manufacturing_question_key_from_request_field(
            requested_field
        )
        if question_key is None:
            guided_fields.append(requested_field)
        else:
            legacy_question_keys.append(question_key)
    return (
        tuple(guided_fields),
        (*explicit_question_keys, *legacy_question_keys),
    )


def _summary(payload: dict[str, object], key: str) -> tuple[tuple[str, str], ...]:
    value = payload.get(key)
    if not isinstance(value, list):
        raise ValueError(f"trial event field {key} must be a pair list")
    result: list[tuple[str, str]] = []
    for item in value:
        if (
            not isinstance(item, list)
            or len(item) != 2
            or not isinstance(item[0], str)
            or not isinstance(item[1], str)
        ):
            raise ValueError(f"trial event field {key} must contain string pairs")
        result.append((item[0], item[1]))
    return tuple(result)


def _object_list(payload: dict[str, object], key: str) -> tuple[dict[str, object], ...]:
    value = payload.get(key)
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ValueError(f"trial event field {key} must be an object list")
    return tuple(cast(list[dict[str, object]], value))


def _object(payload: dict[str, object], key: str) -> dict[str, object]:
    value = payload.get(key)
    if not isinstance(value, dict):
        raise ValueError(f"trial event field {key} must be an object")
    return cast(dict[str, object], value)


def _attachments(payload: dict[str, object]) -> tuple[ArchivedAttachmentRef, ...]:
    if "attachments" not in payload:  # backward-compatible JSONL replay
        return ()
    return tuple(
        ArchivedAttachmentRef(
            id=_text(item, "id"),
            filename=_text(item, "filename"),
            media_type=_text(item, "media_type"),
            size_bytes=_integer(item, "size_bytes"),
            sha256=_text(item, "sha256"),
            storage_key=_text(item, "storage_key"),
        )
        for item in _object_list(payload, "attachments")
    )


def _drawing_analysis(payload: dict[str, object]) -> DrawingAnalysisSnapshot:
    attachment_id = _text(payload, "attachment_id")
    attachment_sha256 = _text(payload, "attachment_sha256")
    facts = tuple(
        DrawingFactSnapshot(
            kind=_text(item, "kind"),
            value=_text(item, "value"),
            confidence=float(_text(item, "confidence")),
            evidence_ref=_text(item, "evidence_ref"),
            requires_owner_confirmation=_boolean(
                item, "requires_owner_confirmation"
            ),
            evidence=_drawing_evidence(
                item,
                attachment_id=attachment_id,
                attachment_sha256=attachment_sha256,
            ),
            subject_ref=_optional_text(item, "subject_ref"),
            subject_label=_optional_text(item, "subject_label"),
        )
        for item in _object_list(payload, "facts")
    )
    review_items = tuple(
        _drawing_review_item(
            item,
            attachment_id=attachment_id,
            attachment_sha256=attachment_sha256,
        )
        for item in (
            _object_list(payload, "review_items")
            if "review_items" in payload
            else ()
        )
    )
    return DrawingAnalysisSnapshot(
        attachment_id=attachment_id,
        attachment_sha256=attachment_sha256,
        disposition=_text(payload, "disposition"),
        facts=facts,
        blocker_codes=_strings(payload, "blocker_codes"),
        parser_version=_text(payload, "parser_version"),
        warnings=(
            _strings(payload, "warnings") if "warnings" in payload else ()
        ),
        pages_processed=(
            _integer(payload, "pages_processed")
            if "pages_processed" in payload
            else 0
        ),
        review_items=review_items,
        schema_version=(
            _integer(payload, "schema_version")
            if "schema_version" in payload
            else 1
        ),
    )


def _drawing_analysis_revision(
    payload: dict[str, object],
    recorded_at: datetime,
) -> DrawingAnalysisRevision:
    versions = _object(payload, "versions")
    return DrawingAnalysisRevision(
        id=_text(payload, "id"),
        command_id=_text(payload, "command_id"),
        message_id=_text(payload, "message_id"),
        version=_integer(payload, "version"),
        analyses=tuple(
            _drawing_analysis(item) for item in _object_list(payload, "analyses")
        ),
        versions=DrawingAnalysisRevisionVersions(
            analyzer=_text(versions, "analyzer"),
            model=_text(versions, "model"),
            prompt=_text(versions, "prompt"),
            verifier=_text(versions, "verifier"),
            policy=_text(versions, "policy"),
        ),
        recorded_at=recorded_at,
        source_task_id=_optional_text(payload, "source_task_id"),
        source_report_id=_optional_text(payload, "source_report_id"),
        supersedes_revision_id=_optional_text(payload, "supersedes_revision_id"),
    )


def _drawing_review_item(
    payload: dict[str, object],
    *,
    attachment_id: str,
    attachment_sha256: str,
) -> DrawingReviewItemSnapshot:
    candidates = tuple(
        DrawingReviewCandidateSnapshot(
            id=_text(item, "id"),
            value=_text(item, "value"),
            confidence=(
                float(_text(item, "confidence"))
                if item.get("confidence") is not None
                else None
            ),
            evidence=tuple(
                _drawing_evidence_object(
                    evidence,
                    attachment_id=attachment_id,
                    attachment_sha256=attachment_sha256,
                )
                for evidence in _object_list(item, "evidence")
            ),
            subject_ref=_optional_text(item, "subject_ref"),
            subject_label=_optional_text(item, "subject_label"),
            subject_status=(
                _text(item, "subject_status")
                if "subject_status" in item
                else "unknown"
            ),
        )
        for item in _object_list(payload, "candidates")
    )
    page = payload.get("page")
    occurrence_count = payload.get("occurrence_count")
    if page is not None and (not isinstance(page, int) or isinstance(page, bool)):
        raise ValueError("trial drawing review page must be an integer or null")
    if occurrence_count is not None and (
        not isinstance(occurrence_count, int) or isinstance(occurrence_count, bool)
    ):
        raise ValueError("trial drawing review occurrence count must be an integer or null")
    return DrawingReviewItemSnapshot(
        id=_text(payload, "id"),
        review_type=DrawingReviewType(_text(payload, "review_type")),
        code=_text(payload, "code"),
        severity=_text(payload, "severity"),
        affected_field=_optional_text(payload, "affected_field"),
        candidates=candidates,
        evidence_refs=_strings(payload, "evidence_refs"),
        page=page,
        occurrence_count=occurrence_count,
        reason_codes=(
            _strings(payload, "reason_codes")
            if "reason_codes" in payload
            else ()
        ),
        relation=_optional_text(payload, "relation"),
        resolution_mode=_optional_text(payload, "resolution_mode"),
    )


def _drawing_evidence(
    payload: dict[str, object],
    *,
    attachment_id: str,
    attachment_sha256: str,
) -> DrawingEvidenceSnapshot | None:
    raw = payload.get("evidence")
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("trial drawing evidence must be an object or null")
    return _drawing_evidence_object(
        cast(dict[str, object], raw),
        attachment_id=attachment_id,
        attachment_sha256=attachment_sha256,
    )


def _drawing_evidence_object(
    evidence: dict[str, object],
    *,
    attachment_id: str,
    attachment_sha256: str,
) -> DrawingEvidenceSnapshot:
    raw_line = evidence.get("line")
    if raw_line is not None and (
        not isinstance(raw_line, int) or isinstance(raw_line, bool)
    ):
        raise ValueError("trial drawing evidence line must be an integer or null")
    raw_bbox = evidence.get("normalized_bbox")
    bbox: tuple[float, float, float, float] | None = None
    if raw_bbox is not None:
        if (
            not isinstance(raw_bbox, list)
            or len(raw_bbox) != 4
            or any(
                not isinstance(value, (int, float)) or isinstance(value, bool)
                for value in raw_bbox
            )
        ):
            raise ValueError("trial drawing evidence bbox must contain four numbers")
        bbox = (
            float(raw_bbox[0]),
            float(raw_bbox[1]),
            float(raw_bbox[2]),
            float(raw_bbox[3]),
        )
    return DrawingEvidenceSnapshot(
        attachment_id=(
            _text(evidence, "attachment_id")
            if "attachment_id" in evidence
            else attachment_id
        ),
        attachment_sha256=(
            _text(evidence, "attachment_sha256")
            if "attachment_sha256" in evidence
            else attachment_sha256
        ),
        ref=_text(evidence, "ref"),
        page=_integer(evidence, "page"),
        line=raw_line,
        kind=_text(evidence, "kind"),
        excerpt=_text(evidence, "excerpt"),
        normalized_bbox=bbox,
    )


def _optional_enum(
    payload: dict[str, object],
    key: str,
    enum_type: type[CustomerIntent],
) -> CustomerIntent | None:
    value = _optional_text(payload, key)
    return enum_type(value) if value is not None else None


def _require_aware(name: str, value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must include a timezone")
