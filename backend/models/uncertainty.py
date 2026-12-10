"""How sure a difference between two sets of predictions is (model review ML 9, ML 3, ML 7).

Two models (or a model with and without an input group, or a club's league model against the global one) are
compared on the same matches: the per-match difference of their log losses has a mean and a standard error, and the
interval mean +- z x standard error (evaluation.interval_z) says whether the difference can be told from zero.
Log losses that differ in the fourth decimal are mostly noise; acting on one needs an interval that excludes zero.

Only predictions and results go in; never a price.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from backend.core.settings import cfg

BINARY = {"ou25": ("p_over25", "y_over25"), "btts": ("p_btts", "y_btts")}


def interval(diff: np.ndarray | pd.Series, z: float | None = None) -> dict[str, Any]:
    """Mean of paired differences with its interval. `clear`: the interval excludes zero. `z` defaults to
    evaluation.interval_z; a wider one is passed when several groups are checked at once (performance.family_z)."""
    d = np.asarray(diff, dtype=float)
    d = d[np.isfinite(d)]
    n = len(d)
    if n < 2:
        return {"n": n, "mean": float(d.mean()) if n else None, "low": None, "high": None, "clear": False}
    mean = float(d.mean())
    half = (z or cfg("evaluation.interval_z")) * float(d.std(ddof=1)) / np.sqrt(n)
    return {"n": n, "mean": round(float(mean), 6), "low": round(float(mean - half), 6),
            "high": round(float(mean + half), 6), "clear": bool(mean - half > 0 or mean + half < 0)}


def market_match_losses(preds: pd.DataFrame, data: pd.DataFrame, markets: list[str] | tuple[str, ...]) -> pd.DataFrame:
    """Per match: the log loss of each market in `markets` the data has a result for, and `loss`, their mean.
    `preds` has match_id and p_* columns; `data` has match_id and the y_* targets."""
    targets = [c for c in ("y_1x2", *(y for _, y in BINARY.values())) if c in data]
    p = preds.merge(data[["match_id", *targets]], on="match_id", how="inner")
    out = pd.DataFrame({"match_id": p["match_id"].to_numpy()})
    if "1x2" in markets and "y_1x2" in p:
        probs = p[["p_home", "p_draw", "p_away"]].to_numpy(dtype=float)
        y = p["y_1x2"].to_numpy()
        ok = np.isfinite(y)
        loss = np.full(len(p), np.nan)
        loss[ok] = -np.log(np.clip(probs[ok][np.arange(ok.sum()), y[ok].astype(int)], 1e-12, 1))
        out["1x2"] = loss
    for market, (prob, target) in BINARY.items():
        if market in markets and prob in p and target in p:
            q = np.clip(p[prob].to_numpy(dtype=float), 1e-12, 1 - 1e-12)
            y = p[target].to_numpy(dtype=float)
            out[market] = -(y * np.log(q) + (1 - y) * np.log(1 - q))
    columns = [m for m in markets if m in out]
    out["loss"] = out[columns].mean(axis=1, skipna=True) if columns else np.nan
    return out


def paired(a: pd.DataFrame, b: pd.DataFrame, column: str = "loss") -> dict[str, Any]:
    """Interval of b - a on the matches both have (positive: `a` had the lower loss, i.e. a is better)."""
    both = a[["match_id", column]].merge(b[["match_id", column]], on="match_id", suffixes=("_a", "_b"))
    return interval(both[f"{column}_b"] - both[f"{column}_a"])


def targets(results: pd.DataFrame) -> pd.DataFrame:
    """match_id, home_goals, away_goals -> match_id and the y_* targets."""
    hg, ag = results["home_goals"].to_numpy(dtype=float), results["away_goals"].to_numpy(dtype=float)
    return pd.DataFrame({"match_id": results["match_id"].to_numpy(),
                         "y_1x2": np.where(hg > ag, 0, np.where(hg == ag, 1, 2)).astype(float),
                         "y_over25": (hg + ag > cfg("picks.goal_line")).astype(float),
                         "y_btts": ((hg > 0) & (ag > 0)).astype(float)})
