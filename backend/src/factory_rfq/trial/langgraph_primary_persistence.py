"""Idempotent business command port for the formal LangGraph runtime."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from hashlib import sha256

from factory_rfq.agent.contracts import ConversationOutcome
from factory_rfq.manufacturing import ManufacturingAnalysisSnapshot
from factory_rfq.orchestration.context_management import ContextManifest
from factory_rfq.orchestration.contracts import (
    InquiryPrimaryRequest,
    PrimaryPreparedOutcome,
)

from .contracts import (
    AgentRunStatus,
    CompleteAgentRun,
    NodeObservation,
    NodeStatus,
    PreparedAgentCompletion,
)
from .workspace import TrialWorkspace

PrimaryOutcomePreparer = Callable[
    [InquiryPrimaryRequest, ManufacturingAnalysisSnapshot, ConversationOutcome],
    CompleteAgentRun,
]


class WorkspacePrimaryPersistence:
    """Persist graph artifacts without giving graph nodes direct table access."""

    def __init__(
        self,
        *,
        workspace: TrialWorkspace,
        run_id: str,
        clock: Callable[[], datetime],
        prepare_outcome: PrimaryOutcomePreparer,
    ) -> None:
        self._workspace = workspace
        self._run_id = run_id
        self._clock = clock
        self._prepare_outcome = prepare_outcome

    def completed_response_id(
        self,
        request: InquiryPrimaryRequest,
    ) -> str | None:
        self._require_request(request)
        run = self._workspace.view_run(self._run_id).run
        if run.status is AgentRunStatus.RUNNING:
            return None
        if run.status is not AgentRunStatus.COMPLETED:
            raise RuntimeError("formal LangGraph run is no longer executable")
        response = next(
            (
                item
                for item in self._workspace.view_conversation(request.conversation_id).responses
                if item.run_id == self._run_id
            ),
            None,
        )
        if response is None:
            raise RuntimeError("completed formal LangGraph run has no response")
        return response.id

    def record_manufacturing(
        self,
        request: InquiryPrimaryRequest,
        analysis: ManufacturingAnalysisSnapshot,
        manifest: ContextManifest,
    ) -> ManufacturingAnalysisSnapshot:
        self._require_request(request)
        try:
            existing = self._workspace.manufacturing_analysis(analysis.id)
        except KeyError:
            persisted = self._workspace.record_manufacturing_analysis(analysis)
        else:
            if replace(analysis, created_at=existing.created_at) != existing:
                raise RuntimeError("formal LangGraph manufacturing result changed during retry")
            persisted = existing
        self._record_manifest_once(manifest)
        self._record_node_once(
            name="manufacturing_analysis_completed",
            identity=("analysis_id", persisted.id),
            output_summary=(
                ("analysis_id", persisted.id),
                ("quote_status", persisted.quote_status.value),
                ("process_step_count", str(len(persisted.process_route))),
                ("cost_driver_count", str(len(persisted.cost_drivers))),
                ("risk_count", str(len(persisted.risks))),
                ("missing_input_count", str(len(persisted.missing_inputs))),
                ("orchestrator", "langgraph"),
            ),
            evidence_refs=persisted.evidence_refs,
        )
        return persisted

    def load_manufacturing(
        self,
        manufacturing_analysis_id: str,
    ) -> ManufacturingAnalysisSnapshot:
        return self._workspace.manufacturing_analysis(manufacturing_analysis_id)

    def prepared(
        self,
        request: InquiryPrimaryRequest,
    ) -> PrimaryPreparedOutcome | None:
        self._require_request(request)
        preparation = self._workspace.prepared_agent_completion_for_run(self._run_id)
        if preparation is None:
            return None
        self._require_preparation(request, preparation)
        self._record_prepared_manifest_once(preparation)
        return self._prepared_outcome(preparation)

    def prepare(
        self,
        request: InquiryPrimaryRequest,
        analysis: ManufacturingAnalysisSnapshot,
        outcome: ConversationOutcome,
        manifest: ContextManifest,
    ) -> PrimaryPreparedOutcome:
        self._require_request(request)
        if analysis.id != self._workspace.manufacturing_analysis(analysis.id).id:
            raise RuntimeError("formal LangGraph manufacturing result is unavailable")
        existing = self._workspace.prepared_agent_completion_for_run(self._run_id)
        if existing is not None:
            self._require_preparation(request, existing)
            self._record_prepared_manifest_once(existing)
            return self._prepared_outcome(existing)
        completion = self._prepare_outcome(request, analysis, outcome)
        preparation_id = (
            "primary-preparation:"
            + sha256(
                (
                    f"{request.graph_run_id}\x1f{manifest.manifest_id}\x1f"
                    f"{request.case_snapshot.input_fingerprint}"
                ).encode()
            ).hexdigest()
        )
        preparation = self._workspace.prepare_agent_completion(
            PreparedAgentCompletion(
                id=preparation_id,
                graph_run_id=request.graph_run_id,
                run_id=self._run_id,
                case_fingerprint=request.case_snapshot.input_fingerprint,
                context_manifest_id=manifest.manifest_id,
                context_summary=manifest.trace_summary(),
                context_source_refs=(manifest.source_refs or (f"run:{self._run_id}",)),
                command=completion,
                outcome_action=outcome.action.value,
                outcome_send_policy=outcome.send_policy.value,
                model_call_count=outcome.model_call_count,
                input_tokens=outcome.token_usage.input_tokens,
                output_tokens=outcome.token_usage.output_tokens,
                prepared_at=self._clock(),
            )
        )
        self._record_manifest_once(manifest)
        return self._prepared_outcome(preparation)

    def commit_prepared(
        self,
        request: InquiryPrimaryRequest,
        preparation_id: str,
    ) -> str:
        self._require_request(request)
        existing_response = self.completed_response_id(request)
        if existing_response is not None:
            return existing_response
        preparation = self._workspace.prepared_agent_completion(preparation_id)
        self._require_preparation(request, preparation)
        self._record_node_once(
            name="langgraph_primary_commit_authorized",
            identity=("preparation_id", preparation.id),
            output_summary=(
                ("preparation_id", preparation.id),
                ("context_manifest_id", preparation.context_manifest_id),
                ("action", preparation.outcome_action),
                ("send_policy", preparation.outcome_send_policy),
                ("model_call_count", str(preparation.model_call_count)),
                ("business_command", "complete_agent_run"),
            ),
            evidence_refs=(f"message:{request.message_id}",),
            input_tokens=preparation.input_tokens,
            output_tokens=preparation.output_tokens,
        )
        return self._workspace.complete_agent_run(preparation.command).id

    def recover_prepared(
        self,
        *,
        preparation_id: str,
        graph_run_id: str,
        case_fingerprint: str,
    ) -> PrimaryPreparedOutcome:
        preparation = self._workspace.prepared_agent_completion(preparation_id)
        self._require_recovery(
            preparation,
            graph_run_id=graph_run_id,
            case_fingerprint=case_fingerprint,
        )
        return self._prepared_outcome(preparation)

    def commit_recovered(
        self,
        *,
        preparation_id: str,
        graph_run_id: str,
        case_fingerprint: str,
    ) -> str:
        preparation = self._workspace.prepared_agent_completion(preparation_id)
        self._require_recovery(
            preparation,
            graph_run_id=graph_run_id,
            case_fingerprint=case_fingerprint,
        )
        existing_response = self.completed_response_id_for_preparation(preparation)
        if existing_response is not None:
            return existing_response
        run = self._workspace.view_run(self._run_id).run
        self._record_node_once(
            name="langgraph_primary_commit_authorized",
            identity=("preparation_id", preparation.id),
            output_summary=(
                ("preparation_id", preparation.id),
                ("context_manifest_id", preparation.context_manifest_id),
                ("action", preparation.outcome_action),
                ("send_policy", preparation.outcome_send_policy),
                ("model_call_count", str(preparation.model_call_count)),
                ("business_command", "complete_agent_run"),
                ("recovery", "process_restart"),
            ),
            evidence_refs=(f"message:{run.message_id}",),
            input_tokens=preparation.input_tokens,
            output_tokens=preparation.output_tokens,
        )
        return self._workspace.complete_agent_run(preparation.command).id

    def _record_prepared_manifest_once(
        self,
        preparation: PreparedAgentCompletion,
    ) -> None:
        self._record_node_once(
            name="context_manifest_conversation",
            identity=("context_manifest_id", preparation.context_manifest_id),
            output_summary=preparation.context_summary,
            evidence_refs=preparation.context_source_refs,
            input_tokens=preparation.input_tokens,
        )

    def _prepared_outcome(
        self,
        preparation: PreparedAgentCompletion,
    ) -> PrimaryPreparedOutcome:
        summary = dict(preparation.context_summary)
        return PrimaryPreparedOutcome(
            preparation_id=preparation.id,
            response_id=self.completed_response_id_for_preparation(preparation),
            outcome_action=preparation.outcome_action,
            outcome_send_policy=preparation.outcome_send_policy,
            model_call_count=preparation.model_call_count,
            input_tokens=preparation.input_tokens,
            output_tokens=preparation.output_tokens,
            context_manifest_id=preparation.context_manifest_id,
            context_input_fingerprint=summary["context_input_fingerprint"],
            context_policy_version=summary["context_policy_version"],
            context_estimated_tokens=int(summary["context_estimated_input_tokens"]),
            context_omitted_history=int(summary["context_omitted_recent_messages"]),
            context_omitted_drawing_facts=int(summary["context_omitted_drawing_facts"]),
        )

    def completed_response_id_for_preparation(
        self,
        preparation: PreparedAgentCompletion,
    ) -> str | None:
        del preparation
        run = self._workspace.view_run(self._run_id).run
        if run.status is AgentRunStatus.RUNNING:
            return None
        if run.status is not AgentRunStatus.COMPLETED:
            raise RuntimeError("formal LangGraph run is no longer executable")
        return next(
            (
                item.id
                for item in self._workspace.view_conversation(run.conversation_id).responses
                if item.run_id == self._run_id
            ),
            None,
        )

    @staticmethod
    def _require_preparation(
        request: InquiryPrimaryRequest,
        preparation: PreparedAgentCompletion,
    ) -> None:
        if (
            preparation.graph_run_id != request.graph_run_id
            or preparation.run_id != request.agent_run_id
            or preparation.case_fingerprint != request.case_snapshot.input_fingerprint
        ):
            raise RuntimeError("prepared completion belongs to a different frozen input")

    def _require_recovery(
        self,
        preparation: PreparedAgentCompletion,
        *,
        graph_run_id: str,
        case_fingerprint: str,
    ) -> None:
        if (
            preparation.graph_run_id != graph_run_id
            or preparation.run_id != self._run_id
            or preparation.case_fingerprint != case_fingerprint
        ):
            raise RuntimeError("prepared recovery belongs to a different frozen input")

    def _record_manifest_once(self, manifest: ContextManifest) -> None:
        self._record_node_once(
            name=f"context_manifest_{manifest.target.value}",
            identity=("context_manifest_id", manifest.manifest_id),
            output_summary=manifest.trace_summary(),
            evidence_refs=manifest.source_refs or (f"run:{self._run_id}",),
            input_tokens=manifest.actual_input_tokens or 0,
        )

    def _record_node_once(
        self,
        *,
        name: str,
        identity: tuple[str, str],
        output_summary: tuple[tuple[str, str], ...],
        evidence_refs: tuple[str, ...],
        input_tokens: int = 0,
        output_tokens: int = 0,
    ) -> None:
        view = self._workspace.view_run(self._run_id)
        if any(node.name == name and identity in node.output_summary for node in view.nodes):
            return
        if view.run.status is not AgentRunStatus.RUNNING:
            raise RuntimeError("cannot append graph evidence to a completed run")
        self._workspace.record_node(
            NodeObservation(
                run_id=self._run_id,
                name=name,
                status=NodeStatus.SUCCEEDED,
                duration_ms=0,
                input_summary=(),
                output_summary=output_summary,
                evidence_refs=evidence_refs,
                observed_at=self._clock(),
                input_tokens=input_tokens,
                output_tokens=output_tokens,
            )
        )

    def _require_request(self, request: InquiryPrimaryRequest) -> None:
        if request.agent_run_id != self._run_id:
            raise RuntimeError("formal LangGraph request targets a different run")
