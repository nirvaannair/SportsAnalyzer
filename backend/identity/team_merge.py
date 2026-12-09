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

import json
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
# Each table's key, to record which rows a merge moved (code review D6).
ROW_KEYS: dict[str, str] = {"player_teams": "player_id"}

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
  AND NOT EXISTS (  -- a merge undone from Identity review stays undone
      SELECT 1 FROM team_merges u WHERE u.undone_at IS NOT NULL AND u.drop_id = votes.drop_id
        AND u.keep_id = votes.keep_id)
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


async def merge_team(session: AsyncSession, drop_id: int, keep_id: int, provider: str | None = None,
                     votes: int | None = None) -> dict[str, int]:
    """Move everything of team `drop_id` to `keep_id` (matches, lineups, stats, news, provider mappings),
    then delete `drop_id`. Provider mappings keep their labels, so a re-import of the old name lands on
    `keep_id` too.

    The deleted team's row and the id of every moved row are kept in team_merges (code review D6), so a wrong
    merge can be undone (undo_merge) instead of silently moving a club's history for good."""
    from backend.database.models import TeamMerge

    drop_team = (await session.execute(text("SELECT to_jsonb(t) FROM teams t WHERE id = :drop"),
                                       {"drop": drop_id})).scalar_one()
    keep_name = (await session.execute(text("SELECT name FROM teams WHERE id = :keep"), {"keep": keep_id})).scalar()
    moved: dict[str, int] = {}
    rows: dict[str, list[Any]] = {}
    for table, column in TEAM_COLUMNS:
        key = ROW_KEYS.get(table, "id")
        ids = (await session.execute(text(
            f"UPDATE {table} SET {column} = :keep WHERE {column} = :drop RETURNING {key}"),
            {"keep": keep_id, "drop": drop_id})).scalars().all()
        moved[f"{table}.{column}"] = len(ids)
        rows[f"{table}.{column}"] = list(ids)
    ids = (await session.execute(text(
        "UPDATE provider_entity_mappings SET canonical_id = :keep, updated_at = now() "
        "WHERE entity_type = 'team' AND canonical_id = :drop RETURNING id"),
        {"keep": keep_id, "drop": drop_id})).scalars().all()
    moved["mappings"] = len(ids)
    rows["mappings"] = list(ids)
    await session.execute(text("DELETE FROM teams WHERE id = :drop"), {"drop": drop_id})
    session.add(TeamMerge(drop_id=drop_id, keep_id=keep_id, drop_name=drop_team.get("name"), keep_name=keep_name,
                          provider=provider, votes=votes, drop_team=drop_team, moved=rows))
    await session.flush()
    return moved


async def undo_merge(session: AsyncSession, merge_id: int) -> dict[str, int]:
    """Put a merged team back: the team row is re-created with its old id, every moved row goes back to it, and the
    provider's match mappings to its matches are cleared so they are linked again by the right team. The pair is
    never merged automatically again."""
    from datetime import UTC, datetime

    from backend.database.models import TeamMerge

    merge = await session.get(TeamMerge, merge_id)
    if merge is None or merge.undone_at is not None:
        return {}
    await session.execute(text("INSERT INTO teams SELECT * FROM jsonb_populate_record(NULL::teams, CAST(:row AS jsonb))"),
                          {"row": json.dumps(merge.drop_team)})
    back: dict[str, int] = {}
    for table, column in TEAM_COLUMNS:
        ids = merge.moved.get(f"{table}.{column}") or []
        key = ROW_KEYS.get(table, "id")
        if ids:
            result = await session.execute(text(
                f"UPDATE {table} SET {column} = :drop WHERE {column} = :keep AND {key} = ANY(:ids)"),
                {"drop": merge.drop_id, "keep": merge.keep_id, "ids": ids})
            back[f"{table}.{column}"] = result.rowcount or 0
    if merge.moved.get("mappings"):
        result = await session.execute(text(
            "UPDATE provider_entity_mappings SET canonical_id = :drop, updated_at = now() "
            "WHERE id = ANY(:ids) AND canonical_id = :keep"),
            {"drop": merge.drop_id, "keep": merge.keep_id, "ids": merge.moved["mappings"]})
        back["mappings"] = result.rowcount or 0
    matches = merge.moved.get("matches.home_team_id", []) + merge.moved.get("matches.away_team_id", [])
    back["match_mappings_cleared"] = await clear_match_mappings(session, matches, since=merge.merged_at)
    merge.undone_at = datetime.now(UTC)
    await session.flush()
    return back


async def clear_match_mappings(session: AsyncSession, match_ids: list[int], provider: str | None = None,
                               since: Any = None) -> int:
    """Provider match mappings (not set by hand) to these matches -> unresolved, to be linked again."""
    if not match_ids:
        return 0
    result = await session.execute(text(
        "UPDATE provider_entity_mappings SET canonical_id = NULL, status = 'unresolved', updated_at = now() "
        "WHERE entity_type = 'match' AND canonical_id = ANY(:ids) AND coalesce(method, '') <> 'manual_override' "
        "AND (CAST(:provider AS text) IS NULL OR provider_name = :provider) "
        "AND (CAST(:since AS timestamptz) IS NULL OR updated_at >= :since)"),
        {"ids": list(match_ids), "provider": provider, "since": since})
    return result.rowcount or 0


async def merge_split_teams(session: AsyncSession, provider: str = "api_football") -> dict[str, Any]:
    """Find and merge every split club, then map the provider's fixtures that were waiting for it."""
    from backend.identity.team_resolver import link_fixtures_to_matches

    pairs = await find_split_teams(session, provider)
    for pair in pairs:
        pair["moved"] = await merge_team(session, pair["drop_id"], pair["keep_id"], provider, pair["votes"])
    linked = await link_fixtures_to_matches(session, provider) if pairs else 0
    return {"merged": pairs, "linked": linked}
