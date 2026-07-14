"""Add reviewed factory knowledge documents, pgvector chunks, and typed ledgers."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_knowledge_document_system"
down_revision: str | None = "0004_attachment_customer_binding"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    dialect = op.get_bind().dialect.name
    vector_type: sa.types.TypeEngine[object]
    if dialect == "postgresql":
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")
        from pgvector.sqlalchemy import VECTOR

        vector_type = VECTOR(512)
    else:
        vector_type = sa.JSON()

    op.create_table(
        "knowledge_documents",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("title", sa.String(512), nullable=False),
        sa.Column("category", sa.String(64), nullable=False),
        sa.Column("notes", sa.String(4000), nullable=False),
        sa.Column("latest_version_id", sa.String(64), nullable=False),
        sa.Column("active_version", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "knowledge_document_versions",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "document_id",
            sa.String(64),
            sa.ForeignKey("knowledge_documents.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(64), nullable=False),
        sa.Column("filename", sa.String(1024), nullable=False),
        sa.Column("media_type", sa.String(255), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("storage_key", sa.String(2048), nullable=False),
        sa.Column("cloud_ai_allowed", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("disposition", sa.String(32), nullable=True),
        sa.Column("fine_categories", sa.JSON(), nullable=False),
        sa.Column("parser_version", sa.String(128), nullable=True),
        sa.Column("analyzer_model", sa.String(128), nullable=True),
        sa.Column("prompt_version", sa.String(128), nullable=True),
        sa.Column("embedding_model", sa.String(255), nullable=True),
        sa.Column("embedding_dimensions", sa.Integer(), nullable=True),
        sa.Column("factory_generic_confirmed", sa.Boolean(), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("warnings", sa.JSON(), nullable=False),
        sa.Column("chunk_count", sa.Integer(), nullable=False),
        sa.Column("structured_fact_count", sa.Integer(), nullable=False),
        sa.UniqueConstraint("document_id", "version", name="uq_knowledge_document_version"),
        sa.UniqueConstraint("sha256", name="uq_knowledge_document_sha256"),
    )
    op.create_index(
        "ix_knowledge_version_status",
        "knowledge_document_versions",
        ["status", "updated_at"],
    )
    op.create_table(
        "knowledge_processing_jobs",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "document_version_id",
            sa.String(64),
            sa.ForeignKey("knowledge_document_versions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("error_code", sa.String(128), nullable=True),
        sa.Column("error_message", sa.String(2000), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("document_version_id", name="uq_knowledge_job_document_version"),
    )
    op.create_index(
        "ix_knowledge_job_status_created",
        "knowledge_processing_jobs",
        ["status", "created_at"],
    )
    op.create_table(
        "knowledge_chunks",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "document_id",
            sa.String(64),
            sa.ForeignKey("knowledge_documents.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "document_version_id",
            sa.String(64),
            sa.ForeignKey("knowledge_document_versions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("source", sa.JSON(), nullable=False),
        sa.Column("embedding", vector_type, nullable=False),
        sa.Column("review_status", sa.String(32), nullable=False),
        sa.Column("reviewed_content", sa.Text(), nullable=True),
        sa.Column("review_action", sa.String(32), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("document_version_id", "ordinal", name="uq_knowledge_chunk_ordinal"),
    )
    op.create_index(
        "ix_knowledge_chunk_document",
        "knowledge_chunks",
        ["document_id", "document_version_id"],
    )
    if dialect == "postgresql":
        op.execute(
            "CREATE INDEX ix_knowledge_chunks_embedding_hnsw "
            "ON knowledge_chunks USING hnsw (embedding vector_cosine_ops)"
        )
    op.create_table(
        "structured_fact_candidates",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "document_id",
            sa.String(64),
            sa.ForeignKey("knowledge_documents.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "document_version_id",
            sa.String(64),
            sa.ForeignKey("knowledge_document_versions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("record_type", sa.String(64), nullable=False),
        sa.Column("record_key", sa.String(512), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("source", sa.JSON(), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("review_status", sa.String(32), nullable=False),
        sa.Column("conflict_record_id", sa.String(64), nullable=True),
        sa.Column("reviewed_payload", sa.JSON(), nullable=True),
        sa.Column("reviewed_record_key", sa.String(512), nullable=True),
        sa.Column("review_action", sa.String(32), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_fact_candidate_document_status",
        "structured_fact_candidates",
        ["document_version_id", "review_status"],
    )
    op.create_index(
        "ix_fact_candidate_key",
        "structured_fact_candidates",
        ["record_type", "record_key"],
    )
    _create_typed_ledgers()


def _create_typed_ledgers() -> None:
    def source_columns() -> tuple[sa.Column[object], ...]:
        return (
            sa.Column(
                "source_document_id",
                sa.String(64),
                sa.ForeignKey("knowledge_documents.id", ondelete="RESTRICT"),
                nullable=False,
            ),
            sa.Column(
                "source_document_version_id",
                sa.String(64),
                sa.ForeignKey("knowledge_document_versions.id", ondelete="RESTRICT"),
                nullable=False,
            ),
            sa.Column("source", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )

    def common() -> tuple[sa.Column[object], ...]:
        return (
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("record_key", sa.String(512), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("status", sa.String(32), nullable=False),
        )

    op.create_table(
        "material_prices",
        *common(),
        sa.Column("material_grade", sa.String(255), nullable=False),
        sa.Column("form", sa.String(255), nullable=True),
        sa.Column("specification", sa.String(512), nullable=True),
        sa.Column("supplier", sa.String(512), nullable=True),
        sa.Column("price_minor", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("price_unit", sa.String(64), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=True),
        sa.Column("effective_to", sa.Date(), nullable=True),
        *source_columns(),
        sa.UniqueConstraint("record_key", "version", name="uq_material_price_key_version"),
    )
    op.create_index("ix_material_price_lookup", "material_prices", ["material_grade", "status"])
    op.create_table(
        "materials",
        *common(),
        sa.Column("material_grade", sa.String(255), nullable=False),
        sa.Column("standard", sa.String(255), nullable=True),
        sa.Column("temper", sa.String(255), nullable=True),
        sa.Column("form", sa.String(255), nullable=True),
        sa.Column("specification", sa.String(512), nullable=True),
        *source_columns(),
        sa.UniqueConstraint("record_key", "version", name="uq_material_key_version"),
    )
    op.create_index("ix_material_lookup", "materials", ["material_grade", "status"])
    op.create_table(
        "machine_capabilities",
        *common(),
        sa.Column("machine_code", sa.String(255), nullable=False),
        sa.Column("model", sa.String(255), nullable=False),
        sa.Column("process", sa.String(255), nullable=False),
        sa.Column("axis_count", sa.Integer(), nullable=True),
        sa.Column("x_travel_mm", sa.Float(), nullable=True),
        sa.Column("y_travel_mm", sa.Float(), nullable=True),
        sa.Column("z_travel_mm", sa.Float(), nullable=True),
        sa.Column("accuracy_mm", sa.Float(), nullable=True),
        *source_columns(),
        sa.UniqueConstraint("record_key", "version", name="uq_machine_capability_key_version"),
    )
    op.create_index(
        "ix_machine_capability_lookup",
        "machine_capabilities",
        ["machine_code", "status"],
    )
    op.create_table(
        "process_capabilities",
        *common(),
        sa.Column("capability_code", sa.String(255), nullable=False),
        sa.Column("process", sa.String(255), nullable=False),
        sa.Column("material_grade", sa.String(255), nullable=True),
        sa.Column("min_dimension_mm", sa.Float(), nullable=True),
        sa.Column("max_dimension_mm", sa.Float(), nullable=True),
        sa.Column("tolerance_mm", sa.Float(), nullable=True),
        sa.Column("roughness_ra_um", sa.Float(), nullable=True),
        *source_columns(),
        sa.UniqueConstraint("record_key", "version", name="uq_process_capability_key_version"),
    )
    op.create_index(
        "ix_process_capability_lookup",
        "process_capabilities",
        ["process", "status"],
    )
    op.create_table(
        "quality_boundaries",
        *common(),
        sa.Column("boundary_code", sa.String(255), nullable=False),
        sa.Column("characteristic", sa.String(255), nullable=False),
        sa.Column("operator", sa.String(32), nullable=False),
        sa.Column("limit_value", sa.Float(), nullable=False),
        sa.Column("upper_value", sa.Float(), nullable=True),
        sa.Column("unit", sa.String(64), nullable=False),
        sa.Column("process", sa.String(255), nullable=True),
        sa.Column("material_grade", sa.String(255), nullable=True),
        sa.Column("decision", sa.String(64), nullable=False),
        *source_columns(),
        sa.UniqueConstraint("record_key", "version", name="uq_quality_boundary_key_version"),
    )
    op.create_index(
        "ix_quality_boundary_lookup",
        "quality_boundaries",
        ["characteristic", "status"],
    )


def downgrade() -> None:
    for table in (
        "quality_boundaries",
        "process_capabilities",
        "machine_capabilities",
        "materials",
        "material_prices",
        "structured_fact_candidates",
        "knowledge_chunks",
        "knowledge_processing_jobs",
        "knowledge_document_versions",
        "knowledge_documents",
    ):
        op.drop_table(table)
