"""API collector: stays within plan limits, never asks for odds, reads provider errors correctly."""

import pytest

from backend.collector.engine import classify, finished_fixture_ids
from backend.collector.providers import PROVIDERS, check_endpoint
from backend.core.settings import cfg


@pytest.mark.parametrize("name", list(PROVIDERS))
def test_budgets_and_pacing_stay_inside_plans(name) -> None:
    p = PROVIDERS[name]
    if p.plan_daily_limit is not None:
        assert p.default_daily_budget < p.plan_daily_limit  # headroom for manual use
    per_minute = p.settings.get("plan_per_minute")
    if per_minute:
        assert 60 / p.min_interval_s < per_minute
    else:  # no published limit: stay gentle
        assert p.min_interval_s >= 3.0


@pytest.mark.parametrize("name", list(PROVIDERS))
def test_planned_tasks_never_request_odds(name) -> None:
    tasks = PROVIDERS[name].planner()
    assert tasks
    for t in tasks:
        check_endpoint(t.endpoint)
        assert "odds" not in str(t.params).lower()


def test_odds_endpoints_are_refused() -> None:
    for endpoint in ("odds", "odds/live", "v4/bookmakers", "bets"):
        with pytest.raises(ValueError):
            check_endpoint(endpoint)


def test_api_football_asks_for_every_season_newest_first_only_for_our_leagues(monkeypatch) -> None:
    from backend.collector import providers

    monkeypatch.setattr(providers, "_season_start", lambda today=None: 2026)
    tasks = providers._api_football_tasks()
    ours = {lg["api_football"] for lg in cfg("leagues")}
    cover = [t for t in tasks if t.kind == "coverage"]
    assert {t.params["id"] for t in cover} == ours  # only the leagues we bet on
    lists = [t for t in tasks if t.kind != "coverage"]
    assert {t.params["league"] for t in lists} == ours
    first = cfg("collector.providers.api_football.first_season")
    assert {t.params["season"] for t in lists} == set(range(first, 2027))
    current = {t.kind for t in lists if t.params["season"] == 2026}
    older = {t.kind for t in lists if t.params["season"] < 2026}
    season_kinds = {"fixtures", "injuries", *(s["kind"] for s in cfg("collector.providers.api_football.season_endpoints"))}
    assert older == season_kinds and current == {f"current_{k}" for k in season_kinds}
    refresh = providers.refresh_rules("api_football")
    assert set(current) <= set(refresh) and not set(older) & set(refresh)  # finished seasons aren't re-fetched
    paged = [t for t in lists if t.endpoint == "players"]
    assert paged and all(t.params["page"] == 1 for t in paged)  # later pages once page 1 says how many
    # Coverage first, then season by season: every 2026 list before any 2025 one, 2024 before the older ones.
    assert max(t.priority for t in cover) < min(t.priority for t in lists)
    by_season = {}
    for t in lists:
        lo, hi = by_season.get(t.params["season"], (10 ** 9, -1))
        by_season[t.params["season"]] = (min(lo, t.priority), max(hi, t.priority))
    for season in range(first + 1, 2027):
        assert by_season[season][1] < by_season[season - 1][0]


def test_season_priority_puts_older_seasons_after_everything() -> None:
    from backend.collector.providers import season_priority

    settings = cfg("collector.providers.api_football")
    core = settings["core_seasons"]
    last_core = season_priority(settings["sidelined"]["priority"], 2026 - core + 1, 2026)
    first_old = season_priority(settings["lists"]["injuries"], 2026 - core, 2026)
    assert first_old > last_core
    # The current season's match details run before any club-level request and before last season's lists.
    details = season_priority(settings["details"]["priority"], 2026, 2026)
    assert details < settings["coaches"]["priority"] < season_priority(settings["lists"]["injuries"], 2025, 2026)


def test_pace_follows_the_plans_per_minute_limit() -> None:
    from backend.collector.engine import RUNTIME, daily_limit, interval_s

    runtime = RUNTIME["api_football"]
    saved = dict(runtime)
    try:
        runtime["per_minute"] = 10  # the free plan
        assert 60 / interval_s("api_football") < 10
        runtime["per_minute"] = 300
        assert interval_s("api_football") >= cfg("collector.providers.api_football.min_interval_seconds")
        runtime["plan_status"] = {"plan": "Free", "limit_day": 100}
        assert daily_limit("api_football") == 100  # Pro ended: the reported limit wins over settings
    finally:
        runtime.clear()
        runtime.update(saved)


def test_predictions_endpoint_is_refused() -> None:
    with pytest.raises(ValueError):  # API-Football's own predictions may lean on bookmaker prices
        check_endpoint("predictions")


@pytest.mark.parametrize(("provider", "status", "payload", "expected"), [
    ("api_football", 200, {"errors": {"requests": "You have reached the request limit for the day"}}, "quota"),
    ("api_football", 200, {"errors": {"plan": "Free plans do not have access to this season"}}, "unavailable"),
    ("api_football", 200, {"errors": {"token": "Error/Missing application key"}}, "auth"),
    ("api_football", 200, {"errors": [], "response": []}, "ok"),
    ("football_data_org", 403, {"message": "restricted"}, "unavailable"),
    ("football_data_org", 429, {}, "retry"),
    ("openligadb", 200, [], "ok"),
    ("openligadb", 503, None, "retry"),
])
def test_classify(provider, status, payload, expected) -> None:
    assert classify(provider, status, payload)[0] == expected


def test_finished_fixture_ids() -> None:
    payload = {"parameters": {"season": "2023"}, "response": [
        {"fixture": {"id": 1, "status": {"short": "FT"}}},
        {"fixture": {"id": 2, "status": {"short": "NS"}}},
        {"fixture": {"id": 3, "status": {"short": "PEN"}}},
    ]}
    assert finished_fixture_ids(payload) == [("1", 2023), ("3", 2023)]


# --- batched match details (Pro plan, 2026-12-04) ---

def test_detail_chunks_are_per_season_newest_first_and_skip_covered() -> None:
    from backend.collector.engine import detail_chunks

    fixtures = [(str(i), 2026 if i < 5 else 2025, f"2026-0{1 + i % 9}-01") for i in range(12)]
    chunks = detail_chunks(fixtures, covered={"0", "1"}, batch=2)
    assert [season for season, _ in chunks] == [2026, 2026, 2025, 2025, 2025, 2025][:len(chunks)]
    assert all(len(ids) <= 2 for _, ids in chunks)
    flat = [i for _, ids in chunks for i in ids]
    assert sorted(flat, key=int) == [str(i) for i in range(2, 12)] and len(set(flat)) == len(flat)


async def _fixture_list(session, fixture_ids, season, statuses=None):
    from datetime import UTC, datetime
    from uuid import uuid4

    from backend.database.models import RawProviderObservation

    statuses = statuses or ["FT"] * len(fixture_ids)
    payload = {"parameters": {"league": "39", "season": str(season)},
               "response": [{"fixture": {"id": f, "date": f"{season + 1}-01-0{1 + n % 9}T15:00:00+00:00",
                                         "status": {"short": st}}}
                            for n, (f, st) in enumerate(zip(fixture_ids, statuses, strict=True))]}
    now = datetime.now(UTC)
    session.add(RawProviderObservation(
        provider_name="api_football", endpoint="fixtures", request_id=str(uuid4()), entity_type="fixtures",
        requested_at=now, received_at=now, request_parameters={"league": 39, "season": season},
        response_headers={}, payload_format="json", payload_hash=str(uuid4()), payload=payload, status="stored",
        http_status=200))
    await session.flush()


def _task(kind, fixture, priority, status="pending"):
    from backend.database.models import CollectorTask

    endpoint = {"fixture_players": "fixtures/players", "fixture_statistics": "fixtures/statistics"}[kind]
    return CollectorTask(provider="api_football", kind=kind, endpoint=endpoint, params={"fixture": fixture},
                         label=f"{kind} {fixture}", priority=priority, status=status)


async def test_finished_fixtures_get_batched_details_and_old_tasks_are_superseded(db_session, settings_override) -> None:
    from sqlalchemy import select

    from backend.collector.engine import expand_followups
    from backend.collector.providers import api_football_seasons
    from backend.database.models import CollectorTask

    details = cfg("collector.providers.api_football.details")
    settings_override({"collector": {"providers": {"api_football": {"details": dict(details, fixture_batch=2)}}}})
    newest = api_football_seasons()[0]
    db_session.add_all([_task("fixture_players", 1, 60), _task("fixture_statistics", 2, 50, status="done")])
    await db_session.flush()
    await _fixture_list(db_session, [1, 2, 3, 4], newest, ["FT", "AET", "NS", "PEN"])
    await _fixture_list(db_session, [10], newest - 1)

    counts = await expand_followups(db_session)
    assert counts["added"] == 3 and counts["superseded"] == 1  # (4, 2) (1) for the newest season, (10) the one before
    rows = (await db_session.execute(select(CollectorTask))).scalars().all()
    tasks = [t for t in rows if t.kind == details["kind"]]
    asked = sorted(i for t in tasks for i in t.params["ids"].split("-"))
    assert asked == ["1", "10", "2", "4"]  # the not-started fixture (3) waits until it is finished
    assert all(t.endpoint == "fixtures" for t in tasks)
    by_ids = {t.params["ids"]: t for t in tasks}
    assert by_ids["10"].priority > max(t.priority for t in tasks if t.params["ids"] != "10")  # newest season first
    old = {(t.kind, t.params.get("fixture")): t.status for t in rows if t.kind != details["kind"]}
    assert old == {("fixture_players", 1): "superseded", ("fixture_statistics", 2): "done"}
    assert (await expand_followups(db_session))["added"] == 0  # nothing new to ask for


async def test_reserve_keeps_the_last_requests_for_refreshes(db_session) -> None:
    from backend.collector.engine import next_task, refresh_kinds
    from backend.database.models import CollectorTask

    db_session.add_all([
        CollectorTask(provider="api_football", kind="fixture_details", endpoint="fixtures", params={"ids": "1-2"},
                      label="details", priority=50, status="pending"),
        CollectorTask(provider="api_football", kind="current_fixtures", endpoint="fixtures",
                      params={"league": 39, "season": 2099}, label="current", priority=90, status="pending")])
    await db_session.flush()
    assert (await next_task(db_session, "api_football")).kind == "fixture_details"
    assert (await next_task(db_session, "api_football", refresh_kinds("api_football"))).kind == "current_fixtures"


DETAILS = {"parameters": {"ids": "77"}, "response": [{
    "fixture": {"id": 77, "date": "2025-03-01T15:00:00+00:00", "status": {"short": "FT"}},
    "goals": {"home": 2, "away": 1},
    "lineups": [{"team": {"id": 5}, "startXI": [{"player": {"id": 100}}]}],
    "statistics": [{"team": {"id": 5}, "statistics": [{"type": "expected_goals", "value": "1.73"},
                                                      {"type": "Ball Possession", "value": "61%"}]}],
    "players": [{"team": {"id": 5}, "players": [
        {"player": {"id": 100, "name": "A. Keeper"}, "statistics": [{
            "games": {"minutes": 90, "position": "G", "rating": "7.4", "substitute": False},
            "goals": {"total": None, "conceded": 1, "saves": 4}, "passes": {"total": 30, "accuracy": "80"},
            "cards": {"yellow": 0, "red": 0}}]},
        {"player": {"id": 101, "name": "B. Bench"}, "statistics": [{
            "games": {"minutes": None, "position": "M", "rating": None, "substitute": True}}]},
    ]}],
}]}


def test_player_rows_from_match_details() -> None:
    from backend.collector.af_details import player_rows

    rows = {r["af_player_id"]: r for r in player_rows(DETAILS["response"][0])}
    keeper, bench = rows[100], rows[101]
    assert keeper["started"] and keeper["minutes"] == 90 and keeper["rating"] == 7.4
    assert keeper["stats"]["goals_saves"] == 4 and keeper["stats"]["passes_accuracy"] == 80
    assert "goals_total" not in keeper["stats"]  # missing numbers are left out, not zero
    assert not bench["started"] and bench["minutes"] is None and bench["rating"] is None
    assert str(keeper["match_date"]) == "2025-03-01"
    assert not any("odd" in key for key in keeper["stats"])


async def test_store_details_writes_players(db_session) -> None:
    from sqlalchemy import select

    from backend.collector.af_details import store_details
    from backend.database.models import AfPlayerMatch

    counts = await store_details(db_session, DETAILS)
    assert counts["matches"] == 1 and counts["players"] == 2  # team stats need a linked match (none here)
    await store_details(db_session, DETAILS)  # again: updated, not duplicated
    rows = (await db_session.execute(select(AfPlayerMatch).where(AfPlayerMatch.af_fixture_id == 77))).scalars().all()
    assert len(rows) == 2


def test_csv_answers_are_kept_as_text_and_counted() -> None:
    from backend.collector.engine import _items

    assert _items({"csv": "Rank,Club\n1,A\n2,B\n"}) == 2
    assert _items({"csv": ""}) == 0


async def test_coverage_skips_empty_injury_lists_and_details(db_session) -> None:
    from datetime import UTC, datetime
    from uuid import uuid4

    from sqlalchemy import select

    from backend.collector.engine import apply_coverage, expand_followups
    from backend.collector.providers import api_football_seasons
    from backend.database.models import CollectorTask, RawProviderObservation

    newest = api_football_seasons()[0]
    league = cfg("leagues")[0]["api_football"]
    flags = {newest: {"injuries": True, "fixtures": {"statistics_fixtures": True}},
             newest - 1: {"injuries": False, "fixtures": {"statistics_fixtures": False, "statistics_players": False,
                                                          "lineups": False, "events": False}}}
    now = datetime.now(UTC)
    db_session.add(RawProviderObservation(
        provider_name="api_football", endpoint="leagues", request_id=str(uuid4()), entity_type="coverage",
        requested_at=now, received_at=now, request_parameters={"id": league}, response_headers={},
        payload_format="json", payload_hash=str(uuid4()), status="stored", http_status=200,
        payload={"response": [{"seasons": [{"year": y, "coverage": c} for y, c in flags.items()]}]}))
    db_session.add_all([CollectorTask(provider="api_football", kind="injuries", endpoint="injuries",
                                      params={"league": league, "season": y}, label=f"inj {y}", priority=1,
                                      status="pending") for y in flags])
    await db_session.flush()
    assert await apply_coverage(db_session) == 1
    status = {t.params["season"]: t.status for t in (await db_session.execute(
        select(CollectorTask).where(CollectorTask.kind == "injuries"))).scalars()}
    assert status == {newest: "pending", newest - 1: "skipped"}

    await _fixture_list(db_session, [501], newest)
    await _fixture_list(db_session, [502], newest - 1)  # same league (39 in the helper) only if it is ours
    await expand_followups(db_session)
    asked = {i for t in (await db_session.execute(select(CollectorTask).where(
        CollectorTask.kind == "fixture_details"))).scalars() for i in t.params["ids"].split("-")}
    if league == 39:
        assert asked == {"501"}  # no details for a season without coverage


def test_moved_kickoff_needs_more_than_the_tolerance() -> None:
    from datetime import UTC, datetime, timedelta

    from backend.collector.af_details import moved_kickoff

    tolerance = timedelta(minutes=cfg("collector.providers.api_football.kickoff_change_minutes"))
    ours = datetime(2026, 12, 5, 13, 0, tzinfo=UTC)
    assert moved_kickoff(ours, datetime(2026, 12, 4, 19, 0, tzinfo=UTC), tolerance)  # moved to the Friday
    assert not moved_kickoff(ours, ours + tolerance, tolerance)
    assert moved_kickoff(None, ours, tolerance)  # ours unknown: take API-Football's
    assert "NS" in cfg("collector.providers.api_football.statuses_upcoming")


def test_a_player_listed_twice_in_one_match_is_stored_once() -> None:
    from backend.collector.af_details import player_rows

    def entry(minutes):
        return {"player": {"id": 7, "name": "F. Artioli"}, "statistics": [{"games": {"minutes": minutes, "position": "M"}}]}

    item = {"fixture": {"id": 1601617, "date": "2026-11-24T19:30:00+00:00"},
            "players": [{"team": {"id": 863}, "players": [entry(36), entry(None)]}]}
    rows = player_rows(item)
    assert len(rows) == 1 and rows[0]["minutes"] == 36


async def test_a_task_that_cannot_be_stored_fails_after_max_attempts(db_session) -> None:
    from backend.collector.engine import mark_attempt_failed
    from backend.database.models import CollectorTask

    task = CollectorTask(provider="api_football", kind="fixture_details", endpoint="fixtures", params={"ids": "1"},
                         label="test", priority=1, status="pending")
    db_session.add(task)
    await db_session.flush()
    for _ in range(cfg("collector.max_attempts")):
        await mark_attempt_failed(db_session, task.id, "Could not store the answer: DBAPIError")
    await db_session.refresh(task)
    assert task.status == "failed" and task.attempts == cfg("collector.max_attempts") and "DBAPIError" in task.error


def test_health_tells_working_stalled_failing_and_waiting_apart() -> None:
    from datetime import UTC, datetime, timedelta

    from backend.collector.engine import health

    now = datetime(2026, 12, 4, 16, tzinfo=UTC)
    quiet = timedelta(minutes=cfg("collector.health.stalled_minutes"))
    base = dict(master=True, enabled=True, configured=True, paused_until=None, reason=None, waiting=1368, failed=0,
                last_outcome="ok", last_error=None, errors_today=0, used=205, budget=7300,
                running_since=now - 4 * quiet, now=now)
    assert health(**base, last_request=now - timedelta(minutes=1))["state"] == "working"
    # The 2026-12-04 stall: work waiting, budget left, nothing fetched for an hour.
    stalled = health(**base, last_request=now - timedelta(hours=1))
    assert stalled["state"] == "stalled" and "1 h" in stalled["text"]
    # Just restarted: not called stalled before the collector had a chance to run.
    assert health(**{**base, "running_since": now}, last_request=now - timedelta(hours=1))["state"] == "working"
    # ClubElo not answering: its only task failed.
    failing = health(**{**base, "waiting": 0, "failed": 1, "errors_today": 3, "last_outcome": None,
                        "last_error": "Network error: ConnectTimeout"}, last_request=None)
    assert failing["state"] == "failing" and "ConnectTimeout" in failing["text"]
    # "last success" is the last request that worked, never the last attempt (ClubElo, 2026-12-15).
    tried = health(**{**base, "last_outcome": "retry", "last_error": "Network error: ConnectError"},
                   last_request=now - timedelta(minutes=3))
    assert "last success never" in tried["text"]
    worked = health(**{**base, "last_outcome": "retry", "last_error": "x"}, last_request=now,
                    last_success=now - timedelta(minutes=5))
    assert "last success 5 min ago" in worked["text"]
    assert health(**{**base, "waiting": 0}, last_request=now)["state"] == "idle"
    assert health(**{**base, "used": 7300}, last_request=now - timedelta(hours=1))["state"] == "paused"
    assert health(**{**base, "enabled": False}, last_request=None)["state"] == "off"


def test_scraper_health_on_time_overdue_and_failed() -> None:
    from datetime import UTC, datetime, timedelta

    from backend.database.models import ScrapeRun
    from backend.scraping.auto import health

    now = datetime(2026, 12, 4, 16, tzinfo=UTC)
    recent = {"leagues": "", "date_from": "2026-11-24", "date_to": "2026-12-18"}

    def run(i, spider, minutes_ago, status="finished", args=None, stats=None):
        return ScrapeRun(id=i, spider=spider, status=status, args=args or {}, stats=stats or {"items": 10},
                         created_at=now - timedelta(minutes=minutes_ago), message=None)

    news = [run(10 + i, s, 20, stats={"items": 2000, "http_errors": {"405": 9, "301": 10}})
            for i, s in enumerate(cfg("news.spiders"))]
    ok = health([run(1, "espn_matches", 30, args=recent), *news], enabled=True, now=now)
    assert ok["state"] == "ok"
    assert any(j["refused"] == 9 and "9 pages refused" in j["text"] for j in ok["jobs"])  # 405s, not redirects
    late = health([run(1, "espn_matches", 60 * cfg("scraper.recent_every_hours") + 120, args=recent), *news],
                  enabled=True, now=now)
    assert late["state"] == "late" and late["jobs"][0]["state"] == "late"
    failed = health([run(1, "espn_matches", 30, status="failed", args=recent), *news], enabled=True, now=now)
    assert failed["state"] == "failed"
    assert health([], enabled=False, now=now)["state"] == "off"
