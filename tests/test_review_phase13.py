"""Phase 13 of the reviews (docs/review-phases.md): the smaller model-review items.

ML 14: every store counts its rows back. ML 13: how far a model's Over 2.5 chance is from its own expected goals is
measured, and the pages say the expected goals are for information. ML 16: the constants it named are settings
(checked here so they don't come back). Smaller notes: the market comparison removes the margin by the power method
and covers Over/Under 2.5 too.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import select

from backend import pipeline
from backend.database.models import ModelRun, Prediction
from backend.evaluation import metrics
from tests.test_results import _match

ROOT = Path(__file__).resolve().parents[1]

# ----------------------------------------------------------------------------- ML 14


def _preds(match_id: int) -> pd.DataFrame:
    return pd.DataFrame([{"match_id": match_id, "p_home": 0.5, "p_draw": 0.3, "p_away": 0.2, "p_over25": 0.5,
                          "p_btts": 0.5, "exp_home_goals": 1.4, "exp_away_goals": 1.1}])


async def test_a_short_store_is_written_again(db_session, monkeypatch) -> None:
    match = await _match(db_session, datetime.now(UTC) - timedelta(days=3))
    real, calls = pipeline.stored_rows, []

    async def flaky(session, run_id):
        calls.append(run_id)
        return 0 if len(calls) == 1 else await real(session, run_id)  # the first count comes up short

    monkeypatch.setattr(pipeline, "stored_rows", flaky)
    run_id = await pipeline._store(db_session, "review13", "backtest", _preds(match.id), {}, {"n": 1}, None)
    assert len(calls) == 2
    rows = (await db_session.execute(select(Prediction).where(Prediction.run_id == run_id))).scalars().all()
    assert len(rows) == 1  # written once more, not twice


async def test_a_store_that_stays_short_fails_and_keeps_the_previous_run(db_session, monkeypatch) -> None:
    match = await _match(db_session, datetime.now(UTC) - timedelta(days=3))
    first = await pipeline._store(db_session, "review13", "backtest", _preds(match.id), {}, {"n": 1}, None)

    async def short(session, run_id):
        return 0

    monkeypatch.setattr(pipeline, "stored_rows", short)
    with pytest.raises(RuntimeError, match="stored 0 prediction rows, expected 1"):
        async with db_session.begin_nested():
            await pipeline._store(db_session, "review13", "backtest", _preds(match.id), {}, {"n": 1}, None)
    runs = (await db_session.execute(select(ModelRun.id).where(ModelRun.model == "review13"))).scalars().all()
    assert runs == [first]


async def test_metrics_counting_more_matches_than_stored_rows_is_a_shortfall(db_session) -> None:
    match = await _match(db_session, datetime.now(UTC) - timedelta(days=3))
    with pytest.raises(RuntimeError, match="expected 2"):
        async with db_session.begin_nested():
            await pipeline._store(db_session, "review13", "backtest", _preds(match.id), {}, {"n": 2}, None)


# ----------------------------------------------------------------------------- ML 13

def test_the_gap_between_over_25_and_expected_goals_is_measured() -> None:
    from scipy.stats import poisson

    consistent = 1 - poisson.cdf(2, 2.6)
    preds = pd.DataFrame({"match_id": [1, 2], "p_over25": [consistent, consistent + 0.10],
                          "exp_home_goals": [1.5, 1.5], "exp_away_goals": [1.1, 1.1]})
    gap = metrics.goals_consistency(preds)
    assert gap["mean_gap"] == pytest.approx(0.05, abs=1e-4) and gap["share_far"] == 0.5
    assert metrics.goals_consistency(preds.drop(columns="exp_home_goals")) is None


def test_the_pages_say_expected_goals_are_for_information() -> None:
    for page in ("frontend/src/components/MatchAnalysis.tsx", "frontend/src/pages/LiveAnalysis.tsx"):
        assert "model review ML 13" in (ROOT / page).read_text(encoding="utf-8")


# ----------------------------------------------------------------------------- ML 16

def test_the_constants_ml_16_named_are_settings() -> None:
    ml = (ROOT / "backend/models/ml.py").read_text(encoding="utf-8")
    assert 'cfg("training.nn.grad_clip")' in ml and 'cfg("training.nn.min_improvement")' in ml
    assert "run_seed()" in ml and "seed=7" not in ml and "manual_seed(7)" not in ml
    dc = (ROOT / "backend/models/dixon_coles.py").read_text(encoding="utf-8")
    assert 'cfg("dixon_coles.min_train_rows")' in dc and 'cfg("dixon_coles.rho_bound")' in dc
    assert 'cfg("elo.min_train_rows")' in (ROOT / "backend/models/backtest.py").read_text(encoding="utf-8")


# ----------------------------------------------------------------------------- smaller notes

def test_the_power_method_takes_more_margin_off_long_shots(settings_override) -> None:
    prices = np.array([[1.25, 6.0, 13.0]])  # 1/price sums to 1.043
    settings_override({"evaluation": {"margin_method": "proportional"}})
    proportional = metrics.remove_margin(prices)[0]
    settings_override({"evaluation": {"margin_method": "power"}})
    power = metrics.remove_margin(prices)[0]
    assert power.sum() == pytest.approx(1) and proportional.sum() == pytest.approx(1)
    assert power[2] < proportional[2] and power[0] > proportional[0]  # the long shot loses most of the margin
    fair = metrics.remove_margin(np.array([[2.0, 2.0]]))[0]
    assert fair == pytest.approx([0.5, 0.5])


def test_the_market_is_compared_on_over_under_too() -> None:
    results = pd.DataFrame({"match_id": [1, 2], "home_goals": [3, 0], "away_goals": [1, 0]})
    prices = pd.DataFrame({"match_id": [1, 2], "ou25_over": [1.8, 2.1], "ou25_under": [2.0, 1.75]})
    ref = metrics.market_reference_ou25(prices, results)
    assert ref["n"] == 2 and 0 < ref["logloss"] < np.log(2)
    assert metrics.market_reference_ou25(prices.drop(columns="ou25_under"), results) is None
