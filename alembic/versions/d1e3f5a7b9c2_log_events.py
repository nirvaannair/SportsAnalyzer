"""log_events: one structured log for every part of the app

Revision ID: d1e3f5a7b9c2
Revises: c3e5a7b9d1f2
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "d1e3f5a7b9c2"
down_revision: str | Sequence[str] | None = "c3e5a7b9d1f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "log_events",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("level", sa.String(10), nullable=False),
        sa.Column("level_no", sa.SmallInteger(), nullable=False),
        sa.Column("component", sa.String(40), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("logger", sa.String(120)),
        sa.Column("process", sa.String(60)),
        sa.Column("pid", sa.Integer()),
        sa.Column("run_id", sa.Integer()),
        sa.Column("order_id", sa.Integer()),
        sa.Column("match_id", sa.Integer()),
        sa.Column("bet_id", sa.Integer()),
        sa.Column("context", postgresql.JSONB()),
        sa.Column("exception", sa.Text()),
    )
    op.create_index("ix_log_events_at", "log_events", ["at"])
    op.create_index("ix_log_events_component_at", "log_events", ["component", "at"])
    op.create_index("ix_log_events_level_at", "log_events", ["level_no", "at"])


def downgrade() -> None:
    op.drop_table("log_events")
