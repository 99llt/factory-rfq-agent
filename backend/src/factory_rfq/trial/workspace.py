"""Deep application facade for a local, observable RFQ text-channel trial."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from threading import RLock
from typing import cast
from uuid import uuid4

from factory_rfq.domain.model import ArchivedAttachmentRef
from factory_rfq.trial.contracts import (
    AgentNode,
    AgentResponse,
    AgentRun,
    AgentRunSpec,
    AgentRunStatus,
    AgentRunView,
    AgentTrialContext,
    CandidateHistoryEntry,
    CandidateRequirement,
    CompleteAgentRun,
    ConfirmCandidate,
    ConversationClosureReason,
    ConversationStatus,
    ConversationTurn,
    ConversationView,
    CustomerIntent,
    CustomerMessage,
    DrawingAnalysisSnapshot,
    DrawingEvidenceSnapshot,
    DrawingFactSnapshot,
    EvaluationVerdict,
    InboundChannel,
    MessageReceipt,
    MessageSafety,
    NodeObservation,
    NodeStatus,
    OwnerTask,
    OwnerTaskKind,
    OwnerTaskStatus,
    ReceiveCustomerMessage,
    ReplayInput,
    ReplayReport,
    ReplayRunner,
    ResponseEvaluation,
    ResponseEvaluationInput,
    StoredTrialEvent,
    TrialAgentAction,
    TrialEventStore,
    WorkerHeartbeat,
    WorkItem,
    WorkStatus,
    WorkTrigger,
)


class TrialConcurrencyError(RuntimeError):
    """Raised when concurrent local writers cannot commit after bounded retries."""


class TrialIdempotencyConflict(RuntimeError):
    """Raised when one persistent command id is reused with different content."""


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
        for _ in range(20):
            state = self._load()
            duplicate = self._receipt_for_source(state, command.source_message_id)
            if duplicate is not None:
                original = state.messages[duplicate.message_id]
                original_conversation = state.conversations[original.conversation_id]
                original_analyses = tuple(
                    state.drawing_analyses_by_message.get(original.id, {}).get(
                        attachment.id
                    )
                    for attachment in original.attachments
                    if attachment.id
                    in state.drawing_analyses_by_message.get(original.id, {})
                )
                if (
                    original.redacted_text != command.redacted_text
                    or original_conversation.customer_ref != command.customer_ref
                    or original.attachments != command.attachments
                    or (
                        bool(command.drawing_analyses)
                        and original_analyses != command.drawing_analyses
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
            events.extend(
                _drawing_analysis_event(
                    message_id=message_id,
                    analysis=analysis,
                    recorded_at=command.received_at,
                )
                for analysis in command.drawing_analyses
            )
            work_item_id: str | None = None
            if accepted:
                work_item_id = self._new_id()
                events.append(
                    _event(
                        "work_queued",
                        command.received_at,
                        {
                            "id": work_item_id,
                            "conversation_id": conversation.id,
                            "message_id": message_id,
                            "trigger": WorkTrigger.CUSTOMER_MESSAGE.value,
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
        recorded_at: datetime,
    ) -> DrawingAnalysisSnapshot:
        """Freeze one normalized analysis once so retries and replays use identical input."""

        _require_aware("recorded_at", recorded_at)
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
            existing = state.drawing_analyses_by_message.get(message_id, {}).get(
                analysis.attachment_id
            )
            if existing is not None:
                if existing == analysis:
                    return existing
                raise TrialIdempotencyConflict(
                    "a frozen drawing analysis cannot be replaced with different content"
                )
            event = _drawing_analysis_event(
                message_id=message_id,
                analysis=analysis,
                recorded_at=recorded_at,
            )
            if self._commit(state, (event,)):
                return analysis
        raise TrialConcurrencyError("Could not record drawing analysis after 20 retries.")

    def settle_drawing_analyses(
        self,
        *,
        message_id: str,
        analyses: tuple[DrawingAnalysisSnapshot, ...],
        recorded_at: datetime,
    ) -> WorkItem:
        """Atomically freeze a completed drawing task and queue its follow-up run."""

        _require_aware("recorded_at", recorded_at)
        if not analyses:
            raise ValueError("settled drawing analyses must not be empty")
        for _ in range(20):
            state = self._load()
            message = state.messages.get(message_id)
            if message is None:
                raise KeyError(message_id)
            if message.pending_drawing_analysis_task_id is None:
                raise ValueError("only a pending drawing message can be settled")
            attachments = {item.id: item for item in message.attachments}
            by_attachment = {item.attachment_id: item for item in analyses}
            if len(by_attachment) != len(analyses) or set(by_attachment) != set(attachments):
                raise ValueError("settled analyses must cover every message attachment once")
            if any(
                attachments[attachment_id].sha256 != analysis.attachment_sha256
                for attachment_id, analysis in by_attachment.items()
            ):
                raise ValueError("settled drawing analyses must match attachment hashes")

            recorded = state.drawing_analyses_by_message.get(message_id, {})
            for attachment_id, existing in recorded.items():
                incoming = by_attachment.get(attachment_id)
                if incoming is None or incoming != existing:
                    raise TrialIdempotencyConflict(
                        "a frozen drawing analysis cannot be replaced with different content"
                    )
            existing_work_id = state.drawing_followup_work_id_by_message.get(message_id)
            if existing_work_id is not None:
                return state.work_items[existing_work_id]

            work_item_id = self._new_id()
            events = [
                _drawing_analysis_event(
                    message_id=message_id,
                    analysis=analysis,
                    recorded_at=recorded_at,
                )
                for attachment_id, analysis in by_attachment.items()
                if attachment_id not in recorded
            ]
            events.append(
                _event(
                    "work_queued",
                    recorded_at,
                    {
                        "id": work_item_id,
                        "conversation_id": message.conversation_id,
                        "message_id": message.id,
                        "trigger": WorkTrigger.DRAWING_ANALYSIS_COMPLETED.value,
                    },
                )
            )
            if self._commit(state, tuple(events)):
                return WorkItem(
                    id=work_item_id,
                    conversation_id=message.conversation_id,
                    message_id=message.id,
                    status=WorkStatus.PENDING,
                    created_at=recorded_at,
                    trigger=WorkTrigger.DRAWING_ANALYSIS_COMPLETED,
                )
        raise TrialConcurrencyError("Could not settle drawing analyses after 20 retries.")

    def drawing_analyses_for_message(
        self, message_id: str
    ) -> tuple[DrawingAnalysisSnapshot, ...]:
        state = self._load()
        message = state.messages.get(message_id)
        if message is None:
            raise KeyError(message_id)
        by_attachment = state.drawing_analyses_by_message.get(message_id, {})
        return tuple(
            by_attachment[attachment.id]
            for attachment in message.attachments
            if attachment.id in by_attachment
        )

    def claim_next(self, *, worker_id: str, claimed_at: datetime) -> WorkItem | None:
        if not worker_id.strip():
            raise ValueError("worker_id must not be empty")
        _require_aware("claimed_at", claimed_at)
        for _ in range(20):
            state = self._load()
            pending = sorted(
                (work for work in state.work_items.values() if work.status is WorkStatus.PENDING),
                key=lambda item: (item.created_at, item.id),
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
            conversation = self._conversation(state, run.conversation_id)
            repeated = sorted(set(command.guided_fields) & conversation.guided_fields)
            if repeated:
                raise ValueError(f"fields have already been guided once: {', '.join(repeated)}")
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
                )
        raise TrialConcurrencyError("Could not complete the Agent run after 20 retries.")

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
            events = (
                _event(
                    "run_failed",
                    failed_at,
                    {"run_id": run.id, "error_code": error_code},
                ),
                _event(
                    "work_failed",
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
        )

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
        for evaluation in evaluations:
            response = state.responses[evaluation.response_id]
            turns = self._turns_for_replay(state, conversation, response.id)
            drawing_processing = _response_was_sent_while_drawing_processing(
                state, response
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
                drawing_analyses=(
                    ()
                    if drawing_processing
                    else tuple(
                        state.drawing_analyses_by_message.get(
                            response.message_id, {}
                        ).values()
                    )
                ),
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
        elif event.kind == "drawing_analysis_recorded":
            analysis = _drawing_analysis(payload)
            message_id = _text(payload, "message_id")
            state.drawing_analyses_by_message.setdefault(message_id, {})[
                analysis.attachment_id
            ] = analysis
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
            )
            state.work_items[work.id] = work
            if work.trigger is WorkTrigger.DRAWING_ANALYSIS_COMPLETED:
                state.drawing_followup_work_id_by_message[work.message_id] = work.id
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
            response = AgentResponse(
                id=_text(payload, "response_id"),
                run_id=run_id,
                message_id=run.message_id,
                conversation_id=run.conversation_id,
                action=TrialAgentAction(_text(payload, "action")),
                redacted_text=_text(payload, "redacted_text"),
                requested_fields=_strings(payload, "requested_fields"),
                guided_fields=_strings(payload, "guided_fields"),
                created_at=event.occurred_at,
                customer_intent=_optional_enum(payload, "customer_intent", CustomerIntent),
            )
            state.responses[response.id] = response
            state.response_ids_by_message.setdefault(response.message_id, []).append(
                response.id
            )
            conversation = state.conversations[response.conversation_id]
            conversation.response_ids.append(response.id)
            conversation.guided_fields.update(response.guided_fields)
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
        elif event.kind == "run_failed":
            run_id = _text(payload, "run_id")
            state.runs[run_id] = replace(
                state.runs[run_id],
                status=AgentRunStatus.FAILED,
                completed_at=event.occurred_at,
                error_code=_text(payload, "error_code"),
            )
        elif event.kind == "candidate_confirmed":
            key = (_text(payload, "conversation_id"), _text(payload, "field"))
            state.confirmed_candidate_by_field[key] = (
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
            )
            state.owner_tasks[task.id] = task
            state.conversations[task.conversation_id].owner_task_ids.append(task.id)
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
            distinct = {entry.value for entry in entries}
            return CandidateRequirement(
                field=field_name,
                current_value=entries[-1].value if len(distinct) == 1 else None,
                current_value_confirmed=False,
                has_conflict=len(distinct) > 1,
                history=entries,
            )
        contradictory_later = any(
            record.ordinal > confirmation_ordinal and record.entry.value != selected.entry.value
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
            "blocker_codes": list(analysis.blocker_codes),
            "warnings": list(analysis.warnings),
            "parser_version": analysis.parser_version,
            "pages_processed": analysis.pages_processed,
        },
    )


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
        )
        for item in _object_list(payload, "facts")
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
    evidence = cast(dict[str, object], raw)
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
