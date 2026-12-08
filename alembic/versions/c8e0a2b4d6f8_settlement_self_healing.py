"""Settlement and self-healing (code review phase 4)

Revision ID: c8e0a2b4d6f8
Revises: b5d7f9a1c3e6
Create Date: 2026-12-08 20:00:00

Code review 2026-12-06:
* D1: collector_tasks.retry_at, the back-off after a network error, 429 or 5xx, and when a failed task is queued
  again (they used to fail for good after three tries and wait for the dashboard button).
* L9: bet_legs.p_untempered, the model's chance before the forward-test temperature: what the pick correction is
  fitted on.
* L11: at most one live run per model (the training process and the loop's refresh used to race). Older duplicates
  are deleted first; the newest live run of each model stays.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'c8e0a2b4d6f8'
down_revision: Union[str, Sequence[str], None] = 'b5d7f9a1c3e6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('collector_tasks', sa.Column('retry_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('bet_legs', sa.Column('p_untempered', sa.Float(), nullable=True))
    op.execute("""
        DELETE FROM model_runs r USING model_runs k
        WHERE r.kind = 'live' AND k.kind = 'live' AND r.model = k.model AND r.id < k.id""")
    op.create_index('uq_model_runs_live', 'model_runs', ['model'], unique=True,
                    postgresql_where=sa.text("kind = 'live'"))


def downgrade() -> None:
    op.drop_index('uq_model_runs_live', table_name='model_runs', postgresql_where=sa.text("kind = 'live'"))
    op.drop_column('bet_legs', 'p_untempered')
    op.drop_column('collector_tasks', 'retry_at')
