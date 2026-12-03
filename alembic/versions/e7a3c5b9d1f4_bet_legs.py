"""bet_legs: every selection of every bet with its own result; Stake's slip result on strategy bets

Revision ID: e7a3c5b9d1f4
Revises: d8f2b4c6e0a1
Create Date: 2026-12-03 12:00:00

The owner wants every individual match we win or lose detected and used by the ML system
(2026-12-03, after the first real multi lost). Rows are filled by backend/bet_results.py at the
next automation cycle (it backfills every existing bet), so this migration only makes the tables.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'e7a3c5b9d1f4'
down_revision: Union[str, Sequence[str], None] = 'd8f2b4c6e0a1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('strategy_bets', sa.Column('stake_result', sa.String(16), nullable=True))
    op.add_column('strategy_bets', sa.Column('stake_payout', sa.Float(), nullable=True))
    op.add_column('strategy_bets', sa.Column('mismatch', sa.Boolean(), nullable=False, server_default='false'))
    op.create_table(
        'bet_legs',
        sa.Column('id', sa.BigInteger(), primary_key=True),
        sa.Column('strategy_bet_id', sa.Integer(), sa.ForeignKey('strategy_bets.id', ondelete='CASCADE')),
        sa.Column('stake_order_id', sa.Integer(), sa.ForeignKey('stake_orders.id', ondelete='SET NULL')),
        sa.Column('stake_bet_id', sa.String(128)),
        sa.Column('leg_index', sa.SmallInteger(), nullable=False),
        sa.Column('legs_total', sa.SmallInteger(), nullable=False),
        sa.Column('mode', sa.String(16), nullable=False),
        sa.Column('strategy_id', sa.Integer()),
        sa.Column('model', sa.String(48)),
        sa.Column('match_id', sa.Integer(), sa.ForeignKey('matches.id', ondelete='SET NULL')),
        sa.Column('league', sa.String(16)),
        sa.Column('market', sa.String(16)),
        sa.Column('selection', sa.String(16)),
        sa.Column('outcome_id', sa.String(128)),
        sa.Column('label', sa.String(300), nullable=False),
        sa.Column('p_model', sa.Float()),
        sa.Column('p_used', sa.Float()),
        sa.Column('price', sa.Float()),
        sa.Column('price_source', sa.String(32)),
        sa.Column('slip_status', sa.String(16)),
        sa.Column('status', sa.String(8), nullable=False, server_default='open'),
        sa.Column('our_result', sa.String(8)),
        sa.Column('stake_result', sa.String(8)),
        sa.Column('stake_status', sa.String(32)),
        sa.Column('mismatch', sa.Boolean(), nullable=False, server_default='false'),
        sa.Column('home_goals', sa.SmallInteger()),
        sa.Column('away_goals', sa.SmallInteger()),
        sa.Column('kickoff_at', sa.DateTime(timezone=True)),
        sa.Column('decided_at', sa.DateTime(timezone=True)),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint('strategy_bet_id', 'leg_index', name='uq_bet_legs_strategy_bet'),
        sa.UniqueConstraint('stake_order_id', 'leg_index', name='uq_bet_legs_stake_order'),
    )
    op.create_index('ix_bet_legs_status', 'bet_legs', ['status'])
    op.create_index('ix_bet_legs_match', 'bet_legs', ['match_id'])


def downgrade() -> None:
    op.drop_index('ix_bet_legs_match', table_name='bet_legs')
    op.drop_index('ix_bet_legs_status', table_name='bet_legs')
    op.drop_table('bet_legs')
    op.drop_column('strategy_bets', 'mismatch')
    op.drop_column('strategy_bets', 'stake_payout')
    op.drop_column('strategy_bets', 'stake_result')
