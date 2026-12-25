"""Performance report: how the models and the bets have really done on matches played after they were predicted.

Everything here is judged on live predictions only (forward_predictions, locked at kickoff), never on the back-test.
Every figure has an interval: mean +- evaluation.interval_z x standard error, so a difference whose interval includes
zero is reported as one that can't be told from chance (model review ML 9). The questions it answers:

1. Do the models predict better than the bookmakers? Per match, each model's log loss against the log loss of the
   bookmakers' own closing prices with their margin removed (1X2 and Over/Under 2.5), paired on the same matches.
2. Do they predict as well live as in the back-test? The live log loss with its interval against the latest
   finished training run's back-test.
3. Are their chances honest? Calibration: matches the model gave 30-40% should happen about 35% of the time.
4. Do the bets make money? The forward test's pretend bets (value and favourite rules, one unit each), the strategies'
   slips (paper and real), the ROI the model claimed against the ROI it got, and what the bets were worth at the
   closing price (its margin removed). That last one is the yardstick for betting rules: wins and losses need thousands
   of bets to show what it shows after dozens.
5. How long until we can tell? Matches or bets needed before an edge of performance.detect_* would stand out.

Prices are read here only to score and to pay out, never fed to a model (README section 5.0). Settings:
[performance], [evaluation], strategies.default_model (the model reported first).
"""

from __future__ import annotations

import math
from collections.abc import Callable
from statistics import NormalDist
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.settings import cfg
from backend.database.models import (
    BetLeg,
    Competition,
    ForwardPrediction,
    Match,
    MockBet,
    Strategy,
    StrategyBet,
    TrainingRun,
)
from backend.database.sql import any_of
from backend.evaluation.bet_summary import REAL_MODES, band
from backend.evaluation.metrics import EPS, load_prices, remove_margin
from backend.evaluation.reference_prices import closing_values
from backend.models.uncertainty import interval

MARKETS = ("1x2", "ou25", "btts")
PRICED_MARKETS = {"1x2": ["1x2_home", "1x2_draw", "1x2_away"], "ou25": ["ou25_over", "ou25_under"]}


def _round(value: float | None, digits: int = 4) -> float | None:
    return None if value is None or not math.isfinite(value) else round(float(value), digits)


def family_z(groups: int) -> float:
    """The z that keeps a whole set of `groups` ranges right together as often as one range with
    evaluation.interval_z is on its own (Bonferroni). Checking 25 leagues or bands at 95% each, about one looks
    clearly good or bad by luck alone; with this z, the chance that any of them does stays about 5%. A single
    question chosen in advance (the headline: the model the strategies use, against the bookmakers) keeps the plain z."""
    plain = float(cfg("evaluation.interval_z"))
    if groups <= 1:
        return plain
    miss = 2 * (1 - NormalDist().cdf(plain))  # the chance one plain range misses (two-sided)
    return round(NormalDist().inv_cdf(1 - miss / (2 * groups)), 4)


def family(groups: int) -> dict[str, Any]:
    """What the page says about a set of ranges checked together."""
    return {"groups": int(groups), "z": family_z(groups), "plain_z": float(cfg("evaluation.interval_z"))}


def spread(values: np.ndarray | pd.Series, z: float | None = None) -> dict[str, Any]:
    """Mean of `values` with its interval (interval() rounds to 6 decimals), and its standard deviation."""
    v = np.asarray(values, dtype=float)
    v = v[np.isfinite(v)]
    out = interval(v, z)
    out["sd"] = _round(float(v.std(ddof=1)), 6) if len(v) > 1 else None
    return out


def needed(sd: float | None, effect: float) -> int | None:
    """How many matches or bets before a true difference of `effect` would clear the interval, with this spread."""
    if not sd or effect <= 0:
        return None
    return int(math.ceil((cfg("evaluation.interval_z") * sd / effect) ** 2))


def wilson(hits: float, n: int, z: float | None = None) -> tuple[float | None, float | None]:
    """Interval of a share (hits of n) that stays inside 0-1 for small samples."""
    if n == 0:
        return None, None
    z = z or cfg("evaluation.interval_z")
    share = hits / n
    centre = (share + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(share * (1 - share) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return round(max(0.0, centre - half), 4), round(min(1.0, centre + half), 4)


# --------------------------------------------------------------------------------------------- per-match scores


def outcomes(frame: pd.DataFrame) -> pd.DataFrame:
    """What happened in each match: 1X2 outcome index (home 0, draw 1, away 2), over the goal line, both scored."""
    hg, ag = frame["home_goals"].to_numpy(dtype=float), frame["away_goals"].to_numpy(dtype=float)
    return pd.DataFrame({
        "match_id": frame["match_id"].to_numpy(),
        "result": np.where(hg > ag, 0, np.where(hg == ag, 1, 2)),
        "over": ((hg + ag) > cfg("picks.goal_line")).astype(float),
        "btts": ((hg > 0) & (ag > 0)).astype(float),
    })


def _binary_loss(p: np.ndarray, y: np.ndarray) -> np.ndarray:
    p = np.clip(np.asarray(p, dtype=float), EPS, 1 - EPS)
    return -(y * np.log(p) + (1 - y) * np.log(1 - p))


def model_losses(preds: pd.DataFrame, results: pd.DataFrame) -> pd.DataFrame:
    """Per settled match: the model's log loss in each market (NaN where it gave no chance) and 1X2 hit."""
    data = preds.merge(results, on="match_id")
    probs = data[["p_home", "p_draw", "p_away"]].to_numpy(dtype=float)
    picked = probs[np.arange(len(data)), data["result"].to_numpy(dtype=int)]
    return pd.DataFrame({
        "match_id": data["match_id"].to_numpy(),
        "1x2": -np.log(np.clip(picked, EPS, 1)),
        "ou25": _binary_loss(data["p_over25"].to_numpy(dtype=float), data["over"].to_numpy()),
        "btts": _binary_loss(data["p_btts"].to_numpy(dtype=float), data["btts"].to_numpy()),
        "hit": (probs.argmax(axis=1) == data["result"].to_numpy()).astype(float),
    })


def market_losses(prices: pd.DataFrame, results: pd.DataFrame) -> pd.DataFrame:
    """Per match: the log loss of the bookmakers' closing prices with their margin removed (comparison only)."""
    out = results[["match_id"]].copy()
    data = results.merge(prices, on="match_id", how="left")
    for market, cols in PRICED_MARKETS.items():
        out[market] = np.nan
        if not set(cols) <= set(data.columns):
            continue
        ok = data[cols].notna().all(axis=1).to_numpy()
        if not ok.any():
            continue
        fair = remove_margin(data.loc[ok, cols].to_numpy(dtype=float))
        if market == "1x2":
            p = fair[np.arange(len(fair)), data.loc[ok, "result"].to_numpy(dtype=int)]
            loss = -np.log(np.clip(p, EPS, 1))
        else:
            loss = _binary_loss(fair[:, 0], data.loc[ok, "over"].to_numpy())
        out.loc[ok, market] = loss
    return out


def backtest_scores(results: dict[str, Any] | None) -> dict[str, dict[str, float | None]]:
    """Forward-test model name -> the back-test's log loss per market, from a training run's results."""
    out: dict[str, dict[str, float | None]] = {}
    keys = {"1x2": "logloss_1x2", "ou25": "ou25_logloss", "btts": "btts_logloss"}

    def scores(entry: dict[str, Any]) -> dict[str, float | None]:
        return {**{m: entry.get(k) for m, k in keys.items()}, "n": entry.get("n")}

    for name, entry in ((results or {}).get("statistical") or {}).items():
        if isinstance(entry, dict) and "logloss_1x2" in entry:
            out[name] = scores(entry)
    for family, entry in (results or {}).items():
        if not isinstance(entry, dict) or not isinstance(entry.get("variants"), dict):
            continue
        variants = entry["variants"]
        if family == "ml_ensemble":
            # the variant the ensemble uses; a run stores the chosen ensemble's scores under its one entry
            chosen = variants.get(entry.get("variant")) or (next(iter(variants.values())) if len(variants) == 1
                                                             else None)
            if isinstance(chosen, dict):
                out[family] = scores(chosen)
            continue
        for variant, s in variants.items():
            if isinstance(s, dict) and "logloss_1x2" in s:
                out[family if variant == "global" else f"{family}_{variant}"] = scores(s)
    return out


def compare(model: pd.Series, market: pd.Series, z: float | None = None) -> dict[str, Any]:
    """Per-match market loss minus model loss on the matches both have: above zero = the model predicted better."""
    both = model.notna() & market.notna()
    return spread((market[both] - model[both]).to_numpy(), z)


def against_backtest(live: dict[str, Any], expected: float | None) -> str | None:
    """Where the back-test's log loss sits against the live interval: lower log loss is better."""
    if expected is None or live.get("low") is None:
        return None
    if expected < live["low"]:
        return "worse"  # live loss clearly above what the back-test promised
    if expected > live["high"]:
        return "better"
    return "in_line"


# --------------------------------------------------------------------------------------------- calibration


def calibration(p: np.ndarray, y: np.ndarray) -> dict[str, Any]:
    """Chances in evaluation.calibration_bins equal-width bins: what the model said, what happened, and whether the
    gap is clear of chance (the happened-share's interval excludes the said chance, widened for the number of bins
    checked together: family_z)."""
    p, y = np.asarray(p, dtype=float), np.asarray(y, dtype=float)
    keep = np.isfinite(p)
    p, y = p[keep], y[keep]
    edges = np.linspace(0, 1, int(cfg("evaluation.calibration_bins")) + 1)
    masks = [(p >= lo) & ((p < hi) if hi < 1 else (p <= hi)) for lo, hi in zip(edges[:-1], edges[1:], strict=True)]
    together = family(sum(bool(m.any()) for m in masks))
    bins = []
    for lo, hi, mask in zip(edges[:-1], edges[1:], masks, strict=True):
        n = int(mask.sum())
        if not n:
            continue
        said, happened = float(p[mask].mean()), float(y[mask].mean())
        low, high = wilson(float(y[mask].sum()), n, together["z"])
        bins.append({"bucket": f"{lo:.1f}–{hi:.1f}", "n": n, "said": round(said, 4), "happened": round(happened, 4),
                     "low": low, "high": high, "clear": bool(low is not None and (said < low or said > high))})
    n = len(p)
    gap = sum(b["n"] * abs(b["happened"] - b["said"]) for b in bins) / n if n else None
    return {"n": n, "bins": bins, "error": _round(gap), "clear_bins": sum(b["clear"] for b in bins),
            "family": together}


def model_calibration(preds: pd.DataFrame, results: pd.DataFrame) -> dict[str, Any]:
    data = preds.merge(results, on="match_id")
    probs = data[["p_home", "p_draw", "p_away"]].to_numpy(dtype=float)
    happened = np.zeros_like(probs)
    happened[np.arange(len(data)), data["result"].to_numpy(dtype=int)] = 1
    return {"1x2": calibration(probs.ravel(), happened.ravel()),
            "ou25": calibration(data["p_over25"].to_numpy(dtype=float), data["over"].to_numpy()),
            "btts": calibration(data["p_btts"].to_numpy(dtype=float), data["btts"].to_numpy())}


# --------------------------------------------------------------------------------------------- bets


def bet_stats(frame: pd.DataFrame, z: float | None = None) -> dict[str, Any]:
    """Settled bets (stake, profit, p, price): count, profit, ROI with its interval, the ROI the model claimed
    (mean of p x price - 1), the hit rate against the chance the model gave, and what the bets were worth at the
    closing price (`at_close`, those that have one; see _at_close). `z`: see family_z."""
    if frame.empty:
        return {"n": 0}
    returns = frame["profit"].to_numpy(dtype=float) / frame["stake"].to_numpy(dtype=float)
    won = (frame["profit"].to_numpy(dtype=float) > 0).astype(float)
    p = frame["p"].to_numpy(dtype=float)
    claimed = frame["p"] * frame["price"] - 1
    expected, var = float(np.nansum(p)), float(np.nansum(p * (1 - p)))
    low, high = wilson(float(won.sum()), len(won), z)
    roi = spread(returns, z)
    if roi["low"] is not None:
        roi["low"] = max(roi["low"], -1.0)  # a bet can't lose more than its stake
    return {
        "n": int(len(frame)), "staked": round(float(frame["stake"].sum()), 2), "profit": round(float(frame["profit"].sum()), 2),
        "roi": roi, "claimed_roi": _round(float(claimed.mean())) if claimed.notna().any() else None,
        "won": int(won.sum()), "hit_rate": round(float(won.mean()), 4), "hit_low": low, "hit_high": high,
        "said": _round(float(np.nanmean(p))) if np.isfinite(p).any() else None,
        "hit_z": round((float(won.sum()) - expected) / math.sqrt(var), 2) if var > 0 else None,
        "mean_price": _round(float(frame["price"].mean()), 2) if frame["price"].notna().any() else None,
        **({"at_close": spread(frame["at_close"], z)} if "at_close" in frame else {}),
    }


def breakdown(frame: pd.DataFrame, by: str) -> dict[str, Any]:
    """Bets split by `by`, every group's ranges widened for the number of groups (family_z)."""
    groups = list(frame.groupby(by, dropna=True))
    together = family(len(groups))
    rows = [{"key": str(key), **bet_stats(part, together["z"])} for key, part in groups]
    min_n = int(cfg("performance.min_group"))
    for row in rows:
        row["enough"] = row["n"] >= min_n
        if not row["enough"] and row.get("roi"):
            # Too few to read: 4 bets that all lost have no spread, so their range shrinks to a point and would
            # look certain. Such a row is shown (dimmed) but never called clear.
            row["roi"]["clear"] = False
        if row.get("at_close", {}).get("n", min_n) < min_n:
            row["at_close"]["clear"] = False
    return {"rows": sorted(rows, key=lambda r: -r["n"]), "family": together}


# --------------------------------------------------------------------------------------------- loading


async def _predictions(session: AsyncSession) -> pd.DataFrame:
    rows = (await session.execute(
        select(ForwardPrediction.id, ForwardPrediction.model, ForwardPrediction.match_id, ForwardPrediction.kickoff_at,
               ForwardPrediction.p_home, ForwardPrediction.p_draw, ForwardPrediction.p_away, ForwardPrediction.p_over25,
               ForwardPrediction.p_btts, Match.home_goals, Match.away_goals, Competition.code)
        .join(Match, Match.id == ForwardPrediction.match_id)
        .join(Competition, Competition.id == Match.competition_id)
        .where(ForwardPrediction.settled_at.is_not(None), ForwardPrediction.outcome != "void",
               Match.home_goals.is_not(None), Match.away_goals.is_not(None))
    )).all()
    return pd.DataFrame(rows, columns=["id", "model", "match_id", "kickoff_at", "p_home", "p_draw", "p_away", "p_over25",
                                       "p_btts", "home_goals", "away_goals", "league"])


async def _mock_bets(session: AsyncSession) -> pd.DataFrame:
    rows = (await session.execute(
        select(MockBet.prediction_id, MockBet.rule, MockBet.market, MockBet.selection, MockBet.p_model, MockBet.price,
               MockBet.stake, MockBet.profit)
        .where(MockBet.status.in_(["won", "lost"]), MockBet.profit.is_not(None))
    )).all()
    return pd.DataFrame(rows, columns=["prediction_id", "rule", "market", "selection", "p", "price", "stake", "profit"])


async def _slips(session: AsyncSession) -> pd.DataFrame:
    rows = (await session.execute(
        select(StrategyBet.id, Strategy.name, StrategyBet.mode, StrategyBet.market, StrategyBet.p_model,
               StrategyBet.price, StrategyBet.stake, StrategyBet.profit, StrategyBet.settled_at, StrategyBet.created_at)
        .join(Strategy, Strategy.id == StrategyBet.strategy_id)
        .where(StrategyBet.status.in_(["won", "lost"]), StrategyBet.stake > 0)
    )).all()
    frame = pd.DataFrame(rows, columns=["id", "strategy", "mode", "market", "p", "price", "stake", "profit",
                                        "settled_at", "created_at"])
    frame["profit"] = frame["profit"].fillna(0.0)
    frame["money"] = np.where(frame["mode"].isin(REAL_MODES), "real", "paper")
    frame["at"] = frame["settled_at"].fillna(frame["created_at"])
    return await _slips_at_close(session, frame)


async def _slips_at_close(session: AsyncSession, slips: pd.DataFrame) -> pd.DataFrame:
    """The slips with what each was worth at the closing prices (`at_close`): its legs' (price x closing chance)
    multiplied, minus 1; its legs are from different matches. Empty unless every leg has a closing price. `picks`
    names the slip's picks: strategies often make the same slip."""
    rows = (await session.execute(
        select(BetLeg.strategy_bet_id, BetLeg.match_id, BetLeg.market, BetLeg.selection, BetLeg.price)
        .where(any_of(BetLeg.strategy_bet_id, [int(i) for i in slips["id"]])))).all()
    legs = await _at_close(session, pd.DataFrame(rows, columns=["slip", "match_id", "market", "selection", "price"]))
    worth, picks = {}, {}
    for slip, part in legs.groupby("slip"):
        worth[slip] = float((1 + part["at_close"]).prod(skipna=False)) - 1
        picks[slip] = str(sorted(zip(part["match_id"], part["market"], part["selection"], strict=True), key=str))
    return slips.assign(at_close=np.array([worth.get(i, np.nan) for i in slips["id"]], dtype=float),
                        picks=[picks.get(i, str(i)) for i in slips["id"]])


async def _each_pick_once(session: AsyncSession, column: str, kind: Callable[[Any, dict[str, Any]], str | None]
                          ) -> pd.DataFrame:
    """The strategies' settled picks, one unit each, sorted into `column` by `kind` (None = left out), which gets the
    settled leg and the slip's own record of it. Each pick counts once: several strategies often bet the same one,
    and counting it for each would make a few results look like many."""
    rows = (await session.execute(
        select(BetLeg.match_id, BetLeg.market, BetLeg.selection, BetLeg.status, BetLeg.price, BetLeg.p_used,
               BetLeg.leg_index, StrategyBet.legs)
        .join(StrategyBet, StrategyBet.id == BetLeg.strategy_bet_id)
        .where(BetLeg.status.in_(["won", "lost"]), BetLeg.slip_status != "void", BetLeg.match_id.is_not(None),
               BetLeg.price.is_not(None), BetLeg.p_used.is_not(None)).order_by(BetLeg.id))).all()
    picks: dict[tuple, dict[str, Any]] = {}
    for r in rows:
        which = kind(r, r.legs[r.leg_index] if r.legs and r.leg_index < len(r.legs) else {})
        if which is not None:
            picks.setdefault((r.match_id, r.market, r.selection), {
                "match_id": r.match_id, "market": r.market, "selection": r.selection, column: which, "p": r.p_used,
                "price": r.price, "stake": 1.0, "profit": r.price - 1 if r.status == "won" else -1.0})
    return pd.DataFrame(list(picks.values()), columns=["match_id", "market", "selection", column, "p", "price",
                                                       "stake", "profit"])


async def _agreement(session: AsyncSession) -> pd.DataFrame:
    """The picks by whether every model agreed they were likely or one disputed them (more than
    strategies.simple.max_disagreement below). Slips may bet disputed picks too (real_max_disagreement,
    paper_max_disagreement); this shows whether skipping them would help."""
    limit = cfg("strategies.simple.max_disagreement")

    def views(r: Any, leg: dict[str, Any]) -> str | None:
        low = leg.get("models_low")  # None: a slip from before the models' views were kept
        return None if low is None else "agreed" if r.p_used - low <= limit else "disputed"

    return await _each_pick_once(session, "views", views)


async def _value_kinds(session: AsyncSession) -> pd.DataFrame:
    """The picks by the value they had at their price: "corrected" (after the pick correction), "own" (only by the
    model's own chance: the last step of the simple setup, engine.own_value_slip) or "none" (from before 2026-12-19,
    when no value was needed). Shows whether that last step costs money."""
    def value(r: Any, leg: dict[str, Any]) -> str | None:
        own = leg.get("p_raw")
        if own is None:
            return None
        return "corrected" if r.p_used * r.price >= 1 else "own" if own * r.price >= 1 else "none"

    return await _each_pick_once(session, "value", value)


async def _latest_backtest(session: AsyncSession) -> tuple[int | None, dict[str, Any] | None]:
    row = (await session.execute(
        select(TrainingRun.id, TrainingRun.results).where(TrainingRun.status == "finished")
        .order_by(TrainingRun.id.desc()).limit(1))).first()
    return (row[0], row[1]) if row else (None, None)


async def _at_close(session: AsyncSession, frame: pd.DataFrame) -> pd.DataFrame:
    """The bets with two columns from the last prices before kickoff (The Odds API; reference_prices.py), empty where a
    match has none: `clv`, how much better the price was than the closing one, and `at_close`, what the bet was worth
    then: its price x the closing chance with the bookmaker's margin removed, minus 1."""
    values = await closing_values(session, [(None if pd.isna(r.match_id) else int(r.match_id), r.market, r.selection,
                                             None if pd.isna(r.price) else float(r.price))
                                            for r in frame.itertuples()])
    return frame.assign(clv=np.array([v["clv"] for v in values], dtype=float),
                        at_close=np.array([v["clv_fair"] for v in values], dtype=float))


# --------------------------------------------------------------------------------------------- the report


def _week(stamps: pd.Series) -> pd.Series:
    """Monday of each date's week, as YYYY-MM-DD."""
    dates = pd.to_datetime(stamps, utc=True).dt.tz_localize(None).dt.normalize()
    return (dates - pd.to_timedelta(dates.dt.day_of_week, unit="D")).dt.strftime("%Y-%m-%d")


async def report(session: AsyncSession) -> dict[str, Any]:
    preds = await _predictions(session)
    primary = cfg("strategies.default_model")
    run_id, run_results = await _latest_backtest(session)
    expected = backtest_scores(run_results)
    if preds.empty:
        return {"primary": primary, "settled_matches": 0, "models": [], "backtest_run": run_id}

    results = outcomes(preds.drop_duplicates("match_id"))
    match_ids = sorted(int(m) for m in results["match_id"])
    market = market_losses(await load_prices(session, match_ids), results).set_index("match_id")
    detect_loss, detect_roi = cfg("performance.detect_logloss"), cfg("performance.detect_roi")

    bets = await _mock_bets(session)
    bets = bets.merge(preds[["id", "model", "match_id", "kickoff_at", "league"]], left_on="prediction_id",
                      right_on="id") if not bets.empty else bets.assign(model=None, match_id=None, kickoff_at=None,
                                                                         league=None)

    models = []
    # The table compares every model at once; the headline (the primary model) is one question, asked in advance.
    together = family(preds["model"].nunique())
    for model, group in preds.groupby("model"):
        losses = model_losses(group, results).set_index("match_id")
        entry: dict[str, Any] = {"model": model, "matches": int(len(losses)),
                                 "accuracy": _round(float(losses["hit"].mean())), "markets": {}}
        for m in MARKETS:
            live = spread(losses[m].to_numpy(), together["z"])
            row: dict[str, Any] = {"logloss": live["mean"], "low": live["low"], "high": live["high"], "n": live["n"]}
            back = (expected.get(model) or {}).get(m)
            row["backtest"] = _round(back)
            row["vs_backtest"] = against_backtest(live, back)
            if model == primary:
                row["vs_backtest_alone"] = against_backtest(spread(losses[m].to_numpy()), back)
            if m in PRICED_MARKETS:
                gap = compare(losses[m], market[m].reindex(losses.index), together["z"])
                row["vs_market"] = gap
                if model == primary:  # the headline's own, plain range
                    row["vs_market_alone"] = compare(losses[m], market[m].reindex(losses.index))
                    gap = row["vs_market_alone"]
                row["market_logloss"] = _round(float(market[m].reindex(losses.index).mean()))
                row["needed"] = needed(gap["sd"], detect_loss)
            entry["markets"][m] = row
        mine = bets[bets["model"] == model] if not bets.empty else bets
        entry["rules"] = {rule: bet_stats(part) for rule, part in mine.groupby("rule")} if not mine.empty else {}
        models.append(entry)
    models.sort(key=lambda e: (e["model"] != primary, e["markets"]["1x2"]["logloss"] or 0))

    out: dict[str, Any] = {
        "primary": primary, "backtest_run": run_id, "settled_matches": int(len(results)),
        "first_match": str(preds["kickoff_at"].min())[:10], "last_match": str(preds["kickoff_at"].max())[:10],
        "priced_matches": {m: int(market[m].notna().sum()) for m in PRICED_MARKETS},
        "detect": {"logloss": detect_loss, "roi": detect_roi}, "models": models, "models_family": together,
    }

    # The model the strategies use, in depth.
    mine = preds[preds["model"] == primary]
    if not mine.empty:
        out["calibration"] = model_calibration(mine, results)
        value = bets[(bets["model"] == primary) & (bets["rule"] == "value")].copy() if not bets.empty else bets
        if not value.empty:
            value["claimed_edge"] = value["p"] * value["price"] - 1
            value["edge_band"] = value["claimed_edge"].map(lambda v: band(v, cfg("performance.edge_bands")))
            value["price_band"] = value["price"].map(lambda v: band(v, cfg("bets.price_bands")))
            value = await _at_close(session, value)
            stats = bet_stats(value)
            stats["needed"] = needed((stats["roi"] or {}).get("sd"), detect_roi)
            clv = value["clv"].dropna()
            stats["beat_close"] = _round(float((clv > 0).mean())) if len(clv) else None
            out["value_bets"] = {"all": stats, **{by: breakdown(value, by) for by in
                                                    ("market", "league", "edge_band", "price_band")}}
        out["weekly"] = _weekly(mine, results, market, value if not bets.empty else pd.DataFrame())
        losses = model_losses(mine, results).set_index("match_id")
        out["leagues"] = []
        out["leagues_family"] = family(mine["league"].nunique())
        for league, part in mine.groupby("league"):
            ids = part["match_id"]
            gap = compare(losses["1x2"].reindex(ids), market["1x2"].reindex(ids), out["leagues_family"]["z"])
            enough = len(part) >= int(cfg("performance.min_group"))
            if not enough:
                gap["clear"] = False  # too few matches to read (see breakdown)
            out["leagues"].append({"league": league, "matches": int(len(part)),
                                   "logloss": _round(float(losses["1x2"].reindex(ids).mean())), "vs_market": gap,
                                   "enough": enough})
        out["leagues"].sort(key=lambda r: -r["matches"])

    # The strategies' slips, in paper and real money.
    slips = await _slips(session)
    out["slips"] = {kind: {"all": {**bet_stats(part),
                                   # the same slip of several strategies counts once, or a few would look like many
                                   "at_close": spread(part.drop_duplicates("picks")["at_close"])},
                           "strategies": breakdown(part, "strategy")}
                    for kind, part in slips.groupby("money")} if not slips.empty else {}
    picks = await _agreement(session)
    if not picks.empty:
        out["agreement"] = breakdown(await _at_close(session, picks), "views")
    picks = await _value_kinds(session)
    if not picks.empty:
        out["value_kinds"] = breakdown(await _at_close(session, picks), "value")
    out["verdict"] = verdict(out)
    return out


def _weekly(preds: pd.DataFrame, results: pd.DataFrame, market: pd.DataFrame, value: pd.DataFrame
            ) -> list[dict[str, Any]]:
    losses = model_losses(preds, results)
    losses["week"] = _week(preds.set_index("match_id").loc[losses["match_id"], "kickoff_at"].reset_index(drop=True))
    losses["market"] = market["1x2"].reindex(losses["match_id"]).to_numpy()
    rows = []
    for week, part in losses.groupby("week"):
        both = part["market"].notna()
        rows.append({"week": week, "matches": int(len(part)), "logloss": _round(float(part["1x2"].mean())),
                     "market_logloss": _round(float(part.loc[both, "market"].mean())) if both.any() else None,
                     "gap": _round(float((part.loc[both, "market"] - part.loc[both, "1x2"]).mean())) if both.any()
                     else None})
    by_week = {r["week"]: r for r in rows}
    if not value.empty:
        value = value.assign(week=_week(value["kickoff_at"]))
        for week, part in value.groupby("week"):
            row = by_week.setdefault(week, {"week": week, "matches": 0})
            row["value_bets"], row["value_profit"] = int(len(part)), round(float(part["profit"].sum()), 2)
    total = 0.0
    for row in sorted(by_week.values(), key=lambda r: r["week"]):
        total += row.get("value_profit", 0.0)
        row["value_cumulative"] = round(total, 2)
    return sorted(by_week.values(), key=lambda r: r["week"])


def verdict(report: dict[str, Any]) -> dict[str, Any]:
    """The headline answers for the model the strategies use, as states the page puts in words:
    better / worse / unclear (an interval that includes zero), plus how far the evidence is from telling."""
    model = next((m for m in report["models"] if m["model"] == report["primary"]), None)
    if model is None:
        return {}

    def state(iv: dict[str, Any] | None) -> str | None:
        if not iv or iv.get("low") is None:
            return None
        return "unclear" if not iv["clear"] else ("better" if iv["mean"] > 0 else "worse")

    out: dict[str, Any] = {"matches": model["matches"]}
    for m in PRICED_MARKETS:
        row = model["markets"][m]
        alone = row.get("vs_market_alone") or row.get("vs_market") or {}
        out[f"vs_market_{m}"] = {"state": state(alone), "gap": alone.get("mean"), "needed": row.get("needed"),
                                 "n": alone.get("n")}
    out["vs_backtest"] = {m: model["markets"][m].get("vs_backtest_alone", model["markets"][m]["vs_backtest"])
                          for m in MARKETS}
    value = (report.get("value_bets") or {}).get("all")
    if value and value.get("n"):
        out["value_roi"] = {"state": state(value["roi"]), "roi": value["roi"]["mean"], "low": value["roi"]["low"],
                            "high": value["roi"]["high"], "claimed": value["claimed_roi"], "n": value["n"],
                            "needed": value.get("needed")}
        worth = value["at_close"]
        out["at_close"] = {"state": state(worth), "mean": worth["mean"], "low": worth["low"], "high": worth["high"],
                           "n": worth["n"], "needed": needed(worth["sd"], report["detect"]["roi"]),
                           "beat_close": value.get("beat_close")}
    cal = (report.get("calibration") or {}).get("1x2") or {}
    out["calibration"] = {"error": cal.get("error"), "clear_bins": cal.get("clear_bins"), "bins": len(cal.get("bins") or [])}
    return out
