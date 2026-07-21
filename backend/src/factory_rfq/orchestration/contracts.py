"""Small orchestration seam shared by current and future graph runtimes."""

from __future__ import annotations

from enum import StrEnum
from typing import Protocol

from factory_rfq.trial.contracts import ProcessedTrialWork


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
