"""Add durable process instances and append-only transition history."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_process_history"
down_revision: str | None = "0001_persistence_foundation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "process_instances",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("inquiry_id", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["inquiry_id"], ["inquiries.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_process_inquiry_kind_status",
        "process_instances",
        ["inquiry_id", "kind", "status"],
        unique=False,
    )
    op.create_table(
        "process_events",
        sa.Column("event_id", sa.String(length=160), nullable=False),
        sa.Column("process_id", sa.String(length=64), nullable=False),
        sa.Column("inquiry_id", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["process_id"], ["process_instances.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["inquiry_id"], ["inquiries.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("event_id"),
        sa.UniqueConstraint("process_id", "version", name="uq_process_event_version"),
    )
    op.create_index(
        "ix_process_event_inquiry_occurred",
        "process_events",
        ["inquiry_id", "occurred_at"],
        unique=False,
    )
    _install_append_only_guards()


def downgrade() -> None:
    _remove_append_only_guards()
    op.drop_index("ix_process_event_inquiry_occurred", table_name="process_events")
    op.drop_table("process_events")
    op.drop_index("ix_process_inquiry_kind_status", table_name="process_instances")
    op.drop_table("process_instances")


def _install_append_only_guards() -> None:
    dialect = op.get_bind().dialect.name
    if dialect == "sqlite":
        op.execute(
            """
            CREATE TRIGGER process_events_no_update
            BEFORE UPDATE ON process_events
            BEGIN
                SELECT RAISE(ABORT, 'process_events are append-only');
            END
            """
        )
        op.execute(
            """
            CREATE TRIGGER process_events_no_delete
            BEFORE DELETE ON process_events
            BEGIN
                SELECT RAISE(ABORT, 'process_events are append-only');
            END
            """
        )
    elif dialect == "postgresql":
        op.execute(
            """
            CREATE FUNCTION factory_rfq_reject_process_event_mutation()
            RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION 'process_events are append-only';
            END;
            $$ LANGUAGE plpgsql
            """
        )
        op.execute(
            """
            CREATE TRIGGER process_events_no_update
            BEFORE UPDATE ON process_events
            FOR EACH ROW EXECUTE FUNCTION factory_rfq_reject_process_event_mutation()
            """
        )
        op.execute(
            """
            CREATE TRIGGER process_events_no_delete
            BEFORE DELETE ON process_events
            FOR EACH ROW EXECUTE FUNCTION factory_rfq_reject_process_event_mutation()
            """
        )


def _remove_append_only_guards() -> None:
    dialect = op.get_bind().dialect.name
    if dialect == "sqlite":
        op.execute("DROP TRIGGER IF EXISTS process_events_no_update")
        op.execute("DROP TRIGGER IF EXISTS process_events_no_delete")
    elif dialect == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS process_events_no_update ON process_events")
        op.execute("DROP TRIGGER IF EXISTS process_events_no_delete ON process_events")
        op.execute("DROP FUNCTION IF EXISTS factory_rfq_reject_process_event_mutation()")
