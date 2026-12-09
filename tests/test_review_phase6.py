"""Phase 6 of the 2026-12-06 code review (docs/review-phases.md): ready for API-Football Pro ending (2027-01-05).

D2 moved kick-offs keep being followed (ESPN when no fresh API-Football list covers a match); M3 input groups whose
data stopped arriving are dropped, frozen inputs go blank; D6 automatic team merges are recorded and can be undone,
automatic links can be unlinked; D8 identical answers aren't stored again, superseded list copies are pruned; D9 the
smaller data items (bad fdcuk rows, the news load lock, silent RSS feeds, an idle collector that sleeps).
"""

from __future__ import annotations

import inspect
import logging
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import httpx
import numpy as np
import pandas as pd
from sqlalchemy import func, select, text

from backend.collector import engine as collector
from backend.collector.af_details import apply_kickoffs
from backend.collector.fdorg_matches import newest_payloads
from backend.database.models import (
    Competition,
    Match,
    ProviderEntityMapping,
    RawProviderObservation,
    ScrapedItem,
    Season,
    Team,
    TeamMerge,
)
from backend.identity import team_merge
from backend.identity.team_resolver import resolve_mapping
from backend.models import ml
from backend.models.extra_inputs import (
    AF_STATS_FEATURES,
    AF_XG_FEATURES,
    XG_KEY,
    _af_form_features,
    _coach_features,
)
from backend.models.features import build_features
from tests.test_ml import two_leagues
from tests.test_review_phase3 import _Factory


async def _league(session, n_teams: int = 3) -> SimpleNamespace:
    comp = Competition(code="PH6", name="Phase 6 League", country="Testland", tier=1)
    session.add(comp)
    await session.flush()
    season = Season(competition_id=comp.id, start_year=2026, label="2026/27")
    teams = [Team(name=f"Club {i}", country="Testland") for i in range(n_teams)]
    session.add_all([season, *teams])
    await session.flush()
    return SimpleNamespace(comp=comp, season=season, teams=teams)


def _raw(provider: str, endpoint: str, params: dict, payload, received_at: datetime | None = None,
         digest: str = "h") -> RawProviderObservation:
    when = received_at or datetime.now(UTC)
    return RawProviderObservation(
        provider_name=provider, endpoint=endpoint, request_id=str(uuid4()), entity_type=endpoint,
        requested_at=when, received_at=when, request_parameters=params, response_headers={}, payload_format="json",
        payload_hash=digest, status="stored", http_status=200, payload=payload)


# ----------------------------------------------------------------------------- D2: moved kick-offs after Pro

async def _espn_fixture(session, event_id: str, kickoff: str, time_valid=True) -> None:
    session.add(ScrapedItem(spider="espn_matches", item_type="fixture", key=event_id, source_url="test",
                            data={"event_id": event_id, "kickoff": kickoff, "date": kickoff[:10], "completed": False,
                                  "status": "STATUS_SCHEDULED", "time_valid": time_valid}))


async def test_espn_moves_a_kickoff_no_fresh_api_football_list_covers(db_session) -> None:
    lg = await _league(db_session, 4)
    day = date.today() + timedelta(days=3)
    ours = datetime(day.year, day.month, day.day, 15, 0, tzinfo=UTC)
    moved = Match(competition_id=lg.comp.id, season_id=lg.season.id, match_date=day, kickoff_at=ours,
                  home_team_id=lg.teams[0].id, away_team_id=lg.teams[1].id, status="scheduled")
    placeholder = Match(competition_id=lg.comp.id, season_id=lg.season.id, match_date=day, kickoff_at=ours,
                        home_team_id=lg.teams[2].id, away_team_id=lg.teams[3].id, status="scheduled")
    db_session.add_all([moved, placeholder])
    await db_session.flush()
    for event, match in (("e1", moved), ("e2", placeholder)):
        db_session.add(ProviderEntityMapping(provider_name="espn", entity_type="match", provider_entity_id=event,
                                             provider_label=event, canonical_id=match.id, status="active"))
    await _espn_fixture(db_session, "e1", f"{day.isoformat()}T19:30Z")
    await _espn_fixture(db_session, "e2", f"{day.isoformat()}T05:00Z", time_valid=False)  # "TBD"
    # A stale API-Football list (Pro ended) says 15:00 for e1's fixture: it doesn't count any more.
    db_session.add(ProviderEntityMapping(provider_name="api_football", entity_type="match", provider_entity_id="900",
                                         provider_label="900", canonical_id=moved.id, status="active"))
    db_session.add(_raw("api_football", "fixtures", {"league": 1, "season": 2026},
                        {"response": [{"fixture": {"id": 900, "date": ours.isoformat(), "status": {"short": "NS"}}}]},
                        received_at=datetime.now(UTC) - timedelta(days=10)))
    await db_session.flush()

    counts = await apply_kickoffs(db_session)
    assert counts["moved_by_espn"] == 1
    assert moved.kickoff_at == datetime(day.year, day.month, day.day, 19, 30, tzinfo=UTC)
    assert placeholder.kickoff_at == ours  # a placeholder time moves nothing


async def test_a_fresh_api_football_list_wins_over_espn(db_session) -> None:
    lg = await _league(db_session, 2)
    day = date.today() + timedelta(days=3)
    ours = datetime(day.year, day.month, day.day, 15, 0, tzinfo=UTC)
    match = Match(competition_id=lg.comp.id, season_id=lg.season.id, match_date=day, kickoff_at=ours,
                  home_team_id=lg.teams[0].id, away_team_id=lg.teams[1].id, status="scheduled")
    db_session.add(match)
    await db_session.flush()
    db_session.add_all([
        ProviderEntityMapping(provider_name="espn", entity_type="match", provider_entity_id="e9", provider_label="e9",
                              canonical_id=match.id, status="active"),
        ProviderEntityMapping(provider_name="api_football", entity_type="match", provider_entity_id="901",
                              provider_label="901", canonical_id=match.id, status="active"),
        _raw("api_football", "fixtures", {"league": 2, "season": 2026},
             {"response": [{"fixture": {"id": 901, "date": f"{day.isoformat()}T17:00:00+00:00",
                                        "status": {"short": "NS"}}}]})])
    await _espn_fixture(db_session, "e9", f"{day.isoformat()}T19:30Z")
    await db_session.flush()
    counts = await apply_kickoffs(db_session)
    assert counts["moved"] == 1 and counts["moved_by_espn"] == 0
    assert match.kickoff_at.hour == 17


def test_espn_scoreboard_keeps_whether_the_time_is_real() -> None:
    from backend.core.leagues import LEAGUES_BY_CODE
    from backend.scraping.espn_parse import parse_scoreboard

    event = {"id": "1", "date": "2027-01-10T05:00Z", "status": {"type": {"completed": False, "name": "STATUS_SCHEDULED"}},
             "competitions": [{"timeValid": False, "competitors": [
                 {"homeAway": "home", "team": {"id": "10", "displayName": "A"}},
                 {"homeAway": "away", "team": {"id": "11", "displayName": "B"}}]}]}
    (fixture,) = parse_scoreboard({"events": [event]}, LEAGUES_BY_CODE["ENG2"])
    assert fixture["time_valid"] is False


# ----------------------------------------------------------------------------- M3: data that stopped arriving

def test_live_coverage_counts_upcoming_and_recent_matches() -> None:
    from backend.training import live_coverage

    cols = {c: [1.0, 1.0, np.nan, np.nan] for c in ("home_coach_days", "home_coach_changes_year", "away_coach_days",
                                                   "away_coach_changes_year")}
    feats = pd.DataFrame({"status": ["finished", "finished", "scheduled", "scheduled"],
                          "date": pd.to_datetime(["2026-01-01", "2026-12-01", "2026-12-10", "2026-12-12"]), **cols})
    assert live_coverage(feats, "coach") == {"upcoming": 0.0, "recent": 1.0}
    assert live_coverage(feats[feats["status"] == "finished"], "coach")["upcoming"] is None


def test_a_group_whose_data_stopped_arriving_is_not_kept(monkeypatch, settings_override) -> None:
    from backend import training

    settings_override({"training": {"auto_select_holdout_seasons": 1, "auto_select_seasons": 1, "warmup_days": 30,
                                    "auto_select_min_coverage": 0.0, "auto_select_min_gain": -1.0}})
    feats = build_features(two_leagues(4))
    coach = ["home_coach_days", "home_coach_changes_year", "away_coach_days", "away_coach_changes_year"]
    feats[coach] = 100.0
    recent = feats["date"] > feats["date"].max() - pd.Timedelta(days=cfg_days())
    feats.loc[recent, coach] = np.nan  # the feed froze, then went blank

    def fake_walk_forward(data, family, first, report, per_league=True):
        rows = ml.training_rows(data)
        rows = rows[rows["season"] >= first]
        return {"global": rows[["match_id"]].assign(p_home=0.4, p_draw=0.3, p_away=0.3, p_over25=0.5, p_btts=0.5,
                                                   exp_home_goals=1.3, exp_away_goals=1.1)}, None

    monkeypatch.setattr(ml, "walk_forward", fake_walk_forward)
    report = SimpleNamespace(stage=lambda *a: None, finish_model=lambda: None)
    chosen, tested = training.select_feature_groups(feats, report)
    assert chosen["coach"] is False
    assert tested["groups"]["coach"]["why"] == "its data no longer arrives for recent matches"
    assert tested["groups"]["coach"]["live_coverage"]["recent"] == 0.0


def cfg_days() -> int:
    from backend.core.settings import cfg

    return int(cfg("training.auto_select_recent_days"))


def test_af_form_goes_blank_after_too_many_matches_without_stats(settings_override) -> None:
    settings_override({"features": {"af_stats": {"max_missed_matches": 2, "max_age_days": 1000},
                                    "af_xg": {"max_missed_matches": 2, "max_age_days": 1000}}})
    from backend.core.settings import cfg

    named = list(dict(cfg("features.af_stats.stats")).values())
    days = pd.date_range("2026-08-01", periods=8, freq="7D")
    matches = pd.DataFrame({"match_id": range(1, 9), "date": days, "home_id": 1, "away_id": [2, 3] * 4,
                            "home_goals": 1, "away_goals": 0})
    stats = pd.DataFrame([{"match_id": m, "team_id": t, **{k: 10.0 for k in named}, XG_KEY: 1.2}
                          for m in range(1, 5) for t in (1, 2 if m % 2 else 3)])  # Pro ended after match 4
    out = _af_form_features(matches, stats)
    home = out[out["side"] == "home"].set_index("match_id")
    columns = [*AF_STATS_FEATURES, *AF_XG_FEATURES]
    assert home.loc[[5, 6, 7], columns].notna().all().all()  # 0, 1, 2 matches missed
    assert home.loc[8, columns].isna().all()                  # 3 missed: a frozen feed, unknown


def test_coach_inputs_go_blank_when_the_history_is_old(settings_override) -> None:
    settings_override({"features": {"coach": {"history_max_age_days": 21}}})
    coaches = pd.DataFrame({"team_id": [1], "coach": [7], "start": pd.to_datetime(["2025-07-01"]),
                            "fetched": pd.to_datetime(["2026-01-01"])})
    sides = pd.DataFrame({"match_id": [1, 2, 3], "side": "home", "team_id": 1,
                          "date": pd.to_datetime(["2025-10-01", "2026-01-10", "2026-03-01"])})
    out = _coach_features(sides, coaches).set_index("match_id")
    assert out.loc[1, "coach_days"] > 0 and out.loc[2, "coach_days"] > 0  # covered by the history
    assert np.isnan(out.loc[3, "coach_days"])  # fetched 2 months before: a sacking since would be missing


# ----------------------------------------------------------------------------- D6: merges and links can be undone

async def _split_club(session, settings_override) -> SimpleNamespace:
    settings_override({"identity": {"split_min_matches": 1}})
    lg = await _league(session, 3)
    old, kept, other = lg.teams  # "old" is the renamed club's old name, "kept" its current team
    day = date(2026, 9, 5)
    match = Match(competition_id=lg.comp.id, season_id=lg.season.id, match_date=day, home_team_id=old.id,
                  away_team_id=other.id, status="finished", home_goals=1, away_goals=0)
    session.add(match)
    session.add_all([
        ProviderEntityMapping(provider_name="api_football", entity_type="team", provider_entity_id="100",
                              provider_label="Kept", canonical_id=kept.id, status="active"),
        ProviderEntityMapping(provider_name="api_football", entity_type="team", provider_entity_id="200",
                              provider_label="Other", canonical_id=other.id, status="active"),
        ProviderEntityMapping(provider_name="api_football", entity_type="match", provider_entity_id="555",
                              provider_label="Kept v Other", status="unresolved",
                              context={"date": day.isoformat(), "home_id": "100", "away_id": "200",
                                       "home_goals": 1, "away_goals": 0})])
    await session.flush()
    return SimpleNamespace(old=old, kept=kept, other=other, match=match)


async def test_a_merge_is_recorded_and_can_be_undone_for_good(db_session, settings_override) -> None:
    s = await _split_club(db_session, settings_override)
    old_id, old_name = s.old.id, s.old.name
    assert await team_merge.find_split_teams(db_session) == [{"drop_id": old_id, "keep_id": s.kept.id, "votes": 1}]
    result = await team_merge.merge_split_teams(db_session)
    assert result["merged"][0]["moved"]["matches.home_team_id"] == 1
    db_session.expunge_all()
    assert await db_session.get(Team, old_id) is None
    merge = (await db_session.execute(select(TeamMerge))).scalar_one()
    assert merge.drop_name == old_name and merge.moved["matches.home_team_id"] == [s.match.id]
    linked = (await db_session.execute(select(ProviderEntityMapping).where(
        ProviderEntityMapping.provider_entity_id == "555"))).scalar_one()
    assert linked.canonical_id == s.match.id  # the provider's fixture was linked through the merge

    back = await team_merge.undo_merge(db_session, merge.id)
    assert back["matches.home_team_id"] == 1 and back["match_mappings_cleared"] == 1
    db_session.expunge_all()
    assert (await db_session.get(Team, old_id)).name == old_name
    assert (await db_session.get(Match, s.match.id)).home_team_id == old_id
    assert (await db_session.get(TeamMerge, merge.id)).undone_at is not None
    assert await team_merge.find_split_teams(db_session) == []  # never merged automatically again
    assert await team_merge.undo_merge(db_session, merge.id) == {}


async def test_an_automatic_link_can_be_unlinked(db_session, monkeypatch) -> None:
    from backend.api import routes_data

    lg = await _league(db_session, 2)
    match = Match(competition_id=lg.comp.id, season_id=lg.season.id, match_date=date(2026, 12, 20),
                  home_team_id=lg.teams[0].id, away_team_id=lg.teams[1].id, status="scheduled")
    db_session.add(match)
    await db_session.flush()
    team_link = ProviderEntityMapping(provider_name="odds_api", entity_type="team", provider_entity_id="Club Zero",
                                      provider_label="Club Zero", canonical_id=lg.teams[0].id, status="active",
                                      method="name_and_context", confidence=0.5)
    match_link = ProviderEntityMapping(provider_name="odds_api", entity_type="match", provider_entity_id="ev1",
                                       provider_label="Club Zero v Club 1", canonical_id=match.id, status="active",
                                       method="name_and_context", confidence=0.5)
    db_session.add_all([team_link, match_link])
    await db_session.flush()
    monkeypatch.setattr(routes_data, "AsyncSessionFactory", _Factory(db_session))

    review = await routes_data.identity_review()
    assert [u["label"] for u in review["unsure"]] == ["Club Zero"]
    assert (await routes_data.unmap(team_link.id))["match_links_cleared"] == 1
    db_session.expunge_all()
    team_link = await db_session.get(ProviderEntityMapping, team_link.id)
    assert team_link.status == "unresolved" and team_link.canonical_id is None
    assert team_link.context["not"] == [lg.teams[0].id]
    assert (await db_session.get(ProviderEntityMapping, match_link.id)).canonical_id is None


def test_the_resolver_never_relinks_an_unlinked_club() -> None:
    clubs = [SimpleNamespace(id=1, name="Club Zero"), SimpleNamespace(id=2, name="Club Two")]
    mapping = SimpleNamespace(provider_label="Club Zero", context={"not": [1]}, candidates=[], status="unresolved",
                              canonical_id=None, method=None, confidence=None)
    import asyncio

    asyncio.run(resolve_mapping(None, mapping, clubs, set()))
    assert [c["team_id"] for c in mapping.candidates] == [2]
    assert mapping.canonical_id is None


# ----------------------------------------------------------------------------- D8: the raw store

def _provider(name: str):
    return SimpleNamespace(name=name, settings={"payload_format": "json"})


async def test_an_identical_answer_is_not_stored_again(db_session) -> None:
    task = SimpleNamespace(endpoint="standings", kind="standings", params={"league": 39, "season": 2026})
    response = httpx.Response(200, headers={"x-ratelimit-remaining": "9"})
    first = await collector._store_raw(db_session, _provider("api_football"), task, response, {"r": [1]},
                                       datetime.now(UTC))
    await db_session.flush()
    again = await collector._store_raw(db_session, _provider("api_football"), task, response, {"r": [1]},
                                       datetime.now(UTC))
    assert again is first and again.confirmed_at is not None
    changed = await collector._store_raw(db_session, _provider("api_football"), task, response, {"r": [2]},
                                         datetime.now(UTC))
    await db_session.flush()
    assert changed is not first
    count = (await db_session.execute(select(func.count()).select_from(RawProviderObservation).where(
        RawProviderObservation.endpoint == "standings"))).scalar()
    assert count == 2


async def test_the_odds_api_keeps_every_copy(db_session) -> None:
    task = SimpleNamespace(endpoint="sports/x/odds", kind="odds", params={"regions": "eu"})
    response = httpx.Response(200)
    first = await collector._store_raw(db_session, _provider("odds_api"), task, response, {"p": 1}, datetime.now(UTC))
    await db_session.flush()
    second = await collector._store_raw(db_session, _provider("odds_api"), task, response, {"p": 1}, datetime.now(UTC))
    assert second is not first  # each answer is a price snapshot and a counted request


async def test_superseded_list_copies_are_pruned_but_the_newest_and_injuries_stay(db_session) -> None:
    now = datetime.now(UTC)
    for days in (10, 5, 0):
        db_session.add(_raw("api_football", "fixtures", {"league": 39, "season": 2026}, {"d": days},
                            received_at=now - timedelta(days=days)))
        db_session.add(_raw("api_football", "injuries", {"league": 39, "season": 2026}, {"d": days},
                            received_at=now - timedelta(days=days)))
    await db_session.flush()
    assert await collector.prune_superseded(db_session) == 2
    left = (await db_session.execute(select(RawProviderObservation.endpoint, RawProviderObservation.payload))).all()
    assert sorted(p["d"] for e, p in left if e == "fixtures") == [0]
    assert sorted(p["d"] for e, p in left if e == "injuries") == [0, 5, 10]  # read point-in-time: kept


async def test_newest_payloads_takes_the_newest_copy_in_sql(db_session) -> None:
    now = datetime.now(UTC)
    for days, n in ((2, "old"), (0, "new")):
        db_session.add(_raw("football_data_org", "competitions/PL/matches", {"season": 2026}, {"v": n},
                            received_at=now - timedelta(days=days)))
    await db_session.flush()
    assert (await newest_payloads(db_session))[("PL", 2026)] == {"v": "new"}


# ----------------------------------------------------------------------------- D9: smaller data items

def test_fdcuk_skips_a_bad_date_and_warns_about_missing_columns(caplog) -> None:
    from backend.core.leagues import LEAGUES_BY_CODE
    from backend.ingestion.fdcuk import parse_csv

    league = LEAGUES_BY_CODE["ENG1"]
    good = "Div,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG,FTR\nE0,16/08/2025,15:00,Arsenal,Chelsea,1,0,H\n"
    with caplog.at_level(logging.WARNING, logger="sportsanalyzer.fdcuk"):
        parsed = parse_csv(good + "E0,31/02/2025,15:00,Leeds,Hull,2,2,D\n", league)
        assert [m.home_team for m in parsed] == ["Arsenal"]
        assert parse_csv("Div,Day,Home,Away\nE0,16/08/2025,Arsenal,Chelsea\n", league) == []
    assert "1 rows with a date we can't read were skipped" in caplog.text
    assert "has no HomeTeam, AwayTeam, Date column" in caplog.text


def test_news_loads_wait_for_each_other() -> None:
    from backend.scraping import news_loader

    source = inspect.getsource(news_loader.load_news)
    assert "pg_advisory_xact_lock" in source and "pg_try_advisory" not in source


def test_silent_feeds_are_flagged(settings_override) -> None:
    from backend.core.settings import cfg
    from backend.scraping.auto import health, silent_feeds

    settings_override({"news": {"feed_silent_days": 7}})
    now = datetime(2026, 12, 9, tzinfo=UTC)
    names = [feed["name"] for feed in cfg("news.rss")]
    feeds = {name: now - timedelta(hours=3) for name in names}
    feeds[names[0]] = now - timedelta(days=24)
    feeds[names[1]] = None
    assert [f["feed"] for f in silent_feeds(feeds, now)] == sorted(names[:2])
    run = SimpleNamespace(id=5, spider="rss_news", status="finished", created_at=now - timedelta(minutes=5),
                          stats={"items": 40}, message=None, args={})
    line = next(j for j in health([run], True, now=now, feeds=feeds)["jobs"] if j["job"] == "rss_news")
    assert line["state"] == "ok" and len(line["silent_feeds"]) == 2
    assert "2 of" in line["text"] and "silent for over 7 days" in line["text"]


async def test_an_idle_collector_sleeps_until_the_next_due_moment(db_session, monkeypatch, settings_override) -> None:
    settings_override({"collector": {"idle_max_sleep_seconds": 30}})
    monkeypatch.setattr(collector, "AsyncSessionFactory", _Factory(db_session))
    now = datetime.now(UTC)
    monkeypatch.setattr(collector, "RUNTIME", {"api_football": {"next_at": now + timedelta(seconds=6)}})
    assert 5 <= await collector.idle_wait(now + timedelta(minutes=10), now=now) <= 6
    monkeypatch.setattr(collector, "RUNTIME", {"api_football": {}})
    assert await collector.idle_wait(None, now=now) == 30  # nothing due: the most it sleeps
    assert await collector.idle_wait(now - timedelta(seconds=5), now=now) == 30  # a past moment doesn't count
    await db_session.execute(text("SELECT 1"))
