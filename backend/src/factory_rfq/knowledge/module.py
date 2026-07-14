from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from .model import (
    ArchivedKnowledgeFile,
    CandidateDecision,
    CandidateDecisionAction,
    KnowledgeCategory,
    KnowledgeChunkDecision,
    KnowledgeChunkDecisionAction,
    KnowledgeDocument,
    KnowledgeDocumentStatus,
    KnowledgeDocumentView,
    KnowledgeReviewView,
    MachineView,
    MaterialPriceView,
    MaterialView,
    ProcessCapabilityView,
    QualityBoundaryView,
)
from .ports import ChunkReviewEmbedder, KnowledgeDocumentRepository, ReferenceDataRepository


class KnowledgeDocumentNotFound(LookupError):
    pass


class DuplicateKnowledgeFile(ValueError):
    pass


class IncompleteKnowledgeReview(ValueError):
    pass


class InvalidKnowledgeTransition(ValueError):
    pass


class UnresolvedStructuredConflict(ValueError):
    def __init__(
        self,
        message: str,
        *,
        current_conflict_record_id: str | None = None,
        candidate_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.current_conflict_record_id = current_conflict_record_id
        self.candidate_id = candidate_id


class KnowledgeDocumentModule:
    def __init__(
        self,
        *,
        repository: KnowledgeDocumentRepository,
        clock: Callable[[], datetime],
        id_factory: Callable[[], str],
        review_embedder: ChunkReviewEmbedder | None = None,
    ) -> None:
        self._repository = repository
        self._clock = clock
        self._id_factory = id_factory
        self._review_embedder = review_embedder

    def submit(
        self,
        *,
        file: ArchivedKnowledgeFile,
        category: KnowledgeCategory,
        title: str,
        notes: str = "",
        cloud_ai_allowed: bool = True,
    ) -> KnowledgeDocumentView:
        normalized_title = title.strip()
        if not normalized_title:
            raise ValueError("Knowledge document title must not be empty.")
        now = self._clock()
        document = KnowledgeDocument(
            id=self._id_factory(),
            version_id=self._id_factory(),
            job_id=self._id_factory(),
            title=normalized_title,
            category=category,
            notes=notes.strip(),
            version=1,
            status=KnowledgeDocumentStatus.QUEUED,
            file=file,
            cloud_ai_allowed=cloud_ai_allowed,
            active_version=None,
            created_at=now,
            updated_at=now,
        )
        self._repository.add(document)
        return KnowledgeDocumentView.from_document(document)

    def get(self, document_id: str) -> KnowledgeDocumentView:
        document = self._repository.get(document_id)
        if document is None:
            raise KnowledgeDocumentNotFound(document_id)
        return KnowledgeDocumentView.from_document(document)

    def list_documents(self) -> tuple[KnowledgeDocumentView, ...]:
        return tuple(
            KnowledgeDocumentView.from_document(document)
            for document in self._repository.list_documents()
        )

    def add_version(
        self,
        document_id: str,
        *,
        file: ArchivedKnowledgeFile,
        notes: str | None = None,
        cloud_ai_allowed: bool = True,
    ) -> KnowledgeDocumentView:
        document = self._repository.add_version(
            document_id=document_id,
            version_id=self._id_factory(),
            job_id=self._id_factory(),
            file=file,
            notes=None if notes is None else notes.strip(),
            cloud_ai_allowed=cloud_ai_allowed,
            at=self._clock(),
        )
        return KnowledgeDocumentView.from_document(document)

    def review(self, document_id: str) -> KnowledgeReviewView:
        review = self._repository.review(document_id)
        if review is None:
            raise KnowledgeDocumentNotFound(document_id)
        return review

    def publish(
        self,
        document_id: str,
        *,
        decisions: tuple[CandidateDecision, ...],
        chunk_decisions: tuple[KnowledgeChunkDecision, ...] = (),
        factory_generic_confirmed: bool = False,
    ) -> KnowledgeDocumentView:
        if not factory_generic_confirmed:
            raise InvalidKnowledgeTransition(
                "Publishing requires confirmation that the document is factory-generic."
            )
        edited_chunks = tuple(
            decision
            for decision in chunk_decisions
            if decision.action is KnowledgeChunkDecisionAction.ACCEPT
            and decision.content is not None
        )
        review_embedder = self._review_embedder
        if edited_chunks and review_embedder is None:
            raise InvalidKnowledgeTransition("Edited RAG chunks require the local embedding model.")
        if edited_chunks:
            assert review_embedder is not None
            vectors = review_embedder.embed(
                tuple(decision.content or "" for decision in edited_chunks)
            )
        else:
            vectors = ()
        if len(vectors) != len(edited_chunks):
            raise InvalidKnowledgeTransition(
                "Embedding result count does not match edited RAG chunks."
            )
        chunk_embeddings = {
            decision.chunk_id: tuple(vector)
            for decision, vector in zip(edited_chunks, vectors, strict=True)
        }
        publish_count = sum(
            decision.action
            in {
                CandidateDecisionAction.ACCEPT,
                CandidateDecisionAction.REPLACE,
                CandidateDecisionAction.KEEP_BOTH,
            }
            for decision in decisions
        )
        document = self._repository.publish(
            document_id=document_id,
            decisions=decisions,
            chunk_decisions=chunk_decisions,
            chunk_embeddings=chunk_embeddings,
            factory_generic_confirmed=factory_generic_confirmed,
            record_ids=tuple(self._id_factory() for _ in range(publish_count)),
            at=self._clock(),
        )
        return KnowledgeDocumentView.from_document(document)

    def retry(self, document_id: str) -> KnowledgeDocumentView:
        return KnowledgeDocumentView.from_document(
            self._repository.retry(document_id=document_id, at=self._clock())
        )

    def deactivate(self, document_id: str) -> KnowledgeDocumentView:
        return KnowledgeDocumentView.from_document(
            self._repository.deactivate(document_id=document_id, at=self._clock())
        )


class ReferenceDataModule:
    def __init__(self, repository: ReferenceDataRepository) -> None:
        self._repository = repository

    def material_prices(self, *, material_grade: str) -> tuple[MaterialPriceView, ...]:
        return self._repository.material_prices(material_grade=material_grade.strip())

    def materials(self, *, material_grade: str) -> tuple[MaterialView, ...]:
        return self._repository.materials(material_grade=material_grade.strip())

    def machines(self, *, machine_code: str) -> tuple[MachineView, ...]:
        return self._repository.machines(machine_code=machine_code.strip())

    def process_capabilities(self, *, process: str) -> tuple[ProcessCapabilityView, ...]:
        return self._repository.process_capabilities(process=process.strip())

    def quality_boundaries(self, *, characteristic: str) -> tuple[QualityBoundaryView, ...]:
        return self._repository.quality_boundaries(characteristic=characteristic.strip())
