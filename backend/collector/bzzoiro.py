"""Bzzoiro Sports Data (sports.bzzoiro.com): free match stats for our ten leagues, collected by the API collector.

Why: API-Football Pro ends on 2027-01-04 and its free plan doesn't cover the current season, so the match-stats
inputs would go blank. Bzzoiro's free plan (7,500 requests a day, a key in BZZOIRO_API_KEY) has the same kind of
per-match team stats for every league we bet on, back to about 2013 in the top divisions (xG from 2021/22 there).

Raw data only (owner: no AI agents, no one else's predictions). Requested, per league in [[leagues]] (`bzzoiro`):
  * `seasons`: the league's seasons (refreshed weekly, so a new season appears by itself);
  * `events` / `current_events`: finished matches of each season from first_season on, in pages (the current
    season's pages are fetched again every few hours);
  * `match_stats`: one finished match's team stats (shots, shots inside the box, big chances, possession, passes,
    xG...), queued once the match is linked to ours and has been over for stats_after_days.
Never requested: odds, predictions, polymarket, AI previews, predicted lineups, ratings or projections (the
collector refuses forbidden words; nothing here builds those paths). Bzzoiro's own estimated xG (`estimated`
flags) is dropped: only measured xG is kept.

Matches are linked to ours by teams and date: a club is matched by name among the clubs of that league
(squads.match_club, every name any provider uses for it), or else by the one match of ours that day in that
league with the other club in it. Stats land in team_match_stats under a `bz_` prefix, next to API-Football's
`af_` ones; the bz_stats / bz_xg feature groups read them (backend/models/extra_inputs.py).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.settings import cfg
from backend.database.models import (
    CollectorTask,
    Competition,
    Match,
    ProviderEntityMapping,
    TeamMatchStats,
)

PROVIDER = "bzzoiro"
STAT_PREFIX = "bz_"


def settings() -> dict[str, Any]:
    return cfg(f"collector.providers.{PROVIDER}")


def leagues() -> dict[int, dict[str, Any]]:
    """Bzzoiro league id -> our league settings."""
    return {int(lg[PROVIDER]): lg for lg in cfg("leagues") if lg.get(PROVIDER)}


def seasons_endpoint(league_id: int) -> str:
    return f"api/v2/leagues/{league_id}/seasons/"


EVENTS_ENDPOINT = "api/v2/events/"


def stats_endpoint(event_id: int) -> str:
    return f"api/v2/events/{event_id}/stats/"


def season_priority(base: int, year: int, newest: int) -> int:
    """Lower runs first: the newest season first, then one season older at a time."""
    return int(base + max(0, newest - year) * settings()["season_priority_step"])


def season_start(day: date) -> int:
    return day.year if day.month >= 7 else day.year - 1


# --- seasons answer -> event-list pages --------------------------------------------------------------------------

def event_pages(payload: Any, league_id: int) -> list[dict[str, Any]]:
    """Task rows for every page of finished matches of each season from first_season on. The number of pages comes
    from the season's own match count (every stage), plus one spare page."""
    s = settings()
    events, first = s["events"], int(s["first_season"])
    seasons = [x for x in (payload or {}).get("seasons") or [] if isinstance(x, dict) and x.get("id")]
    if not seasons:
        return []
    newest = max(int(x.get("year") or 0) for x in seasons)
    name = leagues().get(league_id, {}).get("name", str(league_id))
    rows = []
    for season in seasons:
        year = int(season.get("year") or 0)
        if year < first:
            continue
        total = sum(int(st.get("matches") or 0) for st in season.get("stages") or [])
        size = int(events["page_size"])
        current = bool(season.get("is_current"))
        for offset in range(0, total + size, size):
            rows.append({"provider": PROVIDER, "kind": ("current_" if current else "") + events["kind"],
                         "endpoint": EVENTS_ENDPOINT,
                         "params": {"league_id": league_id, "season_id": int(season["id"]), "status": "finished",
                                    "limit": size, "offset": offset},
                         "label": f"{events['label']} {name} {season.get('name') or year} (from {offset + 1})",
                         "priority": season_priority(events["priority"], year, newest), "status": "pending"})
    return rows


async def _insert_tasks(session: AsyncSession, rows: list[dict[str, Any]]) -> int:
    added = 0
    batch = int(cfg("collector.insert_batch"))
    for i in range(0, len(rows), batch):
        statement = insert(CollectorTask).values(rows[i:i + batch]).on_conflict_do_nothing(
            constraint="uq_collector_tasks_request").returning(CollectorTask.id)
        added += len((await session.execute(statement)).all())
    return added


# --- events answer -> links to our matches + stats requests ------------------------------------------------------

def parse_events(payload: Any) -> list[dict[str, Any]]:
    """The fields used from one events page: id, kick-off, clubs, score (nothing else is read)."""
    out = []
    for e in (payload or {}).get("results") or []:
        try:
            when = datetime.fromisoformat(str(e.get("event_date")).replace("Z", "+00:00"))
        except ValueError:
            continue
        if not e.get("id") or not e.get("home_team_id") or not e.get("away_team_id"):
            continue
        out.append({"id": int(e["id"]), "when": when, "status": e.get("status"),
                    "home": {"id": int(e["home_team_id"]), "name": str(e.get("home_team") or "")},
                    "away": {"id": int(e["away_team_id"]), "name": str(e.get("away_team") or "")},
                    "home_goals": e.get("home_score"), "away_goals": e.get("away_score")})
    return out


async def _league_matches(session: AsyncSession, code: str, days: set[date]) -> list[tuple[int, date, int, int]]:
    """Our matches of this league within a day of any of `days`: (id, date, home, away)."""
    span = {d + timedelta(days=k) for d in days for k in (-1, 0, 1)}
    if not span:
        return []
    rows = (await session.execute(
        select(Match.id, Match.match_date, Match.home_team_id, Match.away_team_id)
        .join(Competition, Competition.id == Match.competition_id)
        .where(Competition.code == code, Match.match_date.in_(span)))).all()
    return [(int(r[0]), r[1], int(r[2]), int(r[3])) for r in rows]


async def _league_teams(session: AsyncSession, code: str) -> set[int]:
    rows = (await session.execute(select(Match.home_team_id, Match.away_team_id)
                                  .join(Competition, Competition.id == Match.competition_id)
                                  .where(Competition.code == code).distinct())).all()
    return {int(t) for r in rows for t in r}


async def _mappings(session: AsyncSession, entity: str, ids: list[str]) -> dict[str, int]:
    if not ids:
        return {}
    rows = (await session.execute(select(ProviderEntityMapping.provider_entity_id, ProviderEntityMapping.canonical_id)
                                  .where(ProviderEntityMapping.provider_name == PROVIDER,
                                         ProviderEntityMapping.entity_type == entity,
                                         ProviderEntityMapping.provider_entity_id.in_(ids),
                                         ProviderEntityMapping.canonical_id.is_not(None)))).all()
    return {str(k): int(v) for k, v in rows}


async def _save_mapping(session: AsyncSession, entity: str, provider_id: int, label: str, canonical: int,
                        method: str, context: dict[str, Any]) -> None:
    statement = insert(ProviderEntityMapping).values(
        provider_name=PROVIDER, entity_type=entity, provider_entity_id=str(provider_id), provider_label=label[:200],
        context=context, canonical_id=canonical, status="active", method=method, confidence=1.0, candidates=[])
    await session.execute(statement.on_conflict_do_update(
        constraint="uq_provider_entity_mappings_key",
        set_={"canonical_id": statement.excluded.canonical_id, "status": "active", "method": statement.excluded.method,
              "provider_label": statement.excluded.provider_label, "context": statement.excluded.context}))


def pick_match(home: int | None, away: int | None, day: date,
               candidates: list[tuple[int, date, int, int]]) -> tuple[int, int, int] | None:
    """(match id, our home, our away) for an event whose clubs are (partly) known: both clubs within a day, else the
    one match that day with the known club on the same side. None when it isn't certain."""
    near = [c for c in candidates if abs((c[1] - day).days) <= 1]
    if home is not None and away is not None:
        both = [c for c in near if c[2] == home and c[3] == away]
        return (both[0][0], both[0][2], both[0][3]) if len(both) == 1 else None
    same_day = [c for c in near if c[1] == day]
    if home is not None:
        one = [c for c in same_day if c[2] == home]
    elif away is not None:
        one = [c for c in same_day if c[3] == away]
    else:
        return None
    return (one[0][0], one[0][2], one[0][3]) if len(one) == 1 else None


async def store_events(session: AsyncSession, params: dict[str, Any], payload: Any,
                       today: date | None = None) -> dict[str, int]:
    """Link one page of finished matches to ours, then queue match stats for linked ones over for long enough."""
    from backend.collector.squads import match_club
    from backend.scraping.news_loader import team_aliases

    league = leagues().get(int(params.get("league_id") or 0))
    events = [e for e in parse_events(payload) if e["status"] == "finished"]
    if league is None or not events:
        return {"linked": 0, "queued": 0}
    code, tz_days = league["code"], {e["when"].date() for e in events}
    candidates = await _league_matches(session, code, tz_days)
    team_ids = [str(e[side]["id"]) for e in events for side in ("home", "away")]
    teams = await _mappings(session, "team", team_ids)
    aliases, league_teams = await team_aliases(session), await _league_teams(session, code)
    linked = await _mappings(session, "match", [str(e["id"]) for e in events])
    s = settings()
    newest = season_start(today or datetime.now(UTC).date())
    cutoff = datetime.now(UTC) - timedelta(days=float(s["stats_after_days"]))
    stats_rows = []
    for e in events:
        sides: dict[str, int | None] = {}
        for side in ("home", "away"):
            known = teams.get(str(e[side]["id"]))
            if known is None:
                known = match_club([e[side]["name"]], aliases, league_teams)
                if known is not None:
                    teams[str(e[side]["id"])] = known
                    await _save_mapping(session, "team", e[side]["id"], e[side]["name"], known, "name", {"league": code})
            sides[side] = known
        match_id = linked.get(str(e["id"]))
        if match_id is None:
            found = pick_match(sides["home"], sides["away"], e["when"].date(), candidates)
            if found is None:
                continue
            match_id, our_home, our_away = found
            for side, ours in (("home", our_home), ("away", our_away)):  # the other club, learnt from the match
                if sides[side] is None:
                    teams[str(e[side]["id"])] = ours
                    await _save_mapping(session, "team", e[side]["id"], e[side]["name"], ours, "fixture",
                                        {"league": code})
            await _save_mapping(session, "match", e["id"], f"{e['home']['name']} v {e['away']['name']} {e['when'].date()}", match_id,
                                "teams_date", {"league": code, "date": e["when"].date().isoformat()})
            linked[str(e["id"])] = match_id
        if e["when"] <= cutoff:
            stats = s["stats"]
            stats_rows.append({"provider": PROVIDER, "kind": stats["kind"], "endpoint": stats_endpoint(e["id"]),
                               "params": {}, "label": f"{stats['label']}: {e['home']['name']} v {e['away']['name']}"
                                                      f" {e['when'].date()}",
                               "priority": season_priority(stats["priority"], season_start(e["when"].date()), newest),
                               "status": "pending"})
    return {"linked": len(linked), "queued": await _insert_tasks(session, stats_rows) if stats_rows else 0}


# --- stats answer -> team_match_stats ----------------------------------------------------------------------------

def parse_stats(payload: Any) -> dict[str, dict[str, float]]:
    """{"home"|"away": {bz_<stat>: number}} from one /stats/ answer. A stat given as {value, total, pct} becomes
    <stat>, <stat>_total and <stat>_pct. xG is kept only where Bzzoiro measured it (its own estimates are dropped,
    and so is every xG figure of a match it says carries any estimate)."""
    stats = (payload or {}).get("stats") if isinstance(payload, dict) else None
    if not isinstance(stats, dict):
        return {}
    estimated = bool(payload.get("xg_estimated"))
    xg_names = set(settings()["xg_stats"])
    out: dict[str, dict[str, float]] = {}
    for side in ("home", "away"):
        values: dict[str, float] = {}
        for name, value in (stats.get(side) or {}).items():
            if name in xg_names and estimated:
                continue
            if isinstance(value, dict) and "actual" in value:  # xg: {actual, estimated}
                if value.get("estimated") is False and isinstance(value.get("actual"), int | float):
                    values[f"{STAT_PREFIX}{name}"] = float(value["actual"])
                continue
            if isinstance(value, dict):
                for part, suffix in (("value", ""), ("total", "_total"), ("pct", "_pct")):
                    if isinstance(value.get(part), int | float) and not isinstance(value.get(part), bool):
                        values[f"{STAT_PREFIX}{name}{suffix}"] = float(value[part])
                continue
            if isinstance(value, int | float) and not isinstance(value, bool):
                values[f"{STAT_PREFIX}{name}"] = float(value)
        if values:
            out[side] = values
    return out


async def store_stats(session: AsyncSession, event_id: int, payload: Any) -> int:
    """Save both clubs' stats on our match (merged into team_match_stats next to other providers' stats)."""
    match_id = (await _mappings(session, "match", [str(event_id)])).get(str(event_id))
    if match_id is None:
        return 0
    match = (await session.execute(select(Match.home_team_id, Match.away_team_id).where(Match.id == match_id))).first()
    if match is None:
        return 0
    stored = 0
    for side, values in parse_stats(payload).items():
        team_id = match[0] if side == "home" else match[1]
        statement = insert(TeamMatchStats).values(match_id=match_id, team_id=team_id, stats=values)
        await session.execute(statement.on_conflict_do_update(
            constraint="uq_team_match_stats",
            set_={"stats": TeamMatchStats.stats.op("||")(statement.excluded.stats)}))
        stored += 1
    return stored


async def after_store(session: AsyncSession, kind: str, endpoint: str, params: dict[str, Any], payload: Any) -> None:
    """Parse a stored answer (run_task): seasons -> event pages, events -> links + stats requests, stats -> stats."""
    s = settings()
    if kind == s["seasons"]["kind"]:
        league_id = int(endpoint.strip("/").split("/")[-2])
        rows = event_pages(payload, league_id)
        if rows:
            await _insert_tasks(session, rows)
    elif kind.removeprefix("current_") == s["events"]["kind"]:
        await session.flush()
        await store_events(session, params, payload)
    elif kind == s["stats"]["kind"]:
        await store_stats(session, int(endpoint.strip("/").split("/")[-2]), payload)


def classify(status_code: int, payload: Any) -> tuple[str, str] | None:
    """Bzzoiro's 429 means two things: the day's free allowance is used up (wait for UTC midnight) or a short burst
    limit (wait a moment). None: the generic rules decide."""
    if status_code == 429 and isinstance(payload, dict):
        code = str(payload.get("code") or "")
        if code in settings()["quota_codes"]:
            return "quota", f"HTTP 429 {code}: today's free allowance is used up"
        return "retry", f"HTTP 429 {code or ''}: too many requests, backing off".replace("  ", " ")
    return None
