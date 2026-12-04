"""Edge reality check: what bets with a given claimed edge really did in the backtest.

A strategy bets when the model's chance x the price - 1 (the "edge") is high. The backtest holds an
out-of-sample prediction for ~32,000 finished matches and the bookmakers' closing prices, so we can
check, for every edge level, how often such bets won and what they returned. On 2026-12-04 the answer
was: every edge level lost money, and the bigger the claimed edge, the more it lost (ml_ensemble: edge
0-5% returned -4%, edge 30-50% returned -14%, winning 24% of the time while the model said 38%). A big
edge mostly means the model is wrong, not the price.

The Live analysis page shows this next to every price, so a "value" verdict can be judged against what
such verdicts did before. Prices are only read here, in evaluation, never fed to a model (README §5.0).
Settings: [edge_reality].
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pandas as pd
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.settings import cfg
from backend.database.models import AppSetting, Match, ModelRun, Prediction

STATE_KEY = "edge_reality"
# (market, selection) -> prediction column, price column, and whether it won, from home / away goals.
_SELECTIONS: dict[tuple[str, str], tuple[str, str]] = {
    ("1x2", "home"): ("p_home", "1x2_home"), ("1x2", "draw"): ("p_draw", "1x2_draw"),
    ("1x2", "away"): ("p_away", "1x2_away"), ("ou25", "over"): ("p_over25", "ou25_over"),
    ("ou25", "under"): ("p_over25", "ou25_under"), ("btts", "yes"): ("p_btts", "btts_yes"),
    ("btts", "no"): ("p_btts", "btts_no"),
}


def _won(market: str, selection: str, hg: pd.Series, ag: pd.Series) -> pd.Series:
    if market == "1x2":
        return {"home": hg > ag, "draw": hg == ag, "away": hg < ag}[selection]
    if market == "ou25":
        return (hg + ag > 2.5) if selection == "over" else (hg + ag < 2.5)
    both = (hg > 0) & (ag > 0)
    return both if selection == "yes" else ~both


def bets_frame(preds: pd.DataFrame, prices: pd.DataFrame) -> pd.DataFrame:
    """One row per (match, selection) with a price: market, selection, p, price, won, edge."""
    merged = preds.merge(prices, on="match_id")
    parts = []
    for (market, selection), (p_col, price_col) in _SELECTIONS.items():
        if price_col not in merged or p_col not in merged:
            continue
        p = merged[p_col].astype(float)
        if (market, selection) in (("ou25", "under"), ("btts", "no")):
            p = 1 - p
        parts.append(pd.DataFrame({"market": market, "selection": selection, "p": p,
                                   "price": merged[price_col].astype(float),
                                   "won": _won(market, selection, merged["home_goals"], merged["away_goals"]).astype(float)}))
    if not parts:
        return pd.DataFrame(columns=["market", "selection", "p", "price", "won", "edge"])
    frame = pd.concat(parts, ignore_index=True).dropna()
    frame["edge"] = frame["p"] * frame["price"] - 1
    return frame


def summarise(frame: pd.DataFrame) -> list[dict[str, Any]]:
    """Per edge band (settings): bets, the model's average chance, the real hit rate and the return."""
    settings = cfg("edge_reality")
    low, high = settings["price_range"]
    frame = frame[(frame["price"] >= low) & (frame["price"] <= high)]
    bands = settings["bands"]
    out = []
    for lo, hi in zip(bands[:-1], bands[1:], strict=True):
        part = frame[(frame["edge"] > lo) & (frame["edge"] <= hi)]
        n = int(len(part))
        out.append({"lo": lo, "hi": hi, "n": n,
                    "mean_p": round(float(part["p"].mean()), 4) if n else None,
                    "hit": round(float(part["won"].mean()), 4) if n else None,
                    "roi": round(float((part["won"] * part["price"] - 1).mean()), 4) if n else None})
    return out


async def compute(session: AsyncSession, model: str) -> dict[str, Any]:
    from backend.evaluation.metrics import load_prices

    rows = (await session.execute(
        select(Prediction.match_id, Prediction.p_home, Prediction.p_draw, Prediction.p_away, Prediction.p_over25,
               Prediction.p_btts, Match.home_goals, Match.away_goals)
        .join(ModelRun, ModelRun.id == Prediction.run_id).join(Match, Match.id == Prediction.match_id)
        .where(ModelRun.model == model, ModelRun.kind == "backtest", Match.home_goals.is_not(None)))).all()
    preds = pd.DataFrame(rows, columns=["match_id", "p_home", "p_draw", "p_away", "p_over25", "p_btts",
                                        "home_goals", "away_goals"])
    if preds.empty:
        return {"model": model, "bands": [], "markets": {}, "n_matches": 0}
    prices = await load_prices(session, preds["match_id"].tolist())
    frame = bets_frame(preds, prices)
    return {"model": model, "n_matches": int(preds["match_id"].nunique()), "bands": summarise(frame),
            "markets": {m: summarise(frame[frame["market"] == m]) for m in sorted(frame["market"].unique())},
            "computed_at": datetime.now(UTC).isoformat()}


async def load(session: AsyncSession) -> dict[str, Any]:
    row = await session.get(AppSetting, STATE_KEY)
    return dict(row.value) if row and isinstance(row.value, dict) else {}


async def refresh(session: AsyncSession, force: bool = False) -> dict[str, Any]:
    """Recompute for the strategies' default model when older than edge_reality.refresh_hours."""
    current = await load(session)
    model = cfg("strategies.default_model")
    stamp = current.get("computed_at")
    fresh = stamp and datetime.now(UTC) - datetime.fromisoformat(stamp) < timedelta(hours=cfg("edge_reality.refresh_hours"))
    if not force and fresh and current.get("model") == model:
        return {"edge_reality": "unchanged"}
    state = await compute(session, model)
    statement = insert(AppSetting).values(key=STATE_KEY, value=state)
    await session.execute(statement.on_conflict_do_update(index_elements=["key"], set_={"value": statement.excluded.value}))
    return {"edge_reality": f"recomputed for {model} ({state['n_matches']} matches)"}


def lookup(state: dict[str, Any], market: str, edge: float | None) -> dict[str, Any] | None:
    """The backtest band (this market's, else all markets') a claimed edge falls in."""
    if edge is None or not state:
        return None
    bands = (state.get("markets") or {}).get(market) or state.get("bands") or []
    for band in bands:
        if band["lo"] < edge <= band["hi"] and band["n"] >= cfg("edge_reality.min_bets"):
            return band
    return None


def any_profitable(state: dict[str, Any]) -> bool:
    """Whether any edge band with enough bets made money in the backtest."""
    return any((b.get("roi") or -1) > 0 and b["n"] >= cfg("edge_reality.min_bets")
               for b in state.get("bands") or [] if b["lo"] >= 0)

