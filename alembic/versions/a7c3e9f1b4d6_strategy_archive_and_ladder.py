"""strategies: archived flag, starting bet for the compounding ladder; tidy the starter set

Revision ID: a7c3e9f1b4d6
Revises: e5a9c3d7f1b2
Create Date: 2026-11-29 18:30:00

The owner asked for proper strategies plus a single compounder (2026-11-29). Old experiments are
archived (hidden, their bets kept), the rest renamed to what they are. Every strategy can bet
singles or multis.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'a7c3e9f1b4d6'
down_revision: Union[str, Sequence[str], None] = 'e5a9c3d7f1b2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

RENAMES = {
    "Steady (flat 2%)": "Value singles",
    "Kelly quarter": "Kelly value",
    "Value outsiders (20-50%)": "Underdog value",
    "Compounder (flat 2%, reinvest 100%)": "Compounder",
}
ARCHIVE = ("Treble (3-leg multi)", "5x multi compounding (₹5, real-ready)", "5x multi compounding (paper twin)",
           "5x multi, compounding")


def upgrade() -> None:
    op.add_column('strategies', sa.Column('archived', sa.Boolean(), nullable=False, server_default='false'))
    op.add_column('strategies', sa.Column('starting_bet', sa.Float(), nullable=True))
    bind = op.get_bind()
    for old, new in RENAMES.items():
        bind.execute(sa.text("UPDATE strategies SET name = :new WHERE name = :old"), {"old": old, "new": new})
    bind.execute(sa.text("UPDATE strategies SET archived = true, enabled = false WHERE name = ANY(:names)"),
                 {"names": list(ARCHIVE)})
    # The Compounder becomes a real ladder: starting bet, reinvest % of each win, back to the start on a loss.
    bind.execute(sa.text("UPDATE strategies SET kind = 'compound', starting_bet = 1, bet_style = 'multi', "
                         "target_odds = COALESCE(target_odds, 5) WHERE name = 'Compounder'"))


def downgrade() -> None:
    bind = op.get_bind()
    bind.execute(sa.text("UPDATE strategies SET kind = 'flat' WHERE kind = 'compound'"))
    for old, new in RENAMES.items():
        bind.execute(sa.text("UPDATE strategies SET name = :old WHERE name = :new"), {"old": old, "new": new})
    op.drop_column('strategies', 'starting_bet')
    op.drop_column('strategies', 'archived')
