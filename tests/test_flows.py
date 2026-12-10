"""Flows (owner, 2026-12-11): "Compounder with 15 slips per day should compound the winnings up to 15 times over until
it finally stops and cashes in everything", plus how many separate flows may start a day.

A flow: one slip at the stake per slip; each win rolls onto the next slip; after max_slips_per_flow slips the flow
stops and its winnings are banked; max_flows_per_day new flows a day. And the dashboard's Stop everything button."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient

from backend.core import shutdown
from backend.core.settings import cfg
from backend.database.models import Match, StrategyBet
from backend.strategies import engine
from backend.strategies.core import Candidate, ladder_position, ladder_simulation
from tests.test_chain_modes import _setup, _slip

APP_HEADER = {"x-requested-by": "sportsanalyzer"}


def test_a_ladder_banks_after_its_last_slip() -> None:
    won = ("won", 1.0, 2.0)  # stake 1 at 3.0 odds
    assert ladder_position(1.0, 100, [], max_steps=3) == (1.0, 1)
    assert ladder_position(1.0, 100, [("won", 1.0, 2.0)], max_steps=3) == (3.0, 2)
    assert ladder_position(1.0, 100, [won, ("won", 3.0, 6.0)], max_steps=3) == (9.0, 3)
    # the third win ends the flow: banked, the next flow starts again at the stake per slip
    assert ladder_position(1.0, 100, [won, ("won", 3.0, 6.0), ("won", 9.0, 18.0)], max_steps=3) == (1.0, 1)
    assert ladder_position(1.0, 100, [won, ("lost", 3.0, -3.0)], max_steps=3) == (1.0, 1)
    assert ladder_position(1.0, 100, [won, ("void", 3.0, 0.0)], max_steps=3) == (3.0, 2)
    assert ladder_position(1.0, 100, [won] * 4) == (3.0, 5)  # no limit given: the flow never stops by itself


def test_simulated_flows_are_banked_after_their_slips() -> None:
    free = ladder_simulation(1.0, 2.0, 100, 0.6, 60, 300, 100.0, 7)
    capped = ladder_simulation(1.0, 2.0, 100, 0.6, 60, 300, 100.0, 7, max_steps=2)
    assert capped["median_longest_streak"] <= free["median_longest_streak"]
    assert capped != free


async def _flow_setup(session, slips: int, flows: int) -> dict:
    s = await _setup(session, "paper")
    s["strategy"].max_slips_per_flow, s["strategy"].max_flows_per_day = slips, flows
    s["strategy"].starting_bet, s["strategy"].max_stake, s["strategy"].enabled = 1.0, 100.0, True
    s["strategy"].multi_legs, s["strategy"].target_odds = 2, None
    other = Match(competition_id=s["later"].competition_id, season_id=s["later"].season_id,
                  match_date=s["later"].match_date + timedelta(days=1), home_team_id=s["later"].home_team_id,
                  away_team_id=s["later"].away_team_id, status="scheduled")
    session.add(other)
    await session.flush()
    s["other"] = other
    return s


def _patch(monkeypatch, s: dict) -> None:
    picks = [Candidate(s["later"].id, "1x2", "home", 0.9, 1.5, "market_avg", None, p_raw=0.9),
             Candidate(s["other"].id, "1x2", "away", 0.8, 1.6, "market_avg", None, p_raw=0.8)]

    async def gather(session, strategy, real, trace=None):
        return {"candidates": list(picks), "analysed": 2, "priced": 2, "rejected": Counter()}

    async def wallet_reading(session):
        return {"available": 100.0, "at": None, "fresh": True, "in_play": 0.0, "total": 100.0}

    monkeypatch.setattr(engine, "gather_candidates", gather)
    monkeypatch.setattr(engine, "wallet_reading", wallet_reading)


async def test_one_new_flow_a_day(db_session, monkeypatch) -> None:
    s = await _flow_setup(db_session, slips=3, flows=1)
    _patch(monkeypatch, s)
    result = await engine.generate(db_session, s["strategy"])
    assert result["created"] == 1 and result["decisions"][0]["flow_step"] == 1
    assert await engine.flows_started_today(db_session, s["strategy"]) == 1
    planned = await engine.plan(db_session, s["strategy"])  # the flow's slip is open: no second flow today
    assert planned["bets"] == [] and "1 of 1 flow started today" in planned["notes"][0]


async def test_a_win_rolls_on_even_when_todays_flows_are_used(db_session, monkeypatch) -> None:
    s = await _flow_setup(db_session, slips=3, flows=1)
    _patch(monkeypatch, s)
    first = _slip(s, "paper", "won", profit=2.0)  # today's flow, step 1, won 3.0 back
    db_session.add(first)
    await db_session.flush()
    await engine.generate(db_session, s["strategy"])
    bet = (await db_session.execute(StrategyBet.__table__.select().where(StrategyBet.chain_from == first.id))).one()
    assert bet.flow_step == 2 and bet.stake == 3.0  # the whole return rides on (reinvest 100%)


async def test_a_flow_stops_and_banks_after_its_last_slip(db_session, monkeypatch) -> None:
    s = await _flow_setup(db_session, slips=2, flows=1)
    _patch(monkeypatch, s)
    yesterday = datetime.now(UTC) - timedelta(days=1)
    first = _slip(s, "paper", "won", profit=2.0, created_at=yesterday)
    db_session.add(first)
    await db_session.flush()
    last = _slip(s, "paper", "won", "later", profit=4.0, chain_from=first.id, flow_step=2, created_at=yesterday)
    db_session.add(last)
    await db_session.flush()
    assert await engine.chain_waiting(db_session, s["strategy"]) is None  # slip 2 of 2 won: banked
    planned = await engine.plan(db_session, s["strategy"])  # so today's flow is a new one, at the stake per slip
    assert planned["flow_step"] == 1 and "chain_from" not in planned
    assert planned["bets"][0]["stake"] == 1.0
    s["strategy"].max_slips_per_flow = 3  # more slips per flow: the same win rolls on again
    assert (await engine.chain_waiting(db_session, s["strategy"])).id == last.id


async def test_singles_are_flows_of_one_slip(db_session, monkeypatch) -> None:
    s = await _flow_setup(db_session, slips=5, flows=2)
    s["strategy"].kind, s["strategy"].bet_style, s["strategy"].pick_by = "fixed", "singles", "value"
    _patch(monkeypatch, s)
    planned = await engine.plan(db_session, s["strategy"])
    assert len(planned["bets"]) == 2 and planned["flow_step"] == 1
    s["strategy"].max_flows_per_day = 1
    planned = await engine.plan(db_session, s["strategy"])
    assert len(planned["bets"]) == 1 and "flow started today" in planned["notes"][0]


def test_fields_stay_within_settings() -> None:
    from fastapi import HTTPException
    from pydantic import ValidationError

    from backend.api.routes_strategies import StrategyFields, _validate

    flows = cfg("strategies.flows")
    assert _validate(StrategyFields(max_slips_per_flow=flows["max_slips_per_flow"], max_flows_per_day=1), None) == {
        "max_slips_per_flow": flows["max_slips_per_flow"], "max_flows_per_day": 1}
    for fields in (StrategyFields(max_slips_per_flow=flows["max_slips_per_flow"] + 1),
                   StrategyFields(max_flows_per_day=flows["max_flows_per_day"] + 1)):
        with pytest.raises(HTTPException) as refused:
            _validate(fields, None)
        assert refused.value.status_code == 400 and "At most" in refused.value.detail
    with pytest.raises(ValidationError):
        StrategyFields(max_flows_per_day=0)


# ----------------------------------------------------------------------------- Stop everything

def test_the_stop_window_runs_stop_ps1_everything() -> None:
    command = shutdown.stop_command()
    assert command[0] == "powershell" and "Start-Process powershell" in command[-1]
    assert str(shutdown.stop_script()) in command[-1] and "'-Everything'" in command[-1]
    assert shutdown.stop_script().exists()
    text = shutdown.stop_script().read_text(encoding="utf-8")
    assert "[switch]$Everything" in text and "docker desktop stop" in text and "docker compose stop db" in text


async def test_stop_needs_a_confirmation_and_then_holds_everything(monkeypatch) -> None:
    from backend.api import routes_system
    from backend.api.main import app

    monkeypatch.setattr(shutdown, "_stopping", False)  # restored after the test
    launched = []
    monkeypatch.setattr(shutdown, "launch", lambda: launched.append(True))

    async def nothing_being_placed():
        return 0

    monkeypatch.setattr(routes_system, "orders_being_placed", nothing_being_placed)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        refused = await client.post("/api/system/stop", json={}, headers=APP_HEADER)
        assert refused.status_code == 400 and not launched and not shutdown.stopping()
        answer = await client.post("/api/system/stop", json={"confirm": True}, headers=APP_HEADER)
    assert answer.status_code == 200 and answer.json()["stopping"] and launched == [True]
    assert shutdown.stopping()

    from backend.api.routes_stake import next_order

    assert await next_order() == {"order": None, "reason": "the app is stopping"}  # the helper gets nothing new


async def test_stop_waits_for_a_bet_being_placed(monkeypatch, settings_override) -> None:
    from backend.api import routes_system

    settings_override({"stop_button": {"helper_wait_seconds": 0}, "startup": {"poll_seconds": 0}})
    calls = []

    async def placing():
        calls.append(True)
        return 1 if len(calls) == 1 else 0

    monkeypatch.setattr(routes_system, "orders_being_placed", placing)
    assert await routes_system.wait_for_helper() == 1  # no time to wait: says what is still going on
    settings_override({"stop_button": {"helper_wait_seconds": 5}, "startup": {"poll_seconds": 0}})
    assert await routes_system.wait_for_helper() == 0 and len(calls) == 2


@pytest.mark.parametrize("stopping", [True, False])
async def test_the_watchdog_leaves_docker_stopped(monkeypatch, settings_override, stopping) -> None:
    import asyncio

    from backend.core import db_watchdog

    settings_override({"database_watchdog": {"check_seconds": 0, "failures_before_restart": 1}})
    monkeypatch.setattr(shutdown, "_stopping", stopping)
    restarts = []

    async def down():
        return False

    async def restart():
        restarts.append(True)
        raise asyncio.CancelledError  # end the loop after the first restart

    monkeypatch.setattr(db_watchdog, "database_answers", down)
    monkeypatch.setattr(db_watchdog, "restart_database", restart)
    task = asyncio.create_task(db_watchdog.watch())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert bool(restarts) is not stopping
