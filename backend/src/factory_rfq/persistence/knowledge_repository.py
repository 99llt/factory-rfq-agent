from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from factory_rfq.knowledge.model import (
    ArchivedKnowledgeFile,
    CandidateDecision,
    CandidateDecisionAction,
    ClaimedKnowledgeJob,
    KnowledgeCategory,
    KnowledgeChunkDecision,
    KnowledgeChunkDecisionAction,
    KnowledgeChunkView,
    KnowledgeDocument,
    KnowledgeDocumentStatus,
    KnowledgeDocumentView,
    KnowledgeJobStatus,
    KnowledgeProcessingPlan,
    KnowledgeReviewView,
    KnowledgeSearchHit,
    MachineView,
    MaterialPriceView,
    MaterialView,
    ProcessCapabilityView,
    QualityBoundaryView,
    SourceLocator,
    StructuredFactDraft,
    StructuredFactView,
    StructuredRecordType,
)
from factory_rfq.knowledge.module import (
    DuplicateKnowledgeFile,
    IncompleteKnowledgeReview,
    InvalidKnowledgeTransition,
    UnresolvedStructuredConflict,
)
from factory_rfq.knowledge.schemas import (
    MachinePayload,
    MaterialPayload,
    MaterialPricePayload,
    ProcessCapabilityPayload,
    QualityBoundaryPayload,
)

from .models import (
    KnowledgeChunkRecord,
    KnowledgeDocumentRecord,
    KnowledgeDocumentVersionRecord,
    KnowledgeProcessingJobRecord,
    MachineCapabilityRecord,
    MaterialPriceRecord,
    MaterialRecord,
    ProcessCapabilityRecord,
    QualityBoundaryRecord,
    StructuredFactCandidateRecord,
)


class SqlAlchemyKnowledgeRepository:
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def add(self, document: KnowledgeDocument) -> None:
        session = self._session_factory()
        try:
            with session.begin():
                session.add(
                    KnowledgeDocumentRecord(
                        id=document.id,
                        title=document.title,
                        category=document.category.value,
                        notes=document.notes,
                        latest_version_id=document.version_id,
                        active_version=document.active_version,
                        created_at=document.created_at,
                        updated_at=document.updated_at,
                    )
                )
                session.add(
                    KnowledgeDocumentVersionRecord(
                        id=document.version_id,
                        document_id=document.id,
                        version=document.version,
                        status=document.status.value,
                        filename=document.file.filename,
                        media_type=document.file.media_type,
                        size_bytes=document.file.size_bytes,
                        sha256=document.file.sha256,
                        storage_key=document.file.storage_key,
                        cloud_ai_allowed=document.cloud_ai_allowed,
                        created_at=document.created_at,
                        updated_at=document.updated_at,
                        disposition=None,
                        fine_categories=[],
                        parser_version=None,
                        analyzer_model=None,
                        prompt_version=None,
                        embedding_model=None,
                        embedding_dimensions=None,
                        factory_generic_confirmed=False,
                        published_at=None,
                        warnings=[],
                        chunk_count=0,
                        structured_fact_count=0,
                    )
                )
                session.add(
                    KnowledgeProcessingJobRecord(
                        id=document.job_id,
                        document_version_id=document.version_id,
                        status=KnowledgeJobStatus.QUEUED.value,
                        attempt_count=0,
                        error_code=None,
                        error_message=None,
                        created_at=document.created_at,
                        started_at=None,
                        finished_at=None,
                    )
                )
        except IntegrityError as error:
            session.rollback()
            if "sha256" in str(error).lower():
                raise DuplicateKnowledgeFile(document.file.sha256) from error
            raise
        finally:
            session.close()

    def get(self, document_id: str) -> KnowledgeDocument | None:
        session = self._session_factory()
        try:
            statement = (
                select(
                    KnowledgeDocumentRecord,
                    KnowledgeDocumentVersionRecord,
                    KnowledgeProcessingJobRecord,
                )
                .join(
                    KnowledgeDocumentVersionRecord,
                    KnowledgeDocumentVersionRecord.id == KnowledgeDocumentRecord.latest_version_id,
                )
                .join(
                    KnowledgeProcessingJobRecord,
                    KnowledgeProcessingJobRecord.document_version_id
                    == KnowledgeDocumentVersionRecord.id,
                )
                .where(KnowledgeDocumentRecord.id == document_id)
            )
            row = session.execute(statement).one_or_none()
            if row is None:
                return None
            record, version, job = row
            return KnowledgeDocument(
                id=record.id,
                version_id=version.id,
                job_id=job.id,
                title=record.title,
                category=KnowledgeCategory(record.category),
                notes=record.notes,
                version=version.version,
                status=KnowledgeDocumentStatus(version.status),
                file=ArchivedKnowledgeFile(
                    filename=version.filename,
                    media_type=version.media_type,
                    size_bytes=version.size_bytes,
                    sha256=version.sha256,
                    storage_key=version.storage_key,
                ),
                cloud_ai_allowed=version.cloud_ai_allowed,
                active_version=record.active_version,
                created_at=record.created_at,
                updated_at=version.updated_at,
                fine_categories=tuple(version.fine_categories),
                chunk_count=version.chunk_count,
                structured_fact_count=version.structured_fact_count,
                warnings=tuple(version.warnings),
                embedding_model=version.embedding_model,
                embedding_dimensions=version.embedding_dimensions,
                factory_generic_confirmed=version.factory_generic_confirmed,
                published_at=version.published_at,
            )
        finally:
            session.close()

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
    ) -> KnowledgeDocument:
        session = self._session_factory()
        try:
            with session.begin():
                document = session.get(KnowledgeDocumentRecord, document_id)
                if document is None:
                    raise InvalidKnowledgeTransition("Knowledge document does not exist.")
                latest = session.get(
                    KnowledgeDocumentVersionRecord,
                    document.latest_version_id,
                )
                if latest is None:
                    raise RuntimeError("Knowledge document lost its latest version.")
                version_number = latest.version + 1
                session.add(
                    KnowledgeDocumentVersionRecord(
                        id=version_id,
                        document_id=document.id,
                        version=version_number,
                        status=KnowledgeDocumentStatus.QUEUED.value,
                        filename=file.filename,
                        media_type=file.media_type,
                        size_bytes=file.size_bytes,
                        sha256=file.sha256,
                        storage_key=file.storage_key,
                        cloud_ai_allowed=cloud_ai_allowed,
                        created_at=at,
                        updated_at=at,
                        disposition=None,
                        fine_categories=[],
                        parser_version=None,
                        analyzer_model=None,
                        prompt_version=None,
                        embedding_model=None,
                        embedding_dimensions=None,
                        factory_generic_confirmed=False,
                        published_at=None,
                        warnings=[],
                        chunk_count=0,
                        structured_fact_count=0,
                    )
                )
                session.add(
                    KnowledgeProcessingJobRecord(
                        id=job_id,
                        document_version_id=version_id,
                        status=KnowledgeJobStatus.QUEUED.value,
                        attempt_count=0,
                        error_code=None,
                        error_message=None,
                        created_at=at,
                        started_at=None,
                        finished_at=None,
                    )
                )
                document.latest_version_id = version_id
                if notes is not None:
                    document.notes = notes
                document.updated_at = at
        except IntegrityError as error:
            session.rollback()
            if "sha256" in str(error).lower():
                raise DuplicateKnowledgeFile(file.sha256) from error
            raise
        finally:
            session.close()
        loaded = self.get(document_id)
        if loaded is None:
            raise AssertionError("Versioned knowledge document disappeared.")
        return loaded

    def list_documents(self) -> tuple[KnowledgeDocument, ...]:
        session = self._session_factory()
        try:
            statement = (
                select(
                    KnowledgeDocumentRecord,
                    KnowledgeDocumentVersionRecord,
                    KnowledgeProcessingJobRecord,
                )
                .join(
                    KnowledgeDocumentVersionRecord,
                    KnowledgeDocumentVersionRecord.id == KnowledgeDocumentRecord.latest_version_id,
                )
                .join(
                    KnowledgeProcessingJobRecord,
                    KnowledgeProcessingJobRecord.document_version_id
                    == KnowledgeDocumentVersionRecord.id,
                )
                .order_by(
                    KnowledgeDocumentVersionRecord.updated_at.desc(),
                    KnowledgeDocumentRecord.id.desc(),
                )
            )
            return tuple(
                _knowledge_document_from_records(record, version, job)
                for record, version, job in session.execute(statement).all()
            )
        finally:
            session.close()

    def claim_next_job(self, *, at: datetime) -> ClaimedKnowledgeJob | None:
        session = self._session_factory()
        try:
            with session.begin():
                statement = (
                    select(KnowledgeProcessingJobRecord)
                    .where(KnowledgeProcessingJobRecord.status == KnowledgeJobStatus.QUEUED.value)
                    .order_by(KnowledgeProcessingJobRecord.created_at)
                    .limit(1)
                )
                if session.bind is not None and session.bind.dialect.name == "postgresql":
                    statement = statement.with_for_update(skip_locked=True)
                job = session.scalars(statement).first()
                if job is None:
                    return None
                version = session.get(KnowledgeDocumentVersionRecord, job.document_version_id)
                if version is None:
                    raise RuntimeError("Knowledge processing job lost its document version.")
                document = session.get(KnowledgeDocumentRecord, version.document_id)
                if document is None:
                    raise RuntimeError("Knowledge document version lost its document.")
                job.status = KnowledgeJobStatus.RUNNING.value
                job.attempt_count += 1
                job.started_at = at
                job.error_code = None
                job.error_message = None
                version.status = KnowledgeDocumentStatus.PROCESSING.value
                version.updated_at = at
                document.updated_at = at
                return ClaimedKnowledgeJob(
                    job_id=job.id,
                    document_id=document.id,
                    document_version_id=version.id,
                    category=KnowledgeCategory(document.category),
                    file=ArchivedKnowledgeFile(
                        filename=version.filename,
                        media_type=version.media_type,
                        size_bytes=version.size_bytes,
                        sha256=version.sha256,
                        storage_key=version.storage_key,
                    ),
                    cloud_ai_allowed=version.cloud_ai_allowed,
                )
        finally:
            session.close()

    def complete_processing(
        self,
        *,
        job_id: str,
        plan: KnowledgeProcessingPlan,
        chunk_ids: tuple[str, ...],
        fact_ids: tuple[str, ...],
        at: datetime,
    ) -> KnowledgeDocument:
        if len(chunk_ids) != len(plan.chunks) or len(fact_ids) != len(plan.structured_facts):
            raise ValueError("Processing result ids must match the plan.")
        session = self._session_factory()
        document_id = ""
        try:
            with session.begin():
                job = session.get(KnowledgeProcessingJobRecord, job_id)
                if job is None or job.status != KnowledgeJobStatus.RUNNING.value:
                    raise RuntimeError("Only a running knowledge job can complete.")
                version = session.get(KnowledgeDocumentVersionRecord, job.document_version_id)
                if version is None:
                    raise RuntimeError("Knowledge processing job lost its document version.")
                document = session.get(KnowledgeDocumentRecord, version.document_id)
                if document is None:
                    raise RuntimeError("Knowledge document version lost its document.")
                document_id = document.id
                for ordinal, (chunk_id, chunk) in enumerate(
                    zip(chunk_ids, plan.chunks, strict=True)
                ):
                    session.add(
                        KnowledgeChunkRecord(
                            id=chunk_id,
                            document_id=document.id,
                            document_version_id=version.id,
                            ordinal=ordinal,
                            content=chunk.content,
                            source=chunk.source.as_dict(),
                            embedding=list(chunk.embedding),
                            review_status="pending",
                            reviewed_content=None,
                            review_action=None,
                            reviewed_at=None,
                        )
                    )
                for fact_id, fact in zip(fact_ids, plan.structured_facts, strict=True):
                    candidate_record_key = _derive_draft_record_key(fact)
                    conflict_record_id = _active_record_id(
                        session,
                        record_type=fact.record_type,
                        record_key=candidate_record_key,
                    )
                    session.add(
                        StructuredFactCandidateRecord(
                            id=fact_id,
                            document_id=document.id,
                            document_version_id=version.id,
                            record_type=fact.record_type.value,
                            record_key=candidate_record_key,
                            payload=fact.payload,
                            source=fact.source.as_dict(),
                            confidence=fact.confidence,
                            review_status=(
                                "conflict" if conflict_record_id is not None else "pending"
                            ),
                            conflict_record_id=conflict_record_id,
                            reviewed_payload=None,
                            reviewed_record_key=None,
                            review_action=None,
                            reviewed_at=None,
                        )
                    )
                version.status = KnowledgeDocumentStatus.REVIEW_REQUIRED.value
                version.disposition = plan.disposition
                version.fine_categories = list(plan.fine_categories)
                version.parser_version = plan.parser_version
                version.analyzer_model = plan.analyzer_model
                version.prompt_version = plan.prompt_version
                version.embedding_model = plan.embedding_model
                version.embedding_dimensions = plan.embedding_dimensions
                version.warnings = list(plan.warnings)
                version.chunk_count = len(plan.chunks)
                version.structured_fact_count = len(plan.structured_facts)
                version.updated_at = at
                document.updated_at = at
                job.status = KnowledgeJobStatus.SUCCEEDED.value
                job.finished_at = at
        finally:
            session.close()
        loaded = self.get(document_id)
        if loaded is None:
            raise AssertionError("Completed knowledge document disappeared.")
        return loaded

    def fail_processing(
        self,
        *,
        job_id: str,
        error_code: str,
        error_message: str,
        at: datetime,
    ) -> None:
        session = self._session_factory()
        try:
            with session.begin():
                job = session.get(KnowledgeProcessingJobRecord, job_id)
                if job is None:
                    return
                version = session.get(KnowledgeDocumentVersionRecord, job.document_version_id)
                if version is not None:
                    version.status = KnowledgeDocumentStatus.FAILED.value
                    version.updated_at = at
                job.status = KnowledgeJobStatus.FAILED.value
                job.error_code = error_code[:128]
                job.error_message = error_message[:2000]
                job.finished_at = at
        finally:
            session.close()

    def review(self, document_id: str) -> KnowledgeReviewView | None:
        document = self.get(document_id)
        if document is None:
            return None
        session = self._session_factory()
        try:
            chunks = session.scalars(
                select(KnowledgeChunkRecord)
                .where(KnowledgeChunkRecord.document_version_id == document.version_id)
                .order_by(KnowledgeChunkRecord.ordinal)
            ).all()
            facts = session.scalars(
                select(StructuredFactCandidateRecord)
                .where(StructuredFactCandidateRecord.document_version_id == document.version_id)
                .order_by(StructuredFactCandidateRecord.id)
            ).all()
            return KnowledgeReviewView(
                document=KnowledgeDocumentView.from_document(document),
                chunks=tuple(
                    KnowledgeChunkView(
                        id=chunk.id,
                        content=chunk.content,
                        source=SourceLocator.from_dict(chunk.source),
                        review_status=chunk.review_status,
                        reviewed_content=chunk.reviewed_content,
                        review_action=(
                            None
                            if chunk.review_action is None
                            else KnowledgeChunkDecisionAction(chunk.review_action)
                        ),
                        reviewed_at=chunk.reviewed_at,
                    )
                    for chunk in chunks
                ),
                structured_facts=tuple(
                    StructuredFactView(
                        id=fact.id,
                        record_type=StructuredRecordType(fact.record_type),
                        record_key=fact.record_key,
                        payload=fact.payload,
                        source=SourceLocator.from_dict(fact.source),
                        confidence=fact.confidence,
                        review_status=_current_review_status(session, document, fact),
                        conflict_record_id=_current_conflict_record_id(
                            session,
                            document,
                            fact,
                        ),
                        reviewed_payload=fact.reviewed_payload,
                        reviewed_record_key=fact.reviewed_record_key,
                        review_action=(
                            None
                            if fact.review_action is None
                            else CandidateDecisionAction(fact.review_action)
                        ),
                        reviewed_at=fact.reviewed_at,
                    )
                    for fact in facts
                ),
            )
        finally:
            session.close()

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
    ) -> KnowledgeDocument:
        session = self._session_factory()
        try:
            with session.begin():
                document = session.get(KnowledgeDocumentRecord, document_id)
                if document is None:
                    raise InvalidKnowledgeTransition("Knowledge document does not exist.")
                version = session.get(
                    KnowledgeDocumentVersionRecord,
                    document.latest_version_id,
                )
                if (
                    version is None
                    or version.status != KnowledgeDocumentStatus.REVIEW_REQUIRED.value
                ):
                    raise InvalidKnowledgeTransition(
                        "Only a reviewed knowledge document can be published."
                    )
                if "customer_specific_document" in version.warnings:
                    raise InvalidKnowledgeTransition(
                        "Customer-specific documents cannot enter the factory knowledge base."
                    )
                if not factory_generic_confirmed:
                    raise InvalidKnowledgeTransition(
                        "Factory-generic confirmation is required for publication."
                    )
                facts = session.scalars(
                    select(StructuredFactCandidateRecord)
                    .where(StructuredFactCandidateRecord.document_version_id == version.id)
                    .order_by(StructuredFactCandidateRecord.id)
                ).all()
                chunks = session.scalars(
                    select(KnowledgeChunkRecord)
                    .where(KnowledgeChunkRecord.document_version_id == version.id)
                    .order_by(KnowledgeChunkRecord.ordinal)
                ).all()
                chunk_decision_by_id = {decision.chunk_id: decision for decision in chunk_decisions}
                chunk_ids = {chunk.id for chunk in chunks}
                if (
                    len(chunk_decision_by_id) != len(chunk_decisions)
                    or set(chunk_decision_by_id) != chunk_ids
                ):
                    raise IncompleteKnowledgeReview(
                        "Every RAG chunk must receive exactly one review decision."
                    )
                decision_by_id = {decision.candidate_id: decision for decision in decisions}
                fact_ids = {fact.id for fact in facts}
                if len(decision_by_id) != len(decisions) or set(decision_by_id) != fact_ids:
                    raise IncompleteKnowledgeReview(
                        "Every structured fact must receive exactly one review decision."
                    )
                publish_decisions = [
                    decision
                    for decision in decisions
                    if decision.action
                    in {
                        CandidateDecisionAction.ACCEPT,
                        CandidateDecisionAction.REPLACE,
                        CandidateDecisionAction.KEEP_BOTH,
                    }
                ]
                if len(record_ids) != len(publish_decisions):
                    raise ValueError("Published record ids do not match review decisions.")
                record_id_by_candidate = dict(
                    zip(
                        (decision.candidate_id for decision in publish_decisions),
                        record_ids,
                        strict=True,
                    )
                )
                for chunk in chunks:
                    chunk_decision = chunk_decision_by_id[chunk.id]
                    chunk.review_action = chunk_decision.action.value
                    chunk.reviewed_at = at
                    if chunk_decision.action is KnowledgeChunkDecisionAction.IGNORE:
                        chunk.review_status = "ignored"
                        chunk.reviewed_content = None
                        continue
                    reviewed_content = (
                        chunk.content
                        if chunk_decision.content is None
                        else chunk_decision.content.strip()
                    )
                    if not reviewed_content:
                        raise IncompleteKnowledgeReview(
                            f"Accepted RAG chunk {chunk.id} must not be empty."
                        )
                    chunk.review_status = "accepted"
                    chunk.reviewed_content = reviewed_content
                    if chunk_decision.content is not None:
                        embedding = chunk_embeddings.get(chunk.id)
                        if embedding is None:
                            raise IncompleteKnowledgeReview(
                                f"Edited RAG chunk {chunk.id} has no reviewed embedding."
                            )
                        chunk.embedding = list(embedding)
                for fact in facts:
                    decision = decision_by_id[fact.id]
                    if decision.action is CandidateDecisionAction.IGNORE:
                        fact.review_status = "ignored"
                        fact.review_action = decision.action.value
                        fact.reviewed_at = at
                        continue
                    record_type = StructuredRecordType(fact.record_type)
                    payload = _validated_payload(
                        record_type,
                        decision.payload if decision.payload is not None else fact.payload,
                    )
                    reviewed_record_key = _derive_record_key(record_type, payload)
                    _lock_record_key(
                        session,
                        record_type=record_type,
                        record_key=reviewed_record_key,
                    )
                    current_conflict_record_id = _active_record_id(
                        session,
                        record_type=record_type,
                        record_key=reviewed_record_key,
                    )
                    if current_conflict_record_id != decision.conflict_record_id:
                        raise UnresolvedStructuredConflict(
                            f"Candidate {fact.id} conflict changed after processing; review again.",
                            current_conflict_record_id=current_conflict_record_id,
                            candidate_id=fact.id,
                        )
                    if (
                        current_conflict_record_id is not None
                        and decision.action is CandidateDecisionAction.ACCEPT
                    ):
                        raise UnresolvedStructuredConflict(
                            f"Candidate {fact.id} conflicts with an active structured record.",
                            current_conflict_record_id=current_conflict_record_id,
                            candidate_id=fact.id,
                        )
                    latest_version = _latest_record_version(
                        session,
                        record_type=record_type,
                        record_key=reviewed_record_key,
                    )
                    if decision.action is CandidateDecisionAction.REPLACE:
                        if current_conflict_record_id is None:
                            raise UnresolvedStructuredConflict(
                                f"Candidate {fact.id} has no record to replace.",
                                candidate_id=fact.id,
                            )
                        replaced = session.get(
                            _record_model(record_type),
                            current_conflict_record_id,
                        )
                        if replaced is None or replaced.status != "active":
                            raise UnresolvedStructuredConflict(
                                f"Candidate {fact.id} conflicts with a stale record.",
                                candidate_id=fact.id,
                            )
                        replaced.status = "inactive"
                    session.add(
                        _new_typed_record(
                            record_type=record_type,
                            id=record_id_by_candidate[fact.id],
                            record_key=reviewed_record_key,
                            version=(latest_version or 0) + 1,
                            payload=payload,
                            source_document_id=document.id,
                            source_document_version_id=version.id,
                            source=fact.source,
                            created_at=at,
                        )
                    )
                    fact.reviewed_payload = _normalized_payload(record_type, payload)
                    fact.reviewed_record_key = reviewed_record_key
                    fact.review_action = decision.action.value
                    fact.reviewed_at = at
                    fact.review_status = "accepted"
                if document.active_version is not None:
                    previous = session.scalars(
                        select(KnowledgeDocumentVersionRecord).where(
                            KnowledgeDocumentVersionRecord.document_id == document.id,
                            KnowledgeDocumentVersionRecord.version == document.active_version,
                        )
                    ).one_or_none()
                    if previous is not None:
                        _deactivate_typed_records_for_version(session, previous.id)
                        previous.status = KnowledgeDocumentStatus.DEACTIVATED.value
                        previous.updated_at = at
                version.status = KnowledgeDocumentStatus.PUBLISHED.value
                version.factory_generic_confirmed = True
                version.published_at = at
                version.updated_at = at
                document.active_version = version.version
                document.updated_at = at
        finally:
            session.close()
        loaded = self.get(document_id)
        if loaded is None:
            raise AssertionError("Published knowledge document disappeared.")
        return loaded

    def material_prices(self, *, material_grade: str) -> tuple[MaterialPriceView, ...]:
        session = self._session_factory()
        try:
            records = session.scalars(
                select(MaterialPriceRecord)
                .where(
                    MaterialPriceRecord.material_grade == material_grade,
                    MaterialPriceRecord.status == "active",
                )
                .order_by(MaterialPriceRecord.record_key, MaterialPriceRecord.version.desc())
            ).all()
            return tuple(
                MaterialPriceView(
                    id=record.id,
                    record_key=record.record_key,
                    material_grade=record.material_grade,
                    form=record.form,
                    specification=record.specification,
                    supplier=record.supplier,
                    price_minor=record.price_minor,
                    currency=record.currency,
                    price_unit=record.price_unit,
                    effective_from=(
                        None if record.effective_from is None else record.effective_from.isoformat()
                    ),
                    effective_to=(
                        None if record.effective_to is None else record.effective_to.isoformat()
                    ),
                    source_document_id=record.source_document_id,
                    source=SourceLocator.from_dict(record.source),
                    version=record.version,
                )
                for record in records
            )
        finally:
            session.close()

    def retry(self, *, document_id: str, at: datetime) -> KnowledgeDocument:
        session = self._session_factory()
        try:
            with session.begin():
                document = session.get(KnowledgeDocumentRecord, document_id)
                if document is None:
                    raise InvalidKnowledgeTransition("Knowledge document does not exist.")
                version = session.get(
                    KnowledgeDocumentVersionRecord,
                    document.latest_version_id,
                )
                if version is None or version.status != KnowledgeDocumentStatus.FAILED.value:
                    raise InvalidKnowledgeTransition("Only a failed knowledge document can retry.")
                job = session.scalars(
                    select(KnowledgeProcessingJobRecord).where(
                        KnowledgeProcessingJobRecord.document_version_id == version.id
                    )
                ).one()
                job.status = KnowledgeJobStatus.QUEUED.value
                job.error_code = None
                job.error_message = None
                job.started_at = None
                job.finished_at = None
                version.status = KnowledgeDocumentStatus.QUEUED.value
                version.updated_at = at
                document.updated_at = at
        finally:
            session.close()
        loaded = self.get(document_id)
        if loaded is None:
            raise AssertionError("Retried knowledge document disappeared.")
        return loaded

    def deactivate(self, *, document_id: str, at: datetime) -> KnowledgeDocument:
        session = self._session_factory()
        try:
            with session.begin():
                document = session.get(KnowledgeDocumentRecord, document_id)
                if document is None:
                    raise InvalidKnowledgeTransition("Knowledge document does not exist.")
                if document.active_version is None:
                    raise InvalidKnowledgeTransition("Knowledge document has no active version.")
                version = session.scalars(
                    select(KnowledgeDocumentVersionRecord).where(
                        KnowledgeDocumentVersionRecord.document_id == document.id,
                        KnowledgeDocumentVersionRecord.version == document.active_version,
                    )
                ).one()
                version.status = KnowledgeDocumentStatus.DEACTIVATED.value
                version.updated_at = at
                _deactivate_typed_records_for_version(session, version.id)
                document.active_version = None
                document.updated_at = at
        finally:
            session.close()
        loaded = self.get(document_id)
        if loaded is None:
            raise AssertionError("Deactivated knowledge document disappeared.")
        return loaded

    def materials(self, *, material_grade: str) -> tuple[MaterialView, ...]:
        session = self._session_factory()
        try:
            records = session.scalars(
                select(MaterialRecord)
                .where(
                    MaterialRecord.material_grade == material_grade,
                    MaterialRecord.status == "active",
                )
                .order_by(MaterialRecord.record_key, MaterialRecord.version.desc())
            ).all()
            return tuple(
                MaterialView(
                    id=record.id,
                    record_key=record.record_key,
                    material_grade=record.material_grade,
                    standard=record.standard,
                    temper=record.temper,
                    form=record.form,
                    specification=record.specification,
                    source_document_id=record.source_document_id,
                    source=SourceLocator.from_dict(record.source),
                    version=record.version,
                )
                for record in records
            )
        finally:
            session.close()

    def machines(self, *, machine_code: str) -> tuple[MachineView, ...]:
        session = self._session_factory()
        try:
            records = session.scalars(
                select(MachineCapabilityRecord)
                .where(
                    MachineCapabilityRecord.machine_code == machine_code,
                    MachineCapabilityRecord.status == "active",
                )
                .order_by(
                    MachineCapabilityRecord.record_key,
                    MachineCapabilityRecord.version.desc(),
                )
            ).all()
            return tuple(
                MachineView(
                    id=record.id,
                    record_key=record.record_key,
                    machine_code=record.machine_code,
                    model=record.model,
                    process=record.process,
                    axis_count=record.axis_count,
                    x_travel_mm=record.x_travel_mm,
                    y_travel_mm=record.y_travel_mm,
                    z_travel_mm=record.z_travel_mm,
                    accuracy_mm=record.accuracy_mm,
                    source_document_id=record.source_document_id,
                    source=SourceLocator.from_dict(record.source),
                    version=record.version,
                )
                for record in records
            )
        finally:
            session.close()

    def process_capabilities(self, *, process: str) -> tuple[ProcessCapabilityView, ...]:
        session = self._session_factory()
        try:
            records = session.scalars(
                select(ProcessCapabilityRecord)
                .where(
                    ProcessCapabilityRecord.process == process,
                    ProcessCapabilityRecord.status == "active",
                )
                .order_by(
                    ProcessCapabilityRecord.record_key,
                    ProcessCapabilityRecord.version.desc(),
                )
            ).all()
            return tuple(
                ProcessCapabilityView(
                    id=record.id,
                    record_key=record.record_key,
                    capability_code=record.capability_code,
                    process=record.process,
                    material_grade=record.material_grade,
                    min_dimension_mm=record.min_dimension_mm,
                    max_dimension_mm=record.max_dimension_mm,
                    tolerance_mm=record.tolerance_mm,
                    roughness_ra_um=record.roughness_ra_um,
                    source_document_id=record.source_document_id,
                    source=SourceLocator.from_dict(record.source),
                    version=record.version,
                )
                for record in records
            )
        finally:
            session.close()

    def quality_boundaries(self, *, characteristic: str) -> tuple[QualityBoundaryView, ...]:
        session = self._session_factory()
        try:
            records = session.scalars(
                select(QualityBoundaryRecord)
                .where(
                    QualityBoundaryRecord.characteristic == characteristic,
                    QualityBoundaryRecord.status == "active",
                )
                .order_by(
                    QualityBoundaryRecord.record_key,
                    QualityBoundaryRecord.version.desc(),
                )
            ).all()
            return tuple(
                QualityBoundaryView(
                    id=record.id,
                    record_key=record.record_key,
                    boundary_code=record.boundary_code,
                    characteristic=record.characteristic,
                    operator=record.operator,
                    limit_value=record.limit_value,
                    upper_value=record.upper_value,
                    unit=record.unit,
                    process=record.process,
                    material_grade=record.material_grade,
                    decision=record.decision,
                    source_document_id=record.source_document_id,
                    source=SourceLocator.from_dict(record.source),
                    version=record.version,
                )
                for record in records
            )
        finally:
            session.close()

    def search_chunks(
        self,
        *,
        query_embedding: tuple[float, ...],
        limit: int,
    ) -> tuple[KnowledgeSearchHit, ...]:
        session = self._session_factory()
        try:
            if session.bind is not None and session.bind.dialect.name == "postgresql":
                vector = "[" + ",".join(str(float(value)) for value in query_embedding) + "]"
                pg_rows = session.execute(
                    text(
                        """
                        SELECT chunks.id AS chunk_id,
                               documents.id AS document_id,
                               documents.title AS document_title,
                               versions.version AS document_version,
                               COALESCE(chunks.reviewed_content, chunks.content) AS content,
                               chunks.source AS source,
                               1 - (chunks.embedding <=> CAST(:embedding AS vector)) AS similarity
                        FROM knowledge_chunks AS chunks
                        JOIN knowledge_document_versions AS versions
                          ON versions.id = chunks.document_version_id
                        JOIN knowledge_documents AS documents
                          ON documents.id = chunks.document_id
                        WHERE versions.status = 'published'
                          AND chunks.review_status = 'accepted'
                        ORDER BY chunks.embedding <=> CAST(:embedding AS vector)
                        LIMIT :limit
                        """
                    ),
                    {"embedding": vector, "limit": limit},
                ).mappings()
                return tuple(
                    KnowledgeSearchHit(
                        chunk_id=str(row["chunk_id"]),
                        document_id=str(row["document_id"]),
                        document_title=str(row["document_title"]),
                        document_version=int(row["document_version"]),
                        content=str(row["content"]),
                        source=SourceLocator.from_dict(row["source"]),
                        similarity=float(row["similarity"]),
                    )
                    for row in pg_rows
                )

            sqlite_rows = session.execute(
                select(
                    KnowledgeChunkRecord,
                    KnowledgeDocumentRecord,
                    KnowledgeDocumentVersionRecord,
                )
                .join(
                    KnowledgeDocumentVersionRecord,
                    KnowledgeDocumentVersionRecord.id == KnowledgeChunkRecord.document_version_id,
                )
                .join(
                    KnowledgeDocumentRecord,
                    KnowledgeDocumentRecord.id == KnowledgeChunkRecord.document_id,
                )
                .where(
                    KnowledgeDocumentVersionRecord.status
                    == KnowledgeDocumentStatus.PUBLISHED.value,
                    KnowledgeChunkRecord.review_status == "accepted",
                )
            ).all()
            ranked = sorted(
                (
                    (
                        _cosine_similarity(query_embedding, tuple(chunk.embedding)),
                        chunk,
                        document,
                        version,
                    )
                    for chunk, document, version in sqlite_rows
                ),
                key=lambda item: item[0],
                reverse=True,
            )[:limit]
            return tuple(
                KnowledgeSearchHit(
                    chunk_id=chunk.id,
                    document_id=document.id,
                    document_title=document.title,
                    document_version=version.version,
                    content=chunk.reviewed_content or chunk.content,
                    source=SourceLocator.from_dict(chunk.source),
                    similarity=similarity,
                )
                for similarity, chunk, document, version in ranked
            )
        finally:
            session.close()


def _knowledge_document_from_records(
    record: KnowledgeDocumentRecord,
    version: KnowledgeDocumentVersionRecord,
    job: KnowledgeProcessingJobRecord,
) -> KnowledgeDocument:
    return KnowledgeDocument(
        id=record.id,
        version_id=version.id,
        job_id=job.id,
        title=record.title,
        category=KnowledgeCategory(record.category),
        notes=record.notes,
        version=version.version,
        status=KnowledgeDocumentStatus(version.status),
        file=ArchivedKnowledgeFile(
            filename=version.filename,
            media_type=version.media_type,
            size_bytes=version.size_bytes,
            sha256=version.sha256,
            storage_key=version.storage_key,
        ),
        cloud_ai_allowed=version.cloud_ai_allowed,
        active_version=record.active_version,
        created_at=record.created_at,
        updated_at=version.updated_at,
        fine_categories=tuple(version.fine_categories),
        chunk_count=version.chunk_count,
        structured_fact_count=version.structured_fact_count,
        warnings=tuple(version.warnings),
        embedding_model=version.embedding_model,
        embedding_dimensions=version.embedding_dimensions,
        factory_generic_confirmed=version.factory_generic_confirmed,
        published_at=version.published_at,
    )


@dataclass(frozen=True, slots=True)
class _TypedRecordDescriptor:
    model: type[Any]
    payload_schema: type[Any]


_TYPED_RECORDS = {
    StructuredRecordType.MATERIAL: _TypedRecordDescriptor(MaterialRecord, MaterialPayload),
    StructuredRecordType.MATERIAL_PRICE: _TypedRecordDescriptor(
        MaterialPriceRecord,
        MaterialPricePayload,
    ),
    StructuredRecordType.MACHINE: _TypedRecordDescriptor(
        MachineCapabilityRecord,
        MachinePayload,
    ),
    StructuredRecordType.PROCESS_CAPABILITY: _TypedRecordDescriptor(
        ProcessCapabilityRecord,
        ProcessCapabilityPayload,
    ),
    StructuredRecordType.QUALITY_BOUNDARY: _TypedRecordDescriptor(
        QualityBoundaryRecord,
        QualityBoundaryPayload,
    ),
}


def _record_model(record_type: StructuredRecordType) -> type[Any]:
    return _TYPED_RECORDS[record_type].model


def _deactivate_typed_records_for_version(session: Session, version_id: str) -> None:
    record_models: tuple[type[Any], ...] = (
        MaterialRecord,
        MaterialPriceRecord,
        MachineCapabilityRecord,
        ProcessCapabilityRecord,
        QualityBoundaryRecord,
    )
    for model in record_models:
        for record in session.scalars(
            select(model).where(
                model.source_document_version_id == version_id,
                model.status == "active",
            )
        ):
            record.status = "inactive"


def _active_record_id(
    session: Session,
    *,
    record_type: StructuredRecordType,
    record_key: str,
) -> str | None:
    model = _record_model(record_type)
    return session.scalars(
        select(model.id)
        .where(model.record_key == record_key, model.status == "active")
        .order_by(model.version.desc())
        .limit(1)
    ).first()


def _current_conflict_record_id(
    session: Session,
    document: KnowledgeDocument,
    fact: StructuredFactCandidateRecord,
) -> str | None:
    if document.status is not KnowledgeDocumentStatus.REVIEW_REQUIRED:
        return fact.conflict_record_id
    return _active_record_id(
        session,
        record_type=StructuredRecordType(fact.record_type),
        record_key=fact.record_key,
    )


def _current_review_status(
    session: Session,
    document: KnowledgeDocument,
    fact: StructuredFactCandidateRecord,
) -> str:
    if document.status is not KnowledgeDocumentStatus.REVIEW_REQUIRED:
        return fact.review_status
    return (
        "conflict"
        if _current_conflict_record_id(session, document, fact) is not None
        else "pending"
    )


def _lock_record_key(
    session: Session,
    *,
    record_type: StructuredRecordType,
    record_key: str,
) -> None:
    if session.bind is None or session.bind.dialect.name != "postgresql":
        return
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:record_key, 0))"),
        {"record_key": f"{record_type.value}:{record_key}"},
    )


def _latest_record_version(
    session: Session,
    *,
    record_type: StructuredRecordType,
    record_key: str,
) -> int | None:
    model = _record_model(record_type)
    return session.scalars(
        select(model.version)
        .where(model.record_key == record_key)
        .order_by(model.version.desc())
        .limit(1)
    ).first()


def _validated_payload(record_type: StructuredRecordType, raw: dict[str, Any]) -> Any:
    return _TYPED_RECORDS[record_type].payload_schema.model_validate(raw)


def _normalized_payload(record_type: StructuredRecordType, payload: Any) -> dict[str, Any]:
    result: dict[str, Any] = payload.model_dump(mode="json")
    if record_type is StructuredRecordType.MATERIAL_PRICE:
        result["currency"] = payload.currency.upper()
    return result


def _derive_record_key(record_type: StructuredRecordType, payload: Any) -> str:
    if record_type is StructuredRecordType.MACHINE:
        return str(payload.machine_code)
    if record_type is StructuredRecordType.PROCESS_CAPABILITY:
        return str(payload.capability_code)
    if record_type is StructuredRecordType.QUALITY_BOUNDARY:
        return str(payload.boundary_code)
    parts = [payload.material_grade]
    if payload.form:
        parts.append(payload.form)
    if payload.specification:
        parts.append(payload.specification)
    return "|".join(str(part).strip() for part in parts)


def _derive_draft_record_key(fact: StructuredFactDraft) -> str:
    payload = fact.payload
    if fact.record_type is StructuredRecordType.MACHINE:
        return str(payload.get("machine_code") or fact.record_key).strip()
    if fact.record_type is StructuredRecordType.PROCESS_CAPABILITY:
        return str(payload.get("capability_code") or fact.record_key).strip()
    if fact.record_type is StructuredRecordType.QUALITY_BOUNDARY:
        return str(payload.get("boundary_code") or fact.record_key).strip()
    material_grade = str(payload.get("material_grade") or "").strip()
    if not material_grade:
        return fact.record_key
    parts = [material_grade]
    for field in ("form", "specification"):
        value = str(payload.get(field) or "").strip()
        if value:
            parts.append(value)
    return "|".join(parts)


def _new_typed_record(
    *,
    record_type: StructuredRecordType,
    id: str,
    record_key: str,
    version: int,
    payload: Any,
    source_document_id: str,
    source_document_version_id: str,
    source: dict[str, Any],
    created_at: datetime,
) -> Any:
    common = {
        "id": id,
        "record_key": record_key,
        "version": version,
        "status": "active",
        "source_document_id": source_document_id,
        "source_document_version_id": source_document_version_id,
        "source": source,
        "created_at": created_at,
    }
    values = payload.model_dump()
    if record_type is StructuredRecordType.MATERIAL_PRICE:
        values["currency"] = payload.currency.upper()
    return _record_model(record_type)(**common, **values)


def _cosine_similarity(left: tuple[float, ...], right: tuple[float, ...]) -> float:
    if len(left) != len(right) or not left:
        return 0.0
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    left_norm = sum(value * value for value in left) ** 0.5
    right_norm = sum(value * value for value in right) ** 0.5
    if left_norm == 0 or right_norm == 0:
        return 0.0
    return float(dot / (left_norm * right_norm))
