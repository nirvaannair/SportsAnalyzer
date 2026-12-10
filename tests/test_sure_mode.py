"""Owner's rule (2026-12-04): once the Stake wallet is above strategies.sure_mode.above, strategies only
bet what the models are very, very sure of (corrected chance >= min_chance, still value)."""

from __future__ import annotations

from collections import Counter

from backend.core.settings import cfg
from backend.database.models import Strategy
from backend.strategies import engine
from backend.strategies.core import Candidate, Multi, very_sure

SURE = cfg("strategies.sure_mode")


def _c(match_id: int, p: float, price: float) -> Candidate:
    return Candidate(match_id, "1x2", "home", p, price, "market_avg", None, p_raw=p)


SAFE = _c(1, 0.9, 1.2)       # 90% chance, +8% value
LIKELY = _c(2, 0.6, 2.0)     # 60% chance, +20% value: fine normally, not "very sure"
SURE_BUT_POOR = _c(3, 0.9, 1.1)  # 90% chance but -1% value


def test_very_sure_keeps_only_high_chance_value_picks() -> None:
    assert very_sure([SAFE, LIKELY, SURE_BUT_POOR], 0.8, 0.03) == [SAFE]
    slip = Multi((SAFE, _c(4, 0.9, 1.2)))  # 0.9 x 0.9 = 81% chance, 0.81 x 1.44 - 1 = +16.6% value
    assert very_sure([slip], 0.8, 0.03) == [slip]
    assert very_sure([slip], 0.82, 0.03) == []  # the whole slip must be that sure, not just each leg


def test_settings_are_strict() -> None:
    assert SURE["above"] == 5000
    assert SURE["min_chance"] >= 0.75 and SURE["min_edge"] > 0


async def _strategy(session, **extra) -> Strategy:
    strategy = Strategy(name="Sure test", kind="flat", bankroll_start=1000.0, model="blend", stake_pct=2,
                        max_stake=50, min_edge=0.05, max_flows_per_day=5, **extra)  # singles: one flow each
    session.add(strategy)
    await session.flush()
    return strategy


def _patch(monkeypatch, candidates, wallet, correction_active=True):
    async def gather(session, strategy, real):
        return {"candidates": list(candidates), "analysed": len(candidates), "priced": len(candidates),
                "rejected": Counter()}

    async def wallet_reading(session):
        return {"available": wallet, "at": None, "fresh": True, "in_play": 0.0, "total": wallet}

    async def load_state(session):
        return {"active": correction_active}

    from backend.evaluation import picks

    monkeypatch.setattr(engine, "gather_candidates", gather)
    monkeypatch.setattr(engine, "wallet_reading", wallet_reading)
    monkeypatch.setattr(picks, "load_state", load_state)


def _bet_chances(planned) -> list[float]:
    return [round((b.get("single") or b.get("multi")).p, 3) for b in planned["bets"]]


async def test_below_the_threshold_strategies_bet_as_usual(db_session, monkeypatch) -> None:
    _patch(monkeypatch, [SAFE, LIKELY], wallet=SURE["above"] - 1)
    planned = await engine.plan(db_session, await _strategy(db_session))
    assert "sure_mode" not in planned
    assert sorted(_bet_chances(planned)) == [0.6, 0.9]


async def test_above_the_threshold_only_very_sure_bets(db_session, monkeypatch) -> None:
    from tests.test_bet_results import _setup

    match_id = (await _setup(db_session))["m2"].id  # a real upcoming match, so the paper bet can be saved
    safe = _c(match_id, SAFE.p, SAFE.price)
    _patch(monkeypatch, [safe, LIKELY, SURE_BUT_POOR], wallet=SURE["above"] + 1)
    strategy = await _strategy(db_session, enabled=True)
    planned = await engine.plan(db_session, strategy)
    assert planned["sure_mode"]["blocked"] is None
    assert _bet_chances(planned) == [0.9]
    result = await engine.generate(db_session, strategy)  # paper mode: recorded, never sent to Stake
    assert result["created"] == 1 and result["sure_mode"]
    assert "only-very-sure" in result["notes"][0]


async def test_no_bets_until_the_correction_is_trusted(db_session, monkeypatch) -> None:
    _patch(monkeypatch, [SAFE], wallet=SURE["above"] * 2, correction_active=False)
    planned = await engine.plan(db_session, await _strategy(db_session))
    assert planned["bets"] == []
    assert "correction" in planned["notes"][0]


async def test_multi_slip_must_be_very_sure_as_a_whole(db_session, monkeypatch) -> None:
    legs = [_c(10 + i, 0.85, 1.3) for i in range(3)]  # each leg 85%; three together 61%
    _patch(monkeypatch, legs, wallet=SURE["above"] + 1)
    strategy = await _strategy(db_session, bet_style="multi", multi_legs=3)
    planned = await engine.plan(db_session, strategy)
    assert planned["bets"] == []
    assert "not sure enough" in planned["notes"][-1]

    _patch(monkeypatch, legs, wallet=SURE["above"] - 1)  # below the threshold the same slip is fine
    assert len((await engine.plan(db_session, strategy))["bets"]) == 1


async def test_switch_off(db_session, monkeypatch, settings_override) -> None:
    settings_override({"strategies": {"sure_mode": {"enabled": False}}})
    _patch(monkeypatch, [SAFE, LIKELY], wallet=SURE["above"] * 10)
    planned = await engine.plan(db_session, await _strategy(db_session))
    assert "sure_mode" not in planned and len(planned["bets"]) == 2
