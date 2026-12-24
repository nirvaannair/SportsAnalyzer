"""The Odds API as a price source only: parsing, quota, kickoff-driven refreshes, matching, closing prices, CLV."""

from datetime import UTC, date, datetime, timedelta

import numpy as np
import pytest
from sqlalchemy import select

from backend.collector import odds_api
from backend.collector.engine import classify
from backend.collector.providers import PROVIDERS, check_endpoint
from backend.core.settings import cfg
from backend.database.models import (
    Competition,
    Match,
    OddsQuote,
    ProviderEntityMapping,
    Season,
    Team,
)
from backend.evaluation.metrics import remove_margin
from backend.evaluation.reference_prices import closing_values, clv, fair_chances, reference


def _event(event_id="ev1", home="Hull City", away="Leeds United", kickoff=None, books=None):
    kickoff = kickoff or datetime.now(UTC) + timedelta(hours=5)
    return {"id": event_id, "sport_key": "soccer_efl_champ", "commence_time": kickoff.isoformat().replace("+00:00", "Z"),
            "home_team": home, "away_team": away, "bookmakers": books if books is not None else [
                {"key": "pinnacle", "markets": [
                    {"key": "h2h", "outcomes": [{"name": home, "price": 2.10}, {"name": away, "price": 3.60},
                                                {"name": "Draw", "price": 3.40}]},
                    {"key": "totals", "outcomes": [{"name": "Over", "price": 1.95, "point": 2.5},
                                                   {"name": "Under", "price": 1.93, "point": 2.5}]}]},
                {"key": "unibet_eu", "markets": [
                    {"key": "h2h", "outcomes": [{"name": home, "price": 2.00}, {"name": away, "price": 3.50},
                                                {"name": "Draw", "price": 3.30}]},
                    {"key": "totals", "outcomes": [{"name": "Over", "price": 1.80, "point": 3.0},
                                                   {"name": "Under", "price": 2.00, "point": 3.0}]}]},
                {"key": "betfair_ex_eu", "markets": [
                    {"key": "h2h", "outcomes": [{"name": home, "price": 5.0}, {"name": away, "price": 5.0},
                                                {"name": "Draw", "price": 5.0}]}]},
            ]}


# --------------------------------------------------------------------------- parsing

def test_event_quotes_sharp_average_best_only_the_2_5_line_and_no_exchanges() -> None:
    rows = {(m, s, b): p for m, s, b, p in odds_api.event_quotes(_event())}
    assert rows[("1x2", "home", "pinnacle")] == 2.10
    assert rows[("1x2", "home", "avg")] == pytest.approx(2.05)  # exchange left out
    assert rows[("1x2", "home", "max")] == 2.10
    assert rows[("1x2", "draw", "avg")] == pytest.approx(3.35)
    assert rows[("ou25", "over", "pinnacle")] == 1.95
    assert rows[("ou25", "over", "avg")] == 1.95  # unibet's 3.0 line is not Over/Under 2.5
    assert not any(b == "betfair_ex_eu" for _, _, b in rows)


def test_btts_outcomes() -> None:
    event = _event(books=[{"key": "pinnacle", "markets": [{"key": "btts", "outcomes": [
        {"name": "Yes", "price": 1.80}, {"name": "No", "price": 2.02}]}]}])
    rows = {(m, s, b): p for m, s, b, p in odds_api.event_quotes(event)}
    assert rows[("btts", "yes", "pinnacle")] == 1.80 and rows[("btts", "no", "max")] == 2.02


def test_unknown_outcomes_are_ignored() -> None:
    assert odds_api.selection_of("h2h", {"name": "Someone else"}, "A", "B", 2.5) is None
    assert odds_api.selection_of("spreads", {"name": "A", "point": -1}, "A", "B", 2.5) is None
    assert odds_api.selection_of("totals", {"name": "Over", "point": "x"}, "A", "B", 2.5) is None


# --------------------------------------------------------------------------- quota and scheduling

def test_refresh_more_often_near_kickoff_and_never_far_out() -> None:
    tiers = cfg("collector.providers.odds_api.odds_refresh")
    near, far = odds_api.refresh_every(1, tiers), odds_api.refresh_every(tiers[-1][0] - 1, tiers)
    assert near is not None and far is not None and near < far
    assert odds_api.refresh_every(tiers[-1][0] + 1, tiers) is None
    assert odds_api.refresh_every(-1, tiers) is None  # started: never fetched again (closing price stays)
    now = datetime.now(UTC)
    assert odds_api.is_due(1, None, now, tiers)
    assert not odds_api.is_due(1, now - timedelta(hours=near) / 2, now, tiers)
    assert odds_api.is_due(1, now - timedelta(hours=near), now, tiers)


def test_credits_spread_evenly_until_the_reset(settings_override) -> None:
    settings_override({"collector": {"providers": {"odds_api": {"quota_reset_day": 1, "quota_reserve": 20}}}})
    assert odds_api.days_to_reset(date(2026, 12, 4), 1) == 28
    assert odds_api.days_to_reset(date(2026, 12, 31), 1) == 1
    assert odds_api.days_to_reset(date(2027, 2, 10), 31) == 18  # short month: the last day
    # 300 left at the start of the day (290 now + 10 used today), 20 reserved, 28 days -> 10 a day.
    assert odds_api.monthly_allowance(290, 10, date(2026, 12, 4)) == 10
    assert odds_api.monthly_allowance(10, 0, date(2026, 12, 4)) == 0


def test_costs_and_planner() -> None:
    s = cfg("collector.providers.odds_api")
    assert odds_api.task_cost(s["odds"]["kind"]) == len(s["markets"]) * len(s["regions"])
    assert odds_api.task_cost(s["events"]["kind"]) == 0
    assert s["events"]["kind"] in s["free_kinds"]
    tasks = PROVIDERS["odds_api"].planner()
    assert {t.endpoint for t in tasks} == {odds_api.events_endpoint(k) for k in odds_api.sport_keys().values()}
    assert len(odds_api.sport_keys()) == len(cfg("leagues"))  # every league has a sport key


def test_only_the_price_provider_may_ask_for_odds() -> None:
    endpoint = odds_api.odds_endpoint("soccer_epl")
    check_endpoint(endpoint, "odds_api")
    for provider in (None, "api_football", "football_data_org"):
        with pytest.raises(ValueError):
            check_endpoint(endpoint, provider)


def test_quota_and_key_errors() -> None:
    assert classify("odds_api", 401, {"error_code": "OUT_OF_USAGE_CREDITS", "message": "Usage quota has been reached"})[0] == "quota"
    assert classify("odds_api", 401, {"error_code": "INVALID_KEY", "message": "bad key"})[0] == "auth"
    assert classify("odds_api", 404, {"message": "Event not found"})[0] == "unavailable"
    assert classify("odds_api", 200, [])[0] == "ok"


# --------------------------------------------------------------------------- CLV maths

def test_fair_chances_and_clv() -> None:
    fair = fair_chances({7: ("1x2", {"home": 2.0, "draw": 4.0, "away": 4.0}), 8: ("ou25", {"over": 1.9}),
                         9: ("ou25", {"over": 1.9, "under": 1.9}), 10: ("corners", {"over": 1.9})})
    assert set(fair) == {7, 9}  # an incomplete market has no fair chance, and neither has one we don't bet
    assert fair[7] == pytest.approx({"home": 0.5, "draw": 0.25, "away": 0.25})
    assert fair[9] == pytest.approx({"over": 0.5, "under": 0.5})
    # The margin goes the way the models are compared with the bookmakers (evaluation.margin_method).
    prices = {"home": 1.5, "draw": 4.2, "away": 7.0}
    assert list(fair_chances({1: ("1x2", prices)})[1].values()) == pytest.approx(
        remove_margin(np.array([list(prices.values())]))[0])
    assert clv(2.2, 2.0) == pytest.approx(0.1) and clv(None, 2.0) is None


# --------------------------------------------------------------------------- database: link, store, close

async def _league(session, kickoff):
    comp = Competition(code="ENG2", name="Championship", country="England", tier=2)
    session.add(comp)
    await session.flush()
    season = Season(competition_id=comp.id, start_year=2026, label="2026/27")
    teams = [Team(name=n, country="England") for n in ("Hull", "Leeds", "Hull Vikings", "Coventry")]
    session.add_all([season, *teams])
    await session.flush()
    match = Match(competition_id=comp.id, season_id=season.id, match_date=kickoff.date(), kickoff_at=kickoff,
                  home_team_id=teams[0].id, away_team_id=teams[1].id, status="scheduled")
    other = Match(competition_id=comp.id, season_id=season.id, match_date=kickoff.date(), kickoff_at=kickoff,
                  home_team_id=teams[3].id, away_team_id=teams[2].id, status="scheduled")
    session.add_all([match, other])
    await session.flush()
    return match


async def test_prices_stored_linked_and_closed(db_session) -> None:
    kickoff = datetime.now(UTC) + timedelta(hours=5)
    match = await _league(db_session, kickoff)
    endpoint = odds_api.odds_endpoint("soccer_efl_champ")
    counts = await odds_api.store_payload(db_session, "odds", endpoint, [_event(kickoff=kickoff)])
    assert counts["linked"] == 1 and counts["quotes"] > 0
    mapping = (await db_session.execute(select(ProviderEntityMapping).where(
        ProviderEntityMapping.provider_name == "odds_api", ProviderEntityMapping.entity_type == "match"))).scalar_one()
    assert mapping.canonical_id == match.id and mapping.status == "active"
    teams = (await db_session.execute(select(ProviderEntityMapping.provider_entity_id).where(
        ProviderEntityMapping.provider_name == "odds_api", ProviderEntityMapping.entity_type == "team"))).scalars().all()
    assert set(teams) == {"Hull City", "Leeds United"}  # remembered for next time

    ref = await reference(db_session, [match.id])
    home = ref[(match.id, "1x2", "home")]
    assert home["sharp"] == 2.10 and home["max"] == 2.10 and 0 < home["fair"] < 1 / 2.10

    # Not kicked off yet: no closing price.
    assert await odds_api.finalise_closing(db_session) == 0
    # A later fetch after kickoff must not change the last pre-kickoff price.
    later = kickoff + timedelta(minutes=10)
    moved = _event(kickoff=kickoff, books=[{"key": "pinnacle", "markets": [{"key": "h2h", "outcomes": [
        {"name": "Hull City", "price": 9.0}, {"name": "Leeds United", "price": 1.1}, {"name": "Draw", "price": 6.0}]}]}])
    assert (await odds_api.store_payload(db_session, "odds", endpoint, [moved], at=later))["quotes"] == 0
    assert await odds_api.finalise_closing(db_session, now=later) > 0
    closes = await closing_values(db_session, [(match.id, "1x2", "home", 2.31)])
    assert closes[0]["close"] == 2.10 and closes[0]["clv"] == pytest.approx(0.1)
    assert closes[0]["clv_fair"] is not None
    sources = set((await db_session.execute(select(OddsQuote.source).where(OddsQuote.match_id == match.id))).scalars())
    assert sources == {"odds_api"}


async def test_unsure_match_is_not_linked(db_session) -> None:
    kickoff = datetime.now(UTC) + timedelta(hours=5)
    await _league(db_session, kickoff)
    counts = await odds_api.store_payload(db_session, "odds", odds_api.odds_endpoint("soccer_efl_champ"),
                                          [_event(home="Nowhere Town", away="Elsewhere FC", kickoff=kickoff)])
    assert counts["linked"] == 0 and counts["quotes"] == 0


async def test_plan_due_queues_prices_by_kickoff(db_session) -> None:
    from backend.database.models import CollectorTask

    kickoff = datetime.now(UTC) + timedelta(hours=1)
    await _league(db_session, kickoff)
    await odds_api.store_payload(db_session, "events", odds_api.events_endpoint("soccer_efl_champ"),
                                 [_event(kickoff=kickoff, books=[])])
    counts = await odds_api.plan_due(db_session)
    assert counts["odds"] == 1
    task = (await db_session.execute(select(CollectorTask).where(CollectorTask.provider == "odds_api"))).scalar_one()
    assert task.endpoint == odds_api.odds_endpoint("soccer_efl_champ") and task.status == "pending"
    assert "apiKey" not in task.params  # the key is only added when sending
