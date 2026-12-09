"""Model comparisons with intervals (model review ML 9): every model's back-test against the betting model's, on
the matches both predicted, per market. The per-match losses come from the stored back-test predictions and the
results, so nothing new is stored; the answer is kept until a back-test changes.
"""

from __future__ import annotations

import asyncio
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.settings import cfg
from backend.database.models import Match, ModelRun, Prediction
from backend.models.uncertainty import interval, market_match_losses

MARKETS = ("1x2", "ou25", "btts")
_cache: dict[str, Any] = {"key": None, "value": None}


def targets(results: pd.DataFrame) -> pd.DataFrame:
    """match_id, home_goals, away_goals -> match_id and the y_* targets."""
    hg, ag = results["home_goals"].to_numpy(dtype=float), results["away_goals"].to_numpy(dtype=float)
    return pd.DataFrame({"match_id": results["match_id"].to_numpy(),
                         "y_1x2": np.where(hg > ag, 0, np.where(hg == ag, 1, 2)).astype(float),
                         "y_over25": (hg + ag > cfg("picks.goal_line")).astype(float),
                         "y_btts": ((hg > 0) & (ag > 0)).astype(float)})


def compare(losses: dict[str, pd.DataFrame], reference: str) -> dict[str, Any]:
    """Each model minus the reference, per market, on the matches both predicted. Positive: worse than the
    reference; `clear`: the interval excludes zero."""
    ref = losses.get(reference)
    out: dict[str, Any] = {"reference": reference, "markets": list(MARKETS), "models": {}}
    if ref is None:
        return out
    for model, frame in losses.items():
        if model == reference:
            continue
        both = ref.merge(frame, on="match_id", suffixes=("_ref", ""))
        out["models"][model] = {
            market: {**interval(both[market] - both[f"{market}_ref"]),
                     "model": round(float(both[market].mean()), 5), "reference": round(float(both[f"{market}_ref"].mean()), 5)}
            for market in MARKETS if market in frame and f"{market}_ref" in both and both[market].notna().any()}
    return out


async def model_comparison(session: AsyncSession) -> dict[str, Any]:
    runs = dict((await session.execute(select(ModelRun.model, ModelRun.id).where(ModelRun.kind == "backtest"))).all())
    key = repr(sorted(runs.items()))
    if _cache["key"] == key:
        return _cache["value"]
    results = pd.DataFrame((await session.execute(
        select(Match.id, Match.home_goals, Match.away_goals).where(
            Match.status == "finished", Match.home_goals.is_not(None), Match.away_goals.is_not(None)))).all(),
        columns=["match_id", "home_goals", "away_goals"])
    data = targets(results)
    losses = {}
    for model, run_id in runs.items():
        preds = pd.DataFrame((await session.execute(
            select(Prediction.match_id, Prediction.p_home, Prediction.p_draw, Prediction.p_away, Prediction.p_over25,
                   Prediction.p_btts).where(Prediction.run_id == run_id, Prediction.p_home.is_not(None)))).all(),
            columns=["match_id", "p_home", "p_draw", "p_away", "p_over25", "p_btts"])
        if not preds.empty:
            losses[model] = (await asyncio.to_thread(market_match_losses, preds, data, MARKETS)).drop(columns="loss")
    value = await asyncio.to_thread(compare, losses, cfg("strategies.default_model"))
    _cache.update(key=key, value=value)
    return value
