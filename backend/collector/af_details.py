"""API-Football match details (Pro plan): one /fixtures?ids=a-b-c answer covers up to 20 finished matches.

Each match in the answer carries team stats (incl. expected goals), every player's stats and rating,
lineups and events. This module turns them into:
  * team stats on our match (team_match_stats, af_* names), the same way the free plan's
    /fixtures/statistics answers were stored (engine.store_fixture_statistics);
  * one af_player_matches row per player per match (minutes, rating, shots, passes, duels...).
It also reads API-Football's current-season fixture lists for final scores (results source "api-football")
and for moved kick-off times of upcoming matches (apply_kickoffs).

The raw answers stay untouched in raw_provider_observations; reparse_stored() rebuilds everything from
them (e.g. after a parser change). Nothing here reads or stores odds.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.settings import cfg
from backend.database.models import (
    AfPlayerMatch,
    Competition,
    Match,
    ProviderEntityMapping,
    RawProviderObservation,
)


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
    """af_player_matches rows for one match of a details answer (players who were in the squad).

    API-Football sometimes lists a player twice in one match (e.g. Serie B, 2026-11-24): one row per player is
    kept, the one with the most minutes, since one insert can't write the same (match, player) twice."""
    fixture = item.get("fixture") or {}
    fixture_id, kickoff = fixture.get("id"), str(fixture.get("date") or "")
    try:
        day = date.fromisoformat(kickoff[:10])
    except ValueError:
        return []
    starters = {int(p["player"]["id"]) for lineup in item.get("lineups") or []
                for p in lineup.get("startXI") or [] if (p.get("player") or {}).get("id")}
    rows: dict[int, dict[str, Any]] = {}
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
            row = {
                "af_fixture_id": int(fixture_id), "af_team_id": int(team_id), "af_player_id": int(player["id"]),
                "player_name": str(player.get("name") or "")[:120], "match_date": day,
                "position": (games.get("position") or None), "started": bool(started),
                "minutes": int(minutes) if minutes is not None else None,
                "rating": _number(games.get("rating")), "stats": flat,
            }
            seen = rows.get(row["af_player_id"])
            if seen is None or (row["minutes"] or 0) > (seen["minutes"] or 0):
                rows[row["af_player_id"]] = row
    return list(rows.values())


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
    the current season) -> our matches, through the fixture mappings. Only fills missing scores.

    The 90-minute score (`score.fulltime`), not `goals`: after extra time `goals` holds the score after 120 minutes,
    and every market here is settled on 90 minutes (code review L11)."""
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
        SELECT item->'fixture'->>'id',
               COALESCE((item->'score'->'fulltime'->>'home')::int,
                        CASE WHEN item->'fixture'->'status'->>'short' = ANY(:regular)
                             THEN (item->'goals'->>'home')::int END),
               COALESCE((item->'score'->'fulltime'->>'away')::int,
                        CASE WHEN item->'fixture'->'status'->>'short' = ANY(:regular)
                             THEN (item->'goals'->>'away')::int END)
        FROM newest, jsonb_array_elements(COALESCE(payload->'response', '[]'::jsonb)) item
        WHERE item->'fixture'->'status'->>'short' = ANY(:finished) AND item->'fixture'->>'date' >= :since
    """), {"finished": finished, "since": since,
           "regular": list(cfg("collector.providers.api_football.statuses_regular_time"))})).all()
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


async def apply_statuses(session: AsyncSession, today: date | None = None) -> dict[str, int]:
    """Cancelled, abandoned, awarded and postponed fixtures in the newest API-Football lists -> their match's status
    (backend/settlement.py, code review L3: these statuses sat in the stored answers and were never read)."""
    from backend.settlement import apply_status

    today = today or datetime.now(UTC).date()
    since = (today - timedelta(days=cfg("results.days_back"))).isoformat()
    words = [*cfg("results.void_statuses").get("api_football", []),
             *cfg("results.postponed_statuses").get("api_football", [])]
    rows = (await session.execute(text("""
        WITH newest AS (
            SELECT DISTINCT ON (request_parameters) payload FROM raw_provider_observations
            WHERE provider_name = 'api_football' AND endpoint = 'fixtures' AND request_parameters ? 'league'
              AND status IN ('stored', 'success')
            ORDER BY request_parameters, received_at DESC)
        SELECT m.canonical_id, item->'fixture'->'status'->>'short'
        FROM newest, jsonb_array_elements(COALESCE(payload->'response', '[]'::jsonb)) item
        JOIN provider_entity_mappings m ON m.provider_name = 'api_football' AND m.entity_type = 'match'
         AND m.provider_entity_id = item->'fixture'->>'id' AND m.canonical_id IS NOT NULL
        WHERE item->'fixture'->'status'->>'short' = ANY(:words) AND item->'fixture'->>'date' >= :since
    """), {"words": words, "since": since})).all()
    counts: dict[str, int] = {}
    for match_id, status in rows:
        outcome = await apply_status(session, int(match_id), "api_football", status)
        counts[outcome] = counts.get(outcome, 0) + 1
    await session.flush()
    return counts


def moved_kickoff(current: datetime | None, new: datetime, tolerance: timedelta) -> bool:
    """Whether API-Football's kick-off differs from ours by more than the tolerance (or ours is unknown)."""
    return current is None or abs(current - new) > tolerance


async def _af_kickoffs(session: AsyncSession, today: date) -> dict[str, datetime]:
    """API-Football fixture id -> kick-off, from fixture lists fetched within kickoff_list_max_age_hours."""
    settings = cfg("collector.providers.api_football")
    fresh = datetime.now(UTC) - timedelta(hours=float(settings["kickoff_list_max_age_hours"]))
    rows = (await session.execute(text("""
        WITH newest AS (
            SELECT DISTINCT ON (request_parameters) payload, coalesce(confirmed_at, received_at) AS received_at
            FROM raw_provider_observations
            WHERE provider_name = 'api_football' AND endpoint = 'fixtures' AND request_parameters ? 'league'
              AND status IN ('stored', 'success')
            ORDER BY request_parameters, received_at DESC)
        SELECT item->'fixture'->>'id', item->'fixture'->>'date'
        FROM newest, jsonb_array_elements(COALESCE(payload->'response', '[]'::jsonb)) item
        WHERE item->'fixture'->'status'->>'short' = ANY(:upcoming) AND item->'fixture'->>'date' >= :today
          AND newest.received_at >= CAST(:fresh AS timestamptz)
    """), {"upcoming": list(settings["statuses_upcoming"]), "today": today.isoformat(), "fresh": fresh})).all()
    return {fixture_id: datetime.fromisoformat(stamp) for fixture_id, stamp in rows if stamp}


async def _mapped(session: AsyncSession, provider: str, kickoffs: dict[str, datetime]) -> list[tuple[Match, str, datetime]]:
    """(our scheduled match, its league, the provider's kick-off) through the provider's match mappings."""
    if not kickoffs:
        return []
    targets = (await session.execute(
        select(ProviderEntityMapping.provider_entity_id, Match, Competition.code)
        .join(Match, Match.id == ProviderEntityMapping.canonical_id)
        .join(Competition, Competition.id == Match.competition_id)
        .where(ProviderEntityMapping.provider_name == provider, ProviderEntityMapping.entity_type == "match",
               ProviderEntityMapping.provider_entity_id.in_(list(kickoffs)), Match.status == "scheduled"))).all()
    return [(match, code, kickoffs[pid].astimezone(UTC)) for pid, match, code in targets]


async def _espn_kickoffs(session: AsyncSession, today: date) -> dict[str, datetime]:
    """ESPN event id -> kick-off, from ESPN schedule pages scraped within kickoff_list_max_age_hours (the scraper
    refreshes the next weeks every few hours, on every plan)."""
    from backend.database.models import ScrapedItem
    from backend.scraping.loaders import SPIDER

    fresh = datetime.now(UTC) - timedelta(hours=float(cfg("collector.providers.api_football.kickoff_list_max_age_hours")))
    items = (await session.execute(select(ScrapedItem.data).where(
        ScrapedItem.spider == SPIDER, ScrapedItem.item_type == "fixture", ScrapedItem.scraped_at >= fresh))).scalars()
    upcoming = set(cfg("scraper.espn.upcoming_statuses"))
    out = {}
    for f in items:
        if f.get("completed") or not f.get("kickoff") or f.get("status") not in upcoming or f.get("time_valid") is False:
            continue
        when = datetime.fromisoformat(str(f["kickoff"]).replace("Z", "+00:00"))
        if when.date() >= today:
            out[str(f["event_id"])] = when
    return out


async def apply_kickoffs(session: AsyncSession, today: date | None = None) -> dict[str, int]:
    """Moved kick-offs -> kick-off time and date of our upcoming matches, through the fixture mappings.

    Fixture sources we read days ahead (football-data.co.uk) keep the time they had then; when a league moves a match
    (TV picks, cup ties), Stake shows the new time and the bettable check refused the Stake price ("Stake's kick-off
    time differs from ours"). Only matches still scheduled are changed.

    The newest API-Football fixture list per league and season decides, but only lists fetched within
    kickoff_list_max_age_hours (code review D2): once Pro ends the free plan refuses the current season, and the last
    Pro list would set every later-moved match back to its stale time. A match no fresh API-Football list covers takes
    ESPN's schedule instead (scraped every few hours on any plan), so moved matches keep being followed after Pro."""
    today = today or datetime.now(UTC).date()
    targets = await _mapped(session, "api_football", await _af_kickoffs(session, today))
    covered = {match.id for match, _, _ in targets}
    from backend.scraping.loaders import PROVIDER as ESPN

    fallback = [t for t in await _mapped(session, ESPN, await _espn_kickoffs(session, today)) if t[0].id not in covered]
    counts = await _move_kickoffs(session, targets)
    from_espn = await _move_kickoffs(session, fallback)
    counts["moved_by_espn"] = from_espn["moved"] + from_espn["merged"]
    return counts if targets or fallback else {}


async def _move_kickoffs(session: AsyncSession, targets: list[tuple[Match, str, datetime]]) -> dict[str, int]:
    zones = {lg["code"]: ZoneInfo(lg["timezone"]) for lg in cfg("leagues")}
    tolerance = timedelta(minutes=cfg("collector.providers.api_football.kickoff_change_minutes"))
    counts = {"moved": 0, "unchanged": 0, "merged": 0}
    for match, code, new in targets:
        if not moved_kickoff(match.kickoff_at, new, tolerance):
            counts["unchanged"] += 1
            continue
        day = new.astimezone(zones.get(code, UTC)).date()
        other = None if day == match.match_date else (await session.execute(select(Match).where(
            Match.home_team_id == match.home_team_id, Match.away_team_id == match.away_team_id,
            Match.match_date == day, Match.id != match.id))).scalar_one_or_none()
        if other is not None:
            # The same fixture already has a row on the new date (another source listed it there): merge the two
            # instead of moving this one onto it, which broke uq_matches_teams_date and stopped every result
            # source behind it (code review L7).
            from backend.settlement import merge_match

            await merge_match(session, match.id, other.id)
            other.kickoff_at = new
            counts["merged"] += 1
            continue
        match.kickoff_at = new
        match.match_date = day
        counts["moved"] += 1
    await session.flush()
    return counts
