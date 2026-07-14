"""Bind archived attachment receipts to a target customer."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_attachment_customer_binding"
down_revision: str | None = "0003_attachment_registry"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_LEGACY_UNASSIGNED_PREFIX = "__legacy_unassigned__:"


def upgrade() -> None:
    _remove_immutable_guards()
    op.add_column(
        "archived_attachments",
        sa.Column("customer_ref", sa.String(length=255), nullable=True),
    )
    op.execute(
        sa.text(
            """
            UPDATE archived_attachments
            SET customer_ref = CASE
                WHEN uploaded_by_role = 'customer' THEN uploaded_by_id
                ELSE :legacy_prefix || id
            END
            """
        ).bindparams(legacy_prefix=_LEGACY_UNASSIGNED_PREFIX)
    )
    with op.batch_alter_table("archived_attachments") as batch_op:
        batch_op.alter_column(
            "customer_ref",
            existing_type=sa.String(length=255),
            nullable=False,
        )
    op.create_index(
        "ix_archived_attachment_customer",
        "archived_attachments",
        ["customer_ref", "registered_at"],
        unique=False,
    )
    _install_immutable_guards()


def downgrade() -> None:
    _remove_immutable_guards()
    op.drop_index("ix_archived_attachment_customer", table_name="archived_attachments")
    with op.batch_alter_table("archived_attachments") as batch_op:
        batch_op.drop_column("customer_ref")
    _install_immutable_guards()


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
