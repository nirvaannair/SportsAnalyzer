"""pattern finder: pattern_runs, patterns (remembered across runs) and pattern_findings (history)

Revision ID: f9b1d3e5a7c2
Revises: e7a3c5b9d1f4
Create Date: 2026-12-04 18:00:00

The owner wants the ML models to improve themselves over time by finding patterns in all the
matches (2026-12-04). backend/patterns.py fills these tables after every training run and as
results settle; nothing is filled here.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = 'f9b1d3e5a7c2'
down_revision: Union[str, Sequence[str], None] = 'e7a3c5b9d1f4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'pattern_runs',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('trigger', sa.String(24), nullable=False),
        sa.Column('training_run_id', sa.Integer()),
        sa.Column('model', sa.String(48), nullable=False),
        sa.Column('pid', sa.Integer()),
        sa.Column('summary', JSONB(), nullable=False, server_default='{}'),
        sa.Column('evaluation', JSONB(), nullable=False, server_default='{}'),
        sa.Column('decision', JSONB(), nullable=False, server_default='{}'),
        sa.Column('correctors', JSONB(), nullable=False, server_default='{}'),
        sa.Column('proposals', JSONB(), nullable=False, server_default='[]'),
        sa.Column('message', sa.Text()),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('started_at', sa.DateTime(timezone=True)),
        sa.Column('finished_at', sa.DateTime(timezone=True)),
    )
    op.create_table(
        'patterns',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('key', sa.String(400), nullable=False, unique=True),
        sa.Column('market', sa.String(8), nullable=False),
        sa.Column('selection', sa.String(8), nullable=False),
        sa.Column('labels', JSONB(), nullable=False),
        sa.Column('conditions', JSONB(), nullable=False),
        sa.Column('columns', JSONB(), nullable=False, server_default='[]'),
        sa.Column('text', sa.Text(), nullable=False),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('times_found', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('times_confirmed', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('first_found_run_id', sa.Integer()),
        sa.Column('first_found_at', sa.DateTime(timezone=True)),
        sa.Column('first_confirmed_at', sa.DateTime(timezone=True)),
        sa.Column('last_run_id', sa.Integer()),
        sa.Column('last_seen_at', sa.DateTime(timezone=True)),
        sa.Column('latest', JSONB(), nullable=False, server_default='{}'),
        sa.Column('in_corrector', sa.Boolean(), nullable=False, server_default='false'),
        sa.Column('acted_on', sa.Boolean(), nullable=False, server_default='false'),
        sa.Column('weight', sa.Float()),
    )
    op.create_index('ix_patterns_status', 'patterns', ['status'])
    op.create_table(
        'pattern_findings',
        sa.Column('id', sa.BigInteger(), primary_key=True),
        sa.Column('run_id', sa.Integer(), sa.ForeignKey('pattern_runs.id', ondelete='CASCADE'), nullable=False),
        sa.Column('pattern_id', sa.Integer(), sa.ForeignKey('patterns.id', ondelete='CASCADE'), nullable=False),
        sa.Column('confirmed', sa.Boolean(), nullable=False),
        sa.Column('discovery', JSONB(), nullable=False),
        sa.Column('confirmation', JSONB(), nullable=False, server_default='{}'),
        sa.Column('shift', sa.Float()),
        sa.Column('weight', sa.Float()),
        sa.UniqueConstraint('run_id', 'pattern_id', name='uq_pattern_findings_run_pattern'),
    )
    op.create_index('ix_pattern_findings_pattern', 'pattern_findings', ['pattern_id'])


def downgrade() -> None:
    op.drop_index('ix_pattern_findings_pattern', table_name='pattern_findings')
    op.drop_table('pattern_findings')
    op.drop_index('ix_patterns_status', table_name='patterns')
    op.drop_table('patterns')
    op.drop_table('pattern_runs')
