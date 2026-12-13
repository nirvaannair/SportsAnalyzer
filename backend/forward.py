"""Forward test: mock bets on every upcoming match, inside the app only (never sent to Stake).

1. snapshot()  — copies each model's live prediction for every upcoming match into
                 forward_predictions; it keeps updating until kickoff, then it is LOCKED.
                 Mock bets (pretend, 1 unit, no money) are placed from it:
                   * favourite: the outcome the model thinks most likely;
                   * value: any 1X2 / Over-Under pick where p × price − 1 ≥ forward.value_min_edge
                     (price = the pre-match price, used only as the payout).
2. settle()    — once the real result is in: log loss, right/wrong, mock bet profit.
3. calibrate() — learns from the misses: per model, a temperature T fitted on the older settled forward
                 predictions (p ∝ p_raw^(1/T)). T > 1 means the model was over-confident and
                 gets softened, T < 1 means it was too timid. Applied to live predictions once a
                 model has enough settled matches (forward.calibration_min_matches) and T lowered the
                 log loss on the newest ones, which it wasn't fitted on (code review M9).
Everything here learns from real results only; prices are payouts, never inputs (README §5.0).
"""

from __future__ import annotations

from datetime import UTC, datetime, time
from typing import Any

import numpy as np
import pandas as pd
from scipy.optimize import minimize_scalar
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.settings import cfg
from backend.database.models import (
    AppSetting,
    ForwardPrediction,
    Match,
    MockBet,
    ModelRun,
    Prediction,
)

CALIBRATION_KEY = "forward_calibration"
OUTCOMES = ("home", "draw", "away")
# Model review ML 5 ("it adjusts 1X2 only"): the goal markets get a temperature of their own, judged by the same rules,
# so a model's 1X2 and goal chances are corrected alike. Stored per model under "markets"; 1X2 stays at the top level.
GOAL_MARKETS = {"ou25": "p_over25", "btts": "p_btts"}


# ---------------------------------------------------------------------------------------------
# Calibration (learning from forward-test misses)
# ---------------------------------------------------------------------------------------------

def apply_temperature(probs: np.ndarray, temperature: float) -> np.ndarray:
    """Rows of probabilities -> softened (T>1) or sharpened (T<1), still summing to 1."""
    scaled = np.power(np.clip(probs, 1e-12, 1), 1.0 / temperature)
    return scaled / scaled.sum(axis=1, keepdims=True)


def fit_temperature(probs: np.ndarray, outcome: np.ndarray) -> float:
    low, high = cfg("forward.temperature_bounds")

    def loss(t: float) -> float:
        p = apply_temperature(probs, t)
        return float(-np.mean(np.log(np.clip(p[np.arange(len(outcome)), outcome], 1e-12, 1))))

    return float(minimize_scalar(loss, bounds=(low, high), method="bounded").x)


async def calibrations(session: AsyncSession) -> dict[str, dict[str, Any]]:
    row = await session.get(AppSetting, CALIBRATION_KEY)
    return dict(row.value) if row and isinstance(row.value, dict) else {}


async def active_temperature(session: AsyncSession, model: str, market: str = "1x2") -> float:
    entry = (await calibrations(session)).get(model) or {}
    if market != "1x2":
        entry = (entry.get("markets") or {}).get(market) or {}
    return float(entry["temperature"]) if entry and entry.get("active") else 1.0


def temper_binary(p: float | None, temperature: float | None) -> float | None:
    """A yes/no chance through `temperature` (the two-outcome case of apply_temperature)."""
    if p is None or not temperature or temperature == 1.0:
        return p
    return float(apply_temperature(np.array([[p, 1 - p]], dtype=float), temperature)[0, 0])


def untemper_binary(p: float | None, temperature: float | None) -> float | None:
    """The model's own yes/no chance before `temperature` was applied."""
    return temper_binary(p, 1.0 / temperature if temperature else None)


def temperature_interval(probs: np.ndarray, outcome: np.ndarray) -> tuple[float, float]:
    """Bootstrap interval of the fitted T (forward.temperature_bootstrap resamples; the coverage of
    evaluation.interval_z). A fixed generator, so the same matches give the same interval."""
    from scipy.stats import norm

    rng = np.random.default_rng(cfg("training.seed"))
    n = len(outcome)
    fits = [fit_temperature(probs[idx], outcome[idx])
            for idx in (rng.integers(0, n, n) for _ in range(int(cfg("forward.temperature_bootstrap"))))]
    tail = 1 - float(norm.cdf(cfg("evaluation.interval_z")))
    return float(np.quantile(fits, tail)), float(np.quantile(fits, 1 - tail))


def judge_temperature(probs: np.ndarray, outcome: np.ndarray) -> dict[str, Any]:
    """Fit T on the older settled matches, test it on the newest forward.calibration_test_share (code review M9):
    `logloss_before`/`after` are on the test part only, never on the matches T was fitted on.

    Model review ML 5: at 165 matches T was 1.30 with an interval of [0.84, 1.80]. So the fitted T is pulled towards
    1 in proportion to the evidence (weight n / (n + forward.temperature_prior_matches), as the other correctors are
    shrunk), and it is switched on only with enough matches, a lower held-out log loss AND a bootstrap interval of
    the fitted T that excludes 1."""
    n = len(outcome)
    cut = int(n * (1 - cfg("forward.calibration_test_share")))
    if cut < 2 or cut >= n:
        return {"temperature": 1.0, "n": n, "n_test": 0, "logloss_before": None, "logloss_after": None,
                "active": False}
    fitted = fit_temperature(probs[:cut], outcome[:cut])
    low, high = temperature_interval(probs[:cut], outcome[:cut])
    t = 1 + (fitted - 1) * cut / (cut + cfg("forward.temperature_prior_matches"))
    test, truth = probs[cut:], outcome[cut:]
    before = float(-np.mean(np.log(np.clip(test[np.arange(len(truth)), truth], 1e-12, 1))))
    after_p = apply_temperature(test, t)
    after = float(-np.mean(np.log(after_p[np.arange(len(truth)), truth])))
    clear = low > 1 or high < 1
    return {"temperature": round(t, 4), "fitted": round(fitted, 4), "interval": [round(low, 4), round(high, 4)],
            "n": n, "n_test": int(len(truth)), "logloss_before": round(before, 5), "logloss_after": round(after, 5),
            "active": n >= cfg("forward.calibration_min_matches") and after < before and clear}


async def calibrate(session: AsyncSession) -> dict[str, dict[str, Any]]:
    """Fit a temperature per model on its settled forward predictions (raw probabilities), oldest first: 1X2 at the
    top level, each goal market under "markets" (model review ML 5)."""
    from backend.database.models import Match

    rows = (await session.execute(
        select(ForwardPrediction.model, ForwardPrediction.raw, ForwardPrediction.outcome, ForwardPrediction.p_over25,
               ForwardPrediction.p_btts, Match.home_goals, Match.away_goals)
        .join(Match, Match.id == ForwardPrediction.match_id)
        .where(ForwardPrediction.settled_at.is_not(None))
        .order_by(ForwardPrediction.kickoff_at.asc().nulls_first(), ForwardPrediction.match_id)
    )).all()
    line = cfg("picks.goal_line")
    by_model: dict[str, list[tuple[list[float], int]]] = {}
    goals: dict[str, dict[str, list[tuple[list[float], int]]]] = {}
    for model, raw, outcome, p_over25, p_btts, hg, ag in rows:
        if raw and outcome in OUTCOMES:
            by_model.setdefault(model, []).append(([raw["p_home"], raw["p_draw"], raw["p_away"]], OUTCOMES.index(outcome)))
        if hg is None or ag is None:
            continue
        # The model's own goal chances: stored in raw since goal temperatures exist; before that nothing was tempered.
        stored = {"p_over25": p_over25, "p_btts": p_btts}
        happened = {"ou25": hg + ag > line, "btts": hg > 0 and ag > 0}
        for market, col in GOAL_MARKETS.items():
            p = (raw or {}).get(col, stored[col])
            if p is not None:  # outcome index 0 = yes (over / both score), 1 = no
                goals.setdefault(model, {}).setdefault(market, []).append(([p, 1 - p], 0 if happened[market] else 1))
    result: dict[str, dict[str, Any]] = {}
    now = datetime.now(UTC).isoformat()
    for model in set(by_model) | set(goals):
        items = by_model.get(model, [])
        entry = (judge_temperature(np.array([p for p, _ in items]), np.array([o for _, o in items])) if items
                 else judge_temperature(np.empty((0, 3)), np.empty(0, dtype=int)))
        entry["markets"] = {m: judge_temperature(np.array([p for p, _ in g]), np.array([o for _, o in g]))
                            for m, g in (goals.get(model) or {}).items()}
        result[model] = {**entry, "fitted_at": now}
    statement = insert(AppSetting).values(key=CALIBRATION_KEY, value=result)
    await session.execute(statement.on_conflict_do_update(index_elements=["key"], set_={"value": statement.excluded.value}))
    return result


def untemper_1x2(p_home: float, p_draw: float, p_away: float, temperature: float | None) -> tuple[float, float, float]:
    """The model's own 1X2 chances before `temperature` was applied (the inverse of apply_temperature)."""
    if not temperature or temperature == 1.0:
        return p_home, p_draw, p_away
    raw = apply_temperature(np.array([[p_home, p_draw, p_away]], dtype=float), 1.0 / temperature)[0]
    return float(raw[0]), float(raw[1]), float(raw[2])


def run_temperature(params: dict[str, Any] | None, market: str = "1x2") -> float:
    """The temperature a live run's chances in `market` were stored with (1.0 for runs from before it was recorded,
    when no temperature had ever been switched on)."""
    if market != "1x2":
        return float(((params or {}).get("temperatures") or {}).get(market) or 1.0)
    return float((params or {}).get("temperature") or 1.0)


def untemper_goals(pred: Any, params: dict[str, Any] | None) -> dict[str, float | None]:
    """p_over25 / p_btts as the model gave them, before the run's goal-market temperatures."""
    return {col: untemper_binary(getattr(pred, col), run_temperature(params, market))
            for market, col in GOAL_MARKETS.items()}


async def calibrate_predictions(session: AsyncSession, model: str, preds: pd.DataFrame) -> pd.DataFrame:
    """Apply the model's learned temperatures to its live probabilities: 1X2, and each goal market with its own
    (no-op until active)."""
    if preds.empty:
        return preds
    preds = preds.copy()
    t = await active_temperature(session, model)
    if t != 1.0:
        cols = ["p_home", "p_draw", "p_away"]
        preds[cols] = apply_temperature(preds[cols].to_numpy(dtype=float), t)
    for market, col in GOAL_MARKETS.items():
        tm = await active_temperature(session, model, market)
        if tm != 1.0 and col in preds.columns:
            preds[col] = [temper_binary(None if pd.isna(p) else float(p), tm) for p in preds[col]]
    return preds


# ---------------------------------------------------------------------------------------------
# Snapshot + mock bets
# ---------------------------------------------------------------------------------------------

def _kickoff(match: Match) -> datetime:
    if match.kickoff_at:
        return match.kickoff_at if match.kickoff_at.tzinfo else match.kickoff_at.replace(tzinfo=UTC)
    return datetime.combine(match.match_date, time.min, tzinfo=UTC)


def mock_picks(p: dict[str, float | None], prices: dict[str, float]) -> list[dict[str, Any]]:
    """The pretend bets for one prediction: the favourite, plus value picks at the available prices."""
    stake = cfg("forward.mock_stake")
    probs = {"1x2": {s: p[f"p_{s}"] for s in OUTCOMES}}
    if p.get("p_over25") is not None:
        probs["ou25"] = {"over": p["p_over25"], "under": 1 - p["p_over25"]}
    favourite = max(OUTCOMES, key=lambda s: probs["1x2"][s])
    picks = [{"rule": "favourite", "market": "1x2", "selection": favourite, "p_model": probs["1x2"][favourite],
              "price": prices.get(f"1x2_{favourite}"), "stake": stake}]
    for market, selections in probs.items():
        for selection, prob in selections.items():
            price = prices.get(f"{market}_{selection}")
            if price and prob * price - 1 >= cfg("forward.value_min_edge"):
                picks.append({"rule": "value", "market": market, "selection": selection, "p_model": prob,
                              "price": price, "stake": stake})
    return picks


async def stake_prices(session: AsyncSession, match_ids: list[int]) -> dict[int, dict[str, float]]:
    """Latest Stake prices for our matches (1X2 and Over/Under 2.5), from the helper's captures."""
    from backend.database.models import StakeFixture, StakeOutcome
    from backend.execution.stake_parse import MARKET_1X2, MARKET_TOTAL

    rows = (await session.execute(
        select(StakeFixture.match_id, StakeOutcome.market_code, StakeOutcome.specifiers, StakeOutcome.selection,
               StakeOutcome.price)
        .join(StakeOutcome, StakeOutcome.stake_fixture_id == StakeFixture.id)
        .where(StakeFixture.match_id.in_(match_ids or [0]), StakeOutcome.price.is_not(None))
        .order_by(StakeOutcome.seen_at)
    )).all()
    out: dict[int, dict[str, float]] = {}
    for match_id, market, specifiers, selection, price in rows:
        if market == MARKET_1X2 and selection in OUTCOMES:
            out.setdefault(match_id, {})[f"1x2_{selection}"] = float(price)
        elif market == MARKET_TOTAL and specifiers == "total=2.5" and selection in ("over", "under"):
            out.setdefault(match_id, {})[f"ou25_{selection}"] = float(price)
    return out


async def snapshot(session: AsyncSession, now: datetime | None = None) -> dict[str, int]:
    """Record/refresh forward predictions for upcoming matches; lock those that have kicked off."""
    from backend.evaluation.metrics import load_prices

    now = now or datetime.now(UTC)
    wanted = set(cfg("forward.models"))
    from backend.patterns import live_record

    corrected = await live_record(session)  # the pattern corrector's input (the model's own chances), per match
    rows = (await session.execute(
        select(ModelRun.model, ModelRun.params, Prediction, Match)
        .join(ModelRun, ModelRun.id == Prediction.run_id)
        .join(Match, Match.id == Prediction.match_id)
        .where(ModelRun.kind == "live", Match.status == "scheduled")
    )).all()
    match_ids = list({m.id for *_, m in rows})
    existing = {(f.match_id, f.model): f for f in (await session.execute(
        select(ForwardPrediction).where(ForwardPrediction.match_id.in_(match_ids or [0]))
    )).scalars().all()}
    open_ids = [f.id for f in existing.values() if not f.locked]
    old_picks: dict[int, set[tuple]] = {}
    for bet in (await session.execute(select(MockBet).where(MockBet.prediction_id.in_(open_ids or [0])))).scalars():
        old_picks.setdefault(bet.prediction_id, set()).add(_pick_key(bet.__dict__))
    prices_frame = await load_prices(session, match_ids)
    prices = {int(r["match_id"]): {k: float(v) for k, v in r.items() if k != "match_id" and pd.notna(v)}
              for r in prices_frame.to_dict("records")} if not prices_frame.empty else {}
    for match_id, stake in (await stake_prices(session, match_ids)).items():
        prices[match_id] = {**prices.get(match_id, {}), **stake}  # Stake's own price first: it's what we'd get
    recorded = locked = unchanged = 0
    changed: list[tuple[ForwardPrediction, list[dict[str, Any]]]] = []
    for model, params, pred, match in rows:
        if wanted and model not in wanted:
            continue
        kickoff = _kickoff(match)
        current = existing.get((match.id, model))
        if current and current.locked:
            continue
        if kickoff <= now:  # kicked off: freeze what we had
            if current:
                current.locked = True
                locked += 1
            continue
        # "raw" = the model's own chances: undo the temperature this run was stored with (code review L9).
        t = run_temperature(params)
        raw = untemper_1x2(pred.p_home, pred.p_draw, pred.p_away, t)
        values = {"p_home": pred.p_home, "p_draw": pred.p_draw, "p_away": pred.p_away,
                  "p_over25": pred.p_over25, "p_btts": pred.p_btts, "kickoff_at": kickoff,
                  "raw": {"p_home": raw[0], "p_draw": raw[1], "p_away": raw[2], "temperature": t,
                          **untemper_goals(pred, params),
                          "temperatures": {m: run_temperature(params, m) for m in GOAL_MARKETS}}}
        before = (corrected.get("matches") or {}).get(str(match.id)) if model == corrected.get("model") else None
        if before and corrected.get("adopted"):
            values["raw"]["pattern_raw"] = before["raw"]  # what the model said before the pattern corrector
        picks = mock_picks(values, prices.get(match.id, {}))
        # Only what changed is written (code review L11: every prediction and its mock bets used to be rewritten in
        # every cycle, about 7,000 database round trips).
        if current and all(getattr(current, k) == v for k, v in values.items()) \
                and old_picks.get(current.id, set()) == {_pick_key(p) for p in picks}:
            unchanged += 1
            continue
        if current:
            for k, v in values.items():
                setattr(current, k, v)
            current.updated_at = now
        else:
            current = ForwardPrediction(match_id=match.id, model=model, first_seen_at=now, updated_at=now, **values)
            session.add(current)
        changed.append((current, picks))
        recorded += 1
    await session.flush()  # new rows get their ids, all in one go
    if changed:
        await session.execute(delete(MockBet).where(MockBet.prediction_id.in_([fp.id for fp, _ in changed])))
        new = [{**pk, "prediction_id": fp.id, "status": "open"} for fp, picks in changed for pk in picks]
        for start in range(0, len(new), cfg("forward.insert_batch")):
            await session.execute(insert(MockBet).values(new[start:start + cfg("forward.insert_batch")]))
    return {"recorded": recorded, "locked": locked, "unchanged": unchanged}


def _pick_key(pick: dict[str, Any]) -> tuple:
    """What makes one mock bet: its rule, pick, chance and price (rounded, so float noise isn't a change)."""
    digits = cfg("forward.compare_digits")
    price = pick.get("price")
    return (pick["rule"], pick["market"], pick["selection"], round(float(pick["p_model"]), digits),
            None if price is None else round(float(price), digits), float(pick["stake"]))


async def settle(session: AsyncSession) -> int:
    """Score locked forward predictions whose real result is in; settle their mock bets. A void match (cancelled,
    or no result long after kick-off: backend/settlement.py, code review L3) settles as "void": its mock bets are
    void and it is left out of the log loss and the temperature fit."""
    from backend.database.models import Competition
    from backend.settlement import void_reason

    now = datetime.now(UTC)
    rows = (await session.execute(
        select(ForwardPrediction, Match, Competition.code).join(Match, Match.id == ForwardPrediction.match_id)
        .join(Competition, Competition.id == Match.competition_id)
        .where(ForwardPrediction.settled_at.is_(None),
               ((Match.status == "finished") & Match.home_goals.is_not(None) & Match.away_goals.is_not(None))
               | (ForwardPrediction.kickoff_at <= now) | (Match.status == "void"))
    )).all()
    settled = 0
    for fp, match, code in rows:
        if match.status != "finished" or match.home_goals is None or match.away_goals is None:
            if void_reason(match, code, now) is None:
                continue
            fp.locked, fp.outcome, fp.settled_at = True, "void", now
            for bet in (await session.execute(select(MockBet).where(MockBet.prediction_id == fp.id))).scalars():
                bet.status, bet.profit = "void", None if bet.price is None else 0.0
            settled += 1
            continue
        settled += 1
        hg, ag = match.home_goals, match.away_goals
        outcome = "home" if hg > ag else "draw" if hg == ag else "away"
        p = {"home": fp.p_home, "draw": fp.p_draw, "away": fp.p_away}
        fp.locked, fp.outcome, fp.settled_at = True, outcome, now
        fp.logloss_1x2 = float(-np.log(max(p[outcome], 1e-12)))
        fp.correct_1x2 = max(p, key=p.get) == outcome
        won = {("1x2", outcome), ("ou25", "over" if hg + ag > 2.5 else "under")}
        for bet in (await session.execute(select(MockBet).where(MockBet.prediction_id == fp.id))).scalars():
            bet.status = "won" if (bet.market, bet.selection) in won else "lost"
            bet.profit = None if bet.price is None else (bet.stake * (bet.price - 1) if bet.status == "won" else -bet.stake)
    return settled


async def cycle(session: AsyncSession) -> dict[str, Any]:
    """One automation step: snapshot upcoming, settle finished, re-learn calibration."""
    report = await snapshot(session)
    report["settled"] = await settle(session)
    if report["settled"]:
        fitted = await calibrate(session)
        report["calibrated"] = {m: v["temperature"] for m, v in fitted.items() if v["active"]}
        report["calibrated_goals"] = {f"{m} {g}": e["temperature"] for m, v in fitted.items()
                                      for g, e in (v.get("markets") or {}).items() if e["active"]}
    return report
