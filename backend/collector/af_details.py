"""API-Football match details (Pro plan): one /fixtures?ids=a-b-c answer covers up to 20 finished matches.

Each match in the answer carries team stats (incl. expected goals), every player's stats and rating,
lineups and events. This module turns them into:
  * team stats on our match (team_match_stats, af_* names), the same way the free plan's
    /fixtures/statistics answers were stored (engine.store_fixture_statistics);
  * one af_player_matches row per player per match (minutes, rating, shots, passes, duels...).
It also reads API-Football's current-season fixture lists for final scores (results source "api-football").

The raw answers stay untouched in raw_provider_observations; reparse_stored() rebuilds everything from
them (e.g. after a parser change). Nothing here reads or stores odds.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.settings import cfg
from backend.database.models import AfPlayerMatch, ProviderEntityMapping, RawProviderObservation


def _number(value: Any) -> float | None:
    """API-Football numbers come as ints, floats, numeric strings ("7.5", "85") or "85%"."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip().rstrip("%")
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def player_rows(item: dict[str, Any]) -> list[dict[str, Any]]:
    """af_player_matches rows for one match of a details answer (players who were in the squad)."""
    fixture = item.get("fixture") or {}
    fixture_id, kickoff = fixture.get("id"), str(fixture.get("date") or "")
    try:
        day = date.fromisoformat(kickoff[:10])
    except ValueError:
        return []
    starters = {int(p["player"]["id"]) for lineup in item.get("lineups") or []
                for p in lineup.get("startXI") or [] if (p.get("player") or {}).get("id")}
    rows = []
    for block in item.get("players") or []:
        team_id = (block.get("team") or {}).get("id")
        for entry in block.get("players") or []:
            player = entry.get("player") or {}
            if not fixture_id or not team_id or not player.get("id"):
                continue
            stats = (entry.get("statistics") or [{}])[0] or {}
            games = stats.get("games") or {}
            flat: dict[str, float] = {}
            for group, values in stats.items():
                if group == "games" or not isinstance(values, dict):
                    continue
                for key, value in values.items():
                    number = _number(value)
                    if number is not None:
                        flat[f"{group}_{key}"] = number
            minutes = _number(games.get("minutes"))
            started = int(player["id"]) in starters if starters else games.get("substitute") is False
            rows.append({
                "af_fixture_id": int(fixture_id), "af_team_id": int(team_id), "af_player_id": int(player["id"]),
                "player_name": str(player.get("name") or "")[:120], "match_date": day,
                "position": (games.get("position") or None), "started": bool(started),
                "minutes": int(minutes) if minutes is not None else None,
                "rating": _number(games.get("rating")), "stats": flat,
            })
    return rows


async def store_players(session: AsyncSession, rows: list[dict[str, Any]]) -> int:
    if not rows:
        return 0
    batch = cfg("collector.insert_batch") // len(rows[0])
    for start in range(0, len(rows), batch):
        statement = insert(AfPlayerMatch).values(rows[start:start + batch])
        await session.execute(statement.on_conflict_do_update(
            constraint="uq_af_player_matches",
            set_={c: statement.excluded[c] for c in ("af_team_id", "player_name", "match_date", "position",
                                                     "started", "minutes", "rating", "stats")}))
    return len(rows)


async def store_details(session: AsyncSession, payload: Any) -> dict[str, int]:
    """Team stats (with xG) on our matches and player rows, from one details answer."""
    from backend.collector.engine import store_fixture_statistics

    counts = {"matches": 0, "team_stats": 0, "players": 0}
    items = payload.get("response") if isinstance(payload, dict) else None
    for item in items or []:
        fixture_id = (item.get("fixture") or {}).get("id")
        if not fixture_id:
            continue
        counts["matches"] += 1
        if item.get("statistics"):
            counts["team_stats"] += await store_fixture_statistics(session, int(fixture_id),
                                                                   {"response": item["statistics"]})
        counts["players"] += await store_players(session, player_rows(item))
    return counts


async def reparse_stored(session: AsyncSession) -> dict[str, int]:
    """Rebuild team stats and player rows from every stored details answer, plus the free plan's
    per-fixture answers (fixtures/statistics, fixtures/players), oldest first so newer data wins."""
    from backend.collector.engine import store_fixture_statistics

    counts = {"details": 0, "statistics": 0, "players": 0}
    ids = (await session.execute(
        select(RawProviderObservation.id, RawProviderObservation.endpoint)
        .where(RawProviderObservation.provider_name == "api_football",
               RawProviderObservation.endpoint.in_(("fixtures", "fixtures/statistics", "fixtures/players")),
               RawProviderObservation.status.in_(("stored", "success")))
        .order_by(RawProviderObservation.received_at))).all()
    for raw_id, endpoint in ids:
        row = await session.get(RawProviderObservation, raw_id)
        params = row.request_parameters or {}
        if endpoint == "fixtures" and "ids" in params:
            await store_details(session, row.payload)
            counts["details"] += 1
        elif endpoint == "fixtures/statistics" and "fixture" in params:
            await store_fixture_statistics(session, int(params["fixture"]), row.payload)
            counts["statistics"] += 1
        elif endpoint == "fixtures/players" and "fixture" in params:
            # The free plan's per-fixture answer has the same "players" blocks; the date comes from the list.
            kickoff = (await session.execute(text(
                "SELECT context->>'date' FROM provider_entity_mappings WHERE provider_name = 'api_football' "
                "AND entity_type = 'match' AND provider_entity_id = :id"), {"id": str(params["fixture"])})).scalar()
            if kickoff:
                item = {"fixture": {"id": int(params["fixture"]), "date": kickoff},
                        "players": (row.payload or {}).get("response") or []}
                await store_players(session, player_rows(item))
                counts["players"] += 1
        session.expunge(row)
    await session.flush()
    return counts


async def apply_results(session: AsyncSession, today: date | None = None) -> dict[str, int]:
    """Final scores from the newest API-Football fixture list per league and season (refreshed hourly for
    the current season) -> our matches, through the fixture mappings. Only fills missing scores."""
    from backend.results import apply_result

    today = today or datetime.now(UTC).date()
    since = (today - timedelta(days=cfg("results.days_back"))).isoformat()
    finished = list(cfg("collector.providers.api_football.statuses_finished"))
    rows = (await session.execute(text("""
        WITH newest AS (
            SELECT DISTINCT ON (request_parameters) payload FROM raw_provider_observations
            WHERE provider_name = 'api_football' AND endpoint = 'fixtures' AND request_parameters ? 'league'
              AND status IN ('stored', 'success')
            ORDER BY request_parameters, received_at DESC)
        SELECT item->'fixture'->>'id', (item->'goals'->>'home')::int, (item->'goals'->>'away')::int
        FROM newest, jsonb_array_elements(COALESCE(payload->'response', '[]'::jsonb)) item
        WHERE item->'fixture'->'status'->>'short' = ANY(:finished) AND item->'fixture'->>'date' >= :since
    """), {"finished": finished, "since": since})).all()
    if not rows:
        return {}
    matches = dict((await session.execute(
        select(ProviderEntityMapping.provider_entity_id, ProviderEntityMapping.canonical_id).where(
            ProviderEntityMapping.provider_name == "api_football", ProviderEntityMapping.entity_type == "match",
            ProviderEntityMapping.provider_entity_id.in_([r[0] for r in rows]),
            ProviderEntityMapping.canonical_id.is_not(None)))).all())
    counts: dict[str, int] = {}
    for fixture_id, home_goals, away_goals in rows:
        match_id = matches.get(fixture_id)
        if match_id is None or home_goals is None or away_goals is None:
            outcome = "no_match" if match_id is None else "no_score"
        else:
            outcome = await apply_result(session, int(match_id), home_goals, away_goals, "api-football")
        counts[outcome] = counts.get(outcome, 0) + 1
    await session.flush()
    return counts
