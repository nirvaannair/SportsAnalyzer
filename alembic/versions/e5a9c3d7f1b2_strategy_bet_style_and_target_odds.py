"""strategy bet style (singles / multi) and target odds

Revision ID: e5a9c3d7f1b2
Revises: d2f5a8c1e3b7
Create Date: 2026-11-29 12:00:00

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'e5a9c3d7f1b2'
down_revision: Union[str, Sequence[str], None] = 'd2f5a8c1e3b7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('strategies', sa.Column('bet_style', sa.String(length=16), nullable=False, server_default='singles'))
    op.add_column('strategies', sa.Column('target_odds', sa.Float(), nullable=True))
    # Multis used to be a stake "kind"; now the kind is only how stakes are sized.
    op.execute("UPDATE strategies SET bet_style = 'multi', kind = 'flat' WHERE kind = 'multi'")


def downgrade() -> None:
    op.execute("UPDATE strategies SET kind = 'multi' WHERE bet_style = 'multi'")
    op.drop_column('strategies', 'target_odds')
    op.drop_column('strategies', 'bet_style')
