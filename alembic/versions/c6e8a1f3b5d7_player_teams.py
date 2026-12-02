"""player_teams: each player's current club (rebuilt with the Players page table)

Revision ID: c6e8a1f3b5d7
Revises: b4d2f6a8c1e9
Create Date: 2026-12-02 22:30:00
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'c6e8a1f3b5d7'
down_revision: Union[str, Sequence[str], None] = 'b4d2f6a8c1e9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'player_teams',
        sa.Column('player_id', sa.Integer(), sa.ForeignKey('players.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('team_id', sa.Integer(), sa.ForeignKey('teams.id'), nullable=False),
        sa.Column('league', sa.String(length=8), nullable=True),
        sa.Column('tier', sa.SmallInteger(), nullable=True),
        sa.Column('current', sa.Boolean(), nullable=False),
        sa.Column('source', sa.String(length=32), nullable=True),
        sa.Column('season', sa.String(length=16), nullable=True),
        sa.Column('apps', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('minutes', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('last_played', sa.Date(), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index('ix_player_teams_team', 'player_teams', ['team_id', 'current'])


def downgrade() -> None:
    op.drop_index('ix_player_teams_team', table_name='player_teams')
    op.drop_table('player_teams')
