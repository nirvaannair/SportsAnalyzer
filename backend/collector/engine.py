"""Background collector: works through a queue of free-plan API requests, within each plan's limits.

Runs inside the API server (started from backend.api.main). Off by default; the owner
switches it, and each provider, on from the Data Sources page.

For every request:
  1. the provider must be switched on, have a key if it needs one, and have daily budget left;
  2. requests to one provider are spaced by its min_interval_s;
  3. the response is stored untouched in raw_provider_observations (raw first, always);
  4. usage is counted per UTC day in provider_usage.
Quota errors pause that provider until the next UTC day. Network errors, 429 and 5xx answers are retried with a
growing wait per task (collector.retry_backoff_minutes, doubling), never given up (code review D1). A task that
failed for another reason, or that a refresh kind or the current season can't get yet ("unavailable"), is queued
again by itself later (collector.failed_retry_hours, collector.unavailable_retry_days; code review D1, D7). A good
answer is kept, and its request counted, even when parsing it fails; the stored answer is parsed again later, never
fetched again (code review D3).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
from dotenv import load_dotenv
from sqlalchemy import case, func, literal_column, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.collector.providers import PROVIDERS, Provider, check_endpoint, refresh_rules
from backend.core.config import ENV_FILE
from backend.core.settings import cfg
from backend.database.engine import AsyncSessionFactory
from backend.database.models import (
    AppSetting,
    CollectorTask,
    ProviderEntityMapping,
    ProviderUsage,
    RawProviderObservation,
)

log = logging.getLogger("collector")
SETTING_KEY = "collector"

# In-process runtime state (the loop and the API share one process).
RUNTIME: dict[str, dict[str, Any]] = {name: {} for name in PROVIDERS}
# The loop itself: when it started, its last full pass, and the last error that stopped a pass.
LOOP: dict[str, Any] = {}


def default_state() -> dict[str, Any]:
    """Off until switched on, except providers whose settings say enabled_by_default (the app runs by itself: a new
    provider added once its key is in .env starts without anyone switching it on; the Data sources page can still
    turn it off, and that choice is kept)."""
    return {"enabled": False,
            "providers": {name: {"enabled": bool(p.settings.get("enabled_by_default")),
                                 "daily_budget": p.default_daily_budget}
                          for name, p in PROVIDERS.items()}}


async def get_state(session: AsyncSession) -> dict[str, Any]:
    row = await session.get(AppSetting, SETTING_KEY)
    state = default_state()
    if row and isinstance(row.value, dict):
        state["enabled"] = bool(row.value.get("enabled", False))
        for name, saved in (row.value.get("providers") or {}).items():
            if name in state["providers"] and isinstance(saved, dict):
                state["providers"][name].update({k: saved[k] for k in ("enabled", "daily_budget") if k in saved})
    return state


async def save_state(session: AsyncSession, state: dict[str, Any]) -> None:
    statement = insert(AppSetting).values(key=SETTING_KEY, value=state)
    await session.execute(statement.on_conflict_do_update(index_elements=["key"],
                                                          set_={"value": statement.excluded.value}))


def utc_today() -> date:
    return datetime.now(UTC).date()


async def used_today(session: AsyncSession, provider: str) -> int:
    row = await session.get(ProviderUsage, (provider, utc_today()))
    return row.requests if row else 0


async def _count_usage(session: AsyncSession, provider: str, error: bool, remaining: int | None,
                       cost: int = 1) -> None:
    """Count one request; providers that charge credits (settings `cost_header`) count its cost instead."""
    values = {"provider": provider, "day": utc_today(), "requests": cost, "errors": 1 if error else 0,
              "remaining_reported": remaining}
    statement = insert(ProviderUsage).values(**values)
    set_ = {"requests": ProviderUsage.requests + cost, "errors": ProviderUsage.errors + (1 if error else 0)}
    if remaining is not None:
        set_["remaining_reported"] = remaining
    await session.execute(statement.on_conflict_do_update(index_elements=["provider", "day"], set_=set_))


# ---------------------------------------------------------------------------
# Planning the queue
# ---------------------------------------------------------------------------

async def plan(session: AsyncSession) -> dict[str, int]:
    """Add every task the providers want (existing ones are kept), then follow-ups, and
    mark tasks done whose exact request is already in the raw store (e.g. from the CLI)."""
    added: dict[str, int] = {}
    for name, provider in PROVIDERS.items():
        rows = []
        for spec in provider.planner():
            check_endpoint(spec.endpoint, name)
            rows.append({"provider": name, "kind": spec.kind, "endpoint": spec.endpoint, "params": spec.params,
                         "label": spec.label, "priority": spec.priority, "status": "pending"})
        if rows:
            # A request already queued keeps its status; its kind and label follow the planner (e.g. last
            # season's match list stops being "current_matches" when a new season starts), and so does its
            # priority while it is still pending (e.g. the season order changed).
            added[name] = await _upsert(session, rows)
    if "api_football" in PROVIDERS:
        followups = await expand_followups(session)
        added.update({f"api_football_{k}": v for k, v in followups.items()})
    # Kinds that go stale (e.g. squad lists) are fetched again every refresh_days; a copy older than that
    # in the raw store doesn't count as collected.
    # Days may be fractional (0.25 = every 6 hours).
    rules = [(name, kind, timedelta(days=days).total_seconds()) for name in PROVIDERS
             for kind, days in refresh_rules(name).items()]
    for name, kind, seconds in rules:
        result = await session.execute(text("""
            UPDATE collector_tasks SET status = 'pending', attempts = 0, error = NULL
            WHERE provider = :provider AND kind = :kind AND status = 'done'
              AND done_at < now() - make_interval(secs => :seconds)
        """), {"provider": name, "kind": kind, "seconds": seconds})
        added[f"{name}_{kind}_refresh"] = result.rowcount
    added.update(await requeue_stuck(session))
    # Requests queued by kickoff (The Odds API's prices) are never marked done here: odds_api.plan_due decides.
    by_kickoff = [[name, kind] for name in PROVIDERS if name == "odds_api"
                  for kind in (PROVIDERS[name].settings["odds"]["kind"], PROVIDERS[name].settings["btts"]["kind"])]
    await session.execute(text("""
        UPDATE collector_tasks t SET status = 'done', done_at = now(), error = 'already collected earlier'
        WHERE t.status = 'pending'
          AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(CAST(:by_kickoff AS jsonb)) k
                          WHERE k->>0 = t.provider AND k->>1 = t.kind)
          AND EXISTS (
            SELECT 1 FROM raw_provider_observations r
            WHERE r.provider_name = t.provider AND r.endpoint = t.endpoint
              AND r.request_parameters = t.params AND r.status IN ('stored', 'success')
              AND NOT EXISTS (
                  SELECT 1 FROM jsonb_array_elements(CAST(:rules AS jsonb)) rule
                  WHERE rule->>0 = t.provider AND rule->>1 = t.kind
                    AND coalesce(r.confirmed_at, r.received_at) < now() - make_interval(secs => (rule->>2)::float)))
    """), {"rules": json.dumps(rules), "by_kickoff": json.dumps(by_kickoff)})
    if "odds_api" in PROVIDERS:
        from backend.collector import odds_api

        added.update({f"odds_api_{k}": v for k, v in (await odds_api.plan_due(session)).items()})
        added["odds_api_closing"] = await odds_api.finalise_closing(session)
    return added


async def requeue_stuck(session: AsyncSession, now: datetime | None = None) -> dict[str, int]:
    """Nothing in the queue waits for a person (code review D1, D7):
    * a failed task is queued again once its retry time has come (set when it failed: its refresh interval for kinds
      fetched again every refresh_days, else collector.failed_retry_hours; none set = now);
    * an "unavailable" task (403 / 404 / not in the plan) of a refresh kind or of the current season or later is
      queued again after collector.unavailable_retry_days: a new season the provider hadn't created yet, or a plan
      bought again. Older seasons a plan refuses stay unavailable."""
    from backend.ingestion.fdcuk import season_start_for

    now = now or datetime.now(UTC)
    failed = await session.execute(text("""
        UPDATE collector_tasks SET status = 'pending', attempts = 0, retry_at = NULL
        WHERE status = 'failed' AND COALESCE(retry_at, now()) <= CAST(:now AS timestamptz)
    """), {"now": now})
    refresh = [[name, kind] for name in PROVIDERS for kind in refresh_kinds(name)]
    unavailable = await session.execute(text("""
        UPDATE collector_tasks t SET status = 'pending', attempts = 0, retry_at = NULL
        WHERE t.status = 'unavailable' AND COALESCE(t.done_at, t.created_at) < CAST(:now AS timestamptz) - make_interval(days => :days)
          AND (EXISTS (SELECT 1 FROM jsonb_array_elements(CAST(:refresh AS jsonb)) k
                       WHERE k->>0 = t.provider AND k->>1 = t.kind)
               OR (t.params->>'season' ~ '^[0-9]{4}$' AND (t.params->>'season')::int >= :season))
    """), {"now": now, "days": int(cfg("collector.unavailable_retry_days")), "refresh": json.dumps(refresh),
           "season": season_start_for(now.date())})
    return {"failed_requeued": failed.rowcount or 0, "unavailable_requeued": unavailable.rowcount or 0}


def retry_delay(attempts: int) -> timedelta:
    """Wait before a task's next try after a network error, 429 or 5xx: collector.retry_backoff_minutes, doubling per
    attempt, at most collector.retry_backoff_max_hours (code review D1: these used to fail the task for good after
    collector.max_attempts, e.g. three tries while Wi-Fi came back after sleep)."""
    minutes = cfg("collector.retry_backoff_minutes") * 2 ** max(attempts - 1, 0)
    return timedelta(minutes=min(minutes, cfg("collector.retry_backoff_max_hours") * 60))


def failed_retry_at(provider: str, kind: str, now: datetime | None = None) -> datetime:
    """When a task that failed for good is queued again (requeue_stuck): its refresh interval for refresh kinds,
    else collector.failed_retry_hours."""
    now = now or datetime.now(UTC)
    days = refresh_rules(provider).get(kind)
    wait = timedelta(hours=cfg("collector.failed_retry_hours"))
    if days is not None:
        wait = min(wait, timedelta(days=float(days)))
    return now + wait


def finished_fixture_ids(payload: Any) -> list[tuple[str, int]]:
    """(fixture id, season) for finished matches in an API-Football /fixtures payload."""
    out = []
    if not isinstance(payload, dict):
        return out
    season = (payload.get("parameters") or {}).get("season")
    finished = set(cfg("collector.providers.api_football.statuses_finished"))
    for item in payload.get("response") or []:
        fixture = item.get("fixture") or {}
        if fixture.get("id") and (fixture.get("status") or {}).get("short") in finished:
            out.append((str(fixture["id"]), int(season or 0)))
    return out


def followup_settings(provider: str) -> list[dict[str, Any]]:
    """Per-fixture follow-up requests configured for a provider (none since the batched match details)."""
    return list(cfg(f"collector.providers.{provider}").get("followups") or [])


def held_kinds(provider: str) -> list[str]:
    """Follow-up kinds the settings hold back (hold = true): they stay queued but are never fetched."""
    return [follow["kind"] for follow in followup_settings(provider) if follow.get("hold")]


def refresh_kinds(provider: str) -> list[str]:
    """Kinds fetched again every refresh_days: the only ones that may use the provider's backfill_reserve."""
    return list(refresh_rules(provider))


def detail_chunks(fixtures: list[tuple[str, int, str]], covered: set[str], batch: int) -> list[tuple[int, list[str]]]:
    """(season, fixture ids) chunks of at most `batch` finished fixtures not yet asked for, newest first.

    `fixtures` holds (fixture id, season, kickoff). Each chunk stays inside one season, so its priority
    can follow the season."""
    todo: dict[str, tuple[int, str]] = {}
    for fixture_id, season, kickoff in fixtures:
        if fixture_id not in covered:
            todo[fixture_id] = (season, kickoff or "")
    ordered = sorted(todo.items(), key=lambda kv: (kv[1][0], kv[1][1], kv[0]), reverse=True)
    chunks: list[tuple[int, list[str]]] = []
    for fixture_id, (season, _kickoff) in ordered:
        if chunks and chunks[-1][0] == season and len(chunks[-1][1]) < batch:
            chunks[-1][1].append(fixture_id)
        else:
            chunks.append((season, [fixture_id]))
    return chunks


_NEWEST_LISTS = """
    WITH newest AS (
        SELECT DISTINCT ON (request_parameters) payload, (request_parameters->>'league')::int AS league,
               (request_parameters->>'season')::int AS season
        FROM raw_provider_observations
        WHERE provider_name = 'api_football' AND endpoint = 'fixtures' AND request_parameters ? 'league'
          AND status IN ('stored', 'success')
        ORDER BY request_parameters, received_at DESC)
"""


async def _finished_fixtures(session: AsyncSession) -> list[tuple[str, int, int, str]]:
    """(fixture id, league, season, kickoff) of every finished fixture in the newest list per league and season.

    Read inside Postgres: the lists are large and the current season's is stored again every hour."""
    rows = (await session.execute(text(_NEWEST_LISTS + """
        SELECT item->'fixture'->>'id', league, season, item->'fixture'->>'date'
        FROM newest, jsonb_array_elements(COALESCE(payload->'response', '[]'::jsonb)) item
        WHERE item->'fixture'->'status'->>'short' = ANY(:finished)
    """), {"finished": list(cfg("collector.providers.api_football.statuses_finished"))})).all()
    return [(str(f), int(league), int(season), kickoff or "") for f, league, season, kickoff in rows if f]


async def _clubs(session: AsyncSession, scope: str) -> dict[str, str]:
    """API-Football club id -> name, for every club in one of our leagues during the core seasons (scope "core")
    or any season since first_season ("all")."""
    from backend.collector.providers import api_football_seasons

    seasons = api_football_seasons()
    if scope == "core":
        seasons = seasons[:cfg("collector.providers.api_football.core_seasons")]
    leagues = [int(lg["api_football"]) for lg in cfg("leagues")]
    rows = (await session.execute(text(_NEWEST_LISTS + """
        SELECT DISTINCT side->>'id', side->>'name'
        FROM newest, jsonb_array_elements(COALESCE(payload->'response', '[]'::jsonb)) item,
             LATERAL (VALUES (item->'teams'->'home'), (item->'teams'->'away')) AS t(side)
        WHERE season = ANY(:seasons) AND league = ANY(:leagues)
    """), {"seasons": seasons, "leagues": leagues})).all()
    return {str(team_id): name or str(team_id) for team_id, name in rows if team_id}


async def coverage(session: AsyncSession) -> dict[tuple[int, int], dict[str, Any]]:
    """(league, season) -> API-Football's coverage flags, from the newest leagues?id= answer per league."""
    rows = (await session.execute(
        select(RawProviderObservation.request_parameters, RawProviderObservation.payload)
        .where(RawProviderObservation.provider_name == "api_football", RawProviderObservation.endpoint == "leagues",
               RawProviderObservation.status.in_(("stored", "success")))
        .order_by(RawProviderObservation.received_at.desc()))).all()
    out: dict[tuple[int, int], dict[str, Any]] = {}
    seen = set()
    for params, payload in rows:
        league = (params or {}).get("id")
        if league is None or league in seen:
            continue
        seen.add(league)
        for item in (payload or {}).get("response") or []:
            for season in item.get("seasons") or []:
                if season.get("year") is not None:
                    out[(int(league), int(season["year"]))] = season.get("coverage") or {}
    return out


def has_details(flags: dict[str, Any] | None) -> bool:
    """Whether a match details request would return anything (unknown coverage counts as yes)."""
    if flags is None:
        return True
    fixtures = flags.get("fixtures") or {}
    return any(fixtures.get(k) for k in ("statistics_fixtures", "statistics_players", "lineups", "events"))


def coverage_needs() -> dict[str, str]:
    """League-season endpoint -> the coverage flag (leagues?id=) it needs: injury lists, standings, players..."""
    settings = cfg("collector.providers.api_football")
    needs = {"injuries": settings["injuries_needs"]}
    needs.update({spec["endpoint"]: spec["needs"] for spec in settings.get("season_endpoints") or [] if spec.get("needs")})
    return needs


async def apply_coverage(session: AsyncSession) -> int:
    """Pending league-season requests (injury lists, standings, player stats, top scorers...) for seasons
    API-Football says it has no such data for are skipped: they would come back empty."""
    flags = await coverage(session)
    skipped = 0
    for (league, season), cover in flags.items():
        missing = [endpoint for endpoint, flag in coverage_needs().items() if cover.get(flag) is False]
        if missing:
            result = await session.execute(text("""
                UPDATE collector_tasks SET status = 'skipped', error = 'API-Football has no such data for this season'
                WHERE provider = 'api_football' AND endpoint = ANY(:endpoints) AND status = 'pending'
                  AND (params->>'league')::int = :league AND (params->>'season')::int = :season
            """), {"league": league, "season": season, "endpoints": missing})
            skipped += result.rowcount or 0
    return skipped


async def _insert_new(session: AsyncSession, rows: list[dict[str, Any]], reprioritise: bool = False) -> int:
    """Queue rows that aren't queued yet; with reprioritise, pending (or skipped) ones are queued again with the
    new priority. -> rows added."""
    added = 0
    batch = cfg("collector.insert_batch")
    for start in range(0, len(rows), batch):
        statement = insert(CollectorTask).values(rows[start:start + batch])
        if reprioritise:
            statement = statement.on_conflict_do_update(
                constraint="uq_collector_tasks_request",
                set_={"priority": statement.excluded.priority, "status": "pending", "error": None},
                where=(CollectorTask.status == "skipped")
                | ((CollectorTask.status == "pending") & (CollectorTask.priority != statement.excluded.priority)))
        else:
            statement = statement.on_conflict_do_nothing(constraint="uq_collector_tasks_request")
        result = await session.execute(statement.returning(literal_column("xmax = 0")))
        added += sum(1 for (inserted,) in result.all() if inserted)
    return added


async def expand_followups(session: AsyncSession) -> dict[str, int]:
    """Queue API-Football work that depends on what was collected, only for the leagues we bet on:
      * match details for finished fixtures (batched, `details.fixture_batch` per request), season by season,
        newest first, and only where API-Football's coverage says there are details;
      * per club in our leagues during the core seasons: coach history, squad, transfers;
      * the injury history (sidelined) of every player in those squads, `sidelined.batch` per request.
    Pending per-fixture tasks of the free plan are marked superseded."""
    from backend.collector.providers import api_football_seasons, season_priority

    settings = cfg("collector.providers.api_football")
    counts = {"added": 0, "superseded": 0, "clubs": 0, "sidelined": 0, "skipped": 0}
    superseded = list(settings.get("superseded_kinds") or [])
    if superseded:
        result = await session.execute(update(CollectorTask).where(
            CollectorTask.provider == "api_football", CollectorTask.kind.in_(superseded),
            CollectorTask.status == "pending").values(status="superseded", error="covered by the batched match details"))
        counts["superseded"] = result.rowcount or 0
    counts["skipped"] = await apply_coverage(session)

    newest = api_football_seasons()[0]
    ours = {int(lg["api_football"]) for lg in cfg("leagues")}
    flags = await coverage(session)
    details = settings["details"]
    covered: set[str] = set()
    for (ids,) in (await session.execute(text(
            "SELECT params->>'ids' FROM collector_tasks WHERE provider = 'api_football' AND kind = :kind"),
            {"kind": details["kind"]})).all():
        covered.update((ids or "").split("-"))
    fixtures = [(f, season, kickoff) for f, league, season, kickoff in await _finished_fixtures(session)
                if league in ours and has_details(flags.get((league, season)))]
    rows = [{"provider": "api_football", "kind": details["kind"], "endpoint": "fixtures",
             "params": {"ids": "-".join(ids)},
             "label": f"{details['label']}: {len(ids)} matches ({season}/{(season + 1) % 100:02d})",
             "priority": season_priority(details["priority"], season, newest), "status": "pending"}
            for season, ids in detail_chunks(fixtures, covered, details["fixture_batch"])]
    counts["added"] = await _insert_new(session, rows)

    scopes = {scope: await _clubs(session, scope) for scope in ("core", "all")}
    club_specs = [settings[k] for k in ("coaches", "squads", "transfers")]
    club_rows = [{"provider": "api_football", "kind": spec["kind"], "endpoint": spec["endpoint"],
                  "params": {"team": int(team_id)}, "label": f"{spec['label']}: {name}",
                  "priority": spec["priority"], "status": "pending"}
                 for spec in club_specs for team_id, name in sorted(scopes[spec["clubs"]].items())]
    counts["clubs"] = await _insert_new(session, club_rows, reprioritise=True)
    # Clubs outside the kind's scope (e.g. a squad of a club relegated before the core seasons): their requests wait.
    for spec in club_specs:
        result = await session.execute(text("""
            UPDATE collector_tasks SET status = 'skipped', error = 'club not in our leagues in the seasons this kind covers'
            WHERE provider = 'api_football' AND kind = :kind AND status = 'pending'
              AND NOT ((params->>'team') = ANY(:teams))
        """), {"kind": spec["kind"], "teams": list(scopes[spec["clubs"]])})
        counts["skipped"] += result.rowcount or 0
    clubs = scopes["core"]

    sidelined = settings["sidelined"]
    players: set[int] = set()
    for (payload,) in (await session.execute(text("""
            SELECT DISTINCT ON (request_parameters) payload FROM raw_provider_observations
            WHERE provider_name = 'api_football' AND endpoint = :endpoint AND status IN ('stored', 'success')
              AND (request_parameters->>'team') = ANY(:teams)
            ORDER BY request_parameters, received_at DESC"""),
            {"endpoint": settings["squads"]["endpoint"], "teams": list(clubs)})).all():
        for squad in (payload or {}).get("response") or []:
            players.update(int(p["id"]) for p in squad.get("players") or [] if p.get("id"))
    counts["sidelined"] = await _queue_batches(session, sidelined, "players", players, "players")
    counts["player_trophies"] = await _queue_batches(session, settings["player_trophies"],
                                                     settings["player_trophies"]["param"], players, "players")
    coaches = {int(c) for (c,) in (await session.execute(text("""
        SELECT DISTINCT c->>'id' FROM raw_provider_observations r,
               jsonb_array_elements(COALESCE(r.payload->'response', '[]'::jsonb)) c
        WHERE r.provider_name = 'api_football' AND r.endpoint = :endpoint AND r.status IN ('stored', 'success')
    """), {"endpoint": settings["coaches"]["endpoint"]})).all() if c}
    counts["coach_trophies"] = await _queue_batches(session, settings["coach_trophies"],
                                                    settings["coach_trophies"]["param"], coaches, "coaches")
    counts["pages"] = await queue_pages(session)
    counts["team_seasons"] = await _queue_team_seasons(session, newest)
    counts["headtohead"] = await _queue_headtohead(session, newest)
    counts["predictions"] = await _queue_predictions(session, newest)
    return counts


async def _queue_batches(session: AsyncSession, spec: dict[str, Any], param: str, ids: set[int], noun: str) -> int:
    """Requests that take up to spec["batch"] ids at once (sidelined, trophies), for the ids not asked for yet."""
    asked: set[str] = set()
    for (joined,) in (await session.execute(text(
            "SELECT params->>CAST(:param AS text) FROM collector_tasks WHERE provider = 'api_football' AND kind = :kind"),
            {"param": param, "kind": spec["kind"]})).all():
        asked.update((joined or "").split("-"))
    todo = sorted(str(i) for i in ids if str(i) not in asked)
    batch = int(spec["batch"])
    rows = [{"provider": "api_football", "kind": spec["kind"], "endpoint": spec["endpoint"],
             "params": {param: "-".join(todo[i:i + batch])}, "label": f"{spec['label']}: {len(todo[i:i + batch])} {noun}",
             "priority": spec["priority"], "status": "pending"} for i in range(0, len(todo), batch)]
    return await _insert_new(session, rows)


async def _upsert(session: AsyncSession, rows: list[dict[str, Any]]) -> int:
    """Queue rows not queued yet. A queued request keeps its status; its kind and label follow the new row (last
    season's requests stop being "current_" ones when a new season starts), and so does its priority while it is
    still pending. -> rows added."""
    added = 0
    batch = cfg("collector.insert_batch")
    for start in range(0, len(rows), batch):
        statement = insert(CollectorTask).values(rows[start:start + batch])
        result = await session.execute(
            statement.on_conflict_do_update(
                constraint="uq_collector_tasks_request",
                set_={"kind": statement.excluded.kind, "label": statement.excluded.label,
                      "priority": case((CollectorTask.status == "pending", statement.excluded.priority),
                                       else_=CollectorTask.priority)},
                where=(CollectorTask.kind != statement.excluded.kind) | (CollectorTask.label != statement.excluded.label)
                | ((CollectorTask.status == "pending") & (CollectorTask.priority != statement.excluded.priority)))
            .returning(literal_column("(xmax = 0)")))  # xmax = 0: a new row, not an update
        added += sum(1 for (inserted,) in result.all() if inserted)
    return added


def _season_row(spec: dict[str, Any], params: dict[str, Any], label: str, season: int, newest: int) -> dict[str, Any]:
    from backend.collector.providers import season_kind, season_priority

    return {"provider": "api_football", "kind": season_kind(spec["kind"], season == newest), "endpoint": spec["endpoint"],
            "params": params, "label": f"{spec['label']} {label} {season}/{(season + 1) % 100:02d}",
            "priority": season_priority(spec["priority"], season, newest), "status": "pending"}


async def queue_pages(session: AsyncSession) -> int:
    """Pages 2.. of every paged league-season endpoint (player season stats), from the page count page 1 gave."""
    from backend.collector.providers import api_football_seasons
    from backend.core.leagues import LEAGUES_BY_API_FOOTBALL

    newest = api_football_seasons()[0]
    rows = []
    for spec in cfg("collector.providers.api_football").get("season_endpoints") or []:
        if not spec.get("paged"):
            continue
        answers = (await session.execute(text("""
            SELECT DISTINCT ON (request_parameters) (request_parameters->>'league')::int,
                   (request_parameters->>'season')::int, (payload->'paging'->>'total')::int
            FROM raw_provider_observations
            WHERE provider_name = 'api_football' AND endpoint = :endpoint AND status IN ('stored', 'success')
              AND request_parameters->>'page' = '1' AND request_parameters ? 'league'
            ORDER BY request_parameters, received_at DESC
        """), {"endpoint": spec["endpoint"]})).all()
        for league, season, total in answers:
            name = getattr(LEAGUES_BY_API_FOOTBALL.get(league), "name", str(league))
            rows += [_season_row(spec, {"league": league, "season": season, "page": page}, f"{name} (page {page})",
                                 season, newest) for page in range(2, (total or 1) + 1)]
    return await _upsert(session, rows)


async def _queue_team_seasons(session: AsyncSession, newest: int) -> int:
    """API-Football's season statistics of every club in each of our league-seasons (from the fixture lists)."""
    from backend.core.leagues import LEAGUES_BY_API_FOOTBALL

    spec = cfg("collector.providers.api_football.team_season")
    clubs = (await session.execute(text(_NEWEST_LISTS + """
        SELECT DISTINCT league, season, (side->>'id')::int, side->>'name'
        FROM newest, jsonb_array_elements(COALESCE(payload->'response', '[]'::jsonb)) item,
             LATERAL (VALUES (item->'teams'->'home'), (item->'teams'->'away')) AS t(side)
        WHERE league = ANY(:leagues) AND side->>'id' IS NOT NULL
    """), {"leagues": [int(lg["api_football"]) for lg in cfg("leagues")]})).all()
    rows = [_season_row(spec, {"league": league, "season": season, "team": team},
                        f"{name} ({getattr(LEAGUES_BY_API_FOOTBALL.get(league), 'name', league)})", season, newest)
            for league, season, team, name in clubs]
    return await _upsert(session, rows)


async def _queue_headtohead(session: AsyncSession, newest: int) -> int:
    """Every meeting, all competitions and years, of each pair of clubs that meet in the current season."""
    spec = cfg("collector.providers.api_football.headtohead")
    pairs = (await session.execute(text(_NEWEST_LISTS + """
        SELECT DISTINCT LEAST(h, a), GREATEST(h, a) FROM (
            SELECT (item->'teams'->'home'->>'id')::int AS h, (item->'teams'->'away'->>'id')::int AS a
            FROM newest, jsonb_array_elements(COALESCE(payload->'response', '[]'::jsonb)) item
            WHERE season = :season AND league = ANY(:leagues)) x
        WHERE h IS NOT NULL AND a IS NOT NULL
    """), {"season": newest, "leagues": [int(lg["api_football"]) for lg in cfg("leagues")]})).all()
    rows = [{"provider": "api_football", "kind": spec["kind"], "endpoint": spec["endpoint"], "params": {"h2h": f"{a}-{b}"},
             "label": f"{spec['label']}: clubs {a} and {b}", "priority": spec["priority"], "status": "pending"}
            for a, b in pairs]
    return await _insert_new(session, rows)


async def _queue_predictions(session: AsyncSession, newest: int, now: datetime | None = None) -> int:
    """API-Football's own prediction for each of our matches kicking off within days_ahead. Stored only: never
    parsed, never a model input (settings stored_only_endpoints)."""
    spec = cfg("collector.providers.api_football.predictions")
    now = now or datetime.now(UTC)
    fixtures = (await session.execute(text(_NEWEST_LISTS + """
        SELECT item->'fixture'->>'id', item->'teams'->'home'->>'name', item->'teams'->'away'->>'name'
        FROM newest, jsonb_array_elements(COALESCE(payload->'response', '[]'::jsonb)) item
        WHERE season = :season AND league = ANY(:leagues) AND item->'fixture'->'status'->>'short' = ANY(:upcoming)
          AND (item->'fixture'->>'date')::timestamptz BETWEEN CAST(:now AS timestamptz) AND CAST(:until AS timestamptz)
    """), {"season": newest, "leagues": [int(lg["api_football"]) for lg in cfg("leagues")],
           "upcoming": list(cfg("collector.providers.api_football.statuses_upcoming")), "now": now,
           "until": now + timedelta(days=float(spec["days_ahead"]))})).all()
    rows = [{"provider": "api_football", "kind": spec["kind"], "endpoint": spec["endpoint"],
             "params": {"fixture": int(fixture)}, "label": f"{spec['label']}: {home} v {away}",
             "priority": spec["priority"], "status": "pending"} for fixture, home, away in fixtures if fixture]
    return await _insert_new(session, rows)


# ---------------------------------------------------------------------------
# Running one request
# ---------------------------------------------------------------------------

def _items(payload: Any) -> int | None:
    if isinstance(payload, dict) and isinstance(payload.get("csv"), str):  # CSV kept as text: rows below the header
        return max(0, len(payload["csv"].strip().splitlines()) - 1)
    if isinstance(payload, list):
        return len(payload)
    if isinstance(payload, dict):
        for key in ("response", "matches", "teams", "teams_list", "results", "seasons"):
            if isinstance(payload.get(key), list):
                return len(payload[key])
        if "teams" in payload and payload["teams"] is None:
            return 0
    return None


def _header_int(headers: httpx.Headers, name: str | None) -> int | None:
    value = headers.get(name) if name else None
    try:
        return int(float(value)) if value is not None else None
    except ValueError:
        return None


def _remaining(provider: str, headers: httpx.Headers) -> int | None:
    """Requests left, from the provider's remaining_header; with remaining_pattern, the number that regex captures
    (Bzzoiro's structured RateLimit header: "football";r=7213;t=52800)."""
    settings = cfg(f"collector.providers.{provider}", {})
    name = settings.get("remaining_header")
    value = headers.get(name) if name else None
    if value is not None and settings.get("remaining_pattern"):
        found = re.search(settings["remaining_pattern"], value)
        value = found.group(1) if found else None
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def classify(provider: str, status_code: int, payload: Any) -> tuple[str, str | None]:
    """-> (outcome, message). outcome: ok | unavailable | quota | auth | retry | failed."""
    if provider == "odds_api":
        from backend.collector.odds_api import classify as odds_api_classify

        own = odds_api_classify(status_code, payload)
        if own is not None:
            return own
    if provider == "bzzoiro":
        from backend.collector.bzzoiro import classify as bzzoiro_classify

        own = bzzoiro_classify(status_code, payload)
        if own is not None:
            return own
    if provider == "api_football" and status_code == 200 and isinstance(payload, dict):
        errors = payload.get("errors")
        if errors:
            message = json.dumps(errors)[:300]
            low = message.lower()
            # The per-minute limit ({"rateLimit": "Too many requests ... per minute"}) is a short wait, not the
            # day's quota (code review D4: it used to pause the provider until UTC midnight).
            if any(word in low for word in cfg("collector.rate_limit_words")):
                return "retry", message
            words = cfg("collector.error_words")
            if any(all(word in low for word in group) for group in words["quota"]):
                return "quota", message
            if any(word in low for word in words["auth"]):
                return "auth", message
            if any(word in low for word in words["unavailable"]):
                return "unavailable", message
            return "failed", message
    if status_code == 200:
        return "ok", None
    if status_code in (401,):
        return "auth", f"HTTP {status_code}: the key was refused"
    if status_code in (403, 404):
        return "unavailable", f"HTTP {status_code}: not available on the free plan"
    if status_code == 429:
        return "retry", "HTTP 429: too many requests, backing off"
    if status_code >= 500:
        return "retry", f"HTTP {status_code}: provider error"
    return "failed", f"HTTP {status_code}"


async def _store_raw(session: AsyncSession, provider: Provider, task: CollectorTask, response: httpx.Response,
                     payload: Any, requested_at: datetime) -> RawProviderObservation:
    """Keep the answer. One identical to the newest stored copy of the same request isn't stored again (code review
    D8: about 15 MB a day of copies): that copy's confirmed_at says it is still current, and received_at stays the
    time it was first seen (squads and other point-in-time readers use it). Providers in
    collector.raw_keep_every_copy keep every answer (the Odds API: each row is a price snapshot and a counted
    request)."""
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(body.encode()).hexdigest()
    safe_headers = {k: v for k, v in response.headers.items() if k.lower().startswith(("x-ratelimit", "x-requests", "date", "content-type"))}
    if provider.name not in cfg("collector.raw_keep_every_copy"):
        newest = (await session.execute(
            select(RawProviderObservation).where(
                RawProviderObservation.provider_name == provider.name, RawProviderObservation.endpoint == task.endpoint,
                RawProviderObservation.request_parameters == (task.params or {}))
            .order_by(RawProviderObservation.received_at.desc()).limit(1))).scalar_one_or_none()
        if newest is not None and newest.payload_hash == digest and newest.status in ("stored", "success"):
            newest.confirmed_at = datetime.now(UTC)
            newest.response_headers = safe_headers
            return newest
    raw = RawProviderObservation(
        provider_name=provider.name, endpoint=task.endpoint, request_id=str(uuid4()), entity_type=task.kind,
        provider_entity_id=None, requested_at=requested_at, received_at=datetime.now(UTC),
        request_parameters=task.params, response_headers=safe_headers,
        payload_format=provider.settings.get("payload_format", "json"),
        payload_hash=digest, payload=payload, status="stored",
        http_status=response.status_code,
    )
    session.add(raw)
    return raw


def parse_fixture_statistics(payload: Any) -> dict[str, dict[str, float]]:
    """API-Football /fixtures/statistics -> {provider team id: {stat name: number}} (incl. expected_goals)."""
    out: dict[str, dict[str, float]] = {}
    for block in (payload or {}).get("response") or []:
        team_id = str((block.get("team") or {}).get("id") or "")
        stats = {}
        for stat in block.get("statistics") or []:
            value = stat.get("value")
            if isinstance(value, str) and value.endswith("%"):
                value = value[:-1]
            try:
                stats[str(stat.get("type", "")).strip().lower().replace(" ", "_")] = float(value)
            except (TypeError, ValueError):
                continue
        if team_id and stats:
            out[team_id] = stats
    return out


async def store_fixture_statistics(session: AsyncSession, fixture_id: int, payload: Any) -> int:
    """Save per-team stats (incl. xG) on our match, if the fixture and teams are linked."""
    from backend.database.models import TeamMatchStats

    match_id = (await session.execute(select(ProviderEntityMapping.canonical_id).where(
        ProviderEntityMapping.provider_name == "api_football", ProviderEntityMapping.entity_type == "match",
        ProviderEntityMapping.provider_entity_id == str(fixture_id)))).scalar_one_or_none()
    if match_id is None:
        return 0
    stored = 0
    for provider_team, stats in parse_fixture_statistics(payload).items():
        team_id = (await session.execute(select(ProviderEntityMapping.canonical_id).where(
            ProviderEntityMapping.provider_name == "api_football", ProviderEntityMapping.entity_type == "team",
            ProviderEntityMapping.provider_entity_id == provider_team))).scalar_one_or_none()
        if team_id is None:
            continue
        prefixed = {f"af_{k}": v for k, v in stats.items()}  # kept apart from ESPN's own stat names
        statement = insert(TeamMatchStats).values(match_id=match_id, team_id=team_id, stats=prefixed)
        await session.execute(statement.on_conflict_do_update(
            constraint="uq_team_match_stats",
            set_={"stats": TeamMatchStats.stats.op("||")(statement.excluded.stats)}))
        stored += 1
    return stored


async def _after_store(session: AsyncSession, provider: Provider, task: CollectorTask, payload: Any) -> None:
    """Parse what we can right away. API-Football fixture lists register teams/fixtures (match details for
    them are queued at the next plan); match details become team stats and player rows; The Odds API's
    answers become prices (odds_quotes, source odds_api: payouts and reference prices only)."""
    if provider.name == "odds_api":
        from backend.collector.odds_api import store_payload

        await session.flush()
        await store_payload(session, task.kind, task.endpoint, payload)
        return
    if provider.name == "bzzoiro":
        from backend.collector.bzzoiro import after_store

        await after_store(session, task.kind, task.endpoint, task.params or {}, payload)
        return
    if provider.name == "api_football":
        from backend.collector import af_season_data

        # League-season and club answers (standings, player season stats, coaches...) -> af_* tables.
        if await af_season_data.parse(session, task.endpoint, task.params or {}, payload) is not None:
            if (task.params or {}).get("page") == 1:
                await session.flush()
                await queue_pages(session)  # the other pages, now that page 1 says how many
            return
    if provider.name == "api_football" and task.kind == "fixture_statistics":
        await store_fixture_statistics(session, int(task.params["fixture"]), payload)
        return
    if provider.name == "api_football" and task.kind == cfg("collector.providers.api_football.details.kind"):
        from backend.collector.af_details import store_details

        await store_details(session, payload)
        return
    if provider.name == "clubelo" and task.kind == cfg("collector.providers.clubelo.snapshot.kind"):
        from backend.collector.clubelo import queue_histories

        await queue_histories(session, payload)
        return
    if provider.name == "api_football" and task.kind == cfg("collector.providers.api_football.coverage.kind"):
        await session.flush()
        await apply_coverage(session)
        return
    if provider.name == "api_football" and task.kind in ("fixtures", "current_fixtures"):
        from backend.core.leagues import LEAGUES_BY_API_FOOTBALL
        from backend.identity.team_resolver import (
            link_fixtures_to_matches,
            resolve_unresolved_teams,
        )
        from backend.ingestion.api_football_sync import parse_fixtures, register_fixtures

        league = LEAGUES_BY_API_FOOTBALL.get(int(task.params.get("league", 0)))
        if league is not None:
            await register_fixtures(session, league, int(task.params["season"]), parse_fixtures(payload))
            await resolve_unresolved_teams(session)
            await link_fixtures_to_matches(session)
            from backend.identity.team_merge import merge_split_teams

            await merge_split_teams(session)  # one club split in two by a renamed team (football-data.co.uk)
        await session.flush()
        await expand_followups(session)  # this season's match details and clubs, queued straight away


def request_url(provider: Provider, endpoint: str) -> str:
    """The URL sent. A provider whose key is part of the path (key_in_path: TheSportsDB) gets it here, at send
    time, so it is never stored with the task or the raw answer (code review S7)."""
    parts = [provider.base_url.rstrip("/")]
    if provider.settings.get("key_in_path") and provider.key():
        parts.append(str(provider.key()).strip("/"))
    return "/".join([*parts, endpoint.lstrip("/")])


async def run_task(session: AsyncSession, provider: Provider, task: CollectorTask,
                   client: httpx.AsyncClient) -> str:
    check_endpoint(task.endpoint, provider.name)
    url = request_url(provider, task.endpoint)
    requested_at = datetime.now(UTC)
    task.attempts += 1
    params = dict(task.params or {})
    key_param = provider.settings.get("key_param")
    if key_param and provider.key():  # sent, never stored: raw request_parameters keep task.params only
        params[key_param] = provider.key()
    try:
        timeout = provider.settings.get("http_timeout_seconds")  # a slow provider's own limit, else the client's
        response = await client.get(url, params=params, headers=provider.headers(),
                                    timeout=float(timeout) if timeout else httpx.USE_CLIENT_DEFAULT)
    except httpx.HTTPError as exc:
        await _count_usage(session, provider.name, True, None)
        task.error = f"Network error: {type(exc).__name__}"
        task.status, task.retry_at = "pending", datetime.now(UTC) + retry_delay(task.attempts)  # never given up (D1)
        return "retry"
    if provider.settings.get("payload_format") == "csv":
        payload = {"csv": response.text}  # kept untouched as text (JSON can't hold CSV otherwise)
    else:
        try:
            payload = response.json()
        except ValueError:
            payload = None
    outcome, message = classify(provider.name, response.status_code, payload)
    remaining = _remaining(provider.name, response.headers)
    cost_header = provider.settings.get("cost_header")
    cost = _header_int(response.headers, cost_header) if cost_header else 1
    await _count_usage(session, provider.name, outcome != "ok", remaining, 1 if cost is None else cost)
    if remaining is not None:
        RUNTIME[provider.name]["remaining"] = remaining
        RUNTIME[provider.name]["remaining_day"] = utc_today()
    per_minute = response.headers.get("x-ratelimit-limit")
    if per_minute and per_minute.isdigit():
        RUNTIME[provider.name]["per_minute"] = int(per_minute)

    if outcome == "ok":
        # Raw first, always: the answer and its usage count are kept even if parsing it fails (code review D3).
        raw = await _store_raw(session, provider, task, response, payload, requested_at)
        task.status, task.items, task.error, task.done_at = "done", _items(payload), None, datetime.now(UTC)
        task.retry_at = None
        await session.commit()  # the request's count, the answer and the task are saved before any parsing
        try:
            async with session.begin_nested():
                await _after_store(session, provider, task, payload)
        except Exception as exc:  # parsed again from the stored answer later (reparse_failed), never fetched again
            log.exception("could not parse %s answer for %s", provider.name, task.label)
            raw.status, raw.error_message = PARSE_FAILED, f"{type(exc).__name__}: {exc}"[:1000]
            task.error = f"Stored, but parsing failed (parsed again later): {type(exc).__name__}: {exc}"[:300]
    elif outcome == "unavailable":
        task.status, task.error, task.done_at = "unavailable", message, datetime.now(UTC)
    elif outcome in ("quota", "auth"):
        task.attempts -= 1  # not the task's fault
        task.error = message
    elif outcome == "retry":  # 429, 5xx, the per-minute limit: wait and try again, never give up (D1)
        task.error, task.status = message, "pending"
        task.retry_at = datetime.now(UTC) + retry_delay(task.attempts)
    else:
        task.error = message
        task.status = "failed" if task.attempts >= cfg("collector.max_attempts") else "pending"
        task.retry_at = (failed_retry_at(provider.name, task.kind) if task.status == "failed"
                         else datetime.now(UTC) + retry_delay(task.attempts))
    return outcome


PARSE_FAILED = "parse_failed"  # raw_provider_observations.status of an answer whose parsing failed (a name)


async def prune_superseded(session: AsyncSession) -> int:
    """Delete stored copies of a request that a newer copy replaced more than keep_days ago (code review D8), for the
    lists in collector.prune_superseded whose readers only ever take the newest copy (fixture and match lists
    refreshed hourly). Lists read point-in-time (injuries, squads) are never pruned. At most `batch` per re-plan."""
    rules = cfg("collector.prune_superseded")
    deleted = 0
    for rule in rules["lists"]:
        result = await session.execute(text("""
            DELETE FROM raw_provider_observations WHERE id IN (
                SELECT id FROM (
                    SELECT id, received_at, row_number() OVER (PARTITION BY endpoint, request_parameters
                                                               ORDER BY received_at DESC) AS n
                    FROM raw_provider_observations
                    WHERE provider_name = :provider AND endpoint LIKE :endpoint AND request_parameters ? :param
                      AND status IN ('stored', 'success')) copies
                WHERE n > 1 AND received_at < now() - make_interval(days => :keep)
                LIMIT :batch)"""), {"provider": rule["provider"], "endpoint": rule["endpoint"],
                                    "param": rule["param"], "keep": int(rules["keep_days"]),
                                    "batch": int(rules["batch"])})
        deleted += result.rowcount or 0
    return deleted


async def reparse_failed(session: AsyncSession) -> dict[str, int]:
    """Parse again the stored answers whose parsing failed (code review D3), at most collector.reparse_batch per
    re-plan, oldest first. Nothing is fetched: the answer is already here."""
    from types import SimpleNamespace

    rows = (await session.execute(
        select(RawProviderObservation).where(RawProviderObservation.status == PARSE_FAILED)
        .order_by(RawProviderObservation.received_at).limit(cfg("collector.reparse_batch")))).scalars().all()
    counts = {"reparsed": 0, "still_failing": 0}
    for raw in rows:
        provider = PROVIDERS.get(raw.provider_name)
        if provider is None:
            continue
        task = SimpleNamespace(kind=raw.entity_type, endpoint=raw.endpoint, params=raw.request_parameters or {},
                               label=f"{raw.provider_name} {raw.endpoint}")
        try:
            async with session.begin_nested():
                await _after_store(session, provider, task, raw.payload)
            raw.status, raw.error_message = "stored", None
            counts["reparsed"] += 1
        except Exception as exc:
            raw.error_message = f"{type(exc).__name__}: {exc}"[:1000]
            counts["still_failing"] += 1
    return counts


# ---------------------------------------------------------------------------
# The loop
# ---------------------------------------------------------------------------

def _next_utc_midnight() -> datetime:
    now = datetime.now(UTC)
    return datetime(now.year, now.month, now.day, tzinfo=UTC) + timedelta(days=1)


async def next_task(session: AsyncSession, provider: str, only_kinds: list[str] | None = None) -> CollectorTask | None:
    """The provider's next pending request (lowest priority, then oldest), skipping kinds on hold;
    with `only_kinds`, only those kinds (the reserve kept for refreshes)."""
    query = select(CollectorTask).where(CollectorTask.provider == provider, CollectorTask.status == "pending",
                                        (CollectorTask.retry_at.is_(None)) | (CollectorTask.retry_at <= func.now()))
    if only_kinds is not None:
        query = query.where(CollectorTask.kind.in_(only_kinds))
    held = held_kinds(provider)
    if held:
        query = query.where(CollectorTask.kind.not_in(held))
    return (await session.execute(
        query.order_by(CollectorTask.priority, CollectorTask.id).limit(1).with_for_update(skip_locked=True)
    )).scalar_one_or_none()


async def idle_wait(replan_at: datetime | None, now: datetime | None = None) -> float:
    """Seconds to sleep when no request ran (code review D9: the loop asked the database every second per provider
    even with nothing to do): until the next thing that can change that (a provider's pacing or pause ends, a
    task's retry time, the next re-plan), at least 1 s and at most collector.idle_max_sleep_seconds (tasks the
    dashboard adds, a switch turned on)."""
    now = now or datetime.now(UTC)
    cap = float(cfg("collector.idle_max_sleep_seconds"))
    moments = [m for m in (replan_at, *(r.get(k) for r in RUNTIME.values() for k in ("next_at", "paused_until")))
               if m is not None and m > now]
    async with AsyncSessionFactory() as session:
        retry = (await session.execute(select(func.min(CollectorTask.retry_at)).where(
            CollectorTask.status == "pending", CollectorTask.retry_at > now))).scalar()
    if retry is not None:
        moments.append(retry)
    if not moments:
        return cap
    return max(1.0, min(cap, (min(moments) - now).total_seconds()))


async def tick(client: httpx.AsyncClient) -> int:
    """Run at most one request per provider whose turn it is. Returns how many ran."""
    ran = 0
    now = datetime.now(UTC)
    async with AsyncSessionFactory() as session:
        state = await get_state(session)
        if not state["enabled"]:
            return 0
        for name, provider in PROVIDERS.items():
            settings, runtime = state["providers"][name], RUNTIME[name]
            if not settings["enabled"] or not provider.configured():
                continue
            if runtime.get("paused_until") and now < runtime["paused_until"]:
                continue
            if runtime.get("next_at") and now < runtime["next_at"]:
                continue
            budget = daily_budget(name, settings["daily_budget"])
            used = max(await used_today(session, name), reported_used(name))
            if provider.settings.get("monthly_quota"):
                budget = min(budget, await credit_allowance(session, name, used))
            free = list(provider.settings.get("free_kinds") or [])
            if used >= budget and not free:
                runtime["paused_until"], runtime["reason"] = _next_utc_midnight(), "Daily budget used up"
                continue
            # The last backfill_reserve requests of the day are kept for refreshes (current season lists).
            reserved = used >= budget - backfill_reserve(name, budget)
            task = await next_task(session, name, free if used >= budget else refresh_kinds(name) if reserved else None)
            if task is not None and free and used + task_cost(name, task.kind) > budget:
                # Not enough credits left today for this one: only requests that cost nothing still run.
                task = await next_task(session, name, free)
                if task is None:
                    runtime["reason"] = "Today's credits are used up (the rest waits for tomorrow)"
                    continue
            if task is None:
                runtime["reason"] = ("Today's budget is used up (requests that cost nothing still run)"
                                     if used >= budget else
                                     "Back-fill done for today (the rest of the budget is kept for refreshes)"
                                     if reserved else "Queue empty"
                                     + (" (the rest is on hold in settings)" if held_kinds(name) else ""))
                continue
            task_id, label = task.id, task.label
            error = None
            try:
                outcome = await run_task(session, provider, task, client)
                error = task.error if outcome != "ok" else None
                await session.commit()
            except Exception as exc:
                # One answer we can't parse must never stall the queue (or the other providers behind it):
                # the task is counted as a failed attempt and the loop moves on.
                log.exception("collector task %s (%s) failed", task_id, label)
                await session.rollback()
                error = f"Could not store the answer: {type(exc).__name__}: {exc}"
                await mark_attempt_failed(session, task_id, error)
                await session.commit()
                outcome = "failed"
            ran += 1
            runtime.update({"last_at": datetime.now(UTC), "last_task": label, "last_outcome": outcome,
                            "last_error": error[:300] if error else None,
                            "reason": None, "next_at": datetime.now(UTC) + timedelta(seconds=interval_s(name))})
            if outcome not in ("ok", "unavailable"):  # problems go to the app's log; quota/auth also pause below
                log.log(logging.ERROR if outcome == "auth" else logging.WARNING, "%s: %s %s: %s", name, label,
                        outcome, error or "", extra={"context": {"provider": name, "task_id": task_id,
                                                                 "outcome": outcome}})
            if outcome == "quota":
                runtime["paused_until"], runtime["reason"] = _next_utc_midnight(), "Provider says today's quota is used up"
            elif outcome == "auth":
                runtime["paused_until"] = datetime.now(UTC) + timedelta(hours=1)
                runtime["reason"] = "Key refused; check it in .env"
            elif outcome == "retry":
                runtime["next_at"] = datetime.now(UTC) + timedelta(seconds=cfg("collector.retry_after_seconds"))
    return ran


async def mark_attempt_failed(session: AsyncSession, task_id: int, message: str) -> None:
    """One more failed attempt for a task (failed for good after collector.max_attempts)."""
    attempts = CollectorTask.attempts + 1
    give_up = attempts >= cfg("collector.max_attempts")
    await session.execute(update(CollectorTask).where(CollectorTask.id == task_id).values(
        attempts=attempts, error=message[:300], status=case((give_up, "failed"), else_="pending"),
        retry_at=func.now() + case((give_up, timedelta(hours=cfg("collector.failed_retry_hours"))),
                                   else_=timedelta(minutes=cfg("collector.retry_backoff_minutes")))))


def task_cost(name: str, kind: str) -> int:
    """Credits one request of this kind costs (providers that charge credits); 1 otherwise."""
    if name == "odds_api":
        from backend.collector.odds_api import task_cost as odds_api_cost

        return odds_api_cost(kind)
    return 1


async def credit_allowance(session: AsyncSession, name: str, used: int) -> int:
    """Credits a monthly-quota provider may use today, from the credits it last said were left."""
    from backend.collector.odds_api import monthly_allowance

    remaining = RUNTIME[name].get("remaining")
    if remaining is None:
        remaining = (await session.execute(
            select(ProviderUsage.remaining_reported).where(ProviderUsage.provider == name,
                                                           ProviderUsage.remaining_reported.is_not(None))
            .order_by(ProviderUsage.day.desc()).limit(1))).scalar_one_or_none()
        if remaining is not None:
            RUNTIME[name]["remaining"] = remaining
    return monthly_allowance(remaining, used, utc_today())


def daily_limit(name: str) -> int:
    """Requests a day the provider's plan allows: what its /status reported (API-Football), else settings."""
    status = RUNTIME[name].get("plan_status") or {}
    limit = status.get("limit_day") or PROVIDERS[name].plan_daily_limit
    return int(limit) if limit is not None else 10 ** 9


def paid_plan(name: str, today: date | None = None) -> bool:
    """Whether a paid plan (settings paid_plans) is active: what /status last said, else the date (pro_ends).
    Providers without paid_plans in settings are always on the plan their settings describe."""
    settings = PROVIDERS[name].settings
    if not settings.get("paid_plans"):
        return True
    status = RUNTIME[name].get("plan_status") or {}
    if status.get("plan"):
        return status["plan"] in settings["paid_plans"] and status.get("active") is not False
    return (today or utc_today()) <= date.fromisoformat(settings["pro_ends"])


def daily_budget(name: str, saved: int) -> int:
    """Requests the collector may make today: the owner's budget (Data sources page), capped by the plan's daily
    limit less quota_headroom while a paid plan is active, and by budget_after_pro once it has ended (the free
    plan's limits, by itself)."""
    settings = PROVIDERS[name].settings
    limit = daily_limit(name)
    if not paid_plan(name):
        return max(0, min(int(saved), int(settings["budget_after_pro"]), limit))
    return max(0, min(int(saved), limit - int(settings.get("quota_headroom") or 0)))


def reported_used(name: str) -> int:
    """Requests the provider says were used today, by anyone with the key (CLI, a second client): from the last
    response's remaining-requests header and API-Football's /status. 0 if it said nothing today."""
    runtime, today, used = RUNTIME[name], utc_today(), 0
    if not PROVIDERS[name].settings.get("remaining_is_daily"):  # e.g. The Odds API's credits left this month
        return 0
    limit = daily_limit(name)
    if runtime.get("remaining") is not None and runtime.get("remaining_day") == today:
        used = max(used, limit - int(runtime["remaining"]))
    status = runtime.get("plan_status") or {}
    if status.get("current") is not None and status.get("checked_day") == today:
        used = max(used, int(status["current"]))
    return max(used, 0)


def backfill_reserve(name: str, budget: int) -> int:
    """Requests at the end of the day kept for refresh kinds: backfill_reserve, at most backfill_reserve_share of
    the budget (code review D9: on the free plan the reserve of 400 was larger than the whole budget of 100)."""
    settings = PROVIDERS[name].settings
    reserve = int(settings.get("backfill_reserve") or 0)
    share = settings.get("backfill_reserve_share")
    return min(reserve, int(budget * float(share))) if share is not None else reserve


def interval_s(name: str) -> float:
    """Seconds between requests: the settings' fastest pace, slower if the plan's per-minute limit (from the
    last response's headers) asks for it, using only rate_share of that limit."""
    provider = PROVIDERS[name]
    per_minute = RUNTIME[name].get("per_minute")
    share = provider.settings.get("rate_share")
    if per_minute and share:
        return max(provider.min_interval_s, 60.0 / (per_minute * share))
    return provider.min_interval_s


async def check_plan(client: httpx.AsyncClient) -> dict[str, Any] | None:
    """API-Football's /status (not counted against the quota): plan name, end date and daily limit, so the
    collector follows the plan by itself when Pro ends. None if the call fails."""
    provider = PROVIDERS.get("api_football")
    if provider is None or not provider.configured():
        return None
    try:
        response = await client.get(f"{provider.base_url.rstrip('/')}/status", headers=provider.headers())
        body = (response.json() or {}).get("response") or {}
    except (httpx.HTTPError, ValueError, AttributeError):
        return None
    if not isinstance(body, dict) or not body.get("subscription"):
        return None
    requests = body.get("requests") or {}
    status = {"plan": body["subscription"].get("plan"), "end": body["subscription"].get("end"),
              "active": body["subscription"].get("active"), "limit_day": requests.get("limit_day"),
              "current": requests.get("current"), "checked_day": utc_today()}
    RUNTIME["api_football"]["plan_status"] = status
    return status


async def loop() -> None:
    """The collector loop, as the only copy across processes and restarted if it ever stops (code review D5, L6):
    its pacing and quota pauses live in this process's memory, so two copies would double the pace."""
    from backend.core.supervisor import supervised

    await supervised("The collector loop", "collector", "sportsanalyzer.collector_loop", _loop)


async def _loop() -> None:
    load_dotenv(ENV_FILE)
    await asyncio.sleep(cfg("collector.startup_delay_seconds"))  # let the server finish starting
    planned_at: datetime | None = None
    LOOP.update(started_at=datetime.now(UTC), last_pass_at=None, last_error=None, last_error_at=None)
    async with httpx.AsyncClient(timeout=cfg("collector.http_timeout_seconds"),
                                 headers={"User-Agent": cfg("app.user_agent")}) as client:
        while True:
            try:
                # Re-plan often: new seasons, refreshes that are due, match details for newly finished fixtures.
                due = timedelta(minutes=float(cfg("collector.replan_minutes")))
                if planned_at is None or datetime.now(UTC) - planned_at >= due:
                    async with AsyncSessionFactory() as session:
                        if (await get_state(session))["enabled"]:
                            await check_plan(client)
                            await plan(session)
                            await session.commit()
                            await reparse_failed(session)
                            await session.commit()
                            await prune_superseded(session)
                            await session.commit()
                            if "api_football" in PROVIDERS:
                                from backend.collector.af_season_data import catch_up

                                await catch_up(session)
                                await session.commit()
                            planned_at = datetime.now(UTC)
                ran = await tick(client)
                LOOP["last_pass_at"] = datetime.now(UTC)
                wait = 1.0 if ran else await idle_wait(planned_at + due if planned_at else None)
            except Exception as exc:
                log.exception("collector tick failed")
                LOOP.update(last_error=f"{type(exc).__name__}: {str(exc)[:300]}", last_error_at=datetime.now(UTC))
                await asyncio.sleep(cfg("collector.error_pause_seconds"))
                wait = 1.0
            await asyncio.sleep(wait)


def _plan_text(name: str) -> str:
    """The plan as the provider reports it (API-Football /status), else the settings' description."""
    status = RUNTIME[name].get("plan_status")
    if not status:
        return PROVIDERS[name].plan
    end = str(status.get("end") or "")[:10]
    return f"{status.get('plan')} (reported by the provider){' until ' + end if end else ''}: "            f"{status.get('limit_day')} requests/day" + (f", {RUNTIME[name]['per_minute']}/minute"
                                                       if RUNTIME[name].get("per_minute") else "")


def health(*, failed: int, **kwargs: Any) -> dict[str, str]:
    """`_health`, plus how many requests failed, whatever the state (code review D1: the card went back to "working"
    after the next success elsewhere, hiding a league whose requests had failed). They are queued again by
    themselves (requeue_stuck)."""
    status = _health(failed=failed, **kwargs)
    if failed and status["state"] not in ("off", "failing"):
        status["text"] += f" · {failed:,} failed (tried again later by themselves)"
    return status


def _health(*, master: bool, enabled: bool, configured: bool, paused_until: datetime | None, reason: str | None,
            waiting: int, failed: int, last_request: datetime | None, last_outcome: str | None, last_error: str | None,
            errors_today: int, used: int, budget: int, running_since: datetime | None,
            last_success: datetime | None = None, now: datetime | None = None) -> dict[str, str]:
    """Is this provider really collecting? -> {state, text}. state: off | working | idle | paused | failing | stalled.

    Stalled = it has requests waiting and budget left, isn't paused, the collector has been running for a while,
    and still nothing was fetched for collector.health.stalled_minutes: the sign that something is stuck."""
    now = now or datetime.now(UTC)
    quiet = timedelta(minutes=float(cfg("collector.health.stalled_minutes")))
    ago = "never" if last_request is None else _ago(now - last_request)
    if not configured:
        return {"state": "off", "text": "Needs its key in .env"}
    if not master or not enabled:
        return {"state": "off", "text": "Off"}
    if paused_until and paused_until > now:
        return {"state": "paused", "text": f"Waiting: {reason or 'paused'} (resumes {paused_until:%H:%M} UTC)"}
    if last_outcome in ("retry", "failed", "auth", "quota") or (failed and not waiting and errors_today):
        # The last request that worked, not the last attempt: "last success 3 min ago" was shown for ClubElo, which
        # had never answered once (2026-12-15).
        success = "never" if last_success is None else _ago(now - last_success)
        return {"state": "failing", "text": f"Failing: {last_error or 'the last requests failed'} (last success {success})"}
    if waiting and used < budget and running_since and now - running_since > quiet \
            and (last_request is None or now - last_request > quiet):
        return {"state": "stalled", "text": f"Stalled: {waiting:,} requests waiting and budget left, but nothing "
                                            f"fetched for {ago.removesuffix(' ago')}"}
    if not waiting:
        return {"state": "idle", "text": f"Up to date (nothing waiting) · last request {ago}"}
    if used >= budget:
        return {"state": "paused", "text": f"Today's budget is used up · last request {ago}"}
    return {"state": "working", "text": f"Working · last request {ago}"}


def _ago(delta: timedelta) -> str:
    minutes = int(delta.total_seconds() // 60)
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{minutes} min ago"
    if minutes < 60 * 24:
        return f"{minutes // 60} h ago"
    return f"{minutes // (60 * 24)} d ago"


async def overview(session: AsyncSession) -> dict[str, Any]:
    """Everything the Data Sources page shows about the collector."""
    state = await get_state(session)
    counts = (await session.execute(
        select(CollectorTask.provider, CollectorTask.status, func.count()).group_by(CollectorTask.provider, CollectorTask.status)
    )).all()
    by_provider: dict[str, dict[str, int]] = {}
    for provider, status, n in counts:
        by_provider.setdefault(provider, {})[status] = n
    held_rows = (await session.execute(
        select(CollectorTask.provider, CollectorTask.kind, func.count())
        .where(CollectorTask.status == "pending").group_by(CollectorTask.provider, CollectorTask.kind)
    )).all()
    labels = {(name, f["kind"]): f["label"] for name in PROVIDERS for f in followup_settings(name)}
    on_hold: dict[str, list[dict[str, Any]]] = {}
    for provider, kind, n in held_rows:
        if provider in PROVIDERS and kind in held_kinds(provider):
            on_hold.setdefault(provider, []).append({"kind": kind, "label": labels.get((provider, kind), kind),
                                                     "pending": n})
    usage = {row.provider: row for row in (await session.execute(
        select(ProviderUsage).where(ProviderUsage.day == utc_today()))).scalars().all()}
    providers = []
    for name, p in PROVIDERS.items():
        runtime = RUNTIME[name]
        u = usage.get(name)
        recent = (await session.execute(
            select(CollectorTask).where(CollectorTask.provider == name, CollectorTask.done_at.is_not(None))
            .order_by(CollectorTask.done_at.desc()).limit(5))).scalars().all()
        last_error = (await session.execute(
            select(CollectorTask.error).where(CollectorTask.provider == name, CollectorTask.status == "failed",
                                              CollectorTask.error.is_not(None))
            .order_by(CollectorTask.id.desc()).limit(1))).scalar_one_or_none()
        queue = by_provider.get(name, {})
        held = sum(h["pending"] for h in on_hold.get(name, []))
        budget = daily_budget(name, state["providers"][name]["daily_budget"])
        if p.settings.get("monthly_quota"):
            budget = min(budget, await credit_allowance(session, name, u.requests if u else 0))
        last_request = runtime.get("last_at") or (recent[0].done_at if recent else None)
        last_success = (await session.execute(select(func.max(CollectorTask.done_at)).where(
            CollectorTask.provider == name, CollectorTask.status == "done"))).scalar_one_or_none()
        status = health(
            master=state["enabled"], enabled=state["providers"][name]["enabled"], configured=p.configured(),
            paused_until=runtime.get("paused_until"), reason=runtime.get("reason"),
            waiting=queue.get("pending", 0) - held, failed=queue.get("failed", 0), last_request=last_request,
            last_outcome=runtime.get("last_outcome"), last_error=runtime.get("last_error") or last_error,
            errors_today=u.errors if u else 0, used=u.requests if u else 0, budget=budget,
            running_since=LOOP.get("started_at"), last_success=last_success)
        providers.append({
            "name": name, "label": p.label, "plan": _plan_text(name), "collects": p.collects, "signup_url": p.signup_url,
            "needs_key": p.key_env is not None, "key_env": p.key_env, "configured": p.configured(),
            "plan_daily_limit": daily_limit(name) if p.plan_daily_limit is not None or
            runtime.get("plan_status") else None, **state["providers"][name],
            "used_today": u.requests if u else 0, "errors_today": u.errors if u else 0,
            "remaining_reported": u.remaining_reported if u else None,
            "counts_credits": bool(p.settings.get("cost_header")),
            "allowance_today": await credit_allowance(session, name, u.requests if u else 0)
            if p.settings.get("monthly_quota") else None,
            "queue": by_provider.get(name, {}), "on_hold": on_hold.get(name, []),
            "paused_until": runtime.get("paused_until"), "reason": runtime.get("reason"),
            "last_at": last_request, "last_task": runtime.get("last_task"), "health": status,
            "recent": [{"label": t.label, "status": t.status, "items": t.items, "error": t.error, "done_at": t.done_at}
                       for t in recent],
        })
    return {"enabled": state["enabled"], "providers": providers,
            "loop": {k: LOOP.get(k) for k in ("started_at", "last_pass_at", "last_error", "last_error_at")}}


async def reset_failed(session: AsyncSession, provider: str) -> int:
    result = await session.execute(update(CollectorTask).where(
        CollectorTask.provider == provider, CollectorTask.status == "failed").values(status="pending", attempts=0))
    return result.rowcount or 0
