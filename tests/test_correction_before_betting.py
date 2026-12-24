"""The pick correction is refitted before strategies bet (2026-12-24). A training run replaces the model's chances and its
back-test; the first cycle after one used to bet on the new chances with the previous run's correction."""

from __future__ import annotations

from collections import Counter
from datetime import date

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import delete

from backend import bet_results
from backend.autopilot import _reason
from backend.core.settings import cfg
from backend.database.models import AppSetting, ModelRun, Strategy
from backend.evaluation import picks
from backend.strategies import engine


def _value_picks(n: int, source: str, day: date, won: float, first_match: int = 0) -> pd.DataFrame:
    """n picks a model gave 45% each, of which the share `won` really won."""
    return pd.DataFrame({"source": source, "model": cfg("strategies.default_model"), "match_id": np.arange(n) + first_match,
                         "market": "1x2", "selection": "home", "p": 0.45, "price": 2.6,
                         "won": (np.arange(n) % 100 < won * 100).astype(int), "league": "ENG1", "date": day})


async def _train(session) -> None:
    """A training run, as far as the correction sees it: the model's stored back-test is replaced."""
    model = cfg("strategies.default_model")
    await session.execute(delete(ModelRun).where(ModelRun.model == model, ModelRun.kind == "backtest"))
    session.add(ModelRun(model=model, kind="backtest"))
    await session.flush()


@pytest.fixture
def data(monkeypatch) -> dict:
    """The picks both loaders give, changeable by the test; `reads` counts how often the back-test was read."""
    data = {"reads": 0, "backtest": _value_picks(2000, "backtest", date(2020, 1, 1), 0.35, 10**6),
            "live": _value_picks(200, "forward", date(2026, 12, 1), 0.30)}

    async def load_backtest(session):
        data["reads"] += 1
        return data["backtest"]

    async def load_live(session, backtested=()):
        return data["live"]

    monkeypatch.setattr(picks, "load_backtest_picks", load_backtest)
    monkeypatch.setattr(picks, "load_picks", load_live)
    return data


@pytest.fixture
async def cycle(db_session, monkeypatch):
    """Runs a strategy cycle with one strategy; gives its report and the correction the strategy bet with (None: it was
    not asked to bet)."""
    seen: list[dict] = []

    async def nothing(session):
        return Counter()

    async def settle(session):
        await session.merge(AppSetting(key="settled-in-this-cycle", value=True))
        return Counter()

    async def generate(session, strategy):
        seen.append(await picks.load_state(session))
        return {"created": 0, "notes": [], "candidates": 0}

    db_session.add(Strategy(name="Tester", kind="flat", bankroll_start=100.0, model=cfg("strategies.default_model"),
                            stake_pct=2, max_stake=5, min_edge=0.05, enabled=True))
    await db_session.flush()
    monkeypatch.setattr(engine, "ensure_simple_setup", nothing)
    monkeypatch.setattr(engine, "settle", settle)
    monkeypatch.setattr(bet_results, "sync", nothing)
    monkeypatch.setattr(engine, "generate", generate)

    async def run() -> tuple[dict, dict | None]:
        seen.clear()
        report = await engine._run_cycle(db_session)
        return report, seen[0] if seen else None

    return run


async def test_the_back_test_is_read_only_when_something_changed(db_session, data, settings_override, monkeypatch) -> None:
    async def check() -> str:
        return (await picks.refresh(db_session))["picks"]

    await _train(db_session)
    assert await check() == "refitted"
    assert await check() == "unchanged" and data["reads"] == 1
    data["live"] = _value_picks(201, "forward", date(2026, 12, 1), 0.35)  # one more pick settled
    assert (await check(), await check()) == ("refitted", "unchanged")
    await _train(db_session)
    assert (await check(), await check()) == ("refitted", "unchanged")
    settings_override({"forward": {"value_min_edge": cfg("forward.value_min_edge") * 2}})  # another rule for value picks
    assert (await check(), await check()) == ("refitted", "unchanged")
    monkeypatch.setattr(picks, "_START", "the next start of the app")
    assert (await check(), await check()) == ("refitted", "unchanged")
    assert data["reads"] == 5


async def test_strategies_bet_with_the_correction_of_the_newest_training_run(db_session, data, cycle) -> None:
    await _train(db_session)
    _, before = await cycle()
    await _train(db_session)
    data["backtest"] = _value_picks(2000, "backtest", date(2020, 1, 1), 0.25, 10**6)  # the new model over-claims more
    report, used = await cycle()
    assert report["correction"]["picks"] == "refitted"
    assert used["signature"]["runs"] == await picks.backtest_runs(db_session) != before["signature"]["runs"]
    model = cfg("strategies.default_model")
    assert picks.corrected(used, model, "1x2", "ENG1", 0.45) < picks.corrected(before, model, "1x2", "ENG1", 0.45) - 0.02


async def test_no_bet_on_new_chances_when_the_refit_fails(db_session, data, cycle, monkeypatch) -> None:
    await _train(db_session)
    _, used = await cycle()
    assert used["active"]

    async def broken(session):
        await session.merge(AppSetting(key="half-written", value=True))
        await session.flush()
        raise ValueError("no prices")

    monkeypatch.setattr(picks, "load_backtest_picks", broken)
    monkeypatch.setattr(picks, "_START", "the next start of the app")
    report, used = await cycle()  # the stored correction still belongs to the current training run: betting goes on
    assert report["correction"]["picks"] == "failed" and used is not None

    await _train(db_session)
    report, used = await cycle()
    result = report["strategies"]["Tester"]
    assert used is None and result["created"] == 0
    assert _reason(result).startswith("No bet: the pick correction still belongs to the previous training run")
    assert "ValueError: no prices" in result["why"]
    assert await db_session.get(AppSetting, "settled-in-this-cycle") is not None  # what was settled stays settled
    assert await db_session.get(AppSetting, "half-written", populate_existing=True) is None
