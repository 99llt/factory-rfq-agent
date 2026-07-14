from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from re import fullmatch
from typing import Any


class KnowledgeCategory(StrEnum):
    PROCESS_TECHNOLOGY = "process_technology"
    QUALITY_STANDARD = "quality_standard"
    EQUIPMENT_MATERIAL = "equipment_material"
    QUOTING_COMMERCIAL = "quoting_commercial"
    PACKAGING_LOGISTICS = "packaging_logistics"
    OTHER = "other"


class KnowledgeDocumentStatus(StrEnum):
    QUEUED = "queued"
    PROCESSING = "processing"
    REVIEW_REQUIRED = "review_required"
    PUBLISHED = "published"
    REJECTED = "rejected"
    FAILED = "failed"
    DEACTIVATED = "deactivated"


class KnowledgeJobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class StructuredRecordType(StrEnum):
    MATERIAL = "material"
    MATERIAL_PRICE = "material_price"
    MACHINE = "machine"
    PROCESS_CAPABILITY = "process_capability"
    QUALITY_BOUNDARY = "quality_boundary"


class CandidateDecisionAction(StrEnum):
    ACCEPT = "accept"
    IGNORE = "ignore"
    REPLACE = "replace"
    KEEP_BOTH = "keep_both"


class KnowledgeChunkDecisionAction(StrEnum):
    ACCEPT = "accept"
    IGNORE = "ignore"


@dataclass(frozen=True, slots=True)
class ArchivedKnowledgeFile:
    filename: str
    media_type: str
    size_bytes: int
    sha256: str
    storage_key: str

    def __post_init__(self) -> None:
        if not self.filename.strip() or not self.storage_key.strip():
            raise ValueError("Archived knowledge files require a filename and storage key.")
        if self.size_bytes < 1:
            raise ValueError("Archived knowledge files must not be empty.")
        if fullmatch(r"[0-9a-f]{64}", self.sha256) is None:
            raise ValueError("Archived knowledge file sha256 must be lowercase hexadecimal.")


@dataclass(frozen=True, slots=True)
class SourceLocator:
    page: int | None = None
    sheet: str | None = None
    cell_range: str | None = None
    section: str | None = None
    line_start: int | None = None
    line_end: int | None = None

    def as_dict(self) -> dict[str, int | str]:
        return {
            key: value
            for key, value in (
                ("page", self.page),
                ("sheet", self.sheet),
                ("cell_range", self.cell_range),
                ("section", self.section),
                ("line_start", self.line_start),
                ("line_end", self.line_end),
            )
            if value is not None
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> SourceLocator:
        return cls(
            page=value.get("page"),
            sheet=value.get("sheet"),
            cell_range=value.get("cell_range"),
            section=value.get("section"),
            line_start=value.get("line_start"),
            line_end=value.get("line_end"),
        )


@dataclass(frozen=True, slots=True)
class KnowledgeChunkDraft:
    content: str
    source: SourceLocator
    embedding: tuple[float, ...]

    def __post_init__(self) -> None:
        if not self.content.strip() or not self.embedding:
            raise ValueError("Knowledge chunks require content and an embedding.")


@dataclass(frozen=True, slots=True)
class StructuredFactDraft:
    record_type: StructuredRecordType
    record_key: str
    payload: dict[str, Any]
    source: SourceLocator
    confidence: float

    def __post_init__(self) -> None:
        if not self.record_key.strip() or not self.payload:
            raise ValueError("Structured fact drafts require a key and payload.")
        if not 0 <= self.confidence <= 1:
            raise ValueError("Structured fact confidence must be between zero and one.")


@dataclass(frozen=True, slots=True)
class CandidateDecision:
    candidate_id: str
    action: CandidateDecisionAction
    payload: dict[str, Any] | None = None
    conflict_record_id: str | None = None


@dataclass(frozen=True, slots=True)
class KnowledgeChunkDecision:
    chunk_id: str
    action: KnowledgeChunkDecisionAction
    content: str | None = None


@dataclass(frozen=True, slots=True)
class StructuredFactView:
    id: str
    record_type: StructuredRecordType
    record_key: str
    payload: dict[str, Any]
    source: SourceLocator
    confidence: float
    review_status: str
    conflict_record_id: str | None
    reviewed_payload: dict[str, Any] | None
    reviewed_record_key: str | None
    review_action: CandidateDecisionAction | None
    reviewed_at: datetime | None


@dataclass(frozen=True, slots=True)
class KnowledgeChunkView:
    id: str
    content: str
    source: SourceLocator
    review_status: str
    reviewed_content: str | None
    review_action: KnowledgeChunkDecisionAction | None
    reviewed_at: datetime | None


@dataclass(frozen=True, slots=True)
class KnowledgeSearchHit:
    chunk_id: str
    document_id: str
    document_title: str
    document_version: int
    content: str
    source: SourceLocator
    similarity: float


@dataclass(frozen=True, slots=True)
class KnowledgeCitation:
    chunk_id: str
    document_id: str
    document_title: str
    document_version: int
    source: SourceLocator
    similarity: float


@dataclass(frozen=True, slots=True)
class KnowledgeAnswerPreview:
    answer: str
    refused: bool
    citations: tuple[KnowledgeCitation, ...]


@dataclass(frozen=True, slots=True)
class KnowledgeReviewView:
    document: KnowledgeDocumentView
    chunks: tuple[KnowledgeChunkView, ...]
    structured_facts: tuple[StructuredFactView, ...]


@dataclass(frozen=True, slots=True)
class MaterialPriceView:
    id: str
    record_key: str
    material_grade: str
    form: str | None
    specification: str | None
    supplier: str | None
    price_minor: int
    currency: str
    price_unit: str
    effective_from: str | None
    effective_to: str | None
    source_document_id: str
    source: SourceLocator
    version: int


@dataclass(frozen=True, slots=True)
class MaterialView:
    id: str
    record_key: str
    material_grade: str
    standard: str | None
    temper: str | None
    form: str | None
    specification: str | None
    source_document_id: str
    source: SourceLocator
    version: int


@dataclass(frozen=True, slots=True)
class MachineView:
    id: str
    record_key: str
    machine_code: str
    model: str
    process: str
    axis_count: int | None
    x_travel_mm: float | None
    y_travel_mm: float | None
    z_travel_mm: float | None
    accuracy_mm: float | None
    source_document_id: str
    source: SourceLocator
    version: int


@dataclass(frozen=True, slots=True)
class ProcessCapabilityView:
    id: str
    record_key: str
    capability_code: str
    process: str
    material_grade: str | None
    min_dimension_mm: float | None
    max_dimension_mm: float | None
    tolerance_mm: float | None
    roughness_ra_um: float | None
    source_document_id: str
    source: SourceLocator
    version: int


@dataclass(frozen=True, slots=True)
class QualityBoundaryView:
    id: str
    record_key: str
    boundary_code: str
    characteristic: str
    operator: str
    limit_value: float
    upper_value: float | None
    unit: str
    process: str | None
    material_grade: str | None
    decision: str
    source_document_id: str
    source: SourceLocator
    version: int


@dataclass(frozen=True, slots=True)
class KnowledgeProcessingPlan:
    disposition: str
    fine_categories: tuple[str, ...]
    parser_version: str
    analyzer_model: str
    prompt_version: str
    chunks: tuple[KnowledgeChunkDraft, ...]
    structured_facts: tuple[StructuredFactDraft, ...]
    warnings: tuple[str, ...]
    embedding_model: str | None = None
    embedding_dimensions: int | None = None

    def __post_init__(self) -> None:
        if self.disposition not in {"parsed", "archive_only", "ocr_required"}:
            raise ValueError("Unsupported knowledge processing disposition.")


@dataclass(frozen=True, slots=True)
class ClaimedKnowledgeJob:
    job_id: str
    document_id: str
    document_version_id: str
    category: KnowledgeCategory
    file: ArchivedKnowledgeFile
    cloud_ai_allowed: bool


@dataclass(frozen=True, slots=True)
class KnowledgeDocument:
    id: str
    version_id: str
    job_id: str
    title: str
    category: KnowledgeCategory
    notes: str
    version: int
    status: KnowledgeDocumentStatus
    file: ArchivedKnowledgeFile
    cloud_ai_allowed: bool
    active_version: int | None
    created_at: datetime
    updated_at: datetime
    fine_categories: tuple[str, ...] = ()
    chunk_count: int = 0
    structured_fact_count: int = 0
    warnings: tuple[str, ...] = ()
    embedding_model: str | None = None
    embedding_dimensions: int | None = None
    factory_generic_confirmed: bool = False
    published_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class KnowledgeDocumentView:
    id: str
    title: str
    category: KnowledgeCategory
    notes: str
    version: int
    status: KnowledgeDocumentStatus
    filename: str
    media_type: str
    size_bytes: int
    sha256: str
    cloud_ai_allowed: bool
    active_version: int | None
    created_at: datetime
    updated_at: datetime
    fine_categories: tuple[str, ...]
    chunk_count: int
    structured_fact_count: int
    warnings: tuple[str, ...]
    embedding_model: str | None
    embedding_dimensions: int | None
    factory_generic_confirmed: bool
    published_at: datetime | None

    @classmethod
    def from_document(cls, document: KnowledgeDocument) -> KnowledgeDocumentView:
        return cls(
            id=document.id,
            title=document.title,
            category=document.category,
            notes=document.notes,
            version=document.version,
            status=document.status,
            filename=document.file.filename,
            media_type=document.file.media_type,
            size_bytes=document.file.size_bytes,
            sha256=document.file.sha256,
            cloud_ai_allowed=document.cloud_ai_allowed,
            active_version=document.active_version,
            created_at=document.created_at,
            updated_at=document.updated_at,
            fine_categories=document.fine_categories,
            chunk_count=document.chunk_count,
            structured_fact_count=document.structured_fact_count,
            warnings=document.warnings,
            embedding_model=document.embedding_model,
            embedding_dimensions=document.embedding_dimensions,
            factory_generic_confirmed=document.factory_generic_confirmed,
            published_at=document.published_at,
        )
