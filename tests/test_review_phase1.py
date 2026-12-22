"""Phase 1 of the 2026-12-06 code review (docs/review-phases.md): the automatic loop keeps running and the money
rules stay on. One test group per finding: L1, L2, M1, R2, R12, P1."""

from __future__ import annotations

import asyncio
import time
from collections import Counter
from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import asyncpg as asyncpg_dialect

from backend.core.settings import cfg
from backend.database.models import (
    AppSetting,
    OddsQuote,
    StakeBet,
    StakeOrder,
    Strategy,
    StrategyBet,
)
from backend.database.sql import any_of, none_of
from backend.execution.guardrails import Limits
from backend.strategies import engine
from backend.strategies.core import Candidate, best_chance_multi

# ----------------------------------------------------------------------------- L1: one failing step


def test_refresh_backs_off_after_failures() -> None:
    from backend.automation import refresh_due

    now = datetime.now(UTC)
    every = timedelta(hours=cfg("automation.refresh_hours"))
    retry = timedelta(minutes=cfg("automation.refresh_retry_minutes"))
    assert refresh_due(now, None, None, 0)  # never refreshed
    assert not refresh_due(now, now - every / 2, None, 0)
    assert refresh_due(now, now - every, None, 0)
    # failed just now: not first thing in every cycle, but again after the retry wait, doubling per failure
    assert not refresh_due(now, None, now - retry / 2, 1)
    assert refresh_due(now, None, now - retry, 1)
    assert not refresh_due(now, None, now - retry * 1.5, 2)
    assert refresh_due(now, None, now - retry * 2, 2)
    assert refresh_due(now, None, now - every, 50)  # never waits longer than refresh_hours


class _StopLoop(BaseException):
    """Ends automation.loop() in a test (a BaseException, so the loop's own error handling can't catch it)."""


async def test_a_failing_refresh_or_strategies_step_does_not_stop_the_cycle(monkeypatch, settings_override) -> None:
    from backend import automation, patterns
    from backend.evaluation import edge_reality

    calls: Counter = Counter()

    def ok(name, result=None):
        async def run(*args, **kwargs):
            calls[name] += 1
            return {} if result is None else result
        return run

    def broken(name):
        async def run(*args, **kwargs):
            calls[name] += 1
            raise RuntimeError(f"{name} is down")
        return run

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def commit(self):
            return None

    sleeps: list[float] = []

    async def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) > 2:  # start-up wait, then the end of two cycles
            raise _StopLoop

    saved: list[dict] = []

    async def save(state):
        saved.append({k: (dict(v) if isinstance(v, dict) else v) for k, v in state.items()})

    monkeypatch.setattr(automation, "refresh_fixtures_and_predictions", broken("refresh"))
    monkeypatch.setattr(automation, "strategy_cycle", broken("strategies"))
    for name in ("results_cycle", "retrain_cycle", "forward_cycle", "patterns_cycle", "scraper_cycle", "prune_logs"):
        monkeypatch.setattr(automation, name, ok(name))
    monkeypatch.setattr(edge_reality, "refresh", ok("edge_reality"))
    monkeypatch.setattr(automation, "restart_if_new_code", ok("restart_if_new_code"))
    settings_override({"automation": {"new_code_check_seconds": 10**6}})  # one wait per cycle
    monkeypatch.setattr(patterns, "finished_since", ok("finished_since", False))
    monkeypatch.setattr(automation, "AsyncSessionFactory", Session)
    monkeypatch.setattr(automation, "_save", save)
    monkeypatch.setattr(automation.asyncio, "sleep", sleep)

    with pytest.raises(_StopLoop):
        await automation.cycles()  # the loop's body (loop() adds the single-copy lock and restarts, phase 4)

    assert sleeps[0] == cfg("automation.startup_delay_seconds")
    # Both cycles reached every later step, although refresh and strategies failed.
    for name in ("results_cycle", "strategies", "retrain_cycle", "forward_cycle", "patterns_cycle",
                 "edge_reality", "scraper_cycle"):
        assert calls[name] == 2, name
    assert calls["refresh"] == 1  # the failed refresh waits refresh_retry_minutes, not retried in the next cycle
    first = saved[0]
    assert first["last_error"] is None
    assert first["last_refresh_error"]["failures"] == 1
    assert "strategies is down" in first["last_cycle"]["strategies_error"]


async def test_one_failing_strategy_does_not_stop_the_others(db_session, monkeypatch) -> None:
    from backend import bet_results

    async def nothing(session):
        return Counter()

    async def generate(session, strategy):
        if strategy.name == "Broken":  # writes something, then fails: its writes must be rolled back
            session.add(Strategy(name="Half-written", kind="flat", bankroll_start=1.0, model="blend"))
            await session.flush()
            raise RuntimeError("model failed to predict")
        return {"created": 0, "notes": [], "candidates": 0}

    for name in ("Broken", "Fine"):
        db_session.add(Strategy(name=name, kind="flat", bankroll_start=100.0, model="blend", stake_pct=2,
                                max_stake=5, min_edge=0.05))
    await db_session.flush()
    monkeypatch.setattr(engine, "ensure_simple_setup", nothing)
    monkeypatch.setattr(engine, "settle", nothing)
    monkeypatch.setattr(bet_results, "sync", nothing)
    monkeypatch.setattr(engine, "generate", generate)

    report = await engine._run_cycle(db_session)

    assert report["strategies"]["Broken"]["error"] == "RuntimeError: model failed to predict"
    assert "error" not in report["strategies"]["Fine"]
    names = set((await db_session.execute(select(Strategy.name))).scalars())
    assert "Half-written" not in names and {"Broken", "Fine"} <= names

    from backend.autopilot import _reason

    assert "other strategies still ran" in _reason(report["strategies"]["Broken"])


# ----------------------------------------------------------------------------- L2: the parameter limit

def _parameters(statement) -> int:
    compiled = statement.compile(dialect=asyncpg_dialect.dialect(), compile_kwargs={"render_postcompile": True})
    return len(compiled.positiontup or compiled.params)


def test_long_id_lists_are_one_parameter() -> None:
    ids = range(40_000)  # asyncpg refuses more than 32,767 parameters
    assert _parameters(select(OddsQuote.price).where(OddsQuote.match_id.in_(list(ids)))) > 32_767  # the old way
    assert _parameters(select(OddsQuote.price).where(any_of(OddsQuote.match_id, ids))) == 1
    assert _parameters(select(StrategyBet.id).where(none_of(StrategyBet.id, ids))) == 1


async def test_long_id_lists_run_on_postgres(db_session) -> None:
    ids = np.arange(40_000)  # ids from a DataFrame are numpy integers
    with pytest.raises(Exception, match="32767|arguments"):  # the old way, as the back-test would have hit it
        async with db_session.begin_nested():
            await db_session.execute(select(OddsQuote.id).where(OddsQuote.match_id.in_([int(i) for i in ids])))
    assert (await db_session.execute(select(OddsQuote.id).where(any_of(OddsQuote.match_id, ids)))).all() == []
    assert (await db_session.execute(select(OddsQuote.id).where(any_of(OddsQuote.match_id, [])))).all() == []
    db_session.add(Strategy(name="L2", kind="flat", bankroll_start=1.0, model="blend"))
    await db_session.flush()
    kept = (await db_session.execute(select(Strategy.name).where(none_of(Strategy.id, [])))).scalars().all()
    assert "L2" in kept  # NOT IN an empty list keeps every row

    from backend.evaluation.metrics import load_prices

    frame = await load_prices(db_session, list(ids))  # the back-test price query, with every id at once
    assert frame.empty


# ----------------------------------------------------------------------------- M1: float32 chances

def test_corrected_chances_fit_into_float32_predictions() -> None:
    from backend.patterns import with_corrected

    raw = pd.DataFrame({"match_id": [1, 2], "p_home": [0.5, 0.4], "p_draw": [0.3, 0.3], "p_away": [0.2, 0.3],
                        "p_over25": [0.55, 0.45], "p_btts": [0.5, 0.52]})
    raw[["p_home", "p_draw", "p_away", "p_over25", "p_btts"]] = raw[
        ["p_home", "p_draw", "p_away", "p_over25", "p_btts"]].astype("float32")  # as XGBoost / torch give them
    fixed = raw.copy()
    fixed["p_btts"] = [0.123456789, 0.987654321]
    out = with_corrected(raw, fixed.astype({"p_btts": "float64"}), ["btts"])  # pandas 3 used to raise here
    assert out["p_btts"].tolist() == pytest.approx([0.123456789, 0.987654321])
    assert out["p_home"].tolist() == pytest.approx([0.5, 0.4])  # markets not adopted are untouched


def test_ensemble_gives_float64() -> None:
    from backend.models.ml import OUTPUT_COLUMNS, ensemble

    def part(value: float) -> pd.DataFrame:
        frame = pd.DataFrame({"match_id": [1, 2], **{c: [value, value] for c in OUTPUT_COLUMNS}})
        return frame.astype({c: "float32" for c in OUTPUT_COLUMNS})

    out = ensemble([part(0.25), part(0.75)])
    assert all(out[c].dtype == np.float64 for c in OUTPUT_COLUMNS)
    assert out[OUTPUT_COLUMNS[0]].tolist() == pytest.approx([0.5, 0.5])


# ----------------------------------------------------------------------------- R2: the wallet reading

def test_a_heartbeat_without_a_balance_keeps_the_last_good_reading() -> None:
    from backend.api.routes_stake import kept_balances

    good = {"available": {"inr": 8000.0}}
    assert kept_balances({}, good, "t1") == (good, "t1")
    before = {"balances": good, "balances_at": "t1", "last_seen": "t2"}
    assert kept_balances(before, None, "t3") == (good, "t1")  # still ₹8,000, still read at t1
    assert kept_balances(before, {}, "t3") == (good, "t1")
    assert kept_balances({"balances": good, "last_seen": "t0"}, None, "t3") == (good, "t0")  # saved before balances_at
    assert kept_balances({}, None, "t3") == (None, None)


def _helper(available: float | None, minutes_ago: float) -> AppSetting:
    at = (datetime.now(UTC) - timedelta(minutes=minutes_ago)).isoformat()
    currency = Limits.from_env().currency
    balances = None if available is None else {"available": {currency: available}}
    return AppSetting(key="stake_helper", value={"last_seen": at, "balances": balances, "balances_at": at})


def _sure_candidate(match_id: int) -> Candidate:
    return Candidate(match_id, "1x2", "home", 0.9, 1.2, "stake", "o", p_raw=0.9)


def _patch_candidates(monkeypatch, candidates) -> None:
    async def gather(session, strategy, real, trace=None):
        return {"candidates": list(candidates), "analysed": len(candidates), "priced": len(candidates),
                "rejected": Counter()}

    monkeypatch.setattr(engine, "gather_candidates", gather)


async def _real_strategy(session) -> Strategy:
    strategy = Strategy(name="Real test", kind="flat", mode="auto", bankroll_start=1000.0, model="blend",
                        stake_pct=2, max_stake=50, min_edge=0.0)
    session.add(strategy)
    await session.flush()
    return strategy


async def test_real_slips_wait_without_a_recent_wallet_reading(db_session, monkeypatch) -> None:
    _patch_candidates(monkeypatch, [_sure_candidate(1)])
    strategy = await _real_strategy(db_session)

    planned = await engine.plan(db_session, strategy)  # the helper has never read the wallet
    assert planned["bets"] == [] and "hasn't read the wallet" in planned["notes"][-1]

    old = cfg("strategies.sure_mode.max_wallet_age_minutes") + 5
    db_session.add(_helper(800.0, old))
    await db_session.flush()
    planned = await engine.plan(db_session, strategy)
    assert planned["bets"] == [] and "minutes old" in planned["notes"][-1]


async def test_a_fresh_reading_caps_real_stakes_at_the_wallet(db_session, monkeypatch) -> None:
    _patch_candidates(monkeypatch, [_sure_candidate(1)])
    strategy = await _real_strategy(db_session)
    db_session.add(_helper(3.0, 1))
    await db_session.flush()
    planned = await engine.plan(db_session, strategy)
    assert planned["wallet"] == 3.0
    assert not any("wallet reading" in n or "hasn't read" in n for n in planned["notes"])
    assert all(b["stake"] <= 3.0 for b in planned["bets"])


async def test_money_in_open_bets_still_counts_for_only_very_sure(db_session) -> None:
    above = cfg("strategies.sure_mode.above")
    currency = Limits.from_env().currency
    db_session.add(_helper(above - 500, 1))  # available alone is below the threshold
    db_session.add(StakeBet(id="open-1", status="active", active=True, amount=1000.0, currency=currency, raw={}))
    db_session.add(StakeBet(id="done-1", status="settled", active=False, amount=9999.0, currency=currency, raw={}))
    db_session.add(StakeOrder(source="strategy:x", kind="bet", outcome_id="o", description="sent, no answer yet",
                              amount=200.0, currency=currency, status="sent"))
    db_session.add(StakeOrder(source="strategy:x", kind="bet", outcome_id="o", description="failed",
                              amount=777.0, currency=currency, status="failed"))
    await db_session.flush()

    reading = await engine.wallet_reading(db_session)
    assert reading["fresh"] and reading["in_play"] == pytest.approx(1200.0)
    assert reading["total"] == pytest.approx(above + 700)
    rule = await engine.sure_rule(db_session, reading)
    assert rule is not None and rule["wallet"] == pytest.approx(above + 700)
    assert "in open bets" in engine.sure_note(rule)


async def test_a_bet_placed_after_the_list_was_read_counts_once(db_session) -> None:
    currency = Limits.from_env().currency
    listed_at = datetime.now(UTC) - timedelta(minutes=5)
    db_session.add(StakeBet(id="old", status="active", active=True, amount=10.0, currency=currency, raw={},
                            updated_at=listed_at))
    for minutes, amount in ((10, 40.0), (1, 25.0)):  # placed before the list was read (in it), and after (not yet)
        db_session.add(StakeOrder(source="strategy:x", kind="bet", outcome_id="o", description="placed",
                                  amount=amount, currency=currency, status="placed",
                                  finished_at=datetime.now(UTC) - timedelta(minutes=minutes)))
    await db_session.flush()
    assert await engine.open_real_stakes(db_session, currency) == pytest.approx(10.0 + 25.0)


# ----------------------------------------------------------------------------- R12: the slip search ends

async def test_slip_search_ends() -> None:
    """The search used to widen a window in a loop (R12); with total odds as a maximum (2026-12-09) it is one pass."""
    pool = [Candidate(i, "1x2", "home", 0.6, 1.37 + i / 1000, "stake", f"o{i}") for i in range(6)]

    def search():
        return best_chance_multi(pool, 3.0, min_legs=3, max_legs=3, price_step=0.005)

    started = time.monotonic()
    slip = await asyncio.wait_for(asyncio.to_thread(search), timeout=30)
    assert time.monotonic() - started < 30
    assert slip is not None and len(slip.legs) == 3 and slip.price <= 3.0


# ----------------------------------------------------------------------------- P1: cfg() is cheap

def test_cfg_does_not_check_the_files_on_every_call(monkeypatch) -> None:
    from backend.core import settings as store

    checks = 0
    real_stamp = store._stamp

    def counting_stamp():
        nonlocal checks
        checks += 1
        return real_stamp()

    store.settings()  # a fresh check, so the next calls fall inside app.settings_recheck_seconds
    monkeypatch.setattr(store, "_stamp", counting_stamp)
    for _ in range(10_000):
        cfg("strategies.sure_mode.above")
    assert checks <= 1


def test_a_settings_page_save_applies_at_once(monkeypatch, tmp_path) -> None:
    from backend.core import settings as store

    monkeypatch.setattr(store, "LOCAL_FILE", tmp_path / "settings.local.json")  # other files: checked again
    default = cfg("players.half_life_days")
    store.save_overrides({"players": {"half_life_days": default + 1}})
    assert cfg("players.half_life_days") == default + 1  # no waiting for the re-check interval
    store.reset_overrides("players")
    assert cfg("players.half_life_days") == default
