"""Application commands for the local trial channel and owner workflow."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from factory_rfq.domain.model import Actor
from factory_rfq.files import AttachmentRegistry
from factory_rfq.trial.contracts import (
    ConversationView,
    CustomerMessage,
    DrawingReviewDecisionAction,
    DrawingReviewDecisionInput,
    EvaluationVerdict,
    ReceiveCustomerMessage,
    ReplayRunner,
    ResponseEvaluationInput,
    TrialAgentAction,
)
from factory_rfq.trial.flow import (
    InboundMessagePolicy,
    TrialFlowError,
    TrialOwnerOperations,
    drawing_manual_quote_blockers,
    quote_amount_to_minor,
)
from factory_rfq.trial.workspace import TrialIdempotencyConflict, TrialWorkspace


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
    ) -> None:
        self._workspace = workspace
        self._inbound_policy = inbound_policy
        self._clock = clock
        self._attachment_registry = attachment_registry
        self._owner_operations = owner_operations
        self._replay_runner = replay_runner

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
        receipt = self._workspace.receive_customer_message(
            ReceiveCustomerMessage(
                source_message_id=source_message_id,
                customer_ref=customer_ref,
                redacted_text=prepared.redacted_text,
                received_at=self._clock(),
                safety=prepared.safety,
                attachments=attachments,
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
        return conversation.id

    def decide_drawing_review(
        self,
        *,
        command_id: str,
        actor: Actor,
        message_id: str,
        review_item_id: str,
        action: DrawingReviewDecisionAction,
        candidate_id: str | None,
        manual_value: str | None,
        subject_ref: str | None,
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
                note=note,
                decided_by=actor.id,
                decided_at=self._clock(),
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
