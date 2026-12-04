"""strategy pick_by: value (biggest edge) or chance (best chance for the wanted odds); merges the two heads

Revision ID: b7d2f4a6c8e1
Revises: a3c5e7f9b1d2, f9b1d3e5a7c2
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b7d2f4a6c8e1"
down_revision: str | Sequence[str] | None = ("a3c5e7f9b1d2", "f9b1d3e5a7c2")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("strategies", sa.Column("pick_by", sa.String(16), nullable=False, server_default="value"))


def downgrade() -> None:
    op.drop_column("strategies", "pick_by")
