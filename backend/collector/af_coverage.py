"""What API-Football has given us, per league and season, and whether it lines up with our matches.

The Data sources card only counts requests ("3,854 of 3,854 collected"). This module counts the data:
for each of our leagues and each season, API-Football's fixtures and how many are mapped to our matches,
team stats, xG, player rows with ratings, full lineups and injury-list entries; per club: coach history,
squad and transfers; and the identity problems that would make the data land on the wrong team
(teams of ours with no API-Football mapping, provider teams we refused, matches mapped twice, one club
split into two teams of ours). Read only; nothing here reads odds.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.settings import cfg
from backend.models.extra_inputs import XG_KEY

_CACHE: dict[str, Any] = {}

_NEWEST_LISTS = """
    SELECT DISTINCT ON (request_parameters) (request_parameters->>'league')::int AS league,
           (request_parameters->>'season')::int AS season, payload
    FROM raw_provider_observations
    WHERE provider_name = 'api_football' AND endpoint = :endpoint AND request_parameters ? 'league'
      AND request_parameters ? 'season' AND status IN ('stored', 'success')
    ORDER BY request_parameters, received_at DESC"""

_SEASONS = f"""
WITH lists AS ({_NEWEST_LISTS}),
fx AS (
    SELECT league, season, item->'fixture'->>'id' AS fid,
           item->'fixture'->'status'->>'short' = ANY(:finished) AS done
    FROM lists, jsonb_array_elements(COALESCE(payload->'response', '[]'::jsonb)) item),
mp AS (
    SELECT provider_entity_id AS fid, canonical_id FROM provider_entity_mappings
    WHERE provider_name = 'api_football' AND entity_type = 'match' AND canonical_id IS NOT NULL),
ts AS (
    SELECT match_id, count(*) FILTER (WHERE stats ?| :stat_keys) AS stats_n, count(*) FILTER (WHERE stats ? :xg) AS xg_n
    FROM team_match_stats WHERE stats ?| :all_keys GROUP BY match_id),
pl AS (
    SELECT af_fixture_id::text AS fid, count(*) AS n, count(rating) AS rated, sum(started::int) AS starters
    FROM af_player_matches GROUP BY af_fixture_id)
SELECT fx.league, fx.season, count(*) AS fixtures, count(*) FILTER (WHERE done) AS finished,
       count(mp.canonical_id) FILTER (WHERE done) AS mapped,
       count(*) FILTER (WHERE done AND ts.stats_n >= 2) AS team_stats,
       count(*) FILTER (WHERE done AND ts.xg_n >= 2) AS xg,
       count(pl.fid) FILTER (WHERE done) AS players,
       count(*) FILTER (WHERE done AND pl.rated > 0) AS ratings,
       count(*) FILTER (WHERE done AND pl.starters >= :full_lineups) AS lineups,
       coalesce(sum(pl.n) FILTER (WHERE done), 0) AS player_rows
FROM fx LEFT JOIN mp ON mp.fid = fx.fid LEFT JOIN ts ON ts.match_id = mp.canonical_id LEFT JOIN pl ON pl.fid = fx.fid
GROUP BY fx.league, fx.season"""

_INJURIES = f"""
WITH lists AS ({_NEWEST_LISTS})
SELECT league, season, jsonb_array_length(COALESCE(payload->'response', '[]'::jsonb)) AS entries,
       (SELECT count(DISTINCT i->'fixture'->>'id') FROM jsonb_array_elements(COALESCE(payload->'response', '[]'::jsonb)) i)
       AS fixtures
FROM lists"""

_OURS = """
SELECT c.code, s.start_year, count(*) AS finished,
       count(*) FILTER (WHERE EXISTS (
           SELECT 1 FROM provider_entity_mappings m WHERE m.provider_name = 'api_football'
             AND m.entity_type = 'match' AND m.canonical_id = x.id)) AS with_fixture
FROM matches x JOIN competitions c ON c.id = x.competition_id JOIN seasons s ON s.id = x.season_id
WHERE x.status = 'finished' GROUP BY c.code, s.start_year"""

_PROVIDER_COVERAGE = """
SELECT DISTINCT ON (request_parameters) (request_parameters->>'id')::int AS league, payload
FROM raw_provider_observations
WHERE provider_name = 'api_football' AND endpoint = 'leagues' AND request_parameters ? 'id'
  AND status IN ('stored', 'success')
ORDER BY request_parameters, received_at DESC"""

_CLUBS = f"""
WITH lists AS ({_NEWEST_LISTS}),
clubs AS (
    SELECT DISTINCT league, season, side.value->>'id' AS tid
    FROM lists, jsonb_array_elements(COALESCE(payload->'response', '[]'::jsonb)) item,
         LATERAL (VALUES (item->'teams'->'home'), (item->'teams'->'away')) AS side(value)),
got AS (
    SELECT DISTINCT endpoint, request_parameters->>'team' AS tid FROM raw_provider_observations
    WHERE provider_name = 'api_football' AND endpoint = ANY(:club_endpoints) AND status IN ('stored', 'success')
      AND jsonb_array_length(COALESCE(payload->'response', '[]'::jsonb)) > 0)
SELECT league, season, count(*) AS clubs,
       count(*) FILTER (WHERE EXISTS (SELECT 1 FROM got WHERE got.endpoint = :coaches AND got.tid = clubs.tid)) AS coaches,
       count(*) FILTER (WHERE EXISTS (SELECT 1 FROM got WHERE got.endpoint = :squads AND got.tid = clubs.tid)) AS squads,
       count(*) FILTER (WHERE EXISTS (SELECT 1 FROM got WHERE got.endpoint = :transfers AND got.tid = clubs.tid))
       AS transfers
FROM clubs GROUP BY league, season"""

_TOTALS = """
SELECT (SELECT count(*) FROM af_player_matches) AS player_rows,
       (SELECT count(DISTINCT af_player_id) FROM af_player_matches) AS players,
       (SELECT count(*) FROM raw_provider_observations WHERE provider_name = 'api_football') AS answers,
       (SELECT coalesce(sum(jsonb_array_length(COALESCE(payload->'response', '[]'::jsonb))), 0)
        FROM raw_provider_observations WHERE provider_name = 'api_football' AND endpoint = :sidelined) AS sidelined,
       (SELECT count(DISTINCT p->>'id') FROM raw_provider_observations r,
               jsonb_array_elements(COALESCE(r.payload->'response'->0->'players', '[]'::jsonb)) p
        WHERE r.provider_name = 'api_football' AND r.endpoint = :squads) AS squad_players"""

_UNMAPPED_TEAMS = """
SELECT t.id, t.name, string_agg(DISTINCT c.code, ', ') AS leagues, count(*) AS matches,
       min(x.match_date) AS first, max(x.match_date) AS last
FROM teams t JOIN matches x ON t.id IN (x.home_team_id, x.away_team_id) JOIN competitions c ON c.id = x.competition_id
WHERE x.status = 'finished' AND NOT EXISTS (
    SELECT 1 FROM provider_entity_mappings p WHERE p.provider_name = 'api_football' AND p.entity_type = 'team'
      AND p.canonical_id = t.id)
GROUP BY t.id, t.name ORDER BY count(*) DESC"""

_PROVIDER_TEAMS_NOT_MAPPED = """
SELECT provider_entity_id, provider_label, status, (SELECT string_agg(k, ', ') FROM jsonb_object_keys(
       COALESCE(context->'fixtures', '{}'::jsonb)) k) AS seen_in
FROM provider_entity_mappings
WHERE provider_name = 'api_football' AND entity_type = 'team' AND canonical_id IS NULL ORDER BY provider_label"""

_DUPLICATES = """
SELECT (SELECT count(*) FROM (SELECT canonical_id FROM provider_entity_mappings
            WHERE provider_name = 'api_football' AND entity_type = 'match' AND canonical_id IS NOT NULL
            GROUP BY canonical_id HAVING count(*) > 1) d) AS matches_mapped_twice,
       (SELECT count(*) FROM (SELECT canonical_id FROM provider_entity_mappings
            WHERE provider_name = 'api_football' AND entity_type = 'team' AND canonical_id IS NOT NULL
            GROUP BY canonical_id HAVING count(*) > 1) d) AS teams_mapped_twice"""


# Rows in the af_* tables per league and season (backend/collector/af_season_data.py).
_SEASON_TABLES = """
SELECT af_league_id AS league, season, 'standings' AS what, count(*) AS n FROM af_standings GROUP BY 1, 2
UNION ALL SELECT af_league_id, season, 'team_seasons', count(*) FROM af_team_seasons GROUP BY 1, 2
UNION ALL SELECT af_league_id, season, 'player_seasons', count(*) FROM af_player_seasons GROUP BY 1, 2
UNION ALL SELECT af_league_id, season, 'players', count(DISTINCT af_player_id) FROM af_player_seasons GROUP BY 1, 2
UNION ALL SELECT af_league_id, season, 'leaders', count(DISTINCT list_name) FROM af_season_leaders GROUP BY 1, 2"""

# The collector's requests per league-season endpoint and per kind: what is in and what is still left.
_SEASON_REQUESTS = """
SELECT (params->>'league')::int AS league, (params->>'season')::int AS season, endpoint, status, count(*) AS n
FROM collector_tasks WHERE provider = 'api_football' AND params ? 'league' AND params ? 'season'
GROUP BY 1, 2, 3, 4"""

_QUEUE = """
SELECT kind, status, count(*) AS n FROM collector_tasks WHERE provider = 'api_football' GROUP BY kind, status"""

_SEASON_DATA_TOTALS = """
SELECT (SELECT count(*) FROM af_teams) AS clubs, (SELECT count(*) FROM af_venues) AS venues,
       (SELECT count(*) FROM af_coaches) AS coaches, (SELECT count(*) FROM af_coach_spells) AS coach_spells,
       (SELECT count(*) FROM af_trophies) AS trophies, (SELECT count(*) FROM af_player_seasons) AS player_seasons,
       (SELECT count(*) FROM raw_provider_observations WHERE provider_name = 'api_football'
          AND endpoint = :headtohead) AS headtohead,
       (SELECT count(*) FROM raw_provider_observations WHERE provider_name = 'api_football'
          AND endpoint = :predictions) AS predictions"""


def kind_labels() -> dict[str, str]:
    """Collector kind -> what it is, for the "still to collect" list (current-season kinds say so)."""
    from backend.collector.providers import season_kind

    settings = cfg("collector.providers.api_football")
    specs = [settings[k] for k in ("coverage", "details", "coaches", "squads", "transfers", "sidelined", "team_season",
                                   "headtohead", "coach_trophies", "player_trophies", "predictions")]
    specs += list(settings.get("season_endpoints") or [])
    specs += [{"kind": "fixtures", "label": "Fixture lists"}, {"kind": "injuries", "label": "Injury lists"}]
    labels = {}
    for spec in specs:
        labels[spec["kind"]] = spec["label"]
        labels[season_kind(spec["kind"], True)] = f"{spec['label']} (current season, refreshed)"
    return labels


def queue_summary(rows: list[Any]) -> list[dict[str, Any]]:
    """[(kind, status, n)] -> one entry per kind: done, waiting, and not available (skipped, unavailable,
    superseded); most waiting first."""
    labels = kind_labels()
    out: dict[str, dict[str, Any]] = {}
    for kind, status, n in rows:
        entry = out.setdefault(kind, {"kind": kind, "label": labels.get(kind, kind), "done": 0, "waiting": 0,
                                      "failed": 0, "not_available": 0})
        key = {"done": "done", "pending": "waiting", "failed": "failed"}.get(status, "not_available")
        entry[key] += int(n)
    return sorted(out.values(), key=lambda e: (-e["waiting"], e["label"]))


def season_label(start_year: int) -> str:
    return f"{start_year}/{str(start_year + 1)[-2:]}"


def _provider_flags(payload: Any) -> dict[int, dict[str, bool]]:
    """leagues?id= answer -> {season: {what API-Football says it holds}}."""
    out: dict[int, dict[str, bool]] = {}
    for league in (payload or {}).get("response") or []:
        for season in league.get("seasons") or []:
            cov = season.get("coverage") or {}
            fixtures = cov.get("fixtures") or {}
            if season.get("year") is not None:
                out[int(season["year"])] = {
                    "team_stats": bool(fixtures.get("statistics_fixtures")),
                    "player_stats": bool(fixtures.get("statistics_players")),
                    "lineups": bool(fixtures.get("lineups")), "injuries": bool(cov.get("injuries")),
                    "standings": bool(cov.get("standings")), "players": bool(cov.get("players")),
                    "top_scorers": bool(cov.get("top_scorers"))}
    return out


async def coverage_report(session: AsyncSession) -> dict[str, Any]:
    settings = cfg("collector.providers.api_football")
    leagues = [lg for lg in cfg("leagues") if lg.get("api_football")]
    by_af = {int(lg["api_football"]): lg for lg in leagues}
    stat_keys = list(cfg("features.af_stats.stats").values())
    club_kinds = {k: settings[k]["endpoint"] for k in ("coaches", "squads", "transfers")}

    seasons: dict[tuple[str, int], dict[str, Any]] = {}

    def row(code: str, season: int) -> dict[str, Any]:
        if (code, season) not in seasons:
            seasons[(code, season)] = {"league": code, "season": season, "label": season_label(season)}
        return seasons[(code, season)]

    for r in (await session.execute(text(_SEASONS), {
            "endpoint": "fixtures", "finished": list(settings["statuses_finished"]), "stat_keys": stat_keys,
            "xg": XG_KEY, "all_keys": [*stat_keys, XG_KEY],
            "full_lineups": 2 * cfg("features.af_players.xi_size")})).mappings():
        if r["league"] in by_af:
            row(by_af[r["league"]]["code"], r["season"]).update(
                {k: int(r[k]) for k in ("fixtures", "finished", "mapped", "team_stats", "xg", "players", "ratings",
                                        "lineups", "player_rows")})
    for r in (await session.execute(text(_INJURIES), {"endpoint": "injuries"})).mappings():
        if r["league"] in by_af:
            row(by_af[r["league"]]["code"], r["season"]).update(
                {"injury_entries": int(r["entries"]), "injury_fixtures": int(r["fixtures"])})
    for r in (await session.execute(text(_OURS))).mappings():
        if r["code"] in {lg["code"] for lg in leagues}:
            row(r["code"], r["start_year"]).update(
                {"ours_finished": int(r["finished"]), "ours_with_fixture": int(r["with_fixture"])})
    for r in (await session.execute(text(_PROVIDER_COVERAGE))).mappings():
        if r["league"] in by_af:
            for season, flags in _provider_flags(r["payload"]).items():
                if (by_af[r["league"]]["code"], season) in seasons:
                    seasons[(by_af[r["league"]]["code"], season)]["provider"] = flags
    for r in (await session.execute(text(_CLUBS), {
            "endpoint": "fixtures", "club_endpoints": list(club_kinds.values()), **club_kinds})).mappings():
        if r["league"] in by_af and (by_af[r["league"]]["code"], r["season"]) in seasons:
            seasons[(by_af[r["league"]]["code"], r["season"])]["clubs"] = {
                k: int(r[k]) for k in ("clubs", "coaches", "squads", "transfers")}

    for r in (await session.execute(text(_SEASON_TABLES))).mappings():
        if r["league"] in by_af and (by_af[r["league"]]["code"], r["season"]) in seasons:
            seasons[(by_af[r["league"]]["code"], r["season"])].setdefault("data", {})[r["what"]] = int(r["n"])
    for r in (await session.execute(text(_SEASON_REQUESTS))).mappings():
        if r["league"] in by_af and (by_af[r["league"]]["code"], r["season"]) in seasons:
            requests = seasons[(by_af[r["league"]]["code"], r["season"])].setdefault("requests", {})
            entry = requests.setdefault(r["endpoint"], {"done": 0, "waiting": 0, "not_available": 0})
            key = {"done": "done", "pending": "waiting", "failed": "waiting"}.get(r["status"], "not_available")
            entry[key] += int(r["n"])

    totals = dict((await session.execute(text(_TOTALS), {
        "sidelined": settings["sidelined"]["endpoint"], "squads": club_kinds["squads"]})).mappings().one())
    from backend.identity.team_merge import find_split_teams

    names = dict((await session.execute(text("SELECT id, name FROM teams"))).all())
    split = [{**p, "drop_name": names.get(p["drop_id"]), "keep_name": names.get(p["keep_id"])}
             for p in await find_split_teams(session)]
    issues = {
        "unmapped_teams": [{**dict(r), "first": str(r["first"]), "last": str(r["last"])}
                           for r in (await session.execute(text(_UNMAPPED_TEAMS))).mappings()],
        "provider_teams_not_mapped": [dict(r) for r in (await session.execute(text(_PROVIDER_TEAMS_NOT_MAPPED))).mappings()],
        "split_teams": split,
        **dict((await session.execute(text(_DUPLICATES))).mappings().one()),
    }
    season_totals = dict((await session.execute(text(_SEASON_DATA_TOTALS), {
        "headtohead": settings["headtohead"]["endpoint"], "predictions": settings["predictions"]["endpoint"]})).mappings().one())
    queue = queue_summary((await session.execute(text(_QUEUE))).all())
    order = {lg["code"]: i for i, lg in enumerate(leagues)}
    rows = sorted(seasons.values(), key=lambda r: (order.get(r["league"], len(order)), -r["season"]))
    return {"checked_at": datetime.now(UTC).isoformat(),
            "leagues": [{"code": lg["code"], "name": lg["name"], "tier": lg["tier"]} for lg in leagues],
            "seasons": rows, "totals": {k: int(v or 0) for k, v in {**totals, **season_totals}.items()},
            "queue": queue, "collection": await _collection(session, queue), "issues": issues}


async def _collection(session: AsyncSession, queue: list[dict[str, Any]]) -> dict[str, Any]:
    """Today's budget, the plan and how long the waiting requests take at that pace (back-fill estimate)."""
    from backend.collector import engine

    if "api_football" not in engine.PROVIDERS:
        return {}
    state = await engine.get_state(session)
    budget = engine.daily_budget("api_football", state["providers"]["api_football"]["daily_budget"])
    waiting = sum(e["waiting"] for e in queue)
    return {"budget_today": budget, "paid_plan": engine.paid_plan("api_football"), "waiting": waiting,
            "days_left": (waiting / budget) if budget else None, "pro_ends": cfg("collector.providers.api_football.pro_ends"),
            "plan": engine._plan_text("api_football")}


async def cached_coverage(session: AsyncSession, fresh: bool = False) -> dict[str, Any]:
    """The report, rebuilt at most every collector.coverage_cache_minutes (it reads every raw answer)."""
    now = time.monotonic()
    if fresh or not _CACHE or now - _CACHE["at"] > cfg("collector.coverage_cache_minutes") * 60:
        _CACHE.update(at=now, report=await coverage_report(session))
    return _CACHE["report"]
