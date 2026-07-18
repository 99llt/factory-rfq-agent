from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator


class UTCDateTime(TypeDecorator[datetime]):
    """Round-trip aware UTC datetimes consistently on PostgreSQL and SQLite."""

    impl = DateTime
    cache_ok = True

    def load_dialect_impl(self, dialect: Dialect):  # type: ignore[no-untyped-def]
        return dialect.type_descriptor(DateTime(timezone=True))

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("Persistence datetimes must be timezone-aware.")
        normalized = value.astimezone(UTC)
        if dialect.name == "sqlite":
            return normalized.replace(tzinfo=None)
        return normalized

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


class EmbeddingVector(TypeDecorator[list[float]]):
    """Use pgvector in PostgreSQL while keeping lightweight SQLite tests portable."""

    impl = JSON
    cache_ok = True

    def __init__(self, dimensions: int) -> None:
        super().__init__()
        self.dimensions = dimensions

    def load_dialect_impl(self, dialect: Dialect):  # type: ignore[no-untyped-def]
        if dialect.name == "postgresql":
            try:
                from pgvector.sqlalchemy import VECTOR  # type: ignore[import-not-found]
            except ImportError as error:  # pragma: no cover - deployment dependency
                raise RuntimeError("PostgreSQL knowledge storage requires pgvector.") from error
            return dialect.type_descriptor(VECTOR(self.dimensions))
        return dialect.type_descriptor(JSON())

    def process_bind_param(
        self,
        value: list[float] | None,
        dialect: Dialect,
    ) -> list[float] | None:
        if value is None:
            return None
        if dialect.name == "postgresql" and len(value) != self.dimensions:
            raise ValueError(f"Embedding must have {self.dimensions} dimensions.")
        return [float(item) for item in value]


class Base(DeclarativeBase):
    pass


class InquiryRecord(Base):
    __tablename__ = "inquiries"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_ref: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    customer_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)


class AuditEventRecord(Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        UniqueConstraint("inquiry_id", "position", name="uq_audit_inquiry_position"),
        Index("ix_audit_inquiry_occurred", "inquiry_id", "occurred_at"),
    )

    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    inquiry_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("inquiries.id", ondelete="RESTRICT"), nullable=False
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    action: Mapped[str] = mapped_column(String(128), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(255), nullable=False)
    actor_role: Mapped[str] = mapped_column(String(32), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    inquiry_version: Mapped[int] = mapped_column(Integer, nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)


class CommandInboxRecord(Base):
    __tablename__ = "command_inbox"
    __table_args__ = (Index("ix_command_inbox_status_received", "status", "received_at"),)

    command_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    command_name: Mapped[str] = mapped_column(String(128), nullable=False)
    request_payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    actor_id: Mapped[str] = mapped_column(String(255), nullable=False)
    actor_role: Mapped[str] = mapped_column(String(32), nullable=False)
    expected_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    result_kind: Mapped[str | None] = mapped_column(String(32), nullable=True)
    result_payload: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    received_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class OutboxRecord(Base):
    __tablename__ = "outbox_events"
    __table_args__ = (Index("ix_outbox_pending", "published_at", "occurred_at"),)

    message_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    topic: Mapped[str] = mapped_column(String(255), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    published_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class ArchivedAttachmentRecord(Base):
    __tablename__ = "archived_attachments"
    __table_args__ = (
        CheckConstraint(
            "status IN ('accepted', 'rejected')",
            name="ck_archived_attachment_final_status",
        ),
        UniqueConstraint("storage_key", name="uq_archived_attachment_storage_key"),
        Index("ix_archived_attachment_customer", "customer_ref", "registered_at"),
        Index("ix_archived_attachment_uploader", "uploaded_by_id", "registered_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    filename: Mapped[str] = mapped_column(String(1024), nullable=False)
    media_type: Mapped[str] = mapped_column(String(255), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(2048), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    rejection_reason: Mapped[str | None] = mapped_column(String(128), nullable=True)
    threat: Mapped[str | None] = mapped_column(String(512), nullable=True)
    customer_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    uploaded_by_id: Mapped[str] = mapped_column(String(255), nullable=False)
    uploaded_by_role: Mapped[str] = mapped_column(String(32), nullable=False)
    registered_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


class ProcessInstanceRecord(Base):
    __tablename__ = "process_instances"
    __table_args__ = (Index("ix_process_inquiry_kind_status", "inquiry_id", "kind", "status"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    inquiry_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("inquiries.id", ondelete="RESTRICT"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)


class ProcessEventRecord(Base):
    __tablename__ = "process_events"
    __table_args__ = (
        UniqueConstraint("process_id", "version", name="uq_process_event_version"),
        Index("ix_process_event_inquiry_occurred", "inquiry_id", "occurred_at"),
    )

    event_id: Mapped[str] = mapped_column(String(160), primary_key=True)
    process_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("process_instances.id", ondelete="RESTRICT"), nullable=False
    )
    inquiry_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("inquiries.id", ondelete="RESTRICT"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)


class KnowledgeDocumentRecord(Base):
    __tablename__ = "knowledge_documents"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    category: Mapped[str] = mapped_column(String(64), nullable=False)
    notes: Mapped[str] = mapped_column(String(4000), nullable=False)
    latest_version_id: Mapped[str] = mapped_column(String(64), nullable=False)
    active_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


class KnowledgeDocumentVersionRecord(Base):
    __tablename__ = "knowledge_document_versions"
    __table_args__ = (
        UniqueConstraint("document_id", "version", name="uq_knowledge_document_version"),
        UniqueConstraint("sha256", name="uq_knowledge_document_sha256"),
        Index("ix_knowledge_version_status", "status", "updated_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    document_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("knowledge_documents.id", ondelete="RESTRICT"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(64), nullable=False)
    filename: Mapped[str] = mapped_column(String(1024), nullable=False)
    media_type: Mapped[str] = mapped_column(String(255), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(2048), nullable=False)
    cloud_ai_allowed: Mapped[bool] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    disposition: Mapped[str | None] = mapped_column(String(32), nullable=True)
    fine_categories: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    parser_version: Mapped[str | None] = mapped_column(String(128), nullable=True)
    analyzer_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    prompt_version: Mapped[str | None] = mapped_column(String(128), nullable=True)
    embedding_model: Mapped[str | None] = mapped_column(String(255), nullable=True)
    embedding_dimensions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    factory_generic_confirmed: Mapped[bool] = mapped_column(nullable=False)
    published_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    warnings: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False)
    structured_fact_count: Mapped[int] = mapped_column(Integer, nullable=False)


class KnowledgeProcessingJobRecord(Base):
    __tablename__ = "knowledge_processing_jobs"
    __table_args__ = (
        UniqueConstraint("document_version_id", name="uq_knowledge_job_document_version"),
        Index("ix_knowledge_job_status_created", "status", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    document_version_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("knowledge_document_versions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class DrawingAnalysisTaskRecord(Base):
    __tablename__ = "drawing_analysis_tasks"
    __table_args__ = (
        UniqueConstraint("fingerprint", name="uq_drawing_analysis_task_fingerprint"),
        Index("ix_drawing_analysis_task_status_created", "status", "created_at"),
        Index("ix_drawing_analysis_task_status_lease", "status", "lease_expires_at"),
        Index("ix_drawing_analysis_task_package", "package_id", "package_version"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    package_id: Mapped[str] = mapped_column(String(64), nullable=False)
    package_version: Mapped[int] = mapped_column(Integer, nullable=False)
    inquiry_id: Mapped[str] = mapped_column(String(64), nullable=False)
    inquiry_version: Mapped[int] = mapped_column(Integer, nullable=False)
    customer_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    package_payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    versions_payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False)
    lease_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    report_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    content_fingerprint: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default=""
    )


class DrawingAnalysisReportRecord(Base):
    __tablename__ = "drawing_analysis_reports"
    __table_args__ = (
        UniqueConstraint("task_id", name="uq_drawing_analysis_report_task"),
        UniqueConstraint("fingerprint", name="uq_drawing_analysis_report_fingerprint"),
        Index("ix_drawing_analysis_report_package", "package_id", "package_version"),
        Index("ix_drawing_analysis_report_content", "content_fingerprint"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    task_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("drawing_analysis_tasks.id", ondelete="RESTRICT"),
        nullable=False,
    )
    package_id: Mapped[str] = mapped_column(String(64), nullable=False)
    package_version: Mapped[int] = mapped_column(Integer, nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    technical_status: Mapped[str] = mapped_column(String(32), nullable=False)
    report_payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    content_fingerprint: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default=""
    )


class KnowledgeChunkRecord(Base):
    __tablename__ = "knowledge_chunks"
    __table_args__ = (
        UniqueConstraint("document_version_id", "ordinal", name="uq_knowledge_chunk_ordinal"),
        Index("ix_knowledge_chunk_document", "document_id", "document_version_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    document_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("knowledge_documents.id", ondelete="RESTRICT"), nullable=False
    )
    document_version_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("knowledge_document_versions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(String, nullable=False)
    source: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    embedding: Mapped[list[float]] = mapped_column(EmbeddingVector(512), nullable=False)
    review_status: Mapped[str] = mapped_column(String(32), nullable=False)
    reviewed_content: Mapped[str | None] = mapped_column(String, nullable=True)
    review_action: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class StructuredFactCandidateRecord(Base):
    __tablename__ = "structured_fact_candidates"
    __table_args__ = (
        Index("ix_fact_candidate_document_status", "document_version_id", "review_status"),
        Index("ix_fact_candidate_key", "record_type", "record_key"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    document_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("knowledge_documents.id", ondelete="RESTRICT"), nullable=False
    )
    document_version_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("knowledge_document_versions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    record_type: Mapped[str] = mapped_column(String(64), nullable=False)
    record_key: Mapped[str] = mapped_column(String(512), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    source: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    review_status: Mapped[str] = mapped_column(String(32), nullable=False)
    conflict_record_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reviewed_payload: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    reviewed_record_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    review_action: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class MaterialPriceRecord(Base):
    __tablename__ = "material_prices"
    __table_args__ = (
        UniqueConstraint("record_key", "version", name="uq_material_price_key_version"),
        Index("ix_material_price_lookup", "material_grade", "status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    record_key: Mapped[str] = mapped_column(String(512), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    material_grade: Mapped[str] = mapped_column(String(255), nullable=False)
    form: Mapped[str | None] = mapped_column(String(255), nullable=True)
    specification: Mapped[str | None] = mapped_column(String(512), nullable=True)
    supplier: Mapped[str | None] = mapped_column(String(512), nullable=True)
    price_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    price_unit: Mapped[str] = mapped_column(String(64), nullable=False)
    effective_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    effective_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    source_document_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("knowledge_documents.id", ondelete="RESTRICT"), nullable=False
    )
    source_document_version_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("knowledge_document_versions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    source: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


class MaterialRecord(Base):
    __tablename__ = "materials"
    __table_args__ = (
        UniqueConstraint("record_key", "version", name="uq_material_key_version"),
        Index("ix_material_lookup", "material_grade", "status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    record_key: Mapped[str] = mapped_column(String(512), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    material_grade: Mapped[str] = mapped_column(String(255), nullable=False)
    standard: Mapped[str | None] = mapped_column(String(255), nullable=True)
    temper: Mapped[str | None] = mapped_column(String(255), nullable=True)
    form: Mapped[str | None] = mapped_column(String(255), nullable=True)
    specification: Mapped[str | None] = mapped_column(String(512), nullable=True)
    source_document_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("knowledge_documents.id", ondelete="RESTRICT"), nullable=False
    )
    source_document_version_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("knowledge_document_versions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    source: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


class MachineCapabilityRecord(Base):
    __tablename__ = "machine_capabilities"
    __table_args__ = (
        UniqueConstraint("record_key", "version", name="uq_machine_capability_key_version"),
        Index("ix_machine_capability_lookup", "machine_code", "status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    record_key: Mapped[str] = mapped_column(String(512), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    machine_code: Mapped[str] = mapped_column(String(255), nullable=False)
    model: Mapped[str] = mapped_column(String(255), nullable=False)
    process: Mapped[str] = mapped_column(String(255), nullable=False)
    axis_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    x_travel_mm: Mapped[float | None] = mapped_column(Float, nullable=True)
    y_travel_mm: Mapped[float | None] = mapped_column(Float, nullable=True)
    z_travel_mm: Mapped[float | None] = mapped_column(Float, nullable=True)
    accuracy_mm: Mapped[float | None] = mapped_column(Float, nullable=True)
    source_document_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("knowledge_documents.id", ondelete="RESTRICT"), nullable=False
    )
    source_document_version_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("knowledge_document_versions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    source: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


class ProcessCapabilityRecord(Base):
    __tablename__ = "process_capabilities"
    __table_args__ = (
        UniqueConstraint("record_key", "version", name="uq_process_capability_key_version"),
        Index("ix_process_capability_lookup", "process", "status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    record_key: Mapped[str] = mapped_column(String(512), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    capability_code: Mapped[str] = mapped_column(String(255), nullable=False)
    process: Mapped[str] = mapped_column(String(255), nullable=False)
    material_grade: Mapped[str | None] = mapped_column(String(255), nullable=True)
    min_dimension_mm: Mapped[float | None] = mapped_column(Float, nullable=True)
    max_dimension_mm: Mapped[float | None] = mapped_column(Float, nullable=True)
    tolerance_mm: Mapped[float | None] = mapped_column(Float, nullable=True)
    roughness_ra_um: Mapped[float | None] = mapped_column(Float, nullable=True)
    source_document_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("knowledge_documents.id", ondelete="RESTRICT"), nullable=False
    )
    source_document_version_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("knowledge_document_versions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    source: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


class QualityBoundaryRecord(Base):
    __tablename__ = "quality_boundaries"
    __table_args__ = (
        UniqueConstraint("record_key", "version", name="uq_quality_boundary_key_version"),
        Index("ix_quality_boundary_lookup", "characteristic", "status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    record_key: Mapped[str] = mapped_column(String(512), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    boundary_code: Mapped[str] = mapped_column(String(255), nullable=False)
    characteristic: Mapped[str] = mapped_column(String(255), nullable=False)
    operator: Mapped[str] = mapped_column(String(32), nullable=False)
    limit_value: Mapped[float] = mapped_column(Float, nullable=False)
    upper_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    unit: Mapped[str] = mapped_column(String(64), nullable=False)
    process: Mapped[str | None] = mapped_column(String(255), nullable=True)
    material_grade: Mapped[str | None] = mapped_column(String(255), nullable=True)
    decision: Mapped[str] = mapped_column(String(64), nullable=False)
    source_document_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("knowledge_documents.id", ondelete="RESTRICT"), nullable=False
    )
    source_document_version_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("knowledge_document_versions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    source: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
