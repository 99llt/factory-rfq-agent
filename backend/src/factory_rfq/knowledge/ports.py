from __future__ import annotations

from datetime import datetime
from typing import Protocol

from .model import (
    ArchivedKnowledgeFile,
    CandidateDecision,
    ClaimedKnowledgeJob,
    KnowledgeChunkDecision,
    KnowledgeDocument,
    KnowledgeProcessingPlan,
    KnowledgeReviewView,
    KnowledgeSearchHit,
    MachineView,
    MaterialPriceView,
    MaterialView,
    ProcessCapabilityView,
    QualityBoundaryView,
)


class KnowledgeDocumentRepository(Protocol):
    def add(self, document: KnowledgeDocument) -> None: ...

    def get(self, document_id: str) -> KnowledgeDocument | None: ...

    def list_documents(self) -> tuple[KnowledgeDocument, ...]: ...

    def add_version(
        self,
        *,
        document_id: str,
        version_id: str,
        job_id: str,
        file: ArchivedKnowledgeFile,
        notes: str | None,
        cloud_ai_allowed: bool,
        at: datetime,
    ) -> KnowledgeDocument: ...

    def claim_next_job(self, *, at: datetime) -> ClaimedKnowledgeJob | None: ...

    def complete_processing(
        self,
        *,
        job_id: str,
        plan: KnowledgeProcessingPlan,
        chunk_ids: tuple[str, ...],
        fact_ids: tuple[str, ...],
        at: datetime,
    ) -> KnowledgeDocument: ...

    def fail_processing(
        self,
        *,
        job_id: str,
        error_code: str,
        error_message: str,
        at: datetime,
    ) -> None: ...

    def review(self, document_id: str) -> KnowledgeReviewView | None: ...

    def publish(
        self,
        *,
        document_id: str,
        decisions: tuple[CandidateDecision, ...],
        chunk_decisions: tuple[KnowledgeChunkDecision, ...],
        chunk_embeddings: dict[str, tuple[float, ...]],
        factory_generic_confirmed: bool,
        record_ids: tuple[str, ...],
        at: datetime,
    ) -> KnowledgeDocument: ...

    def retry(self, *, document_id: str, at: datetime) -> KnowledgeDocument: ...

    def deactivate(self, *, document_id: str, at: datetime) -> KnowledgeDocument: ...


class ReferenceDataRepository(Protocol):
    def material_prices(self, *, material_grade: str) -> tuple[MaterialPriceView, ...]: ...

    def materials(self, *, material_grade: str) -> tuple[MaterialView, ...]: ...

    def machines(self, *, machine_code: str) -> tuple[MachineView, ...]: ...

    def process_capabilities(self, *, process: str) -> tuple[ProcessCapabilityView, ...]: ...

    def quality_boundaries(self, *, characteristic: str) -> tuple[QualityBoundaryView, ...]: ...


class KnowledgeSearchRepository(Protocol):
    def search_chunks(
        self,
        *,
        query_embedding: tuple[float, ...],
        limit: int,
    ) -> tuple[KnowledgeSearchHit, ...]: ...


class ChunkReviewEmbedder(Protocol):
    def embed(self, texts: tuple[str, ...]) -> tuple[tuple[float, ...], ...]: ...
