"""API-Football league-season and club data (everything the Pro plan offers)

Revision ID: a7c9e1b3d5f7
Revises: c8e0a2b4d6f8, d1e3f5a7b9c2
Create Date: 2026-12-08 22:00:00

Tables for the API-Football answers the collector now asks for (backend/collector/af_season_data.py): clubs and
venues, team season statistics, standings, player season stats, top scorers / assists / cards, coaches and their
spells, and trophies. Also merges the two heads (settlement self-healing and log events).
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = 'a7c9e1b3d5f7'
down_revision: Union[str, Sequence[str], None] = ('c8e0a2b4d6f8', 'd1e3f5a7b9c2')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _updated_at() -> sa.Column:
    return sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False)


def upgrade() -> None:
    op.create_table(
        'af_venues',
        sa.Column('af_venue_id', sa.Integer(), primary_key=True),
        sa.Column('name', sa.String(160)), sa.Column('address', sa.String(240)), sa.Column('city', sa.String(120)),
        sa.Column('capacity', sa.Integer()), sa.Column('surface', sa.String(40)), _updated_at())
    op.create_table(
        'af_teams',
        sa.Column('af_team_id', sa.Integer(), primary_key=True),
        sa.Column('name', sa.String(160), nullable=False), sa.Column('code', sa.String(8)),
        sa.Column('country', sa.String(80)), sa.Column('founded', sa.SmallInteger()),
        sa.Column('national', sa.Boolean()), sa.Column('af_venue_id', sa.Integer()), _updated_at())
    op.create_table(
        'af_team_seasons',
        sa.Column('id', sa.BigInteger(), primary_key=True),
        sa.Column('af_league_id', sa.Integer(), nullable=False), sa.Column('season', sa.SmallInteger(), nullable=False),
        sa.Column('af_team_id', sa.Integer(), nullable=False), sa.Column('form', sa.Text()),
        sa.Column('stats', postgresql.JSONB(), server_default='{}', nullable=False), _updated_at(),
        sa.UniqueConstraint('af_league_id', 'season', 'af_team_id', name='uq_af_team_seasons'))
    op.create_table(
        'af_standings',
        sa.Column('id', sa.BigInteger(), primary_key=True),
        sa.Column('af_league_id', sa.Integer(), nullable=False), sa.Column('season', sa.SmallInteger(), nullable=False),
        sa.Column('group_name', sa.String(160), server_default='', nullable=False),
        sa.Column('af_team_id', sa.Integer(), nullable=False),
        *[sa.Column(c, sa.SmallInteger()) for c in ('rank', 'points', 'played', 'won', 'drawn', 'lost', 'goals_for',
                                                   'goals_against', 'goal_diff')],
        sa.Column('form', sa.String(40)), sa.Column('description', sa.String(240)),
        sa.Column('home', postgresql.JSONB(), server_default='{}', nullable=False),
        sa.Column('away', postgresql.JSONB(), server_default='{}', nullable=False),
        sa.Column('provider_updated_at', sa.DateTime(timezone=True)), _updated_at(),
        sa.UniqueConstraint('af_league_id', 'season', 'group_name', 'af_team_id', name='uq_af_standings'))
    op.create_table(
        'af_player_seasons',
        sa.Column('id', sa.BigInteger(), primary_key=True),
        sa.Column('af_player_id', sa.Integer(), nullable=False), sa.Column('af_team_id', sa.Integer(), nullable=False),
        sa.Column('af_league_id', sa.Integer(), nullable=False), sa.Column('season', sa.SmallInteger(), nullable=False),
        sa.Column('player_name', sa.String(120), nullable=False), sa.Column('birth_date', sa.Date()),
        sa.Column('nationality', sa.String(80)), sa.Column('height_cm', sa.SmallInteger()),
        sa.Column('weight_kg', sa.SmallInteger()), sa.Column('position', sa.String(20)),
        sa.Column('appearances', sa.SmallInteger()), sa.Column('lineups', sa.SmallInteger()),
        sa.Column('minutes', sa.Integer()), sa.Column('rating', sa.Float()),
        sa.Column('stats', postgresql.JSONB(), server_default='{}', nullable=False), _updated_at(),
        sa.UniqueConstraint('af_player_id', 'af_team_id', 'af_league_id', 'season', name='uq_af_player_seasons'))
    op.create_index('ix_af_player_seasons_league_season', 'af_player_seasons', ['af_league_id', 'season'])
    op.create_table(
        'af_season_leaders',
        sa.Column('id', sa.BigInteger(), primary_key=True),
        sa.Column('af_league_id', sa.Integer(), nullable=False), sa.Column('season', sa.SmallInteger(), nullable=False),
        sa.Column('list_name', sa.String(40), nullable=False), sa.Column('rank', sa.SmallInteger(), nullable=False),
        sa.Column('af_player_id', sa.Integer(), nullable=False), sa.Column('af_team_id', sa.Integer()),
        sa.Column('player_name', sa.String(120), nullable=False), sa.Column('value', sa.Float()),
        sa.UniqueConstraint('af_league_id', 'season', 'list_name', 'rank', name='uq_af_season_leaders'))
    op.create_table(
        'af_coaches',
        sa.Column('af_coach_id', sa.Integer(), primary_key=True),
        sa.Column('name', sa.String(120), nullable=False), sa.Column('birth_date', sa.Date()),
        sa.Column('nationality', sa.String(80)), sa.Column('af_team_id', sa.Integer()), _updated_at())
    op.create_table(
        'af_coach_spells',
        sa.Column('id', sa.BigInteger(), primary_key=True),
        sa.Column('af_coach_id', sa.Integer(), nullable=False), sa.Column('af_team_id', sa.Integer(), nullable=False),
        sa.Column('team_name', sa.String(160)), sa.Column('start_date', sa.Date(), nullable=False),
        sa.Column('end_date', sa.Date()),
        sa.UniqueConstraint('af_coach_id', 'af_team_id', 'start_date', name='uq_af_coach_spells'))
    op.create_index('ix_af_coach_spells_team', 'af_coach_spells', ['af_team_id', 'start_date'])
    op.create_table(
        'af_trophies',
        sa.Column('id', sa.BigInteger(), primary_key=True),
        sa.Column('entity', sa.String(8), nullable=False), sa.Column('af_entity_id', sa.Integer(), nullable=False),
        sa.Column('league', sa.String(160), nullable=False),
        sa.Column('country', sa.String(80), server_default='', nullable=False),
        sa.Column('season', sa.String(20), server_default='', nullable=False),
        sa.Column('place', sa.String(40), server_default='', nullable=False),
        sa.UniqueConstraint('entity', 'af_entity_id', 'league', 'country', 'season', 'place', name='uq_af_trophies'))


def downgrade() -> None:
    for table in ('af_trophies', 'af_coach_spells', 'af_coaches', 'af_season_leaders', 'af_player_seasons',
                  'af_standings', 'af_team_seasons', 'af_teams', 'af_venues'):
        op.drop_table(table)
