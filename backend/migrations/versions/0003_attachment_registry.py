"""Add immutable registry of final attachment archive receipts."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_attachment_registry"
down_revision: str | None = "0002_process_history"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "archived_attachments",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("filename", sa.String(length=1024), nullable=False),
        sa.Column("media_type", sa.String(length=255), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("storage_key", sa.String(length=2048), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("rejection_reason", sa.String(length=128), nullable=True),
        sa.Column("threat", sa.String(length=512), nullable=True),
        sa.Column("uploaded_by_id", sa.String(length=255), nullable=False),
        sa.Column("uploaded_by_role", sa.String(length=32), nullable=False),
        sa.Column("registered_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('accepted', 'rejected')",
            name="ck_archived_attachment_final_status",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("storage_key", name="uq_archived_attachment_storage_key"),
    )
    op.create_index(
        "ix_archived_attachment_uploader",
        "archived_attachments",
        ["uploaded_by_id", "registered_at"],
        unique=False,
    )
    _install_immutable_guards()


def downgrade() -> None:
    _remove_immutable_guards()
    op.drop_index("ix_archived_attachment_uploader", table_name="archived_attachments")
    op.drop_table("archived_attachments")


def _install_immutable_guards() -> None:
    dialect = op.get_bind().dialect.name
    if dialect == "sqlite":
        op.execute(
            """
            CREATE TRIGGER archived_attachments_no_update
            BEFORE UPDATE ON archived_attachments
            BEGIN
                SELECT RAISE(ABORT, 'archived attachment receipts are immutable');
            END
            """
        )
        op.execute(
            """
            CREATE TRIGGER archived_attachments_no_delete
            BEFORE DELETE ON archived_attachments
            BEGIN
                SELECT RAISE(ABORT, 'archived attachment receipts are immutable');
            END
            """
        )
    elif dialect == "postgresql":
        op.execute(
            """
            CREATE FUNCTION factory_rfq_reject_attachment_receipt_mutation()
            RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION 'archived attachment receipts are immutable';
            END;
            $$ LANGUAGE plpgsql
            """
        )
        op.execute(
            """
            CREATE TRIGGER archived_attachments_no_update
            BEFORE UPDATE ON archived_attachments
            FOR EACH ROW EXECUTE FUNCTION factory_rfq_reject_attachment_receipt_mutation()
            """
        )
        op.execute(
            """
            CREATE TRIGGER archived_attachments_no_delete
            BEFORE DELETE ON archived_attachments
            FOR EACH ROW EXECUTE FUNCTION factory_rfq_reject_attachment_receipt_mutation()
            """
        )


def _remove_immutable_guards() -> None:
    dialect = op.get_bind().dialect.name
    if dialect == "sqlite":
        op.execute("DROP TRIGGER IF EXISTS archived_attachments_no_update")
        op.execute("DROP TRIGGER IF EXISTS archived_attachments_no_delete")
    elif dialect == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS archived_attachments_no_update ON archived_attachments")
        op.execute("DROP TRIGGER IF EXISTS archived_attachments_no_delete ON archived_attachments")
        op.execute("DROP FUNCTION IF EXISTS factory_rfq_reject_attachment_receipt_mutation()")
