"""Free-plan collector: stays within plan limits, never asks for odds, reads provider errors correctly."""

import pytest

from backend.collector.engine import classify, finished_fixture_ids
from backend.collector.providers import PROVIDERS, check_endpoint
from backend.core.settings import cfg


@pytest.mark.parametrize("name", list(PROVIDERS))
def test_budgets_and_pacing_stay_inside_free_plans(name) -> None:
    p = PROVIDERS[name]
    if p.plan_daily_limit is not None:
        assert p.default_daily_budget < p.plan_daily_limit  # headroom for manual use
    assert p.min_interval_s >= 3.0
    if name in ("api_football", "football_data_org"):  # both allow 10 requests per minute
        assert 60 / p.min_interval_s < 10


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


def test_api_football_only_asks_for_free_plan_seasons() -> None:
    seasons = {t.params["season"] for t in PROVIDERS["api_football"].planner()}
    assert seasons <= {2022, 2023, 2024}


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


# --- follow-up order and hold (2026-12-03: player stats ran ahead of every xG request) ---

def test_xg_runs_before_player_stats_and_player_stats_are_held() -> None:
    from backend.collector.engine import followup_settings, held_kinds

    offsets = {f["kind"]: f["priority_offset"] for f in followup_settings("api_football")}
    assert offsets["fixture_statistics"] < offsets["fixture_players"]
    assert held_kinds("api_football") == ["fixture_players"]  # no parser reads fixtures/players yet
    assert held_kinds("openligadb") == []


def test_every_xg_season_runs_before_any_player_stats() -> None:
    from backend.collector.engine import followup_priority, followup_settings

    follows = {f["kind"]: f for f in followup_settings("api_football")}
    seasons = cfg("collector.providers.api_football.seasons")
    newest = max(seasons)
    worst_xg = max(followup_priority(follows["fixture_statistics"], s, newest) for s in seasons)
    best_players = min(followup_priority(follows["fixture_players"], s, newest) for s in seasons)
    assert worst_xg < best_players


async def _fixture_list(session, fixture_ids, season):
    from datetime import UTC, datetime
    from uuid import uuid4

    from backend.database.models import RawProviderObservation

    payload = {"parameters": {"season": str(season)},
               "response": [{"fixture": {"id": f, "status": {"short": "FT"}}} for f in fixture_ids]}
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


async def test_stale_pending_followups_are_reprioritised(db_session) -> None:
    from sqlalchemy import select

    from backend.collector.engine import expand_followups, followup_priority, followup_settings
    from backend.database.models import CollectorTask

    newest = max(cfg("collector.providers.api_football.seasons"))
    stale = cfg("collector.followup_priority")  # what player stats got before xG existed
    db_session.add_all([_task("fixture_players", 1, stale), _task("fixture_players", 2, stale, status="done")])
    await db_session.flush()
    await _fixture_list(db_session, [1, 2], newest)

    counts = await expand_followups(db_session)
    assert counts == {"added": 2, "reprioritised": 1}  # xG for both fixtures; the pending player task fixed
    follows = {f["kind"]: f for f in followup_settings("api_football")}
    rows = {(t.kind, t.params["fixture"]): t for t in (await db_session.execute(select(CollectorTask))).scalars()}
    assert rows[("fixture_players", 1)].priority == followup_priority(follows["fixture_players"], newest, newest)
    assert rows[("fixture_players", 2)].priority == stale  # finished tasks are left as they were
    assert rows[("fixture_statistics", 1)].priority < rows[("fixture_players", 1)].priority
    assert await expand_followups(db_session) == {"added": 0, "reprioritised": 0}  # nothing left to change


async def test_next_task_skips_held_kinds(db_session, settings_override) -> None:
    from backend.collector.engine import next_task

    base = cfg("collector.followup_priority")
    db_session.add_all([_task("fixture_players", 7, base - 1), _task("fixture_statistics", 7, base)])
    await db_session.flush()
    assert (await next_task(db_session, "api_football")).kind == "fixture_statistics"

    follows = [dict(f, hold=False) for f in cfg("collector.providers.api_football.followups")]
    settings_override({"collector": {"providers": {"api_football": {"followups": follows}}}})
    assert (await next_task(db_session, "api_football")).kind == "fixture_players"  # released: lowest priority


async def test_overview_counts_held_tasks(db_session) -> None:
    from backend.collector.engine import overview

    db_session.add_all([_task("fixture_players", 8, 60), _task("fixture_players", 9, 60),
                        _task("fixture_statistics", 9, 50)])
    await db_session.flush()
    af = next(p for p in (await overview(db_session))["providers"] if p["name"] == "api_football")
    assert af["on_hold"] == [{"kind": "fixture_players", "label": "Player stats", "pending": 2}]
    assert af["queue"]["pending"] == 3
