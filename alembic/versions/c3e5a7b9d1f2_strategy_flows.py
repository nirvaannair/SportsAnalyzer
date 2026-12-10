"""Flows (owner, 2026-12-11): "slips per day" becomes slips per flow, plus flows per day.

- strategies.max_bets_per_day -> max_slips_per_flow: the most slips one flow (a compounding chain: each win rolls
  onto the next slip) makes before it stops and its winnings are banked.
- strategies.max_flows_per_day: how many new flows a strategy may start a day.
- strategy_bets.flow_step: which slip of its flow a bet is (1 = a new flow), filled in for every bet made so far
  by following chain_from.

Values for the strategies that exist (they made up to N separate slips a day, each a new chain):
- flows per day = 1 for every strategy: the owner's complaint was many separate slips using up the money, and one
  strategy (Compounder) is on Auto with real money. Raise it on the strategy card.
- slips per flow = the old slips per day when it is SLIPS_KEPT_UP_TO or fewer (Compounder's 15 is the owner's own
  example: "should compound the winnings up to 15 times"), else SLIPS_INSTEAD_OF_HIGH: 100 meant "no daily limit",
  not "roll the same money on 100 times".

Revision ID: c3e5a7b9d1f2
Revises: b9d1f3a5c7e9
Create Date: 2026-12-11
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'c3e5a7b9d1f2'
down_revision: Union[str, Sequence[str], None] = 'b9d1f3a5c7e9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SLIPS_KEPT_UP_TO = 15
SLIPS_INSTEAD_OF_HIGH = 5
FLOWS_PER_DAY = 1


def upgrade() -> None:
    op.alter_column('strategies', 'max_bets_per_day', new_column_name='max_slips_per_flow')
    op.add_column('strategies', sa.Column('max_flows_per_day', sa.Integer(), nullable=False,
                                          server_default=str(FLOWS_PER_DAY)))
    op.execute(sa.text("UPDATE strategies SET max_slips_per_flow = :instead WHERE max_slips_per_flow > :kept")
               .bindparams(instead=SLIPS_INSTEAD_OF_HIGH, kept=SLIPS_KEPT_UP_TO))
    op.add_column('strategy_bets', sa.Column('flow_step', sa.Integer(), nullable=False, server_default='1'))
    op.execute("""
        WITH RECURSIVE flow AS (
            SELECT id, 1 AS step FROM strategy_bets WHERE chain_from IS NULL
            UNION ALL
            SELECT b.id, flow.step + 1 FROM strategy_bets b JOIN flow ON b.chain_from = flow.id
        )
        UPDATE strategy_bets SET flow_step = flow.step FROM flow WHERE strategy_bets.id = flow.id
    """)


def downgrade() -> None:
    op.drop_column('strategy_bets', 'flow_step')
    op.drop_column('strategies', 'max_flows_per_day')
    op.alter_column('strategies', 'max_slips_per_flow', new_column_name='max_bets_per_day')
