"""Add content fingerprints for cross-upload drawing analysis reuse."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_drawing_content_fingerprint"
down_revision: str | None = "0006_drawing_analysis_tasks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "drawing_analysis_tasks",
        sa.Column(
            "content_fingerprint",
            sa.String(64),
            nullable=False,
            server_default="",
        ),
    )
    op.add_column(
        "drawing_analysis_reports",
        sa.Column(
            "content_fingerprint",
            sa.String(64),
            nullable=False,
            server_default="",
        ),
    )
    op.create_index(
        "ix_drawing_analysis_report_content",
        "drawing_analysis_reports",
        ["content_fingerprint"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_drawing_analysis_report_content",
        table_name="drawing_analysis_reports",
    )
    op.drop_column("drawing_analysis_reports", "content_fingerprint")
    op.drop_column("drawing_analysis_tasks", "content_fingerprint")
