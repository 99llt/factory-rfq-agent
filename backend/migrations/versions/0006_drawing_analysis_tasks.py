"""Add durable drawing-analysis tasks and immutable evidence reports."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_drawing_analysis_tasks"
down_revision: str | None = "0005_knowledge_document_system"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "drawing_analysis_tasks",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("package_id", sa.String(64), nullable=False),
        sa.Column("package_version", sa.Integer(), nullable=False),
        sa.Column("inquiry_id", sa.String(64), nullable=False),
        sa.Column("inquiry_version", sa.Integer(), nullable=False),
        sa.Column("customer_ref", sa.String(255), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("package_payload", sa.JSON(), nullable=False),
        sa.Column("versions_payload", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("lease_token", sa.String(64), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("report_id", sa.String(64), nullable=True),
        sa.Column("error_code", sa.String(128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "fingerprint",
            name="uq_drawing_analysis_task_fingerprint",
        ),
    )
    op.create_index(
        "ix_drawing_analysis_task_status_created",
        "drawing_analysis_tasks",
        ["status", "created_at"],
    )
    op.create_index(
        "ix_drawing_analysis_task_status_lease",
        "drawing_analysis_tasks",
        ["status", "lease_expires_at"],
    )
    op.create_index(
        "ix_drawing_analysis_task_package",
        "drawing_analysis_tasks",
        ["package_id", "package_version"],
    )
    op.create_table(
        "drawing_analysis_reports",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "task_id",
            sa.String(64),
            sa.ForeignKey("drawing_analysis_tasks.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("package_id", sa.String(64), nullable=False),
        sa.Column("package_version", sa.Integer(), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("technical_status", sa.String(32), nullable=False),
        sa.Column("report_payload", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("task_id", name="uq_drawing_analysis_report_task"),
        sa.UniqueConstraint(
            "fingerprint",
            name="uq_drawing_analysis_report_fingerprint",
        ),
    )
    op.create_index(
        "ix_drawing_analysis_report_package",
        "drawing_analysis_reports",
        ["package_id", "package_version"],
    )
    _install_immutable_report_guards()


def downgrade() -> None:
    _remove_immutable_report_guards()
    op.drop_index(
        "ix_drawing_analysis_report_package",
        table_name="drawing_analysis_reports",
    )
    op.drop_table("drawing_analysis_reports")
    op.drop_index(
        "ix_drawing_analysis_task_package",
        table_name="drawing_analysis_tasks",
    )
    op.drop_index(
        "ix_drawing_analysis_task_status_lease",
        table_name="drawing_analysis_tasks",
    )
    op.drop_index(
        "ix_drawing_analysis_task_status_created",
        table_name="drawing_analysis_tasks",
    )
    op.drop_table("drawing_analysis_tasks")


def _install_immutable_report_guards() -> None:
    dialect = op.get_bind().dialect.name
    if dialect == "sqlite":
        op.execute(
            """
            CREATE TRIGGER drawing_analysis_reports_no_update
            BEFORE UPDATE ON drawing_analysis_reports
            BEGIN
                SELECT RAISE(ABORT, 'drawing analysis reports are immutable');
            END
            """
        )
        op.execute(
            """
            CREATE TRIGGER drawing_analysis_reports_no_delete
            BEFORE DELETE ON drawing_analysis_reports
            BEGIN
                SELECT RAISE(ABORT, 'drawing analysis reports are immutable');
            END
            """
        )
    elif dialect == "postgresql":
        op.execute(
            """
            CREATE FUNCTION factory_rfq_reject_drawing_report_mutation()
            RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION 'drawing analysis reports are immutable';
            END;
            $$ LANGUAGE plpgsql
            """
        )
        op.execute(
            """
            CREATE TRIGGER drawing_analysis_reports_no_update
            BEFORE UPDATE ON drawing_analysis_reports
            FOR EACH ROW
            EXECUTE FUNCTION factory_rfq_reject_drawing_report_mutation()
            """
        )
        op.execute(
            """
            CREATE TRIGGER drawing_analysis_reports_no_delete
            BEFORE DELETE ON drawing_analysis_reports
            FOR EACH ROW
            EXECUTE FUNCTION factory_rfq_reject_drawing_report_mutation()
            """
        )


def _remove_immutable_report_guards() -> None:
    dialect = op.get_bind().dialect.name
    if dialect == "sqlite":
        op.execute("DROP TRIGGER IF EXISTS drawing_analysis_reports_no_update")
        op.execute("DROP TRIGGER IF EXISTS drawing_analysis_reports_no_delete")
    elif dialect == "postgresql":
        op.execute(
            "DROP TRIGGER IF EXISTS drawing_analysis_reports_no_update "
            "ON drawing_analysis_reports"
        )
        op.execute(
            "DROP TRIGGER IF EXISTS drawing_analysis_reports_no_delete "
            "ON drawing_analysis_reports"
        )
        op.execute(
            "DROP FUNCTION IF EXISTS factory_rfq_reject_drawing_report_mutation()"
        )
