"""Results page: how every leg we bet on did, grouped to show where the models are right and wrong.

Per group (model, strategy, market, league, price range, chance range, mode): legs decided, legs
won, hit rate against the model's average chance (and the chance after the selected-pick
correction), how surprising the gap is (z = (won - expected) / sd), and the profit each leg would
have made as a 1-unit single at its price. Slips: real ₹ profit per strategy and mode.

Closing-line value (CLV): each leg's price against the market's last price before kickoff (The Odds API,
backend/evaluation/reference_prices.py): beating the closing line over many picks is the quickest honest sign
of an edge, long before the win/loss record can show it.

Prices are used here only as payouts, for the price ranges and for CLV (reporting), never as model inputs.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.settings import cfg
from backend.database.models import BetLeg, Strategy, StrategyBet
from backend.evaluation.picks import corrected, load_picks, load_state
from backend.evaluation.reference_prices import closing_values

SOURCES = ("bets", "real", "paper", "forward", "picks")
GROUPS = ("model", "strategy", "market", "league", "price_band", "prob_band", "mode")
REAL_MODES = ("approve", "auto", "manual")


def band(value: float | None, edges: list[float]) -> str | None:
    """'1.50-2.00' style label of the range `value` falls in (edges ascending)."""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    for low, high in zip(edges, edges[1:], strict=False):
        if low <= value < high:
            return f"{low:g}–{high:g}"
    return f"{edges[-1]:g}+" if value >= edges[-1] else f"<{edges[0]:g}"


def group_stats(frame: pd.DataFrame, by: str) -> list[dict[str, Any]]:
    """Decided legs (won 1 / lost 0) grouped by one column."""
    out = []
    for key, part in frame.groupby(by, dropna=True):
        y = part["won"].to_numpy(dtype=float)
        p = part["p"].to_numpy(dtype=float)
        expected, var = float(p.sum()), float((p * (1 - p)).sum())
        priced = part["price"].notna().to_numpy()
        unit = np.where(y == 1, part["price"].to_numpy(dtype=float) - 1, -1.0)
        row = {"key": str(key), "n": int(len(part)), "won": int(y.sum()), "hit_rate": round(float(y.mean()), 4),
               "mean_p": round(float(p.mean()), 4), "expected": round(expected, 2),
               "gap": round(float(y.mean() - p.mean()), 4),
               "z": round((float(y.sum()) - expected) / math.sqrt(var), 2) if var > 0 else None,
               "unit_profit": round(float(unit[priced].sum()), 2) if priced.any() else None,
               "roi": round(float(unit[priced].mean()), 4) if priced.any() else None}
        clv = part["clv"].dropna() if "clv" in part else pd.Series(dtype=float)
        if len(clv):
            row["clv_n"] = int(len(clv))
            row["mean_clv"] = round(float(clv.mean()), 4)
            row["beat_close"] = round(float((clv > 0).mean()), 4)
            fair = part["clv_fair"].dropna()
            row["mean_clv_fair"] = round(float(fair.mean()), 4) if len(fair) else None
        if "p_corrected" in part:
            row["mean_p_corrected"] = round(float(part["p_corrected"].mean()), 4)
        if "p_used" in part and part["p_used"].notna().any():
            row["mean_p_used"] = round(float(part["p_used"].dropna().mean()), 4)
        out.append(row)
    return sorted(out, key=lambda r: -r["n"])


async def _legs(session: AsyncSession) -> pd.DataFrame:
    rows = (await session.execute(
        select(BetLeg, Strategy.name).join(Strategy, Strategy.id == BetLeg.strategy_id, isouter=True))).all()
    return pd.DataFrame([{
        "model": leg.model, "strategy": name or ("manual" if leg.mode == "manual" else None), "market": leg.market,
        "league": leg.league, "mode": leg.mode, "p": leg.p_model, "p_used": leg.p_used, "price": leg.price,
        "status": leg.status, "slip_status": leg.slip_status, "mismatch": leg.mismatch,
        "match_id": leg.match_id, "selection": leg.selection,
    } for leg, name in rows], columns=["model", "strategy", "market", "league", "mode", "p", "p_used", "price",
                                       "status", "slip_status", "mismatch", "match_id", "selection"])


async def _slips(session: AsyncSession) -> list[dict[str, Any]]:
    rows = (await session.execute(
        select(Strategy.name, StrategyBet.mode, StrategyBet.status, StrategyBet.stake, StrategyBet.profit,
               StrategyBet.mismatch).join(Strategy, Strategy.id == StrategyBet.strategy_id))).all()
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for name, mode, status, stake, profit, mismatch in rows:
        kind = "real" if mode in REAL_MODES else "paper"
        s = out.setdefault((name, kind), {"strategy": name, "money": kind, "slips": 0, "open": 0, "won": 0,
                                          "lost": 0, "void": 0, "staked": 0.0, "profit": 0.0, "mismatch": 0})
        s["slips"] += 1
        s[status if status in ("open", "won", "lost", "void") else "open"] += 1
        if status in ("won", "lost"):
            s["staked"] += stake
            s["profit"] += profit or 0.0
        s["mismatch"] += int(bool(mismatch))
    for s in out.values():
        s["staked"], s["profit"] = round(s["staked"], 2), round(s["profit"], 2)
        s["roi"] = round(s["profit"] / s["staked"], 4) if s["staked"] else None
    return sorted(out.values(), key=lambda s: (s["money"] != "real", -s["slips"]))


async def summary(session: AsyncSession, source: str = "bets") -> dict[str, Any]:
    """source: bets (paper + real legs of slips that were bet), real, paper, forward (forward-test
    value picks), picks (everything the selected-pick correction learns from)."""
    state = await load_state(session)
    if source in ("forward", "picks"):
        frame = await load_picks(session, state.get("backtested") or ())
        if source == "forward":
            frame = frame[frame["source"] == "forward"]
        frame = frame.assign(strategy=None, mode="forward" if source == "forward" else frame.get("source"),
                             p_used=np.nan)
        decided, open_legs, mismatches = frame, 0, 0
    else:
        legs = await _legs(session)
        legs = legs[legs["slip_status"] != "void"]  # never reached Stake (or expired): not a bet
        if source == "real":
            legs = legs[legs["mode"].isin(REAL_MODES)]
        elif source == "paper":
            legs = legs[legs["mode"] == "paper"]
        open_legs = int((legs["status"] == "open").sum())
        mismatches = int(legs["mismatch"].sum())
        decided = legs[legs["status"].isin(["won", "lost"])].assign(
            won=lambda f: (f["status"] == "won").astype(int))
    decided = decided.copy()
    modelled = decided["p"].notna() & decided["market"].notna()
    with_p = decided[modelled].copy()
    with_p["p_corrected"] = [corrected(state, r.model, r.market, r.league, r.p, r.selection)
                             for r in with_p.itertuples()] \
        if not with_p.empty else []
    with_p["price_band"] = with_p["price"].map(lambda v: band(v, cfg("bets.price_bands")))
    with_p["prob_band"] = with_p["p"].map(lambda v: band(v, cfg("bets.prob_bands")))
    if not with_p.empty:
        values = await closing_values(session, [(None if pd.isna(r.match_id) else int(r.match_id), r.market,
                                                 r.selection, None if pd.isna(r.price) else float(r.price))
                                                for r in with_p.itertuples()])
        with_p["clv"] = [v["clv"] for v in values]
        with_p["clv_fair"] = [v["clv_fair"] for v in values]
    clv = with_p["clv"].dropna() if "clv" in with_p else pd.Series(dtype=float)
    fair = with_p["clv_fair"].dropna() if "clv_fair" in with_p else pd.Series(dtype=float)
    y = decided["won"].to_numpy(dtype=float) if not decided.empty else np.array([])
    return {
        "clv": {"n": int(len(clv)), "mean": round(float(clv.mean()), 4) if len(clv) else None,
                "beat_close": round(float((clv > 0).mean()), 4) if len(clv) else None,
                "mean_fair": round(float(fair.mean()), 4) if len(fair) else None,
                "reference": list(cfg("clv.reference_bookmakers"))},
        "source": source,
        "totals": {"decided": int(len(decided)), "won": int(y.sum()), "lost": int(len(y) - y.sum()),
                   "open": open_legs, "mismatches": mismatches,
                   "with_model_chance": int(len(with_p)),
                   "hit_rate": round(float(y.mean()), 4) if len(y) else None,
                   "mean_p": round(float(with_p["p"].mean()), 4) if not with_p.empty else None,
                   "mean_p_corrected": round(float(with_p["p_corrected"].mean()), 4) if not with_p.empty else None},
        "groups": {by: group_stats(with_p, by) for by in GROUPS if by in with_p and not with_p.empty},
        "slips": await _slips(session) if source in ("bets", "real", "paper") else [],
    }
