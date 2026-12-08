"""TheSportsDB's key no longer stored in collector request paths

Revision ID: b5d7f9a1c3e6
Revises: a4c6e8f0b2d4
Create Date: 2026-12-08 18:30:00

Code review 2026-12-06, S7: TheSportsDB takes its key as the first part of the path, and the planner put it in
the stored endpoint (`<key>/lookup_all_teams.php`), so a key set in .env ended up in collector_tasks and
raw_provider_observations. The key is now added only when the request is sent; this strips it from stored rows.
A task that exists under two keys keeps one row (the one done most recently).
"""
from typing import Sequence, Union

from alembic import op

revision: str = 'b5d7f9a1c3e6'
down_revision: Union[str, Sequence[str], None] = 'a4c6e8f0b2d4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        DELETE FROM collector_tasks t USING collector_tasks k
        WHERE t.provider = 'thesportsdb' AND k.provider = 'thesportsdb' AND t.id <> k.id
          AND split_part(t.endpoint, '/', 2) = split_part(k.endpoint, '/', 2) AND t.params = k.params
          AND position('/' IN t.endpoint) > 0
          AND (coalesce(t.done_at, t.created_at), t.id) < (coalesce(k.done_at, k.created_at), k.id)""")
    op.execute("""
        UPDATE collector_tasks SET endpoint = substring(endpoint FROM position('/' IN endpoint) + 1)
        WHERE provider = 'thesportsdb' AND position('/' IN endpoint) > 0""")
    op.execute("""
        UPDATE raw_provider_observations SET endpoint = substring(endpoint FROM position('/' IN endpoint) + 1)
        WHERE provider_name = 'thesportsdb' AND position('/' IN endpoint) > 0""")


def downgrade() -> None:
    pass  # the key is never written back
