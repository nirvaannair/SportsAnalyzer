"""strategy_bets.chain_from: compounding chains (a won slip funds the next one)

Revision ID: c3e5a7b9d1f2
Revises: b7d2f4a6c8e1
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c3e5a7b9d1f2"
down_revision: str | Sequence[str] | None = "b7d2f4a6c8e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("strategy_bets", sa.Column("chain_from", sa.Integer(),
                                             sa.ForeignKey("strategy_bets.id", ondelete="SET NULL"), nullable=True))


def downgrade() -> None:
    op.drop_column("strategy_bets", "chain_from")
