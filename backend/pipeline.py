"""Glue between the database, the models and the evaluation, used by the CLI.

backend/models never touches odds; this module hands odds only to backend/evaluation.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import delete, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.settings import cfg
from backend.database.models import ModelRun, Prediction
from backend.evaluation.metrics import evaluate, load_prices
from backend.models.backtest import MODELS, live_predictions, run_backtest
from backend.models.chances import load_rated_matches
from backend.models.dixon_coles import DixonColesParams

log = logging.getLogger("sportsanalyzer.pipeline")

PREDICTION_COLUMNS = ("p_home", "p_draw", "p_away", "p_over25", "p_btts", "exp_home_goals", "exp_away_goals")


def _clean(value: Any) -> Any:
    if isinstance(value, float | np.floating):
        return None if not np.isfinite(value) else float(value)
    return value


async def _store(session: AsyncSession, model: str, kind: str, preds: pd.DataFrame,
                 params: dict[str, Any], metrics: dict[str, Any], trained_until: date | None) -> int:
    """Replace the previous run of this model+kind with this one. One writer per model+kind at a time (a Postgres
    advisory lock until the transaction ends), so the training process and the loop's refresh can't both leave a
    live run behind (code review L11)."""
    from sqlalchemy import func

    await session.execute(select(func.pg_advisory_xact_lock(func.hashtext(f"sportsanalyzer.model_run:{model}:{kind}"))))
    if kind == "live":  # apply what the forward test has learned about this model (no-op until enough matches)
        from backend.forward import GOAL_MARKETS, active_temperature, calibrate_predictions

        # The temperature applied is kept with the run, so the forward test can undo exactly that one later
        # (code review L9: it used to undo whatever temperature was active at snapshot time).
        params = {**params, "temperature": await active_temperature(session, model),
                  "temperatures": {m: await active_temperature(session, model, m) for m in GOAL_MARKETS}}
        preds = await calibrate_predictions(session, model, preds)
    old_runs = (await session.execute(
        select(ModelRun.id).where(ModelRun.model == model, ModelRun.kind == kind)
    )).scalars().all()
    if old_runs:
        await session.execute(delete(ModelRun).where(ModelRun.id.in_(old_runs)))

    run = ModelRun(model=model, kind=kind, params=params, metrics=metrics, trained_until=trained_until)
    session.add(run)
    await session.flush()

    records = [
        {"run_id": run.id, "match_id": int(row["match_id"]),
         **{c: _clean(row.get(c)) for c in PREDICTION_COLUMNS}}
        for row in preds.to_dict("records")
    ]
    # Model review ML 14: a stored back-test once held 203 fewer rows than its own metrics were computed on, with no
    # error. The cause was found on 2026-12-25 and is gone (backend/core/eventloop.py). As a check the rows are still
    # counted back after every store; on a shortfall they are written once more, and a second shortfall fails the store
    # (the transaction rolls back, so the previous run stays).
    expected = max(len(records), int(metrics.get("n") or 0))
    for attempt in (1, 2):
        batch = int(cfg("training.store_batch"))
        for start in range(0, len(records), batch):
            await session.execute(insert(Prediction), records[start:start + batch])
        stored = await stored_rows(session, run.id)
        if stored >= expected:
            return run.id
        log.error("%s %s run stored %d prediction rows, expected %d (attempt %d)", model, kind, stored, expected,
                  attempt, extra={"component": "training"})
        await session.execute(delete(Prediction).where(Prediction.run_id == run.id))
    raise RuntimeError(f"{model} {kind}: stored {stored} prediction rows, expected {expected}")


async def stored_rows(session: AsyncSession, run_id: int) -> int:
    from sqlalchemy import func

    return int((await session.execute(select(func.count()).select_from(Prediction).where(
        Prediction.run_id == run_id))).scalar_one())


async def backtest_and_store(session: AsyncSession, start: date,
                             progress: Callable[[str], None] = print) -> dict[str, dict[str, Any]]:
    matches = await load_rated_matches(session)
    params = DixonColesParams()
    predictions = run_backtest(matches, pd.Timestamp(start), params, progress)

    results = matches[matches["status"] == "finished"][["match_id", "home_goals", "away_goals", "season", "league"]]
    prices = await load_prices(session, [int(m) for m in predictions["dixon_coles"]["match_id"]])

    summary = {}
    for model in MODELS:
        preds = predictions[model]
        metrics = evaluate(preds, results, prices)
        await _store(session, model, "backtest", preds,
                     {"start": str(start), **({"dixon_coles": vars(params)} if model != "elo" else {})},
                     metrics, trained_until=None)
        summary[model] = metrics
        progress(f"  {model:<12} n={metrics['n']:,}  1X2 log loss {metrics['1x2']['logloss']:.4f}  "
                 f"accuracy {metrics['1x2']['accuracy']:.1%}")
    baseline = summary["dixon_coles"]["baseline_1x2"]["logloss"]
    progress(f"  {'baseline':<12} always-the-average 1X2 log loss {baseline:.4f}")
    return summary


async def predict_and_store(session: AsyncSession, as_of: date) -> dict[str, int]:
    matches = await load_rated_matches(session)
    predictions = live_predictions(matches, pd.Timestamp(as_of))
    counts = {}
    for model in MODELS:
        preds = predictions[model]
        await _store(session, model, "live", preds, {}, {}, trained_until=as_of)
        counts[model] = len(preds)
    # Trained ML models (saved by backend.training), if any have been trained yet.
    from backend.models.data import (
        load_injuries,
        load_lineups,
        load_news_mentions,
        load_news_players,
        load_team_stats,
    )
    from backend.training import ml_live_predictions
    try:
        lineups, goal_events = await load_lineups(session)
        news = await load_news_mentions(session)
        news_players = await load_news_players(session)
        team_stats = await load_team_stats(session)
        injuries = await load_injuries(session)
        from backend.collector.fdorg_matches import load_europe

        europe = await load_europe(session)
        from backend.models.extra_inputs import load_extra_inputs

        extra_inputs = await load_extra_inputs(session)
        ml = await ml_live_predictions(matches, as_of, lineups, goal_events, news, team_stats, injuries,
                                       news_players, europe, extra_inputs)
    except ImportError as exc:  # xgboost / torch not installed: no ML predictions at all, so say so loudly (M12)
        log.error("no ML live predictions: %s", exc, extra={"component": "training"})
        ml = {}
    for model, preds in ml.items():
        await _store(session, model, "live", preds, {}, {}, trained_until=as_of)
        counts[model] = len(preds)
    return counts
