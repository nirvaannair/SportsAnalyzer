"""One club split into two teams of ours, found and merged with a provider's fixtures as evidence.

football-data.co.uk has no team IDs, only names, and it sometimes renames a club between seasons
("Leonesa" in 2017/18, "Cultural Leonesa" from 2025/26): our importer then creates a second team, its
history is cut in two (Elo, form, player features) and the provider's fixtures from the old seasons
can't be mapped to our matches.

A provider with real team IDs (API-Football) settles it. Its unmapped finished fixtures are compared with
our matches on the same day: if the opponent is the same team of ours, the score is identical, and our
match lists team D where the provider's team is mapped to our team K, that is one vote for "D is K".
D is merged into K when there are enough votes (identity.split_min_matches), D has no mapping of its
own from that provider (the provider would know it as a separate club), and D and K never played in
the same competition season (two clubs in one league at once can't be one club).
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.settings import cfg

# Every column that holds one of our team ids (tables with a foreign key to teams).
TEAM_COLUMNS: tuple[tuple[str, str], ...] = (
    ("matches", "home_team_id"), ("matches", "away_team_id"), ("match_events", "team_id"),
    ("match_players", "team_id"), ("team_match_stats", "team_id"), ("news_mentions", "team_id"),
    ("player_teams", "team_id"),
)

_EVIDENCE = """
WITH tm AS (
    SELECT provider_entity_id AS af, canonical_id FROM provider_entity_mappings
    WHERE provider_name = :provider AND entity_type = 'team' AND status = 'active' AND canonical_id IS NOT NULL),
fx AS (
    SELECT (context->>'date')::date AS d, context->>'home_id' AS h, context->>'away_id' AS a,
           (context->>'home_goals')::int AS hg, (context->>'away_goals')::int AS ag
    FROM provider_entity_mappings
    WHERE provider_name = :provider AND entity_type = 'match' AND canonical_id IS NULL
      AND context->>'home_goals' IS NOT NULL AND context->>'away_goals' IS NOT NULL),
votes AS (
    SELECT m.home_team_id AS drop_id, th.canonical_id AS keep_id
    FROM fx JOIN tm th ON th.af = fx.h JOIN tm ta ON ta.af = fx.a
    JOIN matches m ON m.away_team_id = ta.canonical_id AND m.home_team_id <> th.canonical_id
     AND m.match_date BETWEEN fx.d - 1 AND fx.d + 1 AND m.home_goals = fx.hg AND m.away_goals = fx.ag
    UNION ALL
    SELECT m.away_team_id, ta.canonical_id
    FROM fx JOIN tm th ON th.af = fx.h JOIN tm ta ON ta.af = fx.a
    JOIN matches m ON m.home_team_id = th.canonical_id AND m.away_team_id <> ta.canonical_id
     AND m.match_date BETWEEN fx.d - 1 AND fx.d + 1 AND m.home_goals = fx.hg AND m.away_goals = fx.ag)
SELECT drop_id, keep_id, count(*) AS votes FROM votes
WHERE NOT EXISTS (SELECT 1 FROM tm WHERE tm.canonical_id = votes.drop_id)
  AND NOT EXISTS (
      SELECT 1 FROM matches a JOIN matches b ON a.season_id = b.season_id
      WHERE votes.drop_id IN (a.home_team_id, a.away_team_id) AND votes.keep_id IN (b.home_team_id, b.away_team_id))
GROUP BY drop_id, keep_id HAVING count(*) >= :min_votes
ORDER BY votes DESC
"""


async def find_split_teams(session: AsyncSession, provider: str = "api_football") -> list[dict[str, Any]]:
    """Pairs (drop_id, keep_id, votes): our team `drop_id` is the provider's club mapped to `keep_id`."""
    rows = (await session.execute(text(_EVIDENCE), {
        "provider": provider, "min_votes": cfg("identity.split_min_matches")})).all()
    seen: set[int] = set()
    pairs = []
    for drop_id, keep_id, votes in rows:
        if drop_id in seen:  # one verdict per team: the best-supported one
            continue
        seen.add(drop_id)
        pairs.append({"drop_id": int(drop_id), "keep_id": int(keep_id), "votes": int(votes)})
    return pairs


async def merge_team(session: AsyncSession, drop_id: int, keep_id: int) -> dict[str, int]:
    """Move everything of team `drop_id` to `keep_id` (matches, lineups, stats, news, provider mappings),
    then delete `drop_id`. Provider mappings keep their labels, so a re-import of the old name lands on
    `keep_id` too."""
    moved: dict[str, int] = {}
    for table, column in TEAM_COLUMNS:
        result = await session.execute(text(f"UPDATE {table} SET {column} = :keep WHERE {column} = :drop"),
                                       {"keep": keep_id, "drop": drop_id})
        moved[f"{table}.{column}"] = result.rowcount or 0
    result = await session.execute(text(
        "UPDATE provider_entity_mappings SET canonical_id = :keep, updated_at = now() "
        "WHERE entity_type = 'team' AND canonical_id = :drop"), {"keep": keep_id, "drop": drop_id})
    moved["mappings"] = result.rowcount or 0
    await session.execute(text("DELETE FROM teams WHERE id = :drop"), {"drop": drop_id})
    await session.flush()
    return moved


async def merge_split_teams(session: AsyncSession, provider: str = "api_football") -> dict[str, Any]:
    """Find and merge every split club, then map the provider's fixtures that were waiting for it."""
    from backend.identity.team_resolver import link_fixtures_to_matches

    pairs = await find_split_teams(session, provider)
    for pair in pairs:
        pair["moved"] = await merge_team(session, pair["drop_id"], pair["keep_id"])
    linked = await link_fixtures_to_matches(session, provider) if pairs else 0
    return {"merged": pairs, "linked": linked}
