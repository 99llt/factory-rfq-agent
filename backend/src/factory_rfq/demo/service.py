from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from hmac import compare_digest
from pathlib import Path
from secrets import token_urlsafe
from threading import RLock
from typing import Any
from uuid import uuid4

from factory_rfq.agent import contracts as agent_contracts
from factory_rfq.agent.contracts import (
    REQUIRED_INTAKE_FIELDS,
    AgentNodeName,
    AgentNodeStatus,
    AgentTraceEvent,
    CandidateRequirement,
    ClarificationAttempt,
    ConversationAction,
    ConversationApplication,
    ConversationMessage,
    ConversationOutcome,
    ConversationRole,
    ConversationTurn,
    RequirementField,
    SendPolicyDisposition,
)
from factory_rfq.drawing.analysis_module import (
    DrawingAnalysisSummary,
    DrawingAttachmentRole,
    DrawingTaskStatus,
    validate_drawing_attachment_roles,
)
from factory_rfq.drawing.vision import (
    DEFAULT_DRAWING_VISION_MAX_PROVIDER_CALLS_PER_TASK,
)
from factory_rfq.files import Scanner
from factory_rfq.trial.contracts import (
    AgentRunStatus,
    AgentRunView,
    ConversationStatus,
    MessageReceipt,
    NodeStatus,
    TrialAgentAction,
)
from factory_rfq.trial.contracts import (
    CandidateRequirement as TrialCandidateRequirement,
)
from factory_rfq.trial.flow import InboundMessagePolicy

from .drawing import (
    CurrentDrawingAnalyzer,
    DemoAttachment,
    DemoDrawingAnalysis,
    DemoDrawingAnalyzer,
    DemoDrawingFact,
    DemoUploadError,
    DemoUploadStore,
    present_attachment,
)
from .trial_channel import (
    DemoChannelConflict,
    DemoChannelError,
    DemoChannelView,
    DemoDrawingTaskView,
    WorkspaceDemoChannel,
)

__all__ = [
    "DemoDrawingAnalysis",
    "DemoDrawingFact",
]


class DemoSessionError(RuntimeError):
    pass


class DemoSessionUnauthorized(DemoSessionError):
    pass


class DemoSessionExpired(DemoSessionUnauthorized):
    pass


class DemoLimitExceeded(DemoSessionError):
    pass


@dataclass(frozen=True, slots=True)
class DemoLimits:
    session_ttl: timedelta = timedelta(hours=24)
    max_messages: int = 30
    max_message_chars: int = 4_000
    max_agent_runs_per_minute: int = 6
    max_agent_runs_per_source_per_minute: int = 12
    max_session_creations_per_source_per_minute: int = 10
    max_agent_runs_per_day: int = 500
    max_drawing_vision_provider_calls_per_task: int = (
        DEFAULT_DRAWING_VISION_MAX_PROVIDER_CALLS_PER_TASK
    )
    max_drawing_vision_provider_calls_per_day: int = 1_000
    max_active_sessions: int = 1_000
    max_source_buckets: int = 2_048

    def __post_init__(self) -> None:
        if self.session_ttl <= timedelta(0):
            raise ValueError("Demo session TTL must be positive.")
        if min(
            self.max_messages,
            self.max_message_chars,
            self.max_agent_runs_per_minute,
            self.max_agent_runs_per_source_per_minute,
            self.max_session_creations_per_source_per_minute,
            self.max_agent_runs_per_day,
            self.max_drawing_vision_provider_calls_per_task,
            self.max_drawing_vision_provider_calls_per_day,
            self.max_active_sessions,
            self.max_source_buckets,
        ) < 1:
            raise ValueError("Demo message limits must be positive.")
        if (
            self.max_drawing_vision_provider_calls_per_task
            > self.max_drawing_vision_provider_calls_per_day
        ):
            raise ValueError(
                "The daily drawing vision budget must cover at least one task."
            )


@dataclass(slots=True)
class DemoMessage:
    id: str
    sender: str
    body: str
    sent_at: datetime
    run_id: str | None = None
    summary: dict[str, object] | None = None
    diagnostics: dict[str, object] | None = None
    attachments: tuple[DemoAttachment, ...] = ()
    feedback: dict[str, str] | None = None


_DEMO_TRACE_NODES = frozenset(
    {
        AgentNodeName.CUSTOMER_MESSAGE_RECEIVED,
        AgentNodeName.INPUT_RISK_EVALUATED,
        AgentNodeName.DRAWING_CONTEXT_VALIDATED,
        AgentNodeName.MODEL_INPUT_MINIMIZED,
        AgentNodeName.LOOP_BUDGET_EVALUATED,
        AgentNodeName.MODEL_REQUESTED,
        AgentNodeName.MODEL_COMPLETED,
        AgentNodeName.MODEL_RESPONSE_VALIDATED,
        AgentNodeName.FACTORY_TOOL_ROUTE_EVALUATED,
        AgentNodeName.FACTORY_TOOL_REQUESTED,
        AgentNodeName.FACTORY_TOOL_COMPLETED,
        AgentNodeName.FACTORY_TOOL_RESULT_VALIDATED,
        AgentNodeName.PLANNER_DECISION_VALIDATED,
        AgentNodeName.STEP_POLICY_EVALUATED,
        AgentNodeName.TOOL_POLICY_EVALUATED,
        AgentNodeName.SKILL_STEP_EXECUTED,
        AgentNodeName.STEP_VERIFIED,
        AgentNodeName.LOOP_COMPLETED,
        AgentNodeName.SEND_POLICY_EVALUATED,
        AgentNodeName.CONVERSATION_OUTCOME_PRODUCED,
    }
)
_SAFE_FALLBACK_CODES = frozenset(
    {
        "model_unavailable",
        "model_output_truncated",
        "model_format_invalid",
        "model_call_budget_exhausted",
        "model_token_estimator_failed",
        "token_budget_exhausted",
        "duration_budget_exhausted",
        "skill_step_budget_exhausted",
        "tool_call_budget_exhausted",
    }
)
_TRACE_ERROR_FALLBACK_CODES = {
    "ModelUnavailableError": "model_unavailable",
    "ModelOutputTruncatedError": "model_output_truncated",
    "ModelFormatError": "model_format_invalid",
}


class _DemoTraceCollector:
    """Bounded, privacy-safe projection of one demo Agent run."""

    _MAX_EVENTS = 64

    def __init__(self, *, trigger_id: str, inquiry_id: str) -> None:
        self._trigger_id = trigger_id
        self._inquiry_id = inquiry_id
        self._events: list[AgentTraceEvent] = []

    def record(self, event: AgentTraceEvent) -> None:
        # Observability must never be able to fail the customer-facing path.
        try:
            if (
                event.trigger_id == self._trigger_id
                and event.inquiry_id == self._inquiry_id
                and event.node in _DEMO_TRACE_NODES
                and len(self._events) < self._MAX_EVENTS
            ):
                self._events.append(event)
        except Exception:
            return

    def summarize(self, outcome: ConversationOutcome) -> dict[str, object]:
        fallback_code = self._fallback_code(outcome)
        failed_event = next(
            (
                event
                for event in self._events
                if event.status is AgentNodeStatus.FAILED
            ),
            None,
        )
        failure_stage = _failure_stage(failed_event, fallback_code=fallback_code)
        status = (
            "fallback"
            if fallback_code is not None
            else "degraded"
            if outcome.degraded_mode or failed_event is not None
            else "completed"
        )
        return {
            "status": status,
            "failure_stage": failure_stage,
            "model_call_count": outcome.model_call_count,
            "model_mode": outcome.model_mode.value,
            "input_tokens": outcome.token_usage.input_tokens,
            "output_tokens": outcome.token_usage.output_tokens,
            "format_retry_used": outcome.format_retry_used,
            "thinking_review_used": outcome.thinking_review_used,
            "degraded_mode": outcome.degraded_mode,
            "fallback_code": fallback_code,
            "steps": [_present_trace_step(event) for event in self._events],
        }

    def _fallback_code(self, outcome: ConversationOutcome) -> str | None:
        for reason in outcome.reason_codes:
            if reason in _SAFE_FALLBACK_CODES:
                return reason
        for event in self._events:
            if event.error_code in _TRACE_ERROR_FALLBACK_CODES:
                return _TRACE_ERROR_FALLBACK_CODES[event.error_code]
        return None


@dataclass(slots=True)
class DemoDrawingTaskLink:
    id: str
    client_analysis_id: str
    task_id: str
    attachments: tuple[tuple[DemoAttachment, DrawingAttachmentRole], ...]
    status: DrawingTaskStatus
    summary: DrawingAnalysisSummary | None = None
    error_code: str | None = None
    reused: bool = False


@dataclass(slots=True)
class DemoSession:
    id: str
    secret_hash: str
    created_at: datetime
    expires_at: datetime
    messages: list[DemoMessage] = field(default_factory=list)
    candidates: list[CandidateRequirement] = field(default_factory=list)
    clarification_fields: set[RequirementField] = field(default_factory=set)
    price_negotiation_attempts: int = 0
    closed: bool = False
    agent_run_times: list[datetime] = field(default_factory=list)
    linked_conversation_id: str | None = None
    linked_message_id: str | None = None
    linked_work_item_id: str | None = None
    linked_receipts: dict[str, MessageReceipt] = field(default_factory=dict)
    linked_attachments_by_message: dict[str, tuple[DemoAttachment, ...]] = field(
        default_factory=dict
    )
    drawing_tasks_by_id: dict[str, DemoDrawingTaskLink] = field(default_factory=dict)
    drawing_task_id_by_client_id: dict[str, str] = field(default_factory=dict)
    linked_drawing_task_by_message: dict[str, DemoDrawingTaskLink] = field(
        default_factory=dict
    )
    lock: Any = field(default_factory=RLock, repr=False)

    @property
    def customer_message_count(self) -> int:
        return sum(message.sender == "customer" for message in self.messages) + len(
            self.linked_receipts
        )


class DemoSessionStore:
    def __init__(
        self,
        *,
        clock: Callable[[], datetime],
        on_remove: Callable[[str], None] | None = None,
        max_sessions: int = 1_000,
    ) -> None:
        self._clock = clock
        self._on_remove = on_remove or (lambda _: None)
        self._max_sessions = max_sessions
        self._sessions: dict[str, DemoSession] = {}
        self._lock = RLock()

    def create(self, *, ttl: timedelta) -> tuple[str, DemoSession]:
        self.cleanup_expired()
        with self._lock:
            if len(self._sessions) >= self._max_sessions:
                raise DemoLimitExceeded("演示会话已满，请稍后再试。")
            session_id = str(uuid4())
            secret = token_urlsafe(32)
            now = self._clock()
            session = DemoSession(
                id=session_id,
                secret_hash=_secret_hash(secret),
                created_at=now,
                expires_at=now + ttl,
            )
            self._sessions[session_id] = session
            return f"{session_id}.{secret}", session

    @contextmanager
    def locked(self, token: str) -> Iterator[DemoSession]:
        session_id, session = self._candidate(token)
        session.lock.acquire()
        try:
            expired = False
            with self._lock:
                if self._sessions.get(session_id) is not session:
                    raise DemoSessionUnauthorized("Demo session is invalid.")
                if session.expires_at <= self._clock():
                    self._sessions.pop(session_id, None)
                    expired = True
            if expired:
                self._on_remove(session_id)
                raise DemoSessionExpired("Demo session has expired.")
            yield session
        finally:
            session.lock.release()

    def delete(self, token: str) -> None:
        session_id, session = self._candidate(token)
        session.lock.acquire()
        try:
            with self._lock:
                if self._sessions.get(session_id) is not session:
                    raise DemoSessionUnauthorized("Demo session is invalid.")
                self._sessions.pop(session.id, None)
            self._on_remove(session.id)
        finally:
            session.lock.release()

    def cleanup_expired(self) -> None:
        with self._lock:
            now = self._clock()
            expired = [
                (session_id, session)
                for session_id, session in self._sessions.items()
                if session.expires_at <= now
            ]
        for session_id, session in expired:
            session.lock.acquire()
            try:
                removed = False
                with self._lock:
                    if (
                        self._sessions.get(session_id) is session
                        and session.expires_at <= self._clock()
                    ):
                        self._sessions.pop(session_id, None)
                        removed = True
                if removed:
                    self._on_remove(session_id)
            finally:
                session.lock.release()

    def _candidate(self, token: str) -> tuple[str, DemoSession]:
        session_id, secret = _parse_token(token)
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None or not compare_digest(
                session.secret_hash,
                _secret_hash(secret),
            ):
                raise DemoSessionUnauthorized("Demo session is invalid.")
            return session_id, session


class SqliteDailyBudget:
    """A small cross-process counter for the single-machine public demo."""

    def __init__(self, path: Path) -> None:
        self._path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS demo_daily_budget "
                "(day TEXT PRIMARY KEY, used INTEGER NOT NULL)"
            )

    def reserve(self, *, day: str, limit: int, units: int = 1) -> bool:
        if units < 1:
            raise ValueError("Daily budget reservation units must be positive.")
        with closing(
            sqlite3.connect(self._path, timeout=5, isolation_level=None)
        ) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT used FROM demo_daily_budget WHERE day = ?",
                (day,),
            ).fetchone()
            used = int(row[0]) if row is not None else 0
            if used + units > limit:
                connection.rollback()
                return False
            connection.execute(
                "INSERT INTO demo_daily_budget(day, used) VALUES(?, ?) "
                "ON CONFLICT(day) DO UPDATE SET used = used + ?",
                (day, units, units),
            )
            connection.execute("DELETE FROM demo_daily_budget WHERE day <> ?", (day,))
            connection.commit()
            return True


class DemoConversationService:
    def __init__(
        self,
        *,
        agent: ConversationApplication | None = None,
        trial_channel: WorkspaceDemoChannel | None = None,
        clock: Callable[[], datetime] | None = None,
        limits: DemoLimits | None = None,
        inbound_policy: InboundMessagePolicy | None = None,
        data_dir: Path | None = None,
        drawing_analyzer: DemoDrawingAnalyzer | None = None,
        scanner: Scanner,
    ) -> None:
        if (agent is None) is (trial_channel is None):
            raise ValueError("Configure exactly one demo processor: agent or trial_channel.")
        self._agent = agent
        self._trial_channel = trial_channel
        self._clock = clock or (lambda: datetime.now(UTC))
        self._limits = limits or DemoLimits()
        self._policy = inbound_policy or InboundMessagePolicy()
        root = Path("./data/demo") if data_dir is None else data_dir
        self._uploads = DemoUploadStore(root=root, clock=self._clock, scanner=scanner)
        self._sessions = DemoSessionStore(
            clock=self._clock,
            on_remove=self._uploads.delete_session,
            max_sessions=self._limits.max_active_sessions,
        )
        self._drawing_analyzer = (
            drawing_analyzer
            if drawing_analyzer is not None
            else CurrentDrawingAnalyzer(self._uploads)
            if trial_channel is None
            else None
        )
        self._budget_lock = RLock()
        self._daily_budget = SqliteDailyBudget(root / "demo-budget.sqlite3")
        self._drawing_vision_daily_budget = SqliteDailyBudget(
            root / "demo-drawing-vision-budget.sqlite3"
        )
        self._source_session_times: dict[str, list[datetime]] = {}
        self._source_agent_times: dict[str, list[datetime]] = {}

    def create_session(self, *, source_key: str = "unknown") -> dict[str, object]:
        self._reserve_source_session(source_key)
        token, session = self._sessions.create(ttl=self._limits.session_ttl)
        return {
            "session_token": token,
            "expires_at": session.expires_at.isoformat(),
            "snapshot": self.snapshot_for(session),
        }

    def snapshot(self, token: str) -> dict[str, object]:
        with self._sessions.locked(token) as session:
            return self.snapshot_for(session)

    def delete_session(self, token: str) -> None:
        self._sessions.delete(token)

    @property
    def max_file_bytes(self) -> int:
        return self._uploads.max_file_bytes

    def upload_attachment(
        self,
        token: str,
        *,
        filename: str,
        media_type: str,
        content: bytes,
        declared_sha256: str,
    ) -> dict[str, object]:
        with self._sessions.locked(token) as session:
            attachment = self._uploads.add(
                session_id=session.id,
                filename=filename,
                media_type=media_type,
                content=content,
                declared_sha256=declared_sha256,
            )
            if self._drawing_analyzer is not None:
                try:
                    attachment.analysis = self._drawing_analyzer.analyze(attachment)
                except Exception:
                    self._uploads.delete_attachment(
                        session_id=session.id,
                        attachment_id=attachment.id,
                    )
                    raise
            return present_attachment(attachment)

    def delete_attachment(self, token: str, *, attachment_id: str) -> None:
        with self._sessions.locked(token) as session:
            self._uploads.delete_attachment(
                session_id=session.id,
                attachment_id=attachment_id,
            )

    def start_drawing_analysis(
        self,
        token: str,
        *,
        client_analysis_id: str,
        attachments: tuple[tuple[str, DrawingAttachmentRole], ...],
        source_key: str = "unknown",
    ) -> dict[str, object]:
        client_analysis_id = client_analysis_id.strip()
        if not client_analysis_id:
            raise DemoChannelError("client_analysis_id 不能为空。")
        with self._sessions.locked(token) as session:
            if self._trial_channel is None:
                raise DemoSessionError("异步图纸分析仅在独立演示链路中可用。")
            existing_id = session.drawing_task_id_by_client_id.get(client_analysis_id)
            if existing_id is not None:
                existing = session.drawing_tasks_by_id[existing_id]
                requested = tuple((item_id, role) for item_id, role in attachments)
                original = tuple((item.id, role) for item, role in existing.attachments)
                if requested != original:
                    raise DemoChannelConflict(
                        "同一个图纸分析编号不能用于不同附件，请刷新后重试。"
                    )
                self._refresh_drawing_task(existing)
                if existing.status is DrawingTaskStatus.FAILED:
                    assert self._trial_channel is not None
                    self._reserve_agent_budget(session, source_key=source_key)
                    self._reserve_drawing_vision_budget()
                    self._update_drawing_task(
                        existing,
                        self._trial_channel.submit_drawing_analysis(
                            session_id=session.id,
                            client_analysis_id=client_analysis_id,
                            attachments=existing.attachments,
                            open_attachment=self._uploads.open_read,
                        ),
                    )
                return _present_drawing_task(existing)
            attachment_ids = tuple(item_id for item_id, _ in attachments)
            if len(set(attachment_ids)) != len(attachment_ids):
                raise DemoUploadError("图纸分析附件不能重复。")
            resolved = self._uploads.resolve(
                session_id=session.id,
                attachment_ids=attachment_ids,
            )
            manifest = tuple(
                (attachment, role)
                for attachment, (_, role) in zip(resolved, attachments, strict=True)
            )
            try:
                validate_drawing_attachment_roles(
                    tuple((role, attachment.filename) for attachment, role in manifest)
                )
            except ValueError as error:
                raise DemoChannelError(str(error)) from error
            self._reserve_agent_budget(session, source_key=source_key)
            self._reserve_drawing_vision_budget()
            view = self._trial_channel.submit_drawing_analysis(
                session_id=session.id,
                client_analysis_id=client_analysis_id,
                attachments=manifest,
                open_attachment=self._uploads.open_read,
            )
            public_id = str(uuid4())
            link = DemoDrawingTaskLink(
                id=public_id,
                client_analysis_id=client_analysis_id,
                task_id=view.receipt.task_id,
                attachments=manifest,
                status=view.receipt.status,
                summary=view.summary,
                error_code=view.receipt.error_code,
                reused=view.receipt.reused,
            )
            session.drawing_tasks_by_id[public_id] = link
            session.drawing_task_id_by_client_id[client_analysis_id] = public_id
            return _present_drawing_task(link)

    def drawing_analysis(self, token: str, *, analysis_id: str) -> dict[str, object]:
        with self._sessions.locked(token) as session:
            link = session.drawing_tasks_by_id.get(analysis_id)
            if link is None:
                raise DemoUploadError("图纸分析不存在或不属于当前会话。")
            return self._refresh_drawing_task(link)

    def _refresh_drawing_task(self, link: DemoDrawingTaskLink) -> dict[str, object]:
        assert self._trial_channel is not None
        self._update_drawing_task(
            link,
            self._trial_channel.view_drawing_analysis(link.task_id),
        )
        return _present_drawing_task(link)

    def _refresh_linked_drawing_tasks(self, session: DemoSession) -> None:
        """Keep queued/running analysis cards live while the session is polled."""

        assert self._trial_channel is not None
        refreshed: set[str] = set()
        for link in session.linked_drawing_task_by_message.values():
            if link.id in refreshed or link.status in {
                DrawingTaskStatus.SUCCEEDED,
                DrawingTaskStatus.FAILED,
            }:
                continue
            refreshed.add(link.id)
            try:
                self._refresh_drawing_task(link)
            except DemoChannelError:
                continue  # analyzer unavailable: present the last known status

    @staticmethod
    def _update_drawing_task(
        link: DemoDrawingTaskLink,
        view: DemoDrawingTaskView,
    ) -> None:
        link.task_id = view.receipt.task_id
        link.status = view.receipt.status
        link.summary = view.summary
        link.error_code = view.receipt.error_code
        link.reused = view.receipt.reused

    def evaluate_response(
        self,
        token: str,
        *,
        run_id: str,
        verdict: str,
        note: str,
    ) -> dict[str, object]:
        with self._sessions.locked(token) as session:
            if self._trial_channel is not None:
                if session.linked_conversation_id is None:
                    raise DemoSessionError("Agent reply was not found in this demo session.")
                self._trial_channel.evaluate(
                    conversation_id=session.linked_conversation_id,
                    run_id=run_id,
                    verdict=verdict,
                    note=note,
                )
                return self.snapshot_for(session)
            message = next(
                (
                    item
                    for item in session.messages
                    if item.sender == "agent" and item.run_id == run_id
                ),
                None,
            )
            if message is None:
                raise DemoSessionError("Agent reply was not found in this demo session.")
            message.feedback = {"verdict": verdict, "note": note.strip()}
            return self.snapshot_for(session)

    def send_message(
        self,
        token: str,
        *,
        body: str,
        attachment_ids: tuple[str, ...] = (),
        source_key: str = "unknown",
        client_message_id: str | None = None,
        drawing_analysis_id: str | None = None,
    ) -> dict[str, object]:
        with self._sessions.locked(token) as session:
            return self._send_message_for(
                session,
                body=body,
                attachment_ids=attachment_ids,
                source_key=source_key,
                client_message_id=client_message_id,
                drawing_analysis_id=drawing_analysis_id,
            )

    def _send_message_for(
        self,
        session: DemoSession,
        *,
        body: str,
        attachment_ids: tuple[str, ...],
        source_key: str,
        client_message_id: str | None,
        drawing_analysis_id: str | None,
    ) -> dict[str, object]:
        if self._trial_channel is not None:
            return self._enqueue_linked_message(
                session,
                body=body,
                attachment_ids=attachment_ids,
                source_key=source_key,
                client_message_id=client_message_id or str(uuid4()),
                drawing_analysis_id=drawing_analysis_id,
            )
        if drawing_analysis_id is not None:
            raise DemoSessionError("当前演示处理器不能绑定异步图纸分析。")
        if session.closed:
            raise DemoSessionError("This demo conversation is closed. Start a new session.")
        if session.customer_message_count >= self._limits.max_messages:
            raise DemoLimitExceeded("This demo conversation reached its 30-message limit.")
        prepared = self._policy.prepare(body)
        if len(prepared.redacted_text) > self._limits.max_message_chars:
            raise DemoLimitExceeded(
                f"Demo messages can contain at most {self._limits.max_message_chars} characters."
            )

        message_id = str(uuid4())
        run_id = str(uuid4())
        sent_at = self._clock()
        history = tuple(
            ConversationMessage(
                message_id=message.id,
                role=(
                    ConversationRole.CUSTOMER
                    if message.sender == "customer"
                    else ConversationRole.ASSISTANT
                ),
                text=message.body,
            )
            for message in session.messages[-8:]
            if message.sender in {"customer", "agent"}
        )
        attachments = self._uploads.resolve(
            session_id=session.id,
            attachment_ids=attachment_ids,
        )
        drawing_candidates = _drawing_candidates(attachments, message_id=message_id)
        existing_candidates = _merge_candidates(session.candidates, drawing_candidates)
        turn = ConversationTurn(
            run_id=run_id,
            inquiry_id=f"demo:{session.id}",
            message_id=message_id,
            message_text=prepared.redacted_text,
            history=history,
            candidates=tuple(existing_candidates),
            clarification_attempts=tuple(
                ClarificationAttempt(field=field, attempts=1)
                for field in sorted(session.clarification_fields, key=lambda item: item.value)
            ),
            risk_signals=self._policy.agent_risk_signals(prepared.redacted_text),
            price_negotiation_attempts=session.price_negotiation_attempts,
        )
        turn = _with_drawing_context(turn, attachments)
        self._reserve_agent_budget(session, source_key=source_key)
        trace = _DemoTraceCollector(trigger_id=run_id, inquiry_id=turn.inquiry_id)
        assert self._agent is not None
        outcome = self._agent.handle(turn, observer=trace)

        customer_message = DemoMessage(
            id=message_id,
            sender="customer",
            body=prepared.redacted_text,
            sent_at=sent_at,
            attachments=attachments,
        )
        response_text = _safe_response_text(outcome.send_policy, outcome.draft_response)
        all_candidates = _merge_candidates(existing_candidates, outcome.candidate_requirements)
        summary = _summary(all_candidates, outcome.conflicts, outcome.action, outcome.reason_codes)
        agent_message = DemoMessage(
            id=str(uuid4()),
            sender="agent",
            body=response_text,
            sent_at=self._clock(),
            run_id=run_id,
            summary=summary,
            diagnostics=trace.summarize(outcome),
        )
        session.messages.extend((customer_message, agent_message))
        session.candidates = all_candidates
        session.clarification_fields.update(_guided_fields(outcome.reason_codes))
        if outcome.customer_intent.value == "price_negotiation":
            session.price_negotiation_attempts += 1
        session.closed = outcome.action is ConversationAction.CLOSE_SESSION
        return self.snapshot_for(session)

    def _enqueue_linked_message(
        self,
        session: DemoSession,
        *,
        body: str,
        attachment_ids: tuple[str, ...],
        source_key: str,
        client_message_id: str,
        drawing_analysis_id: str | None,
    ) -> dict[str, object]:
        client_message_id = client_message_id.strip()
        if not client_message_id:
            raise DemoSessionError("client_message_id 不能为空。")
        is_retry = client_message_id in session.linked_receipts
        if not is_retry and session.customer_message_count >= self._limits.max_messages:
            raise DemoLimitExceeded("This demo conversation reached its 30-message limit.")
        prepared = self._policy.prepare(body)
        if len(prepared.redacted_text) > self._limits.max_message_chars:
            raise DemoLimitExceeded(
                f"Demo messages can contain at most {self._limits.max_message_chars} characters."
            )
        attachments = self._uploads.resolve(
            session_id=session.id,
            attachment_ids=attachment_ids,
        )
        drawing_task: DemoDrawingTaskLink | None = None
        if attachments:
            if drawing_analysis_id is None:
                if self._drawing_analyzer is None:
                    raise DemoSessionError("请先完成图纸视觉分析。")
            else:
                drawing_task = session.drawing_tasks_by_id.get(drawing_analysis_id)
                if drawing_task is None:
                    raise DemoUploadError("图纸分析不存在或不属于当前会话。")
                self._refresh_drawing_task(drawing_task)
                if drawing_task.status is DrawingTaskStatus.FAILED:
                    raise DemoSessionError("图纸视觉分析失败，请重新上传。")
                analyzed_ids = tuple(item.id for item, _ in drawing_task.attachments)
                if analyzed_ids != attachment_ids:
                    raise DemoSessionError("图纸分析结果与本次附件不匹配。")
        elif drawing_analysis_id is not None:
            raise DemoSessionError("无附件消息不能绑定图纸分析结果。")
        if not is_retry:
            self._reserve_agent_budget(session, source_key=source_key)
        assert self._trial_channel is not None
        receipt = self._trial_channel.enqueue(
            session_id=session.id,
            client_message_id=client_message_id,
            redacted_text=prepared.redacted_text,
            safety=prepared.safety,
            attachments=attachments,
            open_attachment=self._uploads.open_read,
            drawing_analysis_task_id=(
                drawing_task.task_id if drawing_task is not None else None
            ),
        )
        session.linked_receipts[client_message_id] = receipt
        session.linked_conversation_id = receipt.conversation_id
        session.linked_message_id = receipt.message_id
        session.linked_work_item_id = receipt.work_item_id
        session.linked_attachments_by_message[receipt.message_id] = attachments
        if drawing_task is not None:
            session.linked_drawing_task_by_message[receipt.message_id] = drawing_task
        return self.snapshot_for(session)

    def _reserve_source_session(self, source_key: str) -> None:
        with self._budget_lock:
            now = self._clock()
            self._prune_source_limits(now)
            bucket = self._source_bucket(self._source_session_times, source_key)
            recent = _recent(self._source_session_times.get(bucket, []), now=now)
            if len(recent) >= self._limits.max_session_creations_per_source_per_minute:
                raise DemoLimitExceeded("创建演示会话过于频繁，请稍后再试。")
            recent.append(now)
            self._source_session_times[bucket] = recent

    def _reserve_agent_budget(self, session: DemoSession, *, source_key: str) -> None:
        with self._budget_lock:
            now = self._clock()
            session.agent_run_times = _recent(session.agent_run_times, now=now)
            if len(session.agent_run_times) >= self._limits.max_agent_runs_per_minute:
                raise DemoLimitExceeded("操作太快了，请稍后再发送下一条询盘。")
            self._prune_source_limits(now)
            bucket = self._source_bucket(self._source_agent_times, source_key)
            source_times = _recent(self._source_agent_times.get(bucket, []), now=now)
            if len(source_times) >= self._limits.max_agent_runs_per_source_per_minute:
                raise DemoLimitExceeded("该访问来源操作过于频繁，请稍后再试。")
            if not self._daily_budget.reserve(
                day=now.date().isoformat(),
                limit=self._limits.max_agent_runs_per_day,
            ):
                raise DemoLimitExceeded("今天的演示预算已用完，请明天再试。")
            session.agent_run_times.append(now)
            source_times.append(now)
            self._source_agent_times[bucket] = source_times

    def _reserve_drawing_vision_budget(self) -> None:
        now = self._clock()
        if not self._drawing_vision_daily_budget.reserve(
            day=now.date().isoformat(),
            limit=self._limits.max_drawing_vision_provider_calls_per_day,
            units=self._limits.max_drawing_vision_provider_calls_per_task,
        ):
            raise DemoLimitExceeded("今天的图纸视觉调用预算已用完，请明天再试。")

    def _prune_source_limits(self, now: datetime) -> None:
        for mapping in (self._source_session_times, self._source_agent_times):
            for source_key, items in tuple(mapping.items()):
                recent = _recent(items, now=now)
                if recent:
                    mapping[source_key] = recent
                else:
                    mapping.pop(source_key, None)

    def _source_bucket(
        self,
        mapping: dict[str, list[datetime]],
        source_key: str,
    ) -> str:
        if source_key in mapping or len(mapping) < self._limits.max_source_buckets:
            return source_key
        return "__overflow__"

    def cleanup_expired(self) -> None:
        self._sessions.cleanup_expired()

    def snapshot_for(self, session: DemoSession) -> dict[str, object]:
        if self._trial_channel is not None:
            return self._linked_snapshot_for(session)
        return {
            "session_id": session.id,
            "expires_at": session.expires_at.isoformat(),
            "message_limit": self._limits.max_messages,
            "messages": [_present_message(message) for message in session.messages],
            "closed": session.closed,
        }

    def _linked_snapshot_for(self, session: DemoSession) -> dict[str, object]:
        if session.linked_conversation_id is None or session.linked_message_id is None:
            return {
                "session_id": session.id,
                "expires_at": session.expires_at.isoformat(),
                "message_limit": self._limits.max_messages,
                "messages": [],
                "closed": False,
                "linked_conversation_id": None,
                "linked_message_id": None,
                "linked_inquiry_id": None,
                "processing_status": "idle",
            }
        assert self._trial_channel is not None
        self._refresh_linked_drawing_tasks(session)
        linked = self._trial_channel.view(
            conversation_id=session.linked_conversation_id,
            latest_message_id=session.linked_message_id,
        )
        session.closed = linked.conversation.status is ConversationStatus.CLOSED
        return {
            "session_id": session.id,
            "expires_at": session.expires_at.isoformat(),
            "message_limit": self._limits.max_messages,
            "messages": self._present_linked_messages(session, linked),
            "closed": session.closed,
            "linked_conversation_id": linked.conversation.id,
            "linked_message_id": linked.latest_message_id,
            "linked_inquiry_id": linked.conversation.inquiry_id,
            "processing_status": linked.processing_status,
        }

    def _present_linked_messages(
        self,
        session: DemoSession,
        linked: DemoChannelView,
    ) -> list[dict[str, object]]:
        conversation = linked.conversation
        feedback_by_response = {
            item.response_id: {"verdict": item.verdict.value, "note": item.note}
            for item in conversation.evaluations
        }
        run_by_id = {item.run.id: item for item in linked.runs}
        summary = _linked_summary(conversation.requirements, linked.runs)
        timeline: list[tuple[datetime, dict[str, object]]] = []
        for message in conversation.messages:
            attachments = session.linked_attachments_by_message.get(message.id, ())
            drawing_task = session.linked_drawing_task_by_message.get(message.id)
            timeline.append(
                (
                    message.received_at,
                    {
                        "id": message.id,
                        "sender": "customer",
                        "body": message.redacted_text,
                        "sent_at": message.received_at.isoformat(),
                        "run_id": None,
                        "summary": None,
                        "diagnostics": None,
                        "attachments": [present_attachment(item) for item in attachments],
                        "drawing_analysis": (
                            _present_drawing_task(drawing_task)
                            if drawing_task is not None
                            else None
                        ),
                        "feedback": None,
                    },
                )
            )
        for response in conversation.responses:
            run = run_by_id.get(response.run_id)
            timeline.append(
                (
                    response.created_at,
                    {
                        "id": response.id,
                        "sender": "agent",
                        "body": response.redacted_text,
                        "sent_at": response.created_at.isoformat(),
                        "run_id": response.run_id if run is not None else None,
                        "summary": {
                            **summary,
                            "result": _linked_result(response.action),
                        },
                        "diagnostics": (
                            _present_linked_diagnostics(run) if run is not None else None
                        ),
                        "attachments": [],
                        "drawing_analysis": None,
                        "feedback": feedback_by_response.get(response.id),
                    },
                )
            )
        timeline.sort(key=lambda item: item[0])
        return [item for _, item in timeline]


def _parse_token(token: str) -> tuple[str, str]:
    session_id, separator, secret = token.partition(".")
    if not separator or not session_id or not secret:
        raise DemoSessionUnauthorized("Demo session is invalid.")
    return session_id, secret


def _secret_hash(secret: str) -> str:
    return sha256(secret.encode("utf-8")).hexdigest()


def _recent(items: list[datetime], *, now: datetime) -> list[datetime]:
    one_minute_ago = now - timedelta(minutes=1)
    return [item for item in items if item <= now and item > one_minute_ago]


def _safe_response_text(
    disposition: SendPolicyDisposition,
    draft_response: str | None,
) -> str:
    if disposition is SendPolicyDisposition.AUTO_SEND and draft_response:
        return draft_response
    if disposition is SendPolicyDisposition.HUMAN_APPROVAL_REQUIRED:
        return "已记录您的信息，并转交负责人确认，请稍候。"
    return "本次消息已安全处理；如需继续询盘，请重新开始演示。"


def _merge_candidates(
    existing: list[CandidateRequirement],
    incoming: tuple[CandidateRequirement, ...] | list[CandidateRequirement],
) -> list[CandidateRequirement]:
    merged = list(existing)
    identities = {(item.field, item.value.casefold()) for item in merged}
    for candidate in incoming:
        identity = (candidate.field, candidate.value.casefold())
        if identity not in identities:
            identities.add(identity)
            merged.append(candidate)
    return merged


def _drawing_candidates(
    attachments: tuple[DemoAttachment, ...],
    *,
    message_id: str,
) -> list[CandidateRequirement]:
    candidates: list[CandidateRequirement] = []
    for attachment in attachments:
        if attachment.analysis is None:
            continue
        for fact in attachment.analysis.facts:
            requirement_field = fact.requirement_field
            if (
                requirement_field is None
                or requirement_field not in RequirementField._value2member_map_
            ):
                continue
            candidates.append(
                CandidateRequirement(
                    field=RequirementField(requirement_field),
                    value=fact.value,
                    source_message_id=message_id,
                )
            )
    return candidates


def _with_drawing_context(
    turn: ConversationTurn,
    attachments: tuple[DemoAttachment, ...],
) -> ConversationTurn:
    context_type = getattr(agent_contracts, "DrawingAnalysisContext", None)
    fact_type = getattr(agent_contracts, "DrawingFactCandidate", None)
    if context_type is None or fact_type is None or not hasattr(turn, "drawing_analyses"):
        return turn
    contexts = []
    for attachment in attachments:
        analysis = attachment.analysis
        if analysis is None:
            continue
        facts = tuple(
            fact_type(
                kind=fact.kind,
                value=fact.value,
                requirement_field=_optional_requirement_field(fact.requirement_field),
                confidence=fact.confidence,
                evidence_ref=fact.evidence_ref,
            )
            for fact in analysis.facts
        )
        contexts.append(
            context_type(
                attachment_id=attachment.id,
                attachment_sha256=attachment.sha256,
                disposition=analysis.disposition,
                facts=facts,
                blocker_codes=analysis.blocker_codes,
                parser_version=analysis.parser_version,
            )
        )
    return replace(turn, drawing_analyses=tuple(contexts))


def _optional_requirement_field(value: str | None) -> RequirementField | None:
    if value is None or value not in RequirementField._value2member_map_:
        return None
    return RequirementField(value)


def _summary(
    candidates: list[CandidateRequirement],
    conflicts: tuple[object, ...],
    action: ConversationAction,
    reason_codes: tuple[str, ...],
) -> dict[str, object]:
    conflict_fields = {
        conflict.field
        for conflict in conflicts
        if hasattr(conflict, "field") and isinstance(conflict.field, RequirementField)
    }
    latest: dict[RequirementField, CandidateRequirement] = {}
    for candidate in candidates:
        latest[candidate.field] = candidate
    recognized = [
        {
            "field": field.value,
            "value": candidate.value,
            "status": "conflict" if field in conflict_fields else "candidate",
        }
        for field, candidate in sorted(latest.items(), key=lambda item: item[0].value)
    ]
    missing = [
        field.value
        for field in REQUIRED_INTAKE_FIELDS
        if field not in latest or field in conflict_fields
    ]
    return {
        "recognized": recognized,
        "missing_customer_fields": missing,
        "factory_data_gaps": _factory_gaps(reason_codes),
        "result": action.value,
    }


def _factory_gaps(reason_codes: tuple[str, ...]) -> list[str]:
    joined = " ".join(reason_codes)
    gaps: list[str] = []
    for needle, label in (
        ("cost", "成本与材料价格"),
        ("material_price", "成本与材料价格"),
        ("capacity", "产能与交期"),
        ("delivery", "产能与交期"),
        ("process", "机台与工艺能力"),
        ("catalog", "机台与工艺能力"),
        ("quality", "质量与精度边界"),
        ("quote", "报价与审批规则"),
        ("manual_only", "报价与审批规则"),
        ("knowledge", "已发布业务知识"),
    ):
        if needle in joined and label not in gaps:
            gaps.append(label)
    return gaps


def _linked_summary(
    requirements: tuple[TrialCandidateRequirement, ...],
    runs: tuple[AgentRunView, ...],
) -> dict[str, object]:
    recognized: list[dict[str, object]] = []
    known_fields: set[str] = set()
    for requirement in sorted(requirements, key=lambda item: item.field):
        value = requirement.current_value
        if value is None and requirement.history:
            value = requirement.history[-1].value
        if value is None:
            continue
        known_fields.add(requirement.field)
        recognized.append(
            {
                "field": requirement.field,
                "value": value,
                "status": "conflict" if requirement.has_conflict else "candidate",
            }
        )
    missing = [field.value for field in REQUIRED_INTAKE_FIELDS if field.value not in known_fields]
    reason_values = tuple(
        value
        for run in runs
        for node in run.nodes
        for key, value in node.output_summary
        if "reason" in key
    )
    return {
        "recognized": recognized,
        "missing_customer_fields": missing,
        "factory_data_gaps": _factory_gaps(reason_values),
        "result": "ask_information",
    }


def _linked_result(action: TrialAgentAction) -> str:
    return {
        TrialAgentAction.REPLY: "ask_information",
        TrialAgentAction.REQUEST_INFORMATION: "ask_information",
        TrialAgentAction.HANDOFF_TO_OWNER: "handoff",
        TrialAgentAction.READY_FOR_MANUAL_QUOTE: "no_reply",
    }[action]


def _present_linked_diagnostics(view: AgentRunView) -> dict[str, object]:
    failed_nodes = tuple(node for node in view.nodes if node.status is NodeStatus.FAILED)
    facts = {
        key: value
        for node in view.nodes
        for key, value in (*node.input_summary, *node.output_summary)
    }
    if view.run.status is AgentRunStatus.FAILED:
        status = "fallback"
    elif failed_nodes:
        status = "degraded"
    else:
        status = "completed"
    failed_stage = _linked_failure_stage(failed_nodes[0].name) if failed_nodes else None
    return {
        "status": status,
        "failure_stage": failed_stage,
        "model_call_count": sum(node.name == "model_completed" for node in view.nodes),
        "model_mode": facts.get("model_mode"),
        "input_tokens": view.total_input_tokens,
        "output_tokens": view.total_output_tokens,
        "format_retry_used": facts.get("format_retry_used") == "true",
        "thinking_review_used": facts.get("thinking_review_used") == "true",
        "degraded_mode": bool(failed_nodes),
        "fallback_code": "agent_failed" if view.run.status is AgentRunStatus.FAILED else None,
        "steps": [
            {
                "node": node.name,
                "status": node.status.value,
                "duration_ms": node.duration_ms,
                "attempt": _safe_int(dict(node.output_summary).get("attempt")),
                "error_code": (
                    f"{_linked_failure_stage(node.name) or 'agent'}_failed"
                    if node.status is NodeStatus.FAILED
                    else None
                ),
            }
            for node in view.nodes[:64]
        ],
    }


def _linked_failure_stage(node_name: str) -> str | None:
    normalized = node_name.casefold()
    for needle, stage in (
        ("input_risk", "input_policy"),
        ("drawing", "drawing_validation"),
        ("model_completed", "model_call"),
        ("model_response", "response_validation"),
        ("factory_tool", "factory_tool"),
        ("planner", "planning"),
        ("budget", "budget"),
        ("policy", "policy"),
        ("skill_step", "agent_step"),
        ("verified", "verification"),
        ("loop", "agent_loop"),
        ("send_policy", "send_policy"),
    ):
        if needle in normalized:
            return stage
    return None


def _guided_fields(reason_codes: tuple[str, ...]) -> set[RequirementField]:
    fields: set[RequirementField] = set()
    for reason in reason_codes:
        prefix = "guided_clarification:"
        if not reason.startswith(prefix):
            continue
        value = reason.removeprefix(prefix)
        if value in RequirementField._value2member_map_:
            fields.add(RequirementField(value))
    return fields


def _failure_stage(
    event: AgentTraceEvent | None,
    *,
    fallback_code: str | None,
) -> str | None:
    if event is not None:
        stage = _FAILURE_STAGE_BY_NODE.get(event.node)
        if stage is not None:
            return stage
    if fallback_code in {
        "model_call_budget_exhausted",
        "model_token_estimator_failed",
        "token_budget_exhausted",
        "duration_budget_exhausted",
        "skill_step_budget_exhausted",
        "tool_call_budget_exhausted",
    }:
        return "budget"
    return None


_FAILURE_STAGE_BY_NODE = {
    AgentNodeName.INPUT_RISK_EVALUATED: "input_policy",
    AgentNodeName.DRAWING_CONTEXT_VALIDATED: "drawing_validation",
    AgentNodeName.MODEL_COMPLETED: "model_call",
    AgentNodeName.MODEL_RESPONSE_VALIDATED: "response_validation",
    AgentNodeName.FACTORY_TOOL_REQUESTED: "factory_tool",
    AgentNodeName.FACTORY_TOOL_COMPLETED: "factory_tool",
    AgentNodeName.FACTORY_TOOL_RESULT_VALIDATED: "factory_tool_validation",
    AgentNodeName.PLANNER_DECISION_VALIDATED: "planning",
    AgentNodeName.LOOP_BUDGET_EVALUATED: "budget",
    AgentNodeName.STEP_POLICY_EVALUATED: "policy",
    AgentNodeName.TOOL_POLICY_EVALUATED: "policy",
    AgentNodeName.SKILL_STEP_EXECUTED: "agent_step",
    AgentNodeName.STEP_VERIFIED: "verification",
    AgentNodeName.LOOP_COMPLETED: "agent_loop",
    AgentNodeName.SEND_POLICY_EVALUATED: "send_policy",
}


def _present_trace_step(event: AgentTraceEvent) -> dict[str, object]:
    facts = dict((*event.input_facts, *event.output_facts))
    attempt = _safe_int(facts.get("attempt"))
    return {
        "node": event.node.value,
        "status": event.status.value,
        "duration_ms": event.duration_ms,
        "attempt": attempt,
        "error_code": _safe_step_error_code(event),
    }


def _safe_step_error_code(event: AgentTraceEvent) -> str | None:
    if event.status is not AgentNodeStatus.FAILED or event.error_code is None:
        return None
    stage = _FAILURE_STAGE_BY_NODE.get(event.node, "agent")
    return f"{stage}_failed"


def _safe_int(value: str | None) -> int | None:
    if value is None or not value.isascii() or not value.isdigit():
        return None
    return int(value)


def _present_drawing_task(link: DemoDrawingTaskLink) -> dict[str, object]:
    return {
        "id": link.id,
        "status": link.status.value,
        "error_code": (
            "drawing_analysis_failed"
            if link.status is DrawingTaskStatus.FAILED
            else None
        ),
        "reused": link.reused,
        "attachments": [
            {
                "attachment_id": attachment.id,
                "filename": attachment.filename,
                "role": role.value,
            }
            for attachment, role in link.attachments
        ],
        "summary": (
            _present_drawing_summary(link.summary, link.attachments)
            if link.summary is not None
            else None
        ),
    }


def _present_drawing_summary(
    summary: DrawingAnalysisSummary,
    attachments: tuple[tuple[DemoAttachment, DrawingAttachmentRole], ...],
) -> dict[str, object]:
    public_ids = {
        attachment.authoritative_ref.id: attachment.id
        for attachment, _ in attachments
        if attachment.authoritative_ref is not None
    }
    return {
        "technical_status": summary.technical_status.value,
        "facts": [
            {
                "kind": fact.kind.value,
                "value": fact.value,
                "confidence": fact.confidence,
                "technical_status": fact.technical_status.value,
                "evidence_refs": [
                    {
                        "attachment_id": public_ids.get(
                            evidence.attachment_id,
                            "unknown",
                        ),
                        "page": evidence.page,
                        "ref": _public_fact_evidence_ref(
                            public_ids.get(evidence.attachment_id, "unknown"),
                            evidence.page,
                            evidence.normalized_bbox,
                        ),
                        "normalized_bbox": (
                            list(evidence.normalized_bbox)
                            if evidence.normalized_bbox is not None
                            else None
                        ),
                    }
                    for evidence in fact.evidence_refs
                ],
            }
            for fact in summary.facts
        ],
        "issues": [
            {
                "code": issue.code,
                "technical_status": issue.technical_status.value,
                "severity": issue.severity.value,
                "affected_field": (
                    issue.affected_field.value
                    if issue.affected_field is not None
                    else None
                ),
                "attachment_id": (
                    public_ids.get(issue.attachment_id, "unknown")
                    if issue.attachment_id is not None
                    else None
                ),
                "candidate_values": list(issue.candidate_values),
                "evidence_refs": [
                    _public_issue_evidence_ref(reference)
                    for reference in issue.evidence_refs
                ],
            }
            for issue in summary.issues
        ],
    }


def _public_fact_evidence_ref(
    attachment_id: str,
    page: int,
    normalized_bbox: tuple[float, float, float, float] | None,
) -> str:
    locator = f"attachment:{attachment_id}:page:{page}"
    if normalized_bbox is None:
        return locator
    coordinates = ",".join(format(value, ".6g") for value in normalized_bbox)
    return f"{locator}:bbox:{coordinates}"


def _public_issue_evidence_ref(reference: str) -> str:
    parts = reference.split(":")
    try:
        page_index = parts.index("page")
        page = int(parts[page_index + 1])
    except (ValueError, IndexError):
        return "evidence"
    return f"page:{page}"


def _present_message(message: DemoMessage) -> dict[str, object]:
    return {
        "id": message.id,
        "sender": message.sender,
        "body": message.body,
        "sent_at": message.sent_at.isoformat(),
        "run_id": message.run_id,
        "summary": message.summary,
        "diagnostics": message.diagnostics,
        "attachments": [present_attachment(item) for item in message.attachments],
        "drawing_analysis": None,
        "feedback": message.feedback,
    }
