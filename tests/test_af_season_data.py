"""Everything API-Football Pro offers for our leagues (2026-12-08): the new league-season and club requests, their
parsing into af_* tables, the Pro-aware budget, and API-Football's predictions staying out of every model."""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from backend.core.settings import cfg

ROOT = Path(__file__).resolve().parents[1]
AF = "collector.providers.api_football"


def _raw(endpoint: str, params: dict, payload: dict, received_at: datetime | None = None, kind: str = "x"):
    from backend.database.models import RawProviderObservation

    now = received_at or datetime.now(UTC)
    return RawProviderObservation(
        provider_name="api_football", endpoint=endpoint, request_id=str(uuid4()), entity_type=kind, requested_at=now,
        received_at=now, request_parameters=params, response_headers={}, payload_format="json",
        payload_hash=str(uuid4()), payload=payload, status="stored", http_status=200)


def _list(season: int, games: list[tuple[int, int, int, str, str]]) -> dict:
    """A fixtures?league=39&season= answer: (fixture, home, away, status, kickoff)."""
    return {"response": [{"fixture": {"id": f, "date": when, "status": {"short": st}},
                          "teams": {"home": {"id": h, "name": f"Club {h}"}, "away": {"id": a, "name": f"Club {a}"}}}
                         for f, h, a, st, when in games]}


# --- what is asked for ---------------------------------------------------------------------------

def test_every_new_endpoint_has_its_own_settings_and_never_asks_for_odds() -> None:
    from backend.collector.providers import check_endpoint

    settings = cfg(AF)
    specs = [*settings["season_endpoints"], *(settings[k] for k in ("team_season", "headtohead", "coach_trophies",
                                                                     "player_trophies", "predictions"))]
    for spec in specs:
        assert {"kind", "endpoint", "label", "priority"} <= set(spec)
        check_endpoint(spec["endpoint"], "api_football")
    wanted = {"teams", "standings", "teams/statistics", "players", "players/topscorers", "players/topassists",
              "players/topyellowcards", "players/topredcards", "fixtures/rounds", "fixtures/headtohead", "trophies",
              "predictions"}
    assert wanted <= {s["endpoint"] for s in specs}
    assert len({s["kind"] for s in specs}) == len(specs)  # one kind each


def test_predictions_are_stored_only_and_odds_stay_refused() -> None:
    from backend.collector.providers import check_endpoint

    check_endpoint("predictions", "api_football")  # stored_only_endpoints
    for endpoint in ("predictions", "odds", "odds/live", "predictions/odds"):
        with pytest.raises(ValueError):
            check_endpoint(endpoint, None if endpoint == "predictions" else "api_football")
    with pytest.raises(ValueError):
        check_endpoint("predictions", "football_data_org")  # only where settings allow it


def test_no_model_code_reads_api_football_predictions() -> None:
    """Owner rule: API-Football's predictions may be stored, never a model input."""
    kind = cfg(f"{AF}.predictions.kind")
    model_code = [*(ROOT / "backend" / "models").rglob("*.py"), ROOT / "backend" / "training.py",
                  ROOT / "backend" / "pipeline.py", ROOT / "backend" / "collector" / "af_season_data.py"]
    for path in model_code:
        source = path.read_text(encoding="utf-8")
        assert kind not in source and "stored_only" not in source, path.name
    from backend.collector.af_season_data import PARSERS

    assert "predictions" not in PARSERS


def test_refresh_rules_cover_the_current_season_kinds() -> None:
    from backend.collector.providers import refresh_rules

    rules = refresh_rules("api_football")
    for spec in [*cfg(f"{AF}.season_endpoints"), cfg(f"{AF}.team_season")]:
        assert rules[f"current_{spec['kind']}"] == pytest.approx(float(spec["refresh_days"]))
        assert spec["kind"] not in rules  # finished seasons are fetched once
    assert rules["current_fixtures"] == pytest.approx(cfg(f"{AF}.refresh_days.current_fixtures"))


async def test_followups_queue_pages_team_seasons_headtohead_and_predictions(db_session) -> None:
    from backend.collector.engine import (
        _queue_headtohead,
        _queue_predictions,
        _queue_team_seasons,
        queue_pages,
    )
    from backend.collector.providers import api_football_seasons
    from backend.database.models import CollectorTask

    newest = api_football_seasons()[0]
    soon = (datetime.now(UTC) + timedelta(hours=20)).isoformat()
    later = (datetime.now(UTC) + timedelta(days=30)).isoformat()
    db_session.add_all([
        _raw("fixtures", {"league": 39, "season": newest},
             _list(newest, [(1, 10, 20, "FT", "2026-08-16T14:00:00+00:00"), (2, 20, 10, "NS", soon),
                            (3, 30, 10, "NS", later)])),
        _raw("fixtures", {"league": 39, "season": newest - 1}, _list(newest - 1, [(9, 10, 40, "FT", "2025-08-16")])),
        _raw("players", {"league": 39, "season": newest, "page": 1}, {"paging": {"current": 1, "total": 3}, "response": []}),
    ])
    await db_session.flush()

    assert await queue_pages(db_session) == 2
    assert await _queue_team_seasons(db_session, newest) == 5  # 10, 20, 30 now; 10, 40 last season
    assert await _queue_headtohead(db_session, newest) == 2  # 10-20 (both legs once) and 10-30
    assert await _queue_predictions(db_session, newest) == 1  # only the match within days_ahead
    tasks = (await db_session.execute(select(CollectorTask))).scalars().all()
    pages = sorted(t.params["page"] for t in tasks if t.endpoint == "players")
    assert pages == [2, 3] and {t.kind for t in tasks if t.endpoint == "players"} == {"current_players"}
    team = {(t.params["season"], t.params["team"]): t for t in tasks if t.endpoint == "teams/statistics"}
    assert team[(newest, 10)].kind == "current_team_stats" and team[(newest - 1, 40)].kind == "team_stats"
    assert team[(newest, 10)].priority < team[(newest - 1, 40)].priority  # newest season first
    assert {t.params["h2h"] for t in tasks if t.kind == "headtohead"} == {"10-20", "10-30"}
    assert [t.params["fixture"] for t in tasks if t.kind == cfg(f"{AF}.predictions.kind")] == [2]
    assert await queue_pages(db_session) == 0  # nothing new


async def test_coverage_skips_season_endpoints_api_football_has_no_data_for(db_session) -> None:
    from backend.collector.engine import apply_coverage
    from backend.database.models import CollectorTask

    db_session.add(_raw("leagues", {"id": 39}, {"response": [{"seasons": [
        {"year": 2016, "coverage": {"standings": True, "players": False, "top_scorers": False, "injuries": True}}]}]}))
    for endpoint in ("standings", "players", "players/topscorers"):
        db_session.add(CollectorTask(provider="api_football", kind=endpoint, endpoint=endpoint,
                                     params={"league": 39, "season": 2016}, label=endpoint, priority=1, status="pending"))
    await db_session.flush()
    assert await apply_coverage(db_session) == 2
    status = {t.endpoint: t.status for t in (await db_session.execute(select(CollectorTask))).scalars()}
    assert status == {"standings": "pending", "players": "skipped", "players/topscorers": "skipped"}


# --- parsing ---------------------------------------------------------------------------------------

STANDINGS = {"response": [{"league": {"id": 39, "season": 2025, "standings": [[
    {"rank": 1, "team": {"id": 42, "name": "Arsenal"}, "points": 80, "goalsDiff": 40, "group": "Premier League",
     "form": "WWDWW", "description": "Promotion - Champions League", "update": "2026-05-25T00:00:00+00:00",
     "all": {"played": 38, "win": 24, "draw": 8, "lose": 6, "goals": {"for": 70, "against": 30}},
     "home": {"played": 19, "win": 14, "draw": 3, "lose": 2, "goals": {"for": 40, "against": 12}},
     "away": {"played": 19, "win": 10, "draw": 5, "lose": 4, "goals": {"for": 30, "against": 18}}}]]}}]}

TEAM_STATS = {"response": {"league": {"id": 39, "season": 2025}, "team": {"id": 42}, "form": "WDLW",
                           "fixtures": {"played": {"home": 19, "away": 19, "total": 38}},
                           "goals": {"for": {"average": {"total": "1.8"}, "minute": {"0-15": {"total": 5, "percentage": "7.1%"}}}},
                           "clean_sheet": {"total": 15}, "biggest": {"wins": {"home": "5-0"}},
                           "lineups": [{"formation": "4-3-3", "played": 30}]}}

PLAYERS = {"paging": {"current": 1, "total": 1}, "response": [{
    "player": {"id": 7, "name": "B. Saka", "birth": {"date": "2001-09-05"}, "nationality": "England",
               "height": "178 cm", "weight": "72 kg"},
    "statistics": [
        {"team": {"id": 42}, "league": {"id": 39, "season": 2025},
         "games": {"appearences": 35, "lineups": 33, "minutes": 2900, "position": "Attacker", "rating": "7.41"},
         "goals": {"total": 16, "assists": 9}, "passes": {"key": 70, "accuracy": 80}},
        {"team": {"id": 42}, "league": {"id": 2, "season": 2025}, "games": {"minutes": 700}}]}]}


async def test_standings_team_stats_and_player_seasons_are_parsed(db_session) -> None:
    from backend.collector.af_season_data import parse
    from backend.database.models import AfPlayerSeason, AfStanding, AfTeamSeason

    await parse(db_session, "standings", {"league": 39, "season": 2025}, STANDINGS)
    await parse(db_session, "teams/statistics", {"league": 39, "season": 2025, "team": 42}, TEAM_STATS)
    await parse(db_session, "players", {"league": 39, "season": 2025, "page": 1}, PLAYERS)
    await parse(db_session, "standings", {"league": 39, "season": 2025}, STANDINGS)  # again: updated, not doubled

    row = (await db_session.execute(select(AfStanding))).scalar_one()
    assert (row.rank, row.points, row.won, row.goals_for, row.goal_diff, row.home["won"]) == (1, 80, 24, 70, 40, 14)
    stats = (await db_session.execute(select(AfTeamSeason))).scalar_one().stats
    assert stats["fixtures_played_total"] == 38 and stats["goals_for_average_total"] == pytest.approx(1.8)
    assert stats["goals_for_minute_0-15_percentage"] == pytest.approx(7.1) and stats["formation_4-3-3"] == 30
    assert "biggest_wins_home" not in stats  # "5-0" is text, not a number
    player = (await db_session.execute(select(AfPlayerSeason))).scalar_one()  # the Champions League entry left out
    assert (player.appearances, player.minutes, player.rating, player.height_cm) == (35, 2900, pytest.approx(7.41), 178)
    assert player.birth_date == date(2001, 9, 5) and player.stats["goals_total"] == 16


async def test_top_lists_coaches_trophies_and_clubs_are_parsed(db_session) -> None:
    from backend.collector.af_season_data import parse
    from backend.database.models import (
        AfCoach,
        AfCoachSpell,
        AfSeasonLeader,
        AfTeam,
        AfTrophy,
        AfVenue,
    )

    top = {"response": [{"player": {"id": p, "name": f"P{p}"},
                         "statistics": [{"team": {"id": 42}, "league": {"id": 39}, "goals": {"total": g}}]}
                        for p, g in ((7, 20), (8, 18))]}
    await parse(db_session, "players/topscorers", {"league": 39, "season": 2025}, top)
    await parse(db_session, "players/topscorers", {"league": 39, "season": 2025}, {"response": top["response"][1:]})
    leaders = (await db_session.execute(select(AfSeasonLeader))).scalars().all()
    assert [(r.rank, r.af_player_id, r.value) for r in leaders] == [(1, 8, 18)]  # the list is replaced whole

    coachs = {"response": [{"id": 5, "name": "M. Arteta", "birth": {"date": "1982-03-26"}, "team": {"id": 42},
                            "career": [{"team": {"id": 42, "name": "Arsenal"}, "start": "2019-12-01", "end": None},
                                       {"team": {"id": 50, "name": "Man City"}, "start": "2016-07-01", "end": "2019-12-01"},
                                       {"team": {"id": 1}, "start": None}]}]}
    await parse(db_session, "coachs", {"team": 42}, coachs)
    assert (await db_session.execute(select(AfCoach))).scalar_one().birth_date == date(1982, 3, 26)
    assert await db_session.scalar(select(func.count()).select_from(AfCoachSpell)) == 2

    batched = {"response": [{"id": 5, "trophies": [{"league": "Premier League", "country": "England",
                                                    "season": "2022/2023", "place": "2nd Place"}]}]}
    await parse(db_session, "trophies", {"coachs": "5-6"}, batched)
    await parse(db_session, "trophies", {"coachs": "5-6"}, batched)  # same answer again: no duplicate
    await parse(db_session, "trophies", {"player": 7}, {"response": [{"league": "FA Cup", "country": "England",
                                                                     "season": "2019/2020", "place": "Winner"}]})
    trophies = {(t.entity, t.af_entity_id, t.place) for t in (await db_session.execute(select(AfTrophy))).scalars()}
    assert trophies == {("coach", 5, "2nd Place"), ("player", 7, "Winner")}

    await parse(db_session, "teams", {"league": 39, "season": 2025}, {"response": [{
        "team": {"id": 42, "name": "Arsenal", "code": "ARS", "country": "England", "founded": 1886, "national": False},
        "venue": {"id": 494, "name": "Emirates Stadium", "city": "London", "capacity": 60383, "surface": "grass"}}]})
    assert (await db_session.execute(select(AfTeam))).scalar_one().af_venue_id == 494
    assert (await db_session.execute(select(AfVenue))).scalar_one().capacity == 60383


async def test_catch_up_parses_stored_answers_once_in_order(db_session) -> None:
    from backend.collector.af_season_data import CURSOR_KEY, catch_up
    from backend.database.models import AfStanding, AppSetting

    await db_session.execute(AppSetting.__table__.delete().where(AppSetting.key == CURSOR_KEY))
    old = datetime.now(UTC) - timedelta(days=1)
    newer = {"response": [{"league": {**STANDINGS["response"][0]["league"], "standings": [[
        {**STANDINGS["response"][0]["league"]["standings"][0][0], "points": 81}]]}}]}
    db_session.add_all([_raw("standings", {"league": 39, "season": 2025}, STANDINGS, old),
                        _raw("standings", {"league": 39, "season": 2025}, newer),
                        _raw("fixtures/rounds", {"league": 39, "season": 2025}, {"response": ["Regular Season - 1"]})])
    await db_session.flush()
    assert (await catch_up(db_session))["parsed"] == 2  # rounds stay raw only
    assert (await db_session.execute(select(AfStanding))).scalar_one().points == 81  # the newest answer wins
    assert (await catch_up(db_session))["parsed"] == 0


# --- budget ----------------------------------------------------------------------------------------

@pytest.fixture
def af_runtime():
    from backend.collector.engine import RUNTIME

    saved = dict(RUNTIME["api_football"])
    RUNTIME["api_football"].clear()
    yield RUNTIME["api_football"]
    RUNTIME["api_football"].clear()
    RUNTIME["api_football"].update(saved)


def test_pro_uses_the_whole_quota_and_drops_to_the_free_budget_after(af_runtime) -> None:
    from backend.collector.engine import backfill_reserve, daily_budget, paid_plan

    settings = cfg(AF)
    af_runtime["plan_status"] = {"plan": "Pro", "active": True, "limit_day": 7500}
    assert paid_plan("api_football")
    assert daily_budget("api_football", 10 ** 6) == 7500 - settings["quota_headroom"]
    assert daily_budget("api_football", 1000) == 1000  # the owner's own lower budget still holds
    af_runtime["plan_status"] = {"plan": "Free", "active": True, "limit_day": 100}
    assert not paid_plan("api_football")
    budget = daily_budget("api_football", 7500)
    assert budget == min(settings["budget_after_pro"], 100) and budget <= 100
    assert backfill_reserve("api_football", budget) < budget  # code review D9
    af_runtime.clear()  # no /status answer yet: the date decides
    ends = date.fromisoformat(settings["pro_ends"])
    assert paid_plan("api_football", ends) and not paid_plan("api_football", ends + timedelta(days=1))


def test_requests_used_by_any_client_today_count(af_runtime) -> None:
    from backend.collector.engine import reported_used, utc_today

    af_runtime["plan_status"] = {"plan": "Pro", "limit_day": 7500, "current": 300, "checked_day": utc_today()}
    assert reported_used("api_football") == 300
    af_runtime.update(remaining=7000, remaining_day=utc_today())
    assert reported_used("api_football") == 500
    af_runtime.update(remaining=10, remaining_day=utc_today() - timedelta(days=1))  # yesterday's header
    af_runtime["plan_status"]["checked_day"] = utc_today() - timedelta(days=1)
    assert reported_used("api_football") == 0
    assert reported_used("odds_api") == 0  # a monthly credit count is not today's use


# --- coverage page ---------------------------------------------------------------------------------

def test_queue_summary_says_what_is_in_and_what_is_left() -> None:
    from backend.collector.af_coverage import queue_summary

    rows = [("current_standings", "done", 10), ("players", "pending", 300), ("players", "done", 50),
            ("players", "skipped", 4), ("headtohead", "failed", 1)]
    summary = {e["kind"]: e for e in queue_summary(rows)}
    assert summary["players"] == {"kind": "players", "label": "Player season stats", "done": 50, "waiting": 300,
                                  "failed": 0, "not_available": 4}
    assert summary["current_standings"]["label"].startswith("Standings (current season")
    assert queue_summary(rows)[0]["kind"] == "players"  # most waiting first


async def test_coverage_report_counts_the_new_data_per_league_and_season(db_session) -> None:
    from backend.collector.af_coverage import coverage_report
    from backend.collector.af_season_data import parse
    from backend.database.models import CollectorTask

    league = next(lg for lg in cfg("leagues") if lg["api_football"] == 39)
    db_session.add(_raw("fixtures", {"league": 39, "season": 2025},
                        _list(2025, [(1, 42, 20, "FT", "2025-08-16T14:00:00+00:00")])))
    db_session.add_all([CollectorTask(provider="api_football", kind="players", endpoint="players",
                                      params={"league": 39, "season": 2025, "page": p}, label=f"p{p}", priority=1,
                                      status="done" if p == 1 else "pending") for p in (1, 2, 3)])
    await db_session.flush()
    await parse(db_session, "standings", {"league": 39, "season": 2025}, STANDINGS)
    await parse(db_session, "players", {"league": 39, "season": 2025, "page": 1}, PLAYERS)
    report = await coverage_report(db_session)
    row = next(s for s in report["seasons"] if s["league"] == league["code"] and s["season"] == 2025)
    assert row["data"]["standings"] == 1 and row["data"]["player_seasons"] == 1
    assert row["requests"]["players"] == {"done": 1, "waiting": 2, "not_available": 0}
    assert report["collection"]["waiting"] >= 2 and "queue" in report
