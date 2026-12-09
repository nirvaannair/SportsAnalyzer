"""API-Football league-season and club answers (Pro plan) -> af_* tables the models and pages can read.

One parser per endpoint (PARSERS), each fed (request parameters, answer):
  * teams?league&season           -> af_teams, af_venues
  * standings?league&season       -> af_standings
  * teams/statistics?league&season&team -> af_team_seasons (numbers flattened)
  * players?league&season&page    -> af_player_seasons (one row per player, club, league and season)
  * players/topscorers, topassists, topyellowcards, topredcards -> af_season_leaders
  * coachs?team                   -> af_coaches, af_coach_spells
  * trophies?coachs= / players=   -> af_trophies
Rounds, head-to-head records and API-Football's predictions stay in the raw store only (the predictions are never a
model input). Standings, team season stats and player season stats are end-of-season (or today's) totals: a model
may only use them for later seasons. Answers are parsed as they arrive (engine._after_store) and caught up from the
raw store (catch_up). Nothing here reads odds.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import date, datetime
from typing import Any

from sqlalchemy import DateTime, delete, func, literal, select, text, tuple_
from sqlalchemy.dialects.postgresql import UUID, insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.collector.af_details import _number
from backend.core.settings import cfg
from backend.database.models import (
    AfCoach,
    AfCoachSpell,
    AfPlayerSeason,
    AfSeasonLeader,
    AfStanding,
    AfTeam,
    AfTeamSeason,
    AfTrophy,
    AfVenue,
    AppSetting,
    RawProviderObservation,
)

CURSOR_KEY = "af_season_data_parsed_until"  # app_settings: the last raw answer caught up (arrival, id)


def _int(value: Any) -> int | None:
    number = _number(value)
    return int(number) if number is not None else None


def _day(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def _text(value: Any, size: int) -> str | None:
    return str(value)[:size] if value not in (None, "") else None


def flatten(value: Any, prefix: str = "") -> dict[str, float]:
    """Every number in a nested answer, keyed by its path: {"goals": {"for": {"total": {"home": 20}}}} ->
    {"goals_for_total_home": 20.0}. Percent strings count ("45%" -> 45.0); other text is left out."""
    out: dict[str, float] = {}
    if isinstance(value, dict):
        for key, inner in value.items():
            out.update(flatten(inner, f"{prefix}_{key}" if prefix else str(key)))
    elif not isinstance(value, list):
        number = _number(value)
        if number is not None and prefix:
            out[prefix] = number
    return out


def _response(payload: Any) -> Any:
    return payload.get("response") if isinstance(payload, dict) else None


async def _upsert(session: AsyncSession, model: Any, rows: list[dict[str, Any]], keys: list[str],
                  touch: bool = True) -> int:
    """Insert or update rows on their unique key (the last copy of a key in `rows` wins)."""
    unique = list({tuple(r[k] for k in keys): r for r in rows}.values())
    if not unique:
        return 0
    batch = max(1, cfg("collector.insert_batch") // (len(unique[0]) + 1))
    for start in range(0, len(unique), batch):
        statement = insert(model).values(unique[start:start + batch])
        columns = {c: statement.excluded[c] for c in unique[0] if c not in keys}
        if touch and "updated_at" in model.__table__.columns:
            columns["updated_at"] = func.now()
        await session.execute(statement.on_conflict_do_update(index_elements=keys, set_=columns) if columns
                              else statement.on_conflict_do_nothing(index_elements=keys))
    return len(unique)


async def parse_teams(session: AsyncSession, params: dict[str, Any], payload: Any) -> int:
    teams, venues = [], []
    for item in _response(payload) or []:
        team, venue = item.get("team") or {}, item.get("venue") or {}
        if venue.get("id"):
            venues.append({"af_venue_id": int(venue["id"]), "name": _text(venue.get("name"), 160),
                           "address": _text(venue.get("address"), 240), "city": _text(venue.get("city"), 120),
                           "capacity": _int(venue.get("capacity")), "surface": _text(venue.get("surface"), 40)})
        if team.get("id") and team.get("name"):
            teams.append({"af_team_id": int(team["id"]), "name": str(team["name"])[:160],
                          "code": _text(team.get("code"), 8), "country": _text(team.get("country"), 80),
                          "founded": _int(team.get("founded")), "national": team.get("national"),
                          "af_venue_id": int(venue["id"]) if venue.get("id") else None})
    await _upsert(session, AfVenue, venues, ["af_venue_id"])
    return await _upsert(session, AfTeam, teams, ["af_team_id"])


def _record(block: Any) -> dict[str, Any]:
    block = block or {}
    goals = block.get("goals") or {}
    return {"played": _int(block.get("played")), "won": _int(block.get("win")), "drawn": _int(block.get("draw")),
            "lost": _int(block.get("lose")), "goals_for": _int(goals.get("for")),
            "goals_against": _int(goals.get("against"))}


async def parse_standings(session: AsyncSession, params: dict[str, Any], payload: Any) -> int:
    rows = []
    for item in _response(payload) or []:
        league = item.get("league") or {}
        league_id, season = league.get("id") or params.get("league"), league.get("season") or params.get("season")
        if league_id is None or season is None:
            continue
        for group in league.get("standings") or []:
            for entry in group or []:
                team = entry.get("team") or {}
                if not team.get("id"):
                    continue
                stamp = entry.get("update")
                try:
                    updated = datetime.fromisoformat(stamp) if stamp else None
                except ValueError:
                    updated = None
                rows.append({"af_league_id": int(league_id), "season": int(season),
                             "group_name": str(entry.get("group") or "")[:160], "af_team_id": int(team["id"]),
                             "rank": _int(entry.get("rank")), "points": _int(entry.get("points")),
                             **_record(entry.get("all")), "goal_diff": _int(entry.get("goalsDiff")),
                             "form": _text(entry.get("form"), 40), "description": _text(entry.get("description"), 240),
                             "home": _record(entry.get("home")), "away": _record(entry.get("away")),
                             "provider_updated_at": updated})
    return await _upsert(session, AfStanding, rows, ["af_league_id", "season", "group_name", "af_team_id"])


async def parse_team_statistics(session: AsyncSession, params: dict[str, Any], payload: Any) -> int:
    body = _response(payload)
    if not isinstance(body, dict) or not (body.get("team") or {}).get("id"):
        return 0
    league = body.get("league") or {}
    stats = flatten({k: v for k, v in body.items() if k not in ("league", "team", "form", "lineups")})
    for lineup in body.get("lineups") or []:
        if lineup.get("formation") and _number(lineup.get("played")) is not None:
            stats[f"formation_{lineup['formation']}"] = float(_number(lineup["played"]) or 0)
    row = {"af_league_id": int(league.get("id") or params["league"]), "season": int(league.get("season") or params["season"]),
           "af_team_id": int(body["team"]["id"]), "form": _text(body.get("form"), 10000), "stats": stats}
    return await _upsert(session, AfTeamSeason, [row], ["af_league_id", "season", "af_team_id"])


async def parse_players(session: AsyncSession, params: dict[str, Any], payload: Any) -> int:
    rows = []
    for item in _response(payload) or []:
        player = item.get("player") or {}
        if not player.get("id"):
            continue
        for entry in item.get("statistics") or []:
            league, team = entry.get("league") or {}, entry.get("team") or {}
            if not team.get("id") or (params.get("league") and league.get("id")
                                      and int(league["id"]) != int(params["league"])):
                continue
            games = entry.get("games") or {}
            rows.append({
                "af_player_id": int(player["id"]), "af_team_id": int(team["id"]),
                "af_league_id": int(league.get("id") or params["league"]),
                "season": int(league.get("season") or params["season"]),
                "player_name": str(player.get("name") or "")[:120], "birth_date": _day((player.get("birth") or {}).get("date")),
                "nationality": _text(player.get("nationality"), 80), "height_cm": _int(str(player.get("height") or "").split(" ")[0]),
                "weight_kg": _int(str(player.get("weight") or "").split(" ")[0]), "position": _text(games.get("position"), 20),
                "appearances": _int(games.get("appearences", games.get("appearances"))), "lineups": _int(games.get("lineups")),
                "minutes": _int(games.get("minutes")), "rating": _number(games.get("rating")),
                "stats": flatten({k: v for k, v in entry.items() if k not in ("team", "league", "games")})})
    return await _upsert(session, AfPlayerSeason, rows, ["af_player_id", "af_team_id", "af_league_id", "season"])


# The number each top list ranks players by, as a path in the player's statistics (API-Football's answer format).
LEADER_VALUES = {"players/topscorers": ("goals", "total"), "players/topassists": ("goals", "assists"),
                 "players/topyellowcards": ("cards", "yellow"), "players/topredcards": ("cards", "red")}


def leader_parser(endpoint: str) -> Callable[[AsyncSession, dict[str, Any], Any], Awaitable[int]]:
    group, key = LEADER_VALUES[endpoint]
    list_name = endpoint.rsplit("/", 1)[-1]

    async def parse(session: AsyncSession, params: dict[str, Any], payload: Any) -> int:
        if "league" not in params or "season" not in params:
            return 0
        league, season = int(params["league"]), int(params["season"])
        rows = []
        for rank, item in enumerate(_response(payload) or [], start=1):
            player = item.get("player") or {}
            stats = next((s for s in item.get("statistics") or [] if int((s.get("league") or {}).get("id") or league) == league),
                         None) or {}
            if player.get("id"):
                rows.append({"af_league_id": league, "season": season, "list_name": list_name, "rank": rank,
                             "af_player_id": int(player["id"]), "af_team_id": _int((stats.get("team") or {}).get("id")),
                             "player_name": str(player.get("name") or "")[:120],
                             "value": _number((stats.get(group) or {}).get(key))})
        # The list is replaced whole: a player who dropped out of it must not stay listed.
        await session.execute(delete(AfSeasonLeader).where(
            AfSeasonLeader.af_league_id == league, AfSeasonLeader.season == season, AfSeasonLeader.list_name == list_name))
        return await _upsert(session, AfSeasonLeader, rows, ["af_league_id", "season", "list_name", "rank"], touch=False)

    return parse


async def parse_coaches(session: AsyncSession, params: dict[str, Any], payload: Any) -> int:
    coaches, spells = [], []
    for item in _response(payload) or []:
        if not item.get("id") or not item.get("name"):
            continue
        coaches.append({"af_coach_id": int(item["id"]), "name": str(item["name"])[:120],
                        "birth_date": _day((item.get("birth") or {}).get("date")),
                        "nationality": _text(item.get("nationality"), 80),
                        "af_team_id": _int((item.get("team") or {}).get("id"))})
        for spell in item.get("career") or []:
            team, start = spell.get("team") or {}, _day(spell.get("start"))
            if team.get("id") and start:
                spells.append({"af_coach_id": int(item["id"]), "af_team_id": int(team["id"]),
                               "team_name": _text(team.get("name"), 160), "start_date": start,
                               "end_date": _day(spell.get("end"))})
    await _upsert(session, AfCoachSpell, spells, ["af_coach_id", "af_team_id", "start_date"], touch=False)
    return await _upsert(session, AfCoach, coaches, ["af_coach_id"])


async def parse_trophies(session: AsyncSession, params: dict[str, Any], payload: Any) -> int:
    """Batched answers ([{id, trophies: [...]}], params coachs= / players=) and single ones (coach= / player=)."""
    entity = "coach" if any(k in params for k in ("coach", "coachs")) else "player"
    single = params.get("coach") or params.get("player")
    rows = []
    for item in _response(payload) or []:
        owner, trophies = (item.get("id"), item.get("trophies") or []) if "trophies" in item else (single, [item])
        for trophy in trophies:
            if owner and trophy.get("league"):
                rows.append({"entity": entity, "af_entity_id": int(owner), "league": str(trophy["league"])[:160],
                             "country": str(trophy.get("country") or "")[:80], "season": str(trophy.get("season") or "")[:20],
                             "place": str(trophy.get("place") or "")[:40]})
    keys = ["entity", "af_entity_id", "league", "country", "season", "place"]
    return await _upsert(session, AfTrophy, rows, keys, touch=False)


PARSERS: dict[str, Callable[[AsyncSession, dict[str, Any], Any], Awaitable[int]]] = {
    "teams": parse_teams, "standings": parse_standings, "teams/statistics": parse_team_statistics,
    "players": parse_players, "coachs": parse_coaches, "trophies": parse_trophies,
    **{endpoint: leader_parser(endpoint) for endpoint in LEADER_VALUES},
}


async def parse(session: AsyncSession, endpoint: str, params: dict[str, Any], payload: Any) -> int | None:
    """Parse one answer if its endpoint has a parser. -> rows written, None if the endpoint isn't parsed."""
    parser = PARSERS.get(endpoint)
    return None if parser is None else await parser(session, params or {}, payload)


async def catch_up(session: AsyncSession) -> dict[str, int]:
    """Parse stored answers not caught up yet (e.g. the coach histories stored before af_coaches existed), oldest
    first, at most collector.providers.api_football.parse_batch per call. An answer whose parsing fails is marked
    like any other (engine.PARSE_FAILED) and parsed again by engine.reparse_failed."""
    from backend.collector.engine import PARSE_FAILED

    row = await session.get(AppSetting, CURSOR_KEY)
    saved = row.value if row and isinstance(row.value, dict) else {}
    query = (select(RawProviderObservation.id, RawProviderObservation.received_at, RawProviderObservation.endpoint,
                    RawProviderObservation.request_parameters)
             .where(RawProviderObservation.provider_name == "api_football",
                    RawProviderObservation.endpoint.in_(list(PARSERS)),
                    RawProviderObservation.status.in_(("stored", "success")))
             .order_by(RawProviderObservation.received_at, RawProviderObservation.id)
             .limit(cfg("collector.providers.api_football.parse_batch")))
    if saved.get("received_at"):  # answers are caught up in order of arrival (ids are random UUIDs)
        query = query.where(tuple_(RawProviderObservation.received_at, RawProviderObservation.id)
                            > tuple_(literal(datetime.fromisoformat(saved["received_at"]), DateTime(timezone=True)),
                                     literal(saved["id"], UUID(as_uuid=False))))
    raws = (await session.execute(query)).all()
    counts = {"parsed": 0, "failed": 0}
    for raw_id, received_at, endpoint, params in raws:
        payload = (await session.execute(select(RawProviderObservation.payload)
                                         .where(RawProviderObservation.id == raw_id))).scalar_one()
        try:
            async with session.begin_nested():
                await parse(session, endpoint, params or {}, payload)
            counts["parsed"] += 1
        except Exception as exc:  # kept for reparse_failed; the rest goes on
            await session.execute(text("UPDATE raw_provider_observations SET status = :status, error_message = :error "
                                       "WHERE id = CAST(:id AS uuid)"), {"status": PARSE_FAILED, "id": raw_id,
                                                                         "error": f"{type(exc).__name__}: {exc}"[:1000]})
            counts["failed"] += 1
        saved = {"received_at": received_at.isoformat(), "id": str(raw_id)}
    if raws:
        statement = insert(AppSetting).values(key=CURSOR_KEY, value=saved)
        await session.execute(statement.on_conflict_do_update(index_elements=["key"],
                                                              set_={"value": statement.excluded.value}))
    return counts
