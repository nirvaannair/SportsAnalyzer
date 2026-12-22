"""Flows page (2026-12-22): each slip that rolls on a win records how its stake was worked out.

strategy_bets.roll (JSONB, null for a slip that starts a flow and for every slip made before this): the slip it rolled
on from, that slip's return, the reinvest % in force when this slip was made and the stake that was due (before any cap
trimmed it). Without it, a roll could only be checked against today's reinvest %, which the owner may have changed
since.

Revision ID: a7c9e1f3b5d7
Revises: e4b6d8f0a2c5
Create Date: 2026-12-22
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = 'a7c9e1f3b5d7'
down_revision: Union[str, Sequence[str], None] = 'e4b6d8f0a2c5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('strategy_bets', sa.Column('roll', postgresql.JSONB(astext_type=sa.Text()), nullable=True))


def downgrade() -> None:
    op.drop_column('strategy_bets', 'roll')
