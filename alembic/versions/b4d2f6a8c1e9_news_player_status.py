"""news_mentions: availability status of a player named in an article (out / doubt / back)

Revision ID: b4d2f6a8c1e9
Revises: a7c3e9f1b4d6
Create Date: 2026-12-02 21:40:00

Players named in news are linked to our players (backend/scraping/news_players.py) with what the
article says about their availability. The match analysis and the news availability features use it.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'b4d2f6a8c1e9'
down_revision: Union[str, Sequence[str], None] = 'a7c3e9f1b4d6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('news_mentions', sa.Column('status', sa.String(length=16), nullable=True))
    op.create_index('ix_news_mentions_player', 'news_mentions', ['player_id', 'article_id'])


def downgrade() -> None:
    op.drop_index('ix_news_mentions_player', table_name='news_mentions')
    op.drop_column('news_mentions', 'status')
