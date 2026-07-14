from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Protocol

from .model import ClaimedKnowledgeJob, KnowledgeDocumentView, KnowledgeProcessingPlan
from .ports import KnowledgeDocumentRepository


class KnowledgeDocumentProcessor(Protocol):
    def process(self, document: ClaimedKnowledgeJob) -> KnowledgeProcessingPlan: ...


class KnowledgeProcessingWorker:
    def __init__(
        self,
        *,
        repository: KnowledgeDocumentRepository,
        processor: KnowledgeDocumentProcessor,
        clock: Callable[[], datetime],
        id_factory: Callable[[], str],
    ) -> None:
        self._repository = repository
        self._processor = processor
        self._clock = clock
        self._id_factory = id_factory

    def run_once(self) -> KnowledgeDocumentView | None:
        claimed = self._repository.claim_next_job(at=self._clock())
        if claimed is None:
            return None
        try:
            plan = self._processor.process(claimed)
            document = self._repository.complete_processing(
                job_id=claimed.job_id,
                plan=plan,
                chunk_ids=tuple(self._id_factory() for _ in plan.chunks),
                fact_ids=tuple(self._id_factory() for _ in plan.structured_facts),
                at=self._clock(),
            )
        except Exception as error:
            self._repository.fail_processing(
                job_id=claimed.job_id,
                error_code=type(error).__name__,
                error_message=str(error),
                at=self._clock(),
            )
            raise
        return KnowledgeDocumentView.from_document(document)
