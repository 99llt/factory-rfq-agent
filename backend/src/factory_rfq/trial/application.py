"""Application commands for the local trial channel and owner workflow."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePath
from typing import Literal

from factory_rfq.domain.model import Actor, ArchivedAttachmentRef
from factory_rfq.drawing.analysis_module import (
    DrawingAnalysisModule,
    DrawingAttachmentRole,
    DrawingPackage,
    DrawingPackageAttachment,
    DrawingTaskStatus,
)
from factory_rfq.files import AttachmentRegistry
from factory_rfq.trial.contracts import (
    AcceptedDrawingReviewCandidate,
    ConversationView,
    CustomerMessage,
    DrawingAnalysisRevisionDraft,
    DrawingAnalysisRevisionVersions,
    DrawingReviewDecisionAction,
    DrawingReviewDecisionInput,
    EvaluationVerdict,
    ReceiveCustomerMessage,
    ReplayRunner,
    RequestDrawingReanalysis,
    ResolveManufacturingWork,
    ResponseEvaluationInput,
    SendOwnerReply,
    TrialAgentAction,
)
from factory_rfq.trial.drawing_snapshots import drawing_analysis_snapshots
from factory_rfq.trial.flow import (
    InboundMessagePolicy,
    InquiryApplication,
    TrialFlowError,
    TrialOwnerOperations,
    drawing_manual_quote_blockers,
    quote_amount_to_minor,
)
from factory_rfq.trial.inquiry_case import authoritative_inquiry_input_fingerprint
from factory_rfq.trial.workspace import (
    TrialDrawingAnalysisRevisionStale,
    TrialIdempotencyConflict,
    TrialWorkspace,
)


class TrialFeatureUnavailable(RuntimeError):
    def __init__(self, feature: str) -> None:
        super().__init__(feature)
        self.feature = feature


class TrialConversationConflict(TrialFlowError):
    pass


class TrialReplayRequiresEvaluation(TrialFlowError):
    pass


@dataclass(frozen=True, slots=True)
class ReplayDimension:
    label: str
    baseline: str
    current: str
    outcome: Literal["improved", "same", "regressed"]


@dataclass(frozen=True, slots=True)
class ReplayComparison:
    baseline_version: str
    replay_version: str
    dimensions: tuple[ReplayDimension, ...]


@dataclass(frozen=True, slots=True)
class TrialReplayResult:
    conversation_id: str
    comparison: ReplayComparison


@dataclass(frozen=True, slots=True)
class _InitialDrawingAnalysis:
    pending_task_id: str | None = None
    revision: DrawingAnalysisRevisionDraft | None = None


class TrialCommandService:
    """Owns trial command lookup, idempotency, and workflow preconditions."""

    def __init__(
        self,
        *,
        workspace: TrialWorkspace,
        inbound_policy: InboundMessagePolicy,
        clock: Callable[[], datetime],
        attachment_registry: AttachmentRegistry | None = None,
        owner_operations: TrialOwnerOperations | None = None,
        replay_runner: ReplayRunner | None = None,
        drawing_analysis: DrawingAnalysisModule | None = None,
        inquiries: InquiryApplication | None = None,
    ) -> None:
        self._workspace = workspace
        self._inbound_policy = inbound_policy
        self._clock = clock
        self._attachment_registry = attachment_registry
        self._owner_operations = owner_operations
        self._replay_runner = replay_runner
        self._drawing_analysis = drawing_analysis
        self._inquiries = inquiries

    def receive_message(
        self,
        *,
        command_id: str,
        actor: Actor,
        conversation_id: str | None,
        body: str,
        attachment_ids: tuple[str, ...],
    ) -> str:
        prepared = self._inbound_policy.prepare(body)
        source_message_id = f"trial-channel:{command_id}"
        conversations = self._workspace.list_conversations()
        duplicate = self._message_by_source_id(conversations, source_message_id)
        if duplicate is not None:
            existing_conversation, existing_message = duplicate
            if (
                existing_message.redacted_text != prepared.redacted_text
                or tuple(item.id for item in existing_message.attachments) != attachment_ids
                or (
                    conversation_id is not None
                    and conversation_id != existing_conversation.id
                )
            ):
                raise TrialIdempotencyConflict(
                    "message command id was reused with different content"
                )
            return existing_conversation.id

        customer_ref = "trial-customer"
        requested_conversation: ConversationView | None = None
        if conversation_id is not None:
            requested_conversation = self._workspace.view_conversation(conversation_id)
            customer_ref = requested_conversation.customer_ref
            latest_for_customer = next(
                (item for item in conversations if item.customer_ref == customer_ref),
                None,
            )
            if (
                latest_for_customer is not None
                and latest_for_customer.id != requested_conversation.id
            ):
                raise TrialConversationConflict(
                    "The requested conversation is not the current conversation."
                )

        if attachment_ids and self._attachment_registry is None:
            raise TrialFeatureUnavailable("attachments")
        attachments = (
            self._attachment_registry.resolve_accepted(
                attachment_ids,
                actor=actor,
                customer_ref=customer_ref,
            )
            if self._attachment_registry is not None
            else ()
        )
        drawing_analysis = self._submit_initial_drawing_analysis(
            source_message_id=source_message_id,
            customer_ref=customer_ref,
            conversation=requested_conversation,
            attachments=attachments,
        )
        receipt = self._workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id=source_message_id,
                customer_ref=customer_ref,
                redacted_text=prepared.redacted_text,
                received_at=self._clock(),
                safety=prepared.safety,
                attachments=attachments,
                initial_drawing_revision=drawing_analysis.revision,
                pending_drawing_analysis_task_id=drawing_analysis.pending_task_id,
            )
        )
        if (
            requested_conversation is not None
            and receipt.conversation_id != requested_conversation.id
            and receipt.reopened_from_conversation_id != requested_conversation.id
        ):
            raise TrialConversationConflict(
                "The message resolved to a different current conversation."
            )
        return receipt.conversation_id

    def send_owner_reply(
        self,
        *,
        command_id: str,
        actor: Actor,
        conversation_id: str,
        manufacturing_analysis_id: str,
        expected_case_fingerprint: str,
        body: str,
        owner_confirmed: bool,
        manufacturing_question_keys: tuple[str, ...] = (),
    ) -> str:
        prepared = self._inbound_policy.prepare(body)
        analysis = self._workspace.latest_manufacturing_analysis(conversation_id)
        current_inquiry_version = None
        current_inquiry_input_fingerprint = None
        if analysis is not None and analysis.inquiry_id is not None:
            if self._inquiries is None:
                raise TrialFeatureUnavailable("inquiry freshness validation")
            current_inquiry = self._inquiries.get(analysis.inquiry_id)
            current_inquiry_version = current_inquiry.version
            current_inquiry_input_fingerprint = (
                authoritative_inquiry_input_fingerprint(current_inquiry)
            )
        response = self._workspace.send_owner_reply(
            SendOwnerReply(
                command_id=command_id,
                conversation_id=conversation_id,
                manufacturing_analysis_id=manufacturing_analysis_id,
                expected_case_fingerprint=expected_case_fingerprint,
                redacted_text=prepared.redacted_text,
                sent_by=actor.id,
                sent_at=self._clock(),
                current_inquiry_version=current_inquiry_version,
                current_inquiry_input_fingerprint=(
                    current_inquiry_input_fingerprint
                ),
                owner_confirmed=owner_confirmed,
                manufacturing_question_keys=manufacturing_question_keys,
            ),
            authoritative_inquiry_reader=(
                self._inquiries.get if self._inquiries is not None else None
            ),
        )
        return response.conversation_id

    def resolve_manufacturing_work(
        self,
        *,
        command_id: str,
        actor: Actor,
        manufacturing_analysis_id: str,
        expected_case_fingerprint: str,
        work_item_keys: tuple[str, ...],
        note: str,
    ) -> str:
        analysis = self._workspace.manufacturing_analysis(
            manufacturing_analysis_id
        )
        resolution = self._workspace.resolve_manufacturing_work(
            ResolveManufacturingWork(
                command_id=command_id,
                conversation_id=analysis.conversation_id,
                manufacturing_analysis_id=analysis.id,
                expected_case_fingerprint=expected_case_fingerprint,
                work_item_keys=work_item_keys,
                note=note,
                resolved_by=actor.id,
                resolved_at=self._clock(),
            )
        )
        return resolution.conversation_id

    def _submit_initial_drawing_analysis(
        self,
        *,
        source_message_id: str,
        customer_ref: str,
        conversation: ConversationView | None,
        attachments: tuple[ArchivedAttachmentRef, ...],
    ) -> _InitialDrawingAnalysis:
        analyzer = self._drawing_analysis
        primary_id = next(
            (
                attachment.id
                for attachment in attachments
                if PurePath(attachment.filename).suffix.casefold()
                not in {".step", ".stp"}
            ),
            None,
        )
        if analyzer is None or primary_id is None:
            return _InitialDrawingAnalysis()
        receipt = analyzer.submit(
            DrawingPackage(
                package_id=f"trial-drawing:{source_message_id}",
                package_version=1,
                customer_ref=customer_ref,
                inquiry_id=(
                    conversation.inquiry_id
                    if conversation is not None and conversation.inquiry_id is not None
                    else f"trial:{source_message_id}"
                ),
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
                    for attachment in attachments
                ),
                cloud_processing_allowed=True,
            )
        )
        if receipt.status is DrawingTaskStatus.SUCCEEDED:
            report = analyzer.get_report(receipt.task_id)
            return _InitialDrawingAnalysis(
                revision=DrawingAnalysisRevisionDraft(
                    analyses=drawing_analysis_snapshots(
                        report,
                        attachments,
                        allow_rebind=receipt.reused,
                    ),
                    versions=DrawingAnalysisRevisionVersions(
                        analyzer=report.versions.analyzer,
                        model=report.versions.model,
                        prompt=report.versions.prompt,
                        verifier=report.versions.verifier,
                        policy=report.versions.policy,
                    ),
                    recorded_at=report.completed_at,
                    source_task_id=report.task_id,
                    source_report_id=report.report_id,
                )
            )
        if receipt.status in {DrawingTaskStatus.QUEUED, DrawingTaskStatus.RUNNING}:
            return _InitialDrawingAnalysis(pending_task_id=receipt.task_id)
        raise TrialFlowError("Drawing analysis task could not be queued.")

    def confirm_candidate(
        self,
        *,
        inquiry_id: str,
        candidate_id: str,
        expected_version: int,
        command_id: str,
    ) -> str:
        operations = self._require_owner_operations()
        conversation = self._conversation_for_inquiry(inquiry_id)
        candidate = next(
            (
                (requirement.field, entry.value, entry.source_message_id)
                for requirement in conversation.requirements
                for entry in requirement.history
                if entry.id == candidate_id
            ),
            None,
        )
        if candidate is None:
            raise KeyError(candidate_id)
        field, value, source_message_id = candidate
        operations.confirm_candidate(
            conversation_id=conversation.id,
            field=field,
            value=value,
            source_message_id=source_message_id,
            expected_version=expected_version,
            command_id=command_id,
        )
        self._workspace.queue_manufacturing_analysis_refresh(
            conversation_id=conversation.id,
            command_id=f"{command_id}:manufacturing-refresh",
            requested_at=self._clock(),
        )
        return conversation.id

    def decide_drawing_review(
        self,
        *,
        command_id: str,
        actor: Actor,
        message_id: str,
        expected_analysis_revision_id: str,
        review_item_id: str,
        action: DrawingReviewDecisionAction,
        candidate_id: str | None,
        manual_value: str | None,
        subject_ref: str | None,
        accepted_candidates: tuple[AcceptedDrawingReviewCandidate, ...],
        note: str,
    ) -> str:
        conversation = next(
            (
                item
                for item in self._workspace.list_conversations()
                if any(message.id == message_id for message in item.messages)
            ),
            None,
        )
        if conversation is None:
            raise KeyError(message_id)
        self._workspace.decide_drawing_review(
            DrawingReviewDecisionInput(
                command_id=command_id,
                message_id=message_id,
                review_item_id=review_item_id,
                action=action,
                candidate_id=candidate_id,
                manual_value=manual_value,
                subject_ref=subject_ref,
                accepted_candidates=accepted_candidates,
                note=note,
                decided_by=actor.id,
                decided_at=self._clock(),
                expected_analysis_revision_id=expected_analysis_revision_id,
            )
        )
        self._workspace.queue_manufacturing_analysis_refresh(
            conversation_id=conversation.id,
            command_id=f"{command_id}:manufacturing-refresh",
            requested_at=self._clock(),
        )
        return conversation.id

    def request_drawing_reanalysis(
        self,
        *,
        command_id: str,
        message_id: str,
        expected_analysis_revision_id: str,
    ) -> str:
        existing = self._workspace.drawing_reanalysis_request_for_command(
            command_id
        )
        if existing is not None:
            if (
                existing.message_id != message_id
                or existing.base_revision_id != expected_analysis_revision_id
            ):
                raise TrialIdempotencyConflict(
                    "drawing reanalysis command id was reused with different content"
                )
            return self._conversation_for_message(message_id).id
        analyzer = self._drawing_analysis
        if analyzer is None:
            raise TrialFeatureUnavailable("drawing_reanalysis")
        conversation = self._conversation_for_message(message_id)
        message = next(item for item in conversation.messages if item.id == message_id)
        package_snapshot = self._workspace.active_drawing_package_snapshot(
            conversation.id,
            include_history=True,
        )
        if package_snapshot is None or package_snapshot.message_id != message.id:
            raise TrialConversationConflict(
                "Only the active drawing message can be reanalyzed."
            )
        if package_snapshot.pending:
            raise TrialFlowError("Drawing analysis is already in progress.")
        revision = next(
            (
                item
                for item in package_snapshot.revision_history
                if item.id == package_snapshot.analysis_revision_id
            ),
            None,
        )
        if revision is None or revision.id != expected_analysis_revision_id:
            raise TrialDrawingAnalysisRevisionStale(
                "drawing reanalysis was requested for an inactive revision"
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
            raise TrialFeatureUnavailable("drawing_reanalysis_primary_drawing")
        task = analyzer.submit(
            DrawingPackage(
                package_id=f"trial-drawing:{message.id}",
                package_version=revision.version + 1,
                customer_ref=conversation.customer_ref,
                inquiry_id=(conversation.inquiry_id or f"trial:{conversation.id}"),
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
        return conversation.id

    def evaluate_response(
        self,
        *,
        run_id: str,
        command_id: str,
        verdict: EvaluationVerdict,
        expected_action: TrialAgentAction | None,
        expected_fields: tuple[str, ...],
        expected_candidates: tuple[tuple[str, str], ...],
        issue_tags: tuple[str, ...],
        note: str,
    ) -> str:
        conversation, response_id = self._response_for_run(run_id)
        self._workspace.evaluate_response(
            ResponseEvaluationInput(
                command_id=command_id,
                response_id=response_id,
                verdict=verdict,
                expected_action=expected_action,
                expected_fields=expected_fields,
                expected_candidates=expected_candidates,
                issue_tags=issue_tags,
                note=note,
                evaluated_at=self._clock(),
            )
        )
        return conversation.id

    def replay_response(self, *, run_id: str, target_version: str) -> TrialReplayResult:
        runner = self._replay_runner
        if runner is None:
            raise TrialFeatureUnavailable("replay")
        conversation, response_id = self._response_for_run(run_id)
        if not any(
            evaluation.response_id == response_id for evaluation in conversation.evaluations
        ):
            raise TrialReplayRequiresEvaluation(
                "The Agent response must be evaluated before replay."
            )
        report = self._workspace.replay(
            conversation.id,
            runner=runner,
            target_response_id=response_id,
        )
        run = self._workspace.view_run(run_id).run
        return TrialReplayResult(
            conversation_id=conversation.id,
            comparison=_replay_comparison(
                baseline_version=run.code_version,
                replay_version=target_version,
                action_evaluated=report.action_evaluated,
                action_matches=report.action_matches,
                fields_evaluated=report.requested_fields_evaluated,
                field_matches=report.requested_fields_matches,
                candidates_evaluated=report.candidates_evaluated,
                candidate_matches=report.candidate_matches,
            ),
        )

    def submit_manual_quote(
        self,
        *,
        inquiry_id: str,
        amount: str,
        currency: str,
        valid_days: int,
        note: str,
        expected_version: int,
        command_id: str,
    ) -> str:
        operations = self._require_owner_operations()
        conversation = self._conversation_for_inquiry(inquiry_id)
        blocking_review_ids = drawing_manual_quote_blockers(
            self._workspace,
            conversation,
        )
        if blocking_review_ids:
            raise TrialFlowError(
                "drawing review is required before quoting: "
                + ", ".join(blocking_review_ids)
            )
        operations.submit_manual_quote(
            conversation_id=conversation.id,
            total_minor=quote_amount_to_minor(amount),
            currency=currency,
            valid_days=valid_days,
            note=note,
            expected_version=expected_version,
            command_id=command_id,
        )
        return conversation.id

    def approve_quote(
        self,
        *,
        inquiry_id: str,
        task_id: str,
        expected_version: int,
        command_id: str,
        note: str,
    ) -> str:
        operations = self._require_owner_operations()
        conversation = self._conversation_for_inquiry(inquiry_id)
        operations.approve_quote(
            conversation_id=conversation.id,
            owner_task_id=task_id,
            expected_version=expected_version,
            command_id=command_id,
            note=note,
        )
        return conversation.id

    def confirm_customer_acceptance(
        self,
        *,
        inquiry_id: str,
        task_id: str,
        expected_version: int,
        command_id: str,
    ) -> str:
        operations = self._require_owner_operations()
        conversation = self._conversation_for_inquiry(inquiry_id)
        operations.confirm_customer_acceptance(
            conversation_id=conversation.id,
            owner_task_id=task_id,
            expected_version=expected_version,
            command_id=command_id,
        )
        return conversation.id

    def approve_production(
        self,
        *,
        inquiry_id: str,
        task_id: str,
        expected_version: int,
        command_id: str,
        note: str,
    ) -> str:
        operations = self._require_owner_operations()
        conversation = self._conversation_for_inquiry(inquiry_id)
        operations.approve_production(
            conversation_id=conversation.id,
            owner_task_id=task_id,
            expected_version=expected_version,
            command_id=command_id,
            note=note,
        )
        return conversation.id

    def _require_owner_operations(self) -> TrialOwnerOperations:
        if self._owner_operations is None:
            raise TrialFeatureUnavailable("owner_operations")
        return self._owner_operations

    def _conversation_for_inquiry(self, inquiry_id: str) -> ConversationView:
        conversation = next(
            (
                item
                for item in self._workspace.list_conversations()
                if item.inquiry_id == inquiry_id
            ),
            None,
        )
        if conversation is None:
            raise KeyError(inquiry_id)
        return conversation

    def _conversation_for_message(self, message_id: str) -> ConversationView:
        conversation = next(
            (
                item
                for item in self._workspace.list_conversations()
                if any(message.id == message_id for message in item.messages)
            ),
            None,
        )
        if conversation is None:
            raise KeyError(message_id)
        return conversation

    def _response_for_run(self, run_id: str) -> tuple[ConversationView, str]:
        run = self._workspace.view_run(run_id).run
        conversation = self._workspace.view_conversation(run.conversation_id)
        response = next((item for item in conversation.responses if item.run_id == run_id), None)
        if response is None:
            raise KeyError(run_id)
        return conversation, response.id

    @staticmethod
    def _message_by_source_id(
        conversations: tuple[ConversationView, ...],
        source_message_id: str,
    ) -> tuple[ConversationView, CustomerMessage] | None:
        for conversation in conversations:
            message = next(
                (
                    item
                    for item in conversation.messages
                    if item.source_message_id == source_message_id
                ),
                None,
            )
            if message is not None:
                return conversation, message
        return None


def _replay_comparison(
    *,
    baseline_version: str,
    replay_version: str,
    action_evaluated: int,
    action_matches: int,
    fields_evaluated: int,
    field_matches: int,
    candidates_evaluated: int,
    candidate_matches: int,
) -> ReplayComparison:
    def dimension(label: str, matches: int, evaluated: int) -> ReplayDimension:
        if evaluated == 0:
            return ReplayDimension(label, "未标注", "未比较", "same")
        return ReplayDimension(
            label=label,
            baseline=f"{evaluated}/{evaluated}",
            current=f"{matches}/{evaluated}",
            outcome="same" if matches == evaluated else "regressed",
        )

    return ReplayComparison(
        baseline_version=baseline_version,
        replay_version=replay_version,
        dimensions=(
            dimension("动作匹配", action_matches, action_evaluated),
            dimension("追问字段匹配", field_matches, fields_evaluated),
            dimension("候选字段匹配", candidate_matches, candidates_evaluated),
        ),
    )
