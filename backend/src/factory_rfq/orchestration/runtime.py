"""Adapters and fail-closed selection for inquiry orchestration."""

from __future__ import annotations

from dataclasses import dataclass

from factory_rfq.trial.contracts import ProcessedTrialWork

from .contracts import (
    InquiryOrchestrator,
    InquiryWorkRunner,
    OrchestratorMode,
    OrchestratorUnavailableError,
)


@dataclass(frozen=True, slots=True)
class CurrentOrchestratorAdapter:
    """Expose the proven TrialWorker through the orchestration seam unchanged."""

    worker: InquiryWorkRunner

    def run_once(self) -> ProcessedTrialWork | None:
        return self.worker.run_once()


@dataclass(frozen=True, slots=True)
class ShadowOrchestratorAdapter:
    """Run the proven worker with an injected no-side-effect shadow execution."""

    worker: InquiryWorkRunner

    def run_once(self) -> ProcessedTrialWork | None:
        return self.worker.run_once()


@dataclass(frozen=True, slots=True)
class LangGraphPrimaryOrchestratorAdapter:
    """Expose a TrialWorker whose decision path is owned by the formal graph."""

    worker: InquiryWorkRunner

    def run_once(self) -> ProcessedTrialWork | None:
        return self.worker.run_once()


def select_orchestrator(
    *,
    mode: OrchestratorMode,
    current: InquiryOrchestrator,
    shadow: InquiryOrchestrator | None = None,
    langgraph: InquiryOrchestrator | None = None,
) -> InquiryOrchestrator:
    adapters = {
        OrchestratorMode.CUSTOM: current,
        OrchestratorMode.SHADOW: shadow,
        OrchestratorMode.LANGGRAPH: langgraph,
    }
    selected = adapters[mode]
    if selected is None:
        raise OrchestratorUnavailableError(
            f"{mode.value} orchestrator is not configured"
        )
    return selected
