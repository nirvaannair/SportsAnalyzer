"""Code review phase 6: team merge audit (D6), raw-store duplicates (D8).

- team_merges: every automatic team merge, with the deleted team's row and the ids of every row it moved, so
  a wrong merge can be undone from Identity review.
- raw_provider_observations.confirmed_at: the last time the same answer came back. An identical answer is no
  longer stored again (about 15 MB a day); this column says it is still current.
- An index on (provider, endpoint, request parameters, received_at) for finding the newest copy of a request.

Revision ID: b9d1f3a5c7e9
Revises: a7c9e1b3d5f7
Create Date: 2026-12-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = 'b9d1f3a5c7e9'
down_revision: Union[str, Sequence[str], None] = 'a7c9e1b3d5f7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'team_merges',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('drop_id', sa.Integer(), nullable=False),
        sa.Column('keep_id', sa.Integer(), nullable=False),
        sa.Column('drop_name', sa.String(length=200), nullable=True),
        sa.Column('keep_name', sa.String(length=200), nullable=True),
        sa.Column('provider', sa.String(length=64), nullable=True),
        sa.Column('votes', sa.Integer(), nullable=True),
        sa.Column('drop_team', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('moved', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('merged_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('undone_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index('ix_team_merges_pair', 'team_merges', ['drop_id', 'keep_id'])
    op.add_column('raw_provider_observations', sa.Column('confirmed_at', sa.DateTime(timezone=True), nullable=True))
    op.create_index('ix_raw_provider_observations_request', 'raw_provider_observations',
                    ['provider_name', 'endpoint', 'request_parameters', 'received_at'])


def downgrade() -> None:
    op.drop_index('ix_raw_provider_observations_request', table_name='raw_provider_observations')
    op.drop_column('raw_provider_observations', 'confirmed_at')
    op.drop_index('ix_team_merges_pair', table_name='team_merges')
    op.drop_table('team_merges')
