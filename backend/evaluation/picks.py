"""Selected-pick correction: how far to trust the model's chance on the picks we actually choose.

Why: strategies bet where the model's chance is furthest above the price. Wherever a model is too
optimistic, that shows up as "value" more often, so the picks we choose are over-confident on
average even when the model is well calibrated on all matches (selection bias, the winner's
curse). The forward test shows it: on 2026-12-03 every model's 1X2 favourites won more often than
predicted (the models are a little timid overall), but their value picks won less often than
predicted (e.g. blend: Over/Under value picks said 51%, won 33%).

What: from the real results of settled picks (forward-test value picks of every model, plus every
paper and real bet leg), a Bayesian logistic map per model and market:

    logit(p') = a + b * logit(p) + u[league] + v[market, selection]

fitted in three levels, each shrunk towards the one above: pooled over all models and markets
(shrunk towards "no change": a = 0, b = 1), per market, per model and market. League offsets u
(shrunk towards 0) show where picks do better or worse than predicted. Selection offsets v (shrunk towards 0, one per
market and selection, 2026-12-19) do the same per side of a market: on the back-test's value picks, draws were
over-claimed by about 3 points and home and away wins by about 6, so one map per market cut draws too far (held out
by season, the offsets lowered the neural net's 1X2 pick log loss by 0.0006 [0.0002, 0.0011]). Live picks (the
forward test, paper and real legs) count picks.live_weight times a back-test pick: the back-test's 31,000 picks were
drowning the live ones, and fitting on the back-test plus the earlier live picks scored the later live picks better
with live picks weighted 10x, on all three date splits tried (log loss 0.0014-0.0022 lower). With few results it stays
close to "no change" and moves as evidence comes in. A pick that several models chose counts once
in the pooled fits (one match, one result).

A market without back-test picks (both teams score: no old prices) rests on our own bet legs alone, so two rules hold
there since 2026-12-24. Only legs that were value picks teach the map: 107 of the 121 weren't (bet as the likeliest, before
the value rule); such legs win about as often as the model says, and had taught the map to raise that market's higher
chances. And each leg counts once: there is no back-test to outweigh, and ten times one result isn't ten results.
Elsewhere every leg still teaches: dropping those without value made the over/under picks that pass the value rule fewer,
not more honest.

Only the model's own chance goes in, never a price (README §5.0): the map is learned from real
results and changes betting decisions only (strategies, Value bets page). The models'
predictions, the forward test and training are untouched.

Model review ML 2: the map rests mainly on the walk-forward back-test's value picks (tens of thousands of finished
matches, chosen by the same value rule as the forward test at football-data.co.uk's prices) and is used only while
it is confirmed live: the map fitted on the back-test picks must beat the model's own chance on the later live picks
by picks.min_logloss_gain (`judge`). Every chance it sees is the model's own, before the pattern corrector and the
forward-test temperature (ML 12), so the three layers never stack on a betting decision.

Known limit (measured 2026-12-24, README): the map is about right on value picks as a whole, not on those that pass the
value rule after it (1X2: said 33.0%, won 28.5%). Fitting on the passing picks doesn't fix that: the rule then takes new
ones that are over-claimed again, because the chance never sees the price. Repeated until it settles, the map fails
`judge` on the live picks, which would switch the correction off.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import numpy as np
import pandas as pd
from scipy.optimize import minimize
from scipy.special import expit
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.settings import cfg
from backend.database.models import (
    AppSetting,
    BetLeg,
    Competition,
    ForwardPrediction,
    Match,
    MockBet,
    ModelRun,
    Prediction,
)

STATE_KEY = "pick_calibration"
COLUMNS = ["source", "model", "match_id", "market", "selection", "p", "price", "won", "league", "date"]


def logit(p: np.ndarray | float) -> np.ndarray:
    low, high = cfg("picks.p_clip")
    q = np.clip(np.asarray(p, dtype=float), low, high)
    return np.log(q / (1 - q))


# ----------------------------------------------------------------------------- fitting

def fit_map(z: np.ndarray, y: np.ndarray, w: np.ndarray, *, a0: float = 0.0, b0: float = 1.0,
            sd_a: float, sd_b: float, offset: np.ndarray | None = None,
            groups: np.ndarray | None = None, sd_group: float | None = None) -> tuple[float, float, np.ndarray]:
    """Maximum a-posteriori weighted logistic regression y ~ a + b*z (+ offset) (+ u[group]),
    with priors a ~ N(a0, sd_a), b ~ N(b0, sd_b), u ~ N(0, sd_group). Returns (a, b, u)."""
    k = int(groups.max()) + 1 if groups is not None and len(groups) else 0
    off = np.zeros(len(z)) if offset is None else offset

    def objective(theta: np.ndarray) -> tuple[float, np.ndarray]:
        a, b, u = theta[0], theta[1], theta[2:]
        eta = a + b * z + off + (u[groups] if k else 0.0)
        nll = -np.sum(w * (y * eta - np.logaddexp(0.0, eta)))
        resid = w * (expit(eta) - y)
        value = nll + (a - a0) ** 2 / (2 * sd_a ** 2) + (b - b0) ** 2 / (2 * sd_b ** 2)
        grad = [resid.sum() + (a - a0) / sd_a ** 2, (resid * z).sum() + (b - b0) / sd_b ** 2]
        if k:
            value += float(np.sum(u ** 2)) / (2 * sd_group ** 2)
            grad_u = np.bincount(groups, weights=resid, minlength=k) + u / sd_group ** 2
            return float(value), np.concatenate([grad, grad_u])
        return float(value), np.array(grad)

    start = np.concatenate([[a0, b0], np.zeros(k)])
    result = minimize(objective, start, jac=True, method="L-BFGS-B")
    return float(result.x[0]), float(result.x[1]), result.x[2:]


def _pick_key(frame: pd.DataFrame) -> pd.Series:
    return frame["match_id"].astype(str) + "|" + frame["market"] + "|" + frame["selection"]


def fit_all(frame: pd.DataFrame) -> dict[str, Any]:
    """The three-level map (pooled -> market -> model and market) plus league offsets."""
    c = cfg("picks")
    z, y = logit(frame["p"].to_numpy()), frame["won"].to_numpy(dtype=float)
    key = _pick_key(frame)
    # One unit per distinct pick; a live pick (forward test, paper and real legs: prices and season as we bet them now)
    # counts picks.live_weight times a back-test pick, in the markets that have back-test picks to outweigh.
    live = (frame["source"] != "backtest").to_numpy() if "source" in frame else np.zeros(len(frame), dtype=bool)
    outweighs = live & frame["market"].isin(set(frame.loc[~live, "market"])).to_numpy()
    boost = np.where(outweighs, float(c["live_weight"]), 1.0)
    unit = (1.0 / key.map(key.value_counts())).to_numpy(dtype=float)
    w = unit * boost
    leagues = frame["league"].fillna("?").astype(str)
    names = sorted(leagues.unique())
    groups = leagues.map({name: i for i, name in enumerate(names)}).to_numpy()
    a, b, u = fit_map(z, y, w, sd_a=c["prior_sd_intercept"], sd_b=c["prior_sd_slope"],
                      groups=groups, sd_group=c["league_sd"])
    offset = u[groups]
    selections = frame["selection"].fillna("?").astype(str).to_numpy()
    markets: dict[str, dict[str, Any]] = {}
    for market, idx in frame.groupby("market").indices.items():
        sel_names = sorted(set(selections[idx]))
        sel_groups = np.array([sel_names.index(s) for s in selections[idx]])
        am, bm, v = fit_map(z[idx], y[idx], w[idx], a0=a, b0=b, sd_a=c["child_sd_intercept"],
                            sd_b=c["child_sd_slope"], offset=offset[idx], groups=sel_groups,
                            sd_group=c["selection_sd"])
        offset[idx] = offset[idx] + v[sel_groups]  # the model-level maps keep the selection offsets fixed
        markets[str(market)] = {"a": round(am, 4), "b": round(bm, 4), "n": round(float(unit[idx].sum()), 1),
                                "selections": {name: {"v": round(float(v[i]), 4),
                                                      "n": int((sel_groups == i).sum())}
                                               for i, name in enumerate(sel_names)}}
    models: dict[str, dict[str, dict[str, float]]] = {}
    for (model, market), idx in frame.groupby(["model", "market"]).indices.items():
        parent = markets[str(market)]
        am, bm, _ = fit_map(z[idx], y[idx], boost[idx], a0=parent["a"], b0=parent["b"],
                            sd_a=c["child_sd_intercept"], sd_b=c["child_sd_slope"], offset=offset[idx])
        models.setdefault(str(model), {})[str(market)] = {"a": round(am, 4), "b": round(bm, 4), "n": int(len(idx))}
    counts = leagues.groupby(leagues).size()
    unique = int(key.nunique())
    return {"pooled": {"a": round(a, 4), "b": round(b, 4), "n": unique},
            "leagues": {name: {"u": round(float(u[i]), 4), "n": int(counts[name])} for i, name in enumerate(names)},
            "markets": markets, "models": models, "n_picks": int(len(frame)), "n_unique": unique,
            "active": bool(c["enabled"]) and unique >= c["min_picks"]}


def _params(state: dict[str, Any], model: str | None, market: str | None) -> dict[str, float]:
    return ((state.get("models") or {}).get(model or "", {}).get(market or "")
            or (state.get("markets") or {}).get(market or "") or state["pooled"])


def selection_offset(state: dict[str, Any], market: str | None, selection: str | None) -> float:
    """The learned offset of one side of a market (0 when unknown, or for a map fitted before offsets existed)."""
    found = ((state.get("markets") or {}).get(market or "") or {}).get("selections") or {}
    return float((found.get(selection or "?") or {}).get("v", 0.0))


def corrected(state: dict[str, Any] | None, model: str | None, market: str | None, league: str | None,
              p: float, selection: str | None = None) -> float:
    """The chance to bet with: the model's p through the learned map (unchanged until active)."""
    if not state or not state.get("active") or p is None:
        return p
    params = _params(state, model, market)
    u = ((state.get("leagues") or {}).get(league or "?") or {}).get("u", 0.0)
    v = selection_offset(state, market, selection)
    return float(expit(params["a"] + params["b"] * float(logit(p)) + u + v))


def apply_frame(state: dict[str, Any], frame: pd.DataFrame) -> np.ndarray:
    return np.array([corrected(state, r.model, r.market, r.league, r.p, r.selection) for r in frame.itertuples()])


# ----------------------------------------------------------------------------- honest check

def _logloss(p: np.ndarray, y: np.ndarray) -> float:
    low, high = cfg("picks.p_clip")
    q = np.clip(p, low, high)
    return float(-np.mean(y * np.log(q) + (1 - y) * np.log(1 - q)))


def _scores(frame: pd.DataFrame, cv: np.ndarray) -> dict[str, Any]:
    y, p = frame["won"].to_numpy(dtype=float), frame["p"].to_numpy(dtype=float)
    priced = frame["price"].notna().to_numpy()
    price = frame["price"].to_numpy(dtype=float)
    unit = np.where(y == 1, price - 1, -1.0)
    kept = priced & (cv * np.nan_to_num(price) - 1 >= cfg("forward.value_min_edge"))
    return {"n": int(len(frame)), "hit_rate": round(float(y.mean()), 4), "mean_p": round(float(p.mean()), 4),
            "mean_p_corrected": round(float(cv.mean()), 4),
            "logloss_raw": round(_logloss(p, y), 5), "logloss_corrected": round(_logloss(cv, y), 5),
            "brier_raw": round(float(np.mean((p - y) ** 2)), 5), "brier_corrected": round(float(np.mean((cv - y) ** 2)), 5),
            "priced": int(priced.sum()), "profit_raw": round(float(unit[priced].sum()), 2),
            "kept": int(kept.sum()), "profit_kept": round(float(unit[kept].sum()), 2)}


def cross_validate(frame: pd.DataFrame) -> np.ndarray:
    """Each pick scored by a map fitted only on earlier matches (code review L11: random folds let later results
    help score earlier picks). Matches, in date order, are split into cfg picks.cv_folds blocks; each block is scored
    by a map fitted on the blocks before it. The first block has nothing earlier and keeps the model's own chance."""
    folds = cfg("picks.cv_folds")
    first_seen = frame.groupby("match_id")["date"].min().sort_values(kind="stable")
    block = {m: i * folds // len(first_seen) for i, m in enumerate(first_seen.index)}
    fold = frame["match_id"].map(block).to_numpy()
    out = frame["p"].to_numpy(dtype=float).copy()
    for k in range(1, folds):
        test, train = fold == k, fold < k
        if not test.any() or not train.any():
            continue
        state = {**fit_all(frame[train]), "active": True}
        out[test] = apply_frame(state, frame[test])
    return out


def evaluate(frame: pd.DataFrame) -> dict[str, Any]:
    """Cross-validated: log loss / Brier of the picks before and after the correction, and what the
    value picks the correction would still keep (corrected chance x price - 1 >= the forward test's
    value threshold) earned, as 1-unit singles, versus all of them."""
    cv = cross_validate(frame)
    by_model = {str(model): _scores(frame.iloc[idx], cv[idx]) for model, idx in frame.groupby("model").indices.items()}
    by_market = {str(market): _scores(frame.iloc[idx], cv[idx]) for market, idx in frame.groupby("market").indices.items()}
    return {"overall": _scores(frame, cv), "models": by_model, "markets": by_market}


def judge(backtest: pd.DataFrame, live: pd.DataFrame) -> dict[str, Any]:
    """Is the correction worth using? Fitted only on the back-test's picks (all earlier than the live ones) and scored
    on the live picks, it must lower their log loss by picks.min_logloss_gain. Without back-test picks, the
    time-ordered check on the live picks alone decides. Too few live picks: not yet."""
    c = cfg("picks")
    out: dict[str, Any] = {"n_live": int(len(live)), "n_backtest": int(len(backtest)), "passed": False}
    unique = int(_pick_key(live).nunique()) if not live.empty else 0
    if unique < c["min_picks"]:
        out["why"] = f"{unique} settled live picks; {c['min_picks']} needed to confirm the correction"
        return out
    earlier = backtest[backtest["date"] < live["date"].min()] if not backtest.empty else backtest
    out["n_backtest"] = int(len(earlier))
    if not earlier.empty:  # only back-test picks from before the first live pick: the live results stay unseen
        fixed = apply_frame({**fit_all(earlier), "active": True}, live)
        out["method"] = "fitted on the back-test's value picks, scored on the later live picks"
    else:
        fixed = cross_validate(live)
        out["method"] = "time-ordered check on the live picks"
    y, raw = live["won"].to_numpy(dtype=float), live["p"].to_numpy(dtype=float)
    out["logloss_raw"], out["logloss_corrected"] = round(_logloss(raw, y), 5), round(_logloss(fixed, y), 5)
    out["gain"] = round(out["logloss_raw"] - out["logloss_corrected"], 5)
    out["passed"] = out["gain"] >= c["min_logloss_gain"]
    out["why"] = (f"lowers the live picks' log loss by {out['gain']:.4f}" if out["passed"] else
                  f"doesn't help the live picks enough ({out['gain']:+.4f}; {c['min_logloss_gain']} needed)")
    return out


# ----------------------------------------------------------------------------- data + state

def _won(market: str, selection: str, home: int, away: int) -> int:
    if market == "1x2":
        return int({"home": home > away, "draw": home == away, "away": home < away}[selection])
    total = home + away
    return int(total > cfg("picks.goal_line") if selection == "over" else total < cfg("picks.goal_line"))


async def backtest_runs(session: AsyncSession) -> dict[str, int]:
    """The stored back-test run of each model in picks.backtest_models (empty: the strategies' default model). A training
    run replaces it, so a new id means the model's chances changed."""
    models = cfg("picks.backtest_models") or [cfg("strategies.default_model")]
    newest = dict((await session.execute(select(ModelRun.model, func.max(ModelRun.id)).where(
        ModelRun.model.in_(models), ModelRun.kind == "backtest").group_by(ModelRun.model))).all())
    return {model: int(newest[model]) for model in models if model in newest}


async def load_backtest_picks(session: AsyncSession) -> pd.DataFrame:
    """The value picks of the latest walk-forward back-test of each model in picks.backtest_models (empty: the
    strategies' default model): the forward test's value rule (forward.mock_picks) at football-data.co.uk's prices,
    with the model's own out-of-sample chance and the result."""
    from backend.evaluation.metrics import load_prices
    from backend.forward import mock_picks

    rows: list[dict[str, Any]] = []
    for model, run_id in (await backtest_runs(session)).items():
        found = (await session.execute(
            select(Prediction.match_id, Prediction.p_home, Prediction.p_draw, Prediction.p_away, Prediction.p_over25,
                   Match.home_goals, Match.away_goals, Match.match_date, Competition.code)
            .join(Match, Match.id == Prediction.match_id)
            .join(Competition, Competition.id == Match.competition_id)
            .where(Prediction.run_id == run_id, Match.status == "finished", Match.home_goals.is_not(None),
                   Match.away_goals.is_not(None), Prediction.p_home.is_not(None)))).all()
        if not found:
            continue
        table = await load_prices(session, [int(r[0]) for r in found])
        by_match = {int(r["match_id"]): {k: v for k, v in r.items() if k != "match_id" and pd.notna(v)}
                    for r in table.to_dict("records")} if "match_id" in table else {}
        for match_id, home, draw, away, over, hg, ag, day, league in found:
            chances = {"p_home": home, "p_draw": draw, "p_away": away, "p_over25": over}
            for pick in mock_picks(chances, by_match.get(int(match_id), {})):
                if pick["rule"] != "value":
                    continue
                rows.append({"source": "backtest", "model": model, "match_id": int(match_id),
                             "market": pick["market"], "selection": pick["selection"], "p": float(pick["p_model"]),
                             "price": pick["price"], "won": _won(pick["market"], pick["selection"], hg, ag),
                             "league": league, "date": day})
    return pd.DataFrame(rows, columns=COLUMNS)


def own_chance(raw: dict[str, Any], market: str, selection: str, p: float) -> float:
    """The model's own chance for a forward-test pick: before the pattern corrector (model review ML 12) and the
    temperature (code review L9), as the back-test's chances are."""
    base = raw.get("pattern_raw") or {}
    column = {"1x2": f"p_{selection}", "ou25": "p_over25", "btts": "p_btts"}.get(market)
    value = base.get(column) if base else (raw.get(column) if market == "1x2" else None)
    if value is None:
        return p
    flipped = (market == "ou25" and selection == "under") or (market == "btts" and selection == "no")
    return 1 - float(value) if flipped else float(value)


async def load_picks(session: AsyncSession, backtested: Collection[str] = ()) -> pd.DataFrame:
    """Settled picks: forward-test value picks and the bet legs the models chose (one row per
    model, match, market and selection; a real or paper bet leg wins over the forward test's copy).
    `backtested`: the markets with back-test picks. In any other market the map rests on our own legs alone, so there a
    leg counts only if it was a value pick, by the forward test's and the back-test's own rule."""
    sources = set(cfg("picks.sources"))
    rows: list[dict[str, Any]] = []
    if "forward" in sources:
        for model, match_id, market, selection, p, raw, price, status, league, day in (await session.execute(
                select(ForwardPrediction.model, ForwardPrediction.match_id, MockBet.market, MockBet.selection,
                       MockBet.p_model, ForwardPrediction.raw, MockBet.price, MockBet.status, Competition.code,
                       Match.match_date)
                .join(ForwardPrediction, ForwardPrediction.id == MockBet.prediction_id)
                .join(Match, Match.id == ForwardPrediction.match_id)
                .join(Competition, Competition.id == Match.competition_id)
                .where(MockBet.rule == "value", MockBet.status.in_(["won", "lost"])))).all():
            p = own_chance(raw or {}, market, selection, p)
            rows.append({"source": "forward", "model": model, "match_id": match_id, "market": market,
                         "selection": selection, "p": p, "price": price, "won": int(status == "won"),
                         "league": league, "date": day})
    if "bets" in sources:
        for model, match_id, market, selection, p, price, status, league, day in (await session.execute(
                select(BetLeg.model, BetLeg.match_id, BetLeg.market, BetLeg.selection,
                       func.coalesce(BetLeg.p_untempered, BetLeg.p_model),  # before the temperature (L9)
                       BetLeg.price, BetLeg.status, BetLeg.league, Match.match_date)
                .join(Match, Match.id == BetLeg.match_id)
                .where(BetLeg.status.in_(["won", "lost"]), BetLeg.p_model.is_not(None),
                       BetLeg.model.is_not(None), BetLeg.market.is_not(None)))).all():
            if market not in backtested and (not price or p * price - 1 < cfg("forward.value_min_edge")):
                continue
            rows.append({"source": "bets", "model": model, "match_id": match_id, "market": market,
                         "selection": selection, "p": p, "price": price, "won": int(status == "won"),
                         "league": league, "date": day})
    frame = pd.DataFrame(rows, columns=COLUMNS)
    if frame.empty:
        return frame
    frame["rank"] = (frame["source"] != "bets").astype(int)
    frame = (frame.sort_values("rank").drop_duplicates(["model", "match_id", "market", "selection"])
             .drop(columns="rank").sort_values(["date", "match_id"]).reset_index(drop=True))
    return frame


async def load_state(session: AsyncSession) -> dict[str, Any]:
    row = await session.get(AppSetting, STATE_KEY)
    return dict(row.value) if row and isinstance(row.value, dict) else {}


def _signature(frame: pd.DataFrame) -> str:
    return f"{len(frame)}:{int(frame['won'].sum())}:{int(frame['match_id'].sum())}" if not frame.empty else "0"


# New with every start of the app: new code may read or fit the picks differently, so each start refits once.
_START = uuid4().hex


async def _basis(session: AsyncSession) -> dict[str, Any]:
    """What the map rests on besides the live picks, without reading the back-test's picks (the slow part)."""
    rules = {name: sorted(cfg(name).items()) for name in ("picks", "forward")}
    return {"runs": await backtest_runs(session) if cfg("picks.fit_on_backtest") else {},
            "settings": repr(rules), "start": _START}


async def outdated(session: AsyncSession) -> bool:
    """Do strategies use a map fitted on a back-test that a later training run has replaced?"""
    state = await load_state(session)
    if not (state.get("active") and cfg("picks.apply_to_strategies") and cfg("picks.fit_on_backtest")):
        return False
    basis = state.get("signature")
    return (basis.get("runs") if isinstance(basis, dict) else None) != await backtest_runs(session)


SOURCE_NAMES = {"forward": "forward-test value picks", "bets": "bet legs"}


def judge_by_source(backtest: pd.DataFrame, live: pd.DataFrame) -> dict[str, dict[str, Any]]:
    """The same check on each kind of live pick alone (shown, never used to switch the correction). Found 2026-12-22:
    the correction helps value picks a lot (they are over-claimed: the winner's curse) but made the legs picked as
    the likeliest slightly worse (their raw chances were about right), so it is the right tool for value-rule slips."""
    out: dict[str, dict[str, Any]] = {}
    for source, name in SOURCE_NAMES.items():
        part = live[live["source"] == source] if not live.empty else live
        if not part.empty:
            check = judge(backtest, part)
            out[source] = {"name": name, "n": check["n_live"], "gain": check.get("gain"),
                           "logloss_raw": check.get("logloss_raw"), "logloss_corrected": check.get("logloss_corrected")}
    return out


async def refresh(session: AsyncSession, force: bool = False) -> dict[str, Any]:
    """Refit the map (and its cross-validated check) when something it rests on changed: a settled pick, the back-test
    (every training run replaces it), a setting, or the app was started. Finding out is cheap, so strategies ask right
    before they bet (strategies/engine.py, fresh_correction)."""
    import asyncio

    current = await load_state(session)
    basis = await _basis(session)  # read before the picks: a back-test replaced meanwhile shows at the next check
    if not force and current.get("signature") == {
            **basis, "live": _signature(await load_picks(session, current.get("backtested") or ()))}:
        return {"picks": "unchanged", "n_unique": current.get("n_unique", 0)}
    backtest = await load_backtest_picks(session) if cfg("picks.fit_on_backtest") else pd.DataFrame(columns=COLUMNS)
    backtested = sorted(set(backtest["market"]))
    live = await load_picks(session, backtested)
    if not live.empty:  # a match the live picks hold counts once, as its live pick
        backtest = backtest[~backtest["match_id"].isin(live["match_id"])]
    frame = pd.concat([f for f in (backtest, live) if not f.empty] or [live], ignore_index=True)
    if frame.empty:
        state: dict[str, Any] = {"active": False, "n_picks": 0, "n_unique": 0, "pooled": {"a": 0.0, "b": 1.0, "n": 0},
                                 "leagues": {}, "markets": {}, "models": {}}
    else:
        state = await asyncio.to_thread(fit_all, frame)
        state["cv"] = await asyncio.to_thread(evaluate, live) if not live.empty \
            and live["match_id"].nunique() >= cfg("picks.cv_folds") else None
        state["sources"] = {str(k): int(v) for k, v in frame["source"].value_counts().items()}
    # Used only while confirmed on the live picks (model review ML 2); the map itself rests on every pick.
    state["check"] = await asyncio.to_thread(judge, backtest, live)
    state["check_by_source"] = await asyncio.to_thread(judge_by_source, backtest, live)
    state["active"] = bool(cfg("picks.enabled")) and state["check"]["passed"]
    state.update(signature={**basis, "live": _signature(live)}, fitted_at=datetime.now(UTC).isoformat(),
                 backtested=backtested)
    statement = insert(AppSetting).values(key=STATE_KEY, value=state)
    await session.execute(statement.on_conflict_do_update(index_elements=["key"], set_={"value": statement.excluded.value}))
    return {"picks": "refitted", "n_unique": state["n_unique"], "active": state["active"]}


async def corrector(session: AsyncSession) -> Callable[..., float]:
    """A function (model, market, league, p, p_untempered=None, selection=None) -> the chance to bet with. Identity when switched
    off. The map is fitted on the model's own chances before the forward-test temperature, so it is applied to that
    same chance when given (code review L9: applied to a tempered chance, value picks were shrunk twice)."""
    state = await load_state(session) if cfg("picks.apply_to_strategies") else {}

    def fix(model: str | None, market: str | None, league: str | None, p: float,
            p_untempered: float | None = None, selection: str | None = None) -> float:
        if not state or not state.get("active") or p is None:
            return p
        return corrected(state, model, market, league, p if p_untempered is None else p_untempered, selection)

    return fix


async def evidence(session: AsyncSession) -> dict[str, Any]:
    """What the results say at this moment (saved with every training run, shown on the Results page):
    legs decided per status, forward-test matches settled, and the correction's cross-validated score."""

    legs = {str(s): int(n) for s, n in (await session.execute(
        select(BetLeg.status, func.count()).group_by(BetLeg.status))).all()}
    forward = int((await session.execute(select(func.count(func.distinct(ForwardPrediction.match_id))).where(
        ForwardPrediction.settled_at.is_not(None)))).scalar_one())
    state = await load_state(session)
    overall = ((state.get("cv") or {}).get("overall")) or {}
    return {"legs": legs, "forward_matches_settled": forward, "picks": state.get("n_unique", 0),
            "correction_active": bool(state.get("active")), "pooled": state.get("pooled"),
            "correction_check": state.get("check"),
            "picks_logloss_raw": overall.get("logloss_raw"), "picks_logloss_corrected": overall.get("logloss_corrected")}
