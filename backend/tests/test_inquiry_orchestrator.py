from __future__ import annotations

import unittest

from factory_rfq.orchestration import (
    CurrentOrchestratorAdapter,
    InquiryOrchestrator,
    LangGraphPrimaryOrchestratorAdapter,
    OrchestratorMode,
    OrchestratorUnavailableError,
    ShadowOrchestratorAdapter,
    select_orchestrator,
)
from factory_rfq.trial.flow import ProcessedTrialWork


class _Worker:
    def __init__(self, result: ProcessedTrialWork | None) -> None:
        self.result = result
        self.calls = 0

    def run_once(self) -> ProcessedTrialWork | None:
        self.calls += 1
        return self.result


class _Orchestrator:
    def __init__(self, result: ProcessedTrialWork | None) -> None:
        self.result = result
        self.calls = 0

    def run_once(self) -> ProcessedTrialWork | None:
        self.calls += 1
        return self.result


class InquiryOrchestratorTests(unittest.TestCase):
    def test_current_adapter_preserves_the_worker_result(self) -> None:
        expected = ProcessedTrialWork(
            work_item_id="work-1",
            run_id="run-1",
            status="completed",
            response_id="response-1",
        )
        worker = _Worker(expected)

        result = CurrentOrchestratorAdapter(worker).run_once()

        self.assertIs(result, expected)
        self.assertEqual(worker.calls, 1)

    def test_shadow_adapter_uses_the_worker_that_owns_the_shadow_execution(self) -> None:
        expected = ProcessedTrialWork(
            work_item_id="work-shadow",
            run_id="run-shadow",
            status="completed",
            response_id="response-shadow",
        )
        worker = _Worker(expected)

        result = ShadowOrchestratorAdapter(worker).run_once()

        self.assertIs(result, expected)
        self.assertEqual(worker.calls, 1)

    def test_langgraph_primary_adapter_uses_the_graph_configured_worker(self) -> None:
        expected = ProcessedTrialWork(
            work_item_id="work-primary",
            run_id="run-primary",
            status="completed",
            response_id="response-primary",
        )
        worker = _Worker(expected)

        result = LangGraphPrimaryOrchestratorAdapter(worker).run_once()

        self.assertIs(result, expected)
        self.assertEqual(worker.calls, 1)

    def test_selector_uses_only_the_requested_adapter(self) -> None:
        current = _Orchestrator(None)
        shadow = _Orchestrator(None)
        langgraph = _Orchestrator(None)

        selected = select_orchestrator(
            mode=OrchestratorMode.SHADOW,
            current=current,
            shadow=shadow,
            langgraph=langgraph,
        )
        selected.run_once()

        self.assertIs(selected, shadow)
        self.assertEqual(current.calls, 0)
        self.assertEqual(shadow.calls, 1)
        self.assertEqual(langgraph.calls, 0)

    def test_unavailable_mode_fails_closed_instead_of_silently_falling_back(self) -> None:
        current: InquiryOrchestrator = _Orchestrator(None)

        with self.assertRaisesRegex(
            OrchestratorUnavailableError,
            "shadow orchestrator is not configured",
        ):
            select_orchestrator(
                mode=OrchestratorMode.SHADOW,
                current=current,
            )


if __name__ == "__main__":
    unittest.main()
