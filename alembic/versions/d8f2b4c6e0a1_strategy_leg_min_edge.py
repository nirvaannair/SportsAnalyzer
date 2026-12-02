"""strategies.leg_min_edge: each leg of a multi must have at least this much value

Revision ID: d8f2b4c6e0a1
Revises: c6e8a1f3b5d7
Create Date: 2026-12-02 23:10:00

The owner wants the Value bets page as one automatic multi (2026-12-02): every leg must be a value
bet on its own, not just fair value. The "Value multi" starter strategy is added by the API from
settings ([[strategies.starters]]) like the others.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'd8f2b4c6e0a1'
down_revision: Union[str, Sequence[str], None] = 'c6e8a1f3b5d7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('strategies', sa.Column('leg_min_edge', sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column('strategies', 'leg_min_edge')
