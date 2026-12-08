"""strategies.peak_reset_at: when Resume last reset the pot's peak

Revision ID: a4c6e8f0b2d4
Revises: f9b1d3e5a7c2
Create Date: 2026-12-08 12:00:00

Code review 2026-12-06, R11: the drawdown stop compares the pot with its peak, and the peak was never reset, so the
cycle after Resume paused the strategy again. Resume now sets this time; the peak counts only from it.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'a4c6e8f0b2d4'
down_revision: Union[str, Sequence[str], None] = 'f9b1d3e5a7c2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('strategies', sa.Column('peak_reset_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('strategies', 'peak_reset_at')
