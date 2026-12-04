"""API-Football player stats per match (af_player_matches)

Revision ID: a3c5e7f9b1d2
Revises: e7a3c5b9d1f4
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "a3c5e7f9b1d2"
down_revision: str | Sequence[str] | None = "e7a3c5b9d1f4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "af_player_matches",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("af_fixture_id", sa.Integer(), nullable=False),
        sa.Column("af_team_id", sa.Integer(), nullable=False),
        sa.Column("af_player_id", sa.Integer(), nullable=False),
        sa.Column("player_name", sa.String(length=120), nullable=False),
        sa.Column("match_date", sa.Date(), nullable=False),
        sa.Column("position", sa.String(length=8), nullable=True),
        sa.Column("started", sa.Boolean(), nullable=False),
        sa.Column("minutes", sa.SmallInteger(), nullable=True),
        sa.Column("rating", sa.Float(), nullable=True),
        sa.Column("stats", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("af_fixture_id", "af_player_id", name="uq_af_player_matches"),
    )
    op.create_index("ix_af_player_matches_team_date", "af_player_matches", ["af_team_id", "match_date"])


def downgrade() -> None:
    op.drop_index("ix_af_player_matches_team_date", table_name="af_player_matches")
    op.drop_table("af_player_matches")
