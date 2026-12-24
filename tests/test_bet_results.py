"""Every leg's own result (bet_legs), Stake reconciliation, the Results summary, the Settled-bets
list, and the selected-pick correction the strategies bet with (backend/evaluation/picks.py)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import select

from backend.bet_results import (
    decide,
    slip_money,
    stake_leg_result,
    stake_legs,
    stake_market,
    stake_slip_result,
    sync,
)
from backend.core.settings import cfg
from backend.database.models import (
    AppSetting,
    BetLeg,
    Competition,
    Match,
    Season,
    StakeBet,
    StakeFixture,
    StakeOperation,
    StakeOrder,
    StakeOutcome,
    Strategy,
    StrategyBet,
    Team,
    TrainingRun,
)
from backend.evaluation import picks
from backend.evaluation.bet_summary import band, group_stats
from backend.evaluation.bet_summary import summary as results_summary
from backend.execution.stake_requests import is_settled_list

# ----------------------------------------------------------------------------- Stake's words


def test_stake_market_codes() -> None:
    assert stake_market("1", None) == "1x2"
    assert stake_market("29", "") == "btts"
    assert stake_market("18", "total=2.5") == "ou25"
    assert stake_market("18", "total=3.5") is None  # a line we don't model
    assert stake_market("16", "hcp=-1") is None and stake_market(None, None) is None


def test_stake_leg_words() -> None:
    assert stake_leg_result("Won") == "won" and stake_leg_result("lost") == "lost"
    assert stake_leg_result("voided") == "void" and stake_leg_result("refund") == "void"
    assert stake_leg_result("pending") is None and stake_leg_result(None) is None


def test_stake_slip_result_from_payout() -> None:
    assert stake_slip_result("active", 1.0, 0.0) is None  # still open
    assert stake_slip_result("settled", 1.0, 0.0) == "lost"
    assert stake_slip_result("settled", 1.0, 4.2) == "won"
    assert stake_slip_result("settled", 1.0, 1.0) == "void"  # every leg void: the stake comes back
    assert stake_slip_result("cashout", 1.0, 0.6) == "cashout"
    assert stake_slip_result("cancelled", 1.0, 1.0) == "void"


def test_stake_legs_by_leg_and_outcome_id() -> None:
    raw = {"outcomes": [{"id": "leg-1", "status": "lost", "odds": 2.1,
                         "outcome": {"id": "out-1", "name": "Hull"}, "fixture": {"name": "Hull - Leeds"}},
                        {"id": "leg-2", "status": "pending", "outcome": {"id": "out-2", "name": "Over 2.5"}},
                        "junk"]}
    legs = stake_legs(raw)
    assert legs["leg-1"] is legs["out-1"]
    assert legs["out-1"] == {"status": "lost", "result": "lost", "odds": 2.1, "fixture": "Hull - Leeds",
                             "selection": "Hull"}
    assert legs["out-2"]["result"] is None
    assert stake_legs({}) == {}


def test_decide_prefers_stake_and_flags_disagreement() -> None:
    assert decide(None, None) == ("open", False)
    assert decide("lost", None) == ("lost", False)  # paper, or Stake not settled yet
    assert decide(None, "won") == ("won", False)  # Stake settled before our score arrived
    assert decide("won", "lost") == ("lost", True)  # Stake pays: its result counts, flagged
    assert decide("lost", "void") == ("void", False)  # a void leg is not a disagreement


def test_slip_money() -> None:
    assert slip_money("void", 1.0, 1.0) == ("void", 0.0)
    assert slip_money("lost", 1.0, 0.0) == ("lost", -1.0)
    assert slip_money("won", 1.0, 3.45) == ("won", 2.45)
    assert slip_money("cashout", 1.0, 1.3) == ("won", 0.3)
    assert slip_money("cashout", 1.0, 0.4) == ("lost", -0.6)


def test_is_settled_list() -> None:
    words = cfg("stake.settled_list_words")
    assert is_settled_list({"limit": 50, "status": ["settled", "cashout"]}, words)
    assert is_settled_list({"filter": {"statuses": "Settled"}}, words)
    assert not is_settled_list({"limit": 50, "status": ["active"]}, words)
    assert not is_settled_list({"limit": 50}, words) and not is_settled_list(None, words)


# ----------------------------------------------------------------------------- summary maths


def test_band_labels() -> None:
    edges = [1.0, 1.5, 2.0, 3.0]
    assert band(1.2, edges) == "1–1.5" and band(2.0, edges) == "2–3"
    assert band(4.0, edges) == "3+" and band(0.5, edges) == "<1"
    assert band(None, edges) is None and band(float("nan"), edges) is None


def test_group_stats() -> None:
    frame = pd.DataFrame({"model": ["a", "a", "a", "a", "b"], "won": [1, 0, 0, 0, 1],
                          "p": [0.5, 0.5, 0.5, 0.5, 0.4], "price": [2.0, 2.0, 2.0, None, 3.0]})
    rows = {r["key"]: r for r in group_stats(frame, "model")}
    a = rows["a"]
    assert (a["n"], a["won"], a["hit_rate"], a["mean_p"], a["expected"]) == (4, 1, 0.25, 0.5, 2.0)
    assert a["gap"] == -0.25 and a["z"] == -1.0  # (1 - 2) / sqrt(4 * 0.25)
    assert a["unit_profit"] == -1.0 and a["roi"] == round(-1 / 3, 4)  # three priced legs: +1, -1, -1
    assert rows["b"]["unit_profit"] == 2.0
    assert list(rows) == ["a", "b"]  # biggest group first


# ----------------------------------------------------------------------------- the correction


def _overconfident_picks(n_matches: int = 300, seed: int = 1) -> pd.DataFrame:
    """Value picks whose model says ~50% but which win ~30% (the winner's curse), two models."""
    rng = np.random.default_rng(seed)
    rows = []
    for m in range(n_matches):
        p = float(rng.uniform(0.35, 0.65))
        truth = 1 / (1 + np.exp(-(np.log(p / (1 - p)) - 0.85)))
        won = int(rng.random() < truth)
        for model in ("blend", "xgb"):
            rows.append({"source": "forward", "model": model, "match_id": m, "market": "ou25" if m % 2 else "1x2",
                         "selection": "over" if m % 2 else "home", "p": p, "price": 2.3, "won": won,
                         "league": "ENG1" if m % 3 else "ITA1", "date": None})
    return pd.DataFrame(rows, columns=picks.COLUMNS)


def test_logit_is_clipped() -> None:
    low, high = cfg("picks.p_clip")
    assert np.isfinite(picks.logit(0.0)) and np.isfinite(picks.logit(1.0))
    assert picks.logit(0.0) == pytest.approx(np.log(low / (1 - low)))
    assert picks.logit(0.5) == pytest.approx(0.0)


def test_little_evidence_stays_near_no_change() -> None:
    z, y, w = picks.logit(np.array([0.5, 0.6])), np.array([0.0, 1.0]), np.ones(2)
    a, b, _ = picks.fit_map(z, y, w, sd_a=cfg("picks.prior_sd_intercept"), sd_b=cfg("picks.prior_sd_slope"))
    assert abs(a) < 0.3 and abs(b - 1) < 0.3


def test_learns_overconfidence_and_lowers_the_chance() -> None:
    frame = _overconfident_picks()
    state = picks.fit_all(frame)
    assert state["n_picks"] == len(frame) and state["n_unique"] == frame["match_id"].nunique()
    assert state["active"] is True
    assert state["pooled"]["a"] < -0.4  # chances pulled down
    assert set(state["markets"]) == {"1x2", "ou25"} and set(state["models"]) == {"blend", "xgb"}
    assert set(state["leagues"]) == {"ENG1", "ITA1"}
    p = picks.corrected(state, "blend", "ou25", "ENG1", 0.5)
    assert 0.25 < p < 0.45
    # A model or market without its own fit falls back to the market, then to the pooled map.
    assert picks.corrected(state, "elo", "ou25", "ENG1", 0.5) != 0.5
    assert picks.corrected(state, "elo", "btts", None, 0.5) < 0.5


def test_duplicate_picks_count_once_in_the_pooled_fit() -> None:
    frame = _overconfident_picks()
    once = picks.fit_all(frame[frame["model"] == "blend"])
    twice = picks.fit_all(frame)
    assert once["pooled"]["a"] == pytest.approx(twice["pooled"]["a"], abs=1e-3)


def test_inactive_or_too_few_picks_change_nothing(settings_override) -> None:
    state = picks.fit_all(_overconfident_picks(n_matches=300))
    assert picks.corrected({**state, "active": False}, "blend", "1x2", "ENG1", 0.5) == 0.5
    assert picks.corrected(None, "blend", "1x2", "ENG1", 0.42) == 0.42
    settings_override({"picks": {"min_picks": 10_000}})
    assert picks.fit_all(_overconfident_picks(n_matches=50))["active"] is False


def test_prices_never_enter_the_fit() -> None:
    """README §5.0: only the model's chance and the result; prices are payouts only."""
    frame = _overconfident_picks(n_matches=120)
    other = frame.assign(price=np.linspace(1.2, 9.0, len(frame)))
    assert picks.fit_all(frame) == picks.fit_all(other)


def test_cross_validated_check_shows_the_gain() -> None:
    result = picks.evaluate(_overconfident_picks())
    overall = result["overall"]
    assert overall["logloss_corrected"] < overall["logloss_raw"]
    assert overall["brier_corrected"] < overall["brier_raw"]
    assert abs(overall["mean_p_corrected"] - overall["hit_rate"]) < abs(overall["mean_p"] - overall["hit_rate"])
    assert set(result["models"]) == {"blend", "xgb"} and set(result["markets"]) == {"1x2", "ou25"}
    assert overall["kept"] < overall["priced"]  # the corrected chance drops most of these "value" picks


# ----------------------------------------------------------------------------- database


async def _setup(session) -> dict:
    comp = Competition(code="BRS1", name="Bet Results League", country="Testland", tier=1)
    session.add(comp)
    await session.flush()
    season = Season(competition_id=comp.id, start_year=2026, label="2026/27")
    teams = [Team(name=n, country="Testland") for n in ("Hull", "Leeds", "Cottbus", "Aue")]
    session.add_all([season, *teams])
    await session.flush()
    kickoff = datetime.now(UTC) - timedelta(hours=4)
    m1 = Match(competition_id=comp.id, season_id=season.id, match_date=kickoff.date(), kickoff_at=kickoff,
               home_team_id=teams[0].id, away_team_id=teams[1].id, status="finished", home_goals=0, away_goals=2)
    m2 = Match(competition_id=comp.id, season_id=season.id, match_date=kickoff.date(), kickoff_at=kickoff,
               home_team_id=teams[2].id, away_team_id=teams[3].id, status="scheduled")
    strategy = Strategy(name="Results test", kind="value", bankroll_start=100.0, model="blend")
    session.add_all([m1, m2, strategy])
    await session.flush()
    return {"m1": m1, "m2": m2, "strategy": strategy}


def _multi(s: dict, mode: str, **extra) -> StrategyBet:
    legs = [{"match_id": s["m1"].id, "market": "1x2", "selection": "home", "p": 0.4, "p_raw": 0.55, "price": 2.5,
             "price_source": "stake", "outcome_id": "out-hull"},
            {"match_id": s["m2"].id, "market": "ou25", "selection": "over", "p": 0.5, "p_raw": 0.6, "price": 2.0,
             "price_source": "stake", "outcome_id": "out-over"}]
    return StrategyBet(strategy_id=s["strategy"].id, match_id=s["m1"].id, market="multi", selection="2 legs",
                       mode=mode, p_model=0.2, price=5.0, price_source="stake", edge=0.1, stake=1.0,
                       status="open", legs=legs, **extra)


async def _legs(session, **where) -> list[BetLeg]:
    query = select(BetLeg).order_by(BetLeg.leg_index)
    for key, value in where.items():
        query = query.where(getattr(BetLeg, key) == value)
    return list((await session.execute(query)).scalars())


async def test_paper_multi_legs_decided_from_scores(db_session) -> None:
    s = await _setup(db_session)
    bet = _multi(s, "paper")
    db_session.add(bet)
    await db_session.flush()
    report = await sync(db_session)
    assert report["legs_created"] == 2 and report["legs_lost"] == 1
    hull, over = await _legs(db_session, strategy_bet_id=bet.id)
    assert (hull.status, hull.our_result, hull.stake_result) == ("lost", "lost", None)
    assert (hull.home_goals, hull.away_goals) == (0, 2) and hull.decided_at is not None
    assert hull.label == "Hull v Leeds · Hull to win" and hull.league == "BRS1"
    assert (hull.p_model, hull.p_used, hull.model, hull.legs_total) == (0.55, 0.4, "blend", 2)
    assert over.status == "open" and over.decided_at is None
    # Running again changes nothing and creates nothing.
    assert await sync(db_session) == {}
    # The second match finishes 3-1: the Over leg wins.
    s["m2"].status, s["m2"].home_goals, s["m2"].away_goals = "finished", 3, 1
    await db_session.flush()
    assert (await sync(db_session)).get("legs_won") == 1
    assert (await _legs(db_session, strategy_bet_id=bet.id))[1].status == "won"


async def test_real_multi_reconciled_with_stake(db_session) -> None:
    s = await _setup(db_session)
    order = StakeOrder(source="strategy:Results test", kind="multi", outcome_ids=["out-hull", "out-over"],
                       outcome_id="out-hull", description="2-leg multi", amount=1.0, currency="inr",
                       status="placed", stake_bet_id="sb-1", price_at_creation=5.0)
    db_session.add(order)
    await db_session.flush()
    bet = _multi(s, "auto", stake_order_id=order.id)
    db_session.add(bet)
    # Stake: Hull leg WON (our score says lost: a disagreement), Over still pending, slip lost.
    db_session.add(StakeBet(id="sb-1", status="settled", amount=1.0, payout=0.0, raw={"outcomes": [
        {"id": "l1", "status": "won", "odds": 2.5, "outcome": {"id": "out-hull"}, "fixture": {"name": "Hull - Leeds"}},
        {"id": "l2", "status": "pending", "odds": 2.0, "outcome": {"id": "out-over"}}]}))
    await db_session.flush()
    report = await sync(db_session)
    assert report["legs_mismatch"] == 1 and report["slips_settled_by_stake"] == 1
    hull, over = await _legs(db_session, strategy_bet_id=bet.id)
    assert (hull.status, hull.our_result, hull.stake_result, hull.mismatch) == ("won", "lost", "won", True)
    assert hull.stake_bet_id == "sb-1" and hull.stake_order_id == order.id
    assert over.status == "open" and over.stake_status == "pending"
    assert (bet.status, bet.profit, bet.stake_result, bet.stake_payout) == ("lost", -1.0, "lost", 0.0)
    assert hull.slip_status == "lost" and over.slip_status == "lost"


async def test_stake_corrects_a_slip_we_settled_differently(db_session) -> None:
    s = await _setup(db_session)
    order = StakeOrder(source="strategy:Results test", kind="bet", outcome_id="out-hull", description="Hull",
                       amount=1.0, currency="inr", status="placed", stake_bet_id="sb-2", price_at_creation=2.5)
    db_session.add(order)
    await db_session.flush()
    bet = StrategyBet(strategy_id=s["strategy"].id, match_id=s["m1"].id, market="1x2", selection="home",
                      mode="approve", p_model=0.5, price=2.5, price_source="stake", edge=0.25, stake=1.0,
                      status="lost", profit=-1.0, stake_order_id=order.id)
    db_session.add(bet)
    db_session.add(StakeBet(id="sb-2", status="settled", amount=1.0, payout=2.5, raw={"outcomes": [
        {"id": "l1", "status": "won", "outcome": {"id": "out-hull"}}]}))
    await db_session.flush()
    report = await sync(db_session)
    assert report["slips_corrected"] == 1 and report["slips_mismatch"] == 1
    assert (bet.status, bet.profit, bet.mismatch) == ("won", 1.5, True)
    (leg,) = await _legs(db_session, strategy_bet_id=bet.id)  # an old single: one leg from the bet itself
    assert (leg.outcome_id, leg.status, leg.mismatch, leg.legs_total) == ("out-hull", "won", True, 1)


async def test_manual_test_bet_gets_legs_from_stake(db_session) -> None:
    db_session.add(StakeFixture(id="fx-9", name="Aarhus - Odense"))
    db_session.add(StakeOutcome(outcome_id="out-ah", name="Aarhus -1", stake_fixture_id="fx-9",
                                fixture_name="Aarhus - Odense", market_code="16", specifiers="hcp=-1"))
    order = StakeOrder(source="manual_test", kind="bet", outcome_id="out-ah", description="Aarhus -1",
                       amount=1.0, currency="inr", status="placed", stake_bet_id="sb-3", price_at_creation=1.9)
    db_session.add(order)
    db_session.add(StakeBet(id="sb-3", status="settled", amount=1.0, payout=0.0, raw={"outcomes": [
        {"id": "l1", "status": "lost", "outcome": {"id": "out-ah", "name": "Aarhus -1"},
         "fixture": {"name": "Aarhus - Odense"}}]}))
    await db_session.flush()
    await sync(db_session)
    (leg,) = await _legs(db_session, stake_order_id=order.id)
    assert (leg.mode, leg.market, leg.status, leg.stake_result) == ("manual", None, "lost", "lost")
    assert leg.label == "Aarhus - Odense · Aarhus -1" and leg.price == 1.9 and leg.slip_status == "lost"


async def test_results_summary_groups_and_slips(db_session) -> None:
    s = await _setup(db_session)
    bet = _multi(s, "paper")
    db_session.add(bet)
    await db_session.flush()
    await sync(db_session)
    out = await results_summary(db_session, "bets")
    assert out["totals"]["decided"] == 1 and out["totals"]["lost"] == 1 and out["totals"]["open"] == 1
    assert out["groups"]["model"][0]["key"] == "blend" and out["groups"]["model"][0]["mean_p"] == 0.55
    assert out["groups"]["strategy"][0]["key"] == "Results test"
    assert {r["money"] for r in out["slips"] if r["strategy"] == "Results test"} == {"paper"}
    assert (await results_summary(db_session, "real"))["totals"]["decided"] == 0


async def test_settled_list_moves_out_of_the_active_slot(db_session, monkeypatch) -> None:
    from backend.api import routes_stake

    db_session.add_all([
        StakeOperation(operation_name="FetchSettledBets", kind="query", query="q1",
                       sample_variables={"limit": 10, "status": ["settled", "cashout"]}),
        StakeOperation(operation_name=cfg("stake.active_list_operation"), kind="query", query="q2",
                       sample_variables={"limit": 10}),
        AppSetting(key="stake_bet_list_op", value="FetchSettledBets"),
    ])
    await db_session.flush()
    active, settled = await routes_stake.bet_list_ops(db_session)
    assert active.operation_name == cfg("stake.active_list_operation")
    assert settled.operation_name == "FetchSettledBets"
    assert (await db_session.get(AppSetting, "stake_settled_list_op")).value == "FetchSettledBets"
    assert await routes_stake._settled_list_due(db_session)  # never read yet
    db_session.add(AppSetting(key="stake_settled_list_at", value=datetime.now(UTC).isoformat()))
    await db_session.flush()
    assert not await routes_stake._settled_list_due(db_session)


async def test_strategies_bet_with_the_corrected_chance(db_session, monkeypatch) -> None:
    from backend.strategies import engine

    s = await _setup(db_session)
    monkeypatch.setattr(engine, "upcoming_predictions", _fake_predictions(s["m2"].id))
    monkeypatch.setattr(engine, "stake_prices", _async({}))
    monkeypatch.setattr(engine, "market_prices", _async({(s["m2"].id, "ou25", "over"): 2.0}))
    strategy = s["strategy"]
    strategy.markets, strategy.leagues, strategy.bet_style = ["ou25"], [], "single"
    strategy.min_edge, strategy.min_price, strategy.max_price, strategy.min_prob, strategy.max_prob = 0.05, 1.3, 6, 0, 1
    raw = await engine.gather_candidates(db_session, strategy, real=False)
    (c,) = raw["candidates"]  # 0.6 x 2.0 = +20% value on the raw chance
    assert c.p == c.p_raw == 0.6
    state = {**picks.fit_all(_overconfident_picks()), "active": True}
    db_session.add(AppSetting(key=picks.STATE_KEY, value=state))
    await db_session.flush()
    assert (await engine.gather_candidates(db_session, strategy, real=False))["candidates"] == []
    assert picks.corrected(state, "blend", "ou25", "BRS1", 0.6) * 2.0 - 1 < 0.05


def _leg(match: Match, market: str, selection: str, p: float, price: float, status: str = "lost") -> BetLeg:
    return BetLeg(match_id=match.id, market=market, selection=selection, p_model=p, price=price, status=status,
                  slip_status=status, model="ml_ensemble", league="BRS1", mode="paper", leg_index=0, legs_total=1,
                  label=f"{market} {selection}")


async def test_only_value_legs_teach_a_market_without_a_backtest(db_session) -> None:
    """Both teams score has no back-test picks, so its correction rests on our own legs. Legs bet as the likeliest, without
    value, say nothing about value picks (2026-12-24)."""
    s = await _setup(db_session)
    db_session.add_all([_leg(s["m1"], "btts", "yes", 0.60, 1.65),   # -1%: bet as the likeliest
                        _leg(s["m1"], "btts", "no", 0.50, 1.90),    # -5% ...
                        _leg(s["m1"], "btts", "no", 0.50, 2.30),    # ... and the same pick again at +15%
                        _leg(s["m1"], "ou25", "over", 0.60, 1.60)])  # -4%, where the back-test leads
    await db_session.flush()
    frame = await picks.load_picks(db_session, ["1x2", "ou25"])
    assert sorted(zip(frame["market"], frame["selection"], frame["price"], strict=True)) == [
        ("btts", "no", 2.3), ("ou25", "over", 1.6)]
    assert list((await picks.load_picks(db_session))["market"]) == ["btts"]  # no back-test at all: value picks only


async def test_legs_without_value_never_turn_a_pick_into_value(db_session, monkeypatch) -> None:
    """What happened on 2026-12-22: legs bet as the likeliest had taught the map to raise a 60% both-teams-score chance to
    61%, so a pick at 1.65 (-1% by the model) went on a real slip as value."""
    s = await _setup(db_session)
    m1 = s["m1"]
    matches = [Match(competition_id=m1.competition_id, season_id=m1.season_id, home_team_id=m1.home_team_id,
                     away_team_id=m1.away_team_id, match_date=m1.match_date - timedelta(days=i + 1), status="finished",
                     home_goals=1, away_goals=1) for i in range(68)]
    db_session.add_all(matches)
    await db_session.flush()
    likeliest = [_leg(m, "btts", "yes", 0.60, 1.65, "won" if i % 4 else "lost") for i, m in enumerate(matches[:60])]
    value = [_leg(m, "btts", "yes", 0.60, 1.80, "won" if i % 2 else "lost") for i, m in enumerate(matches[60:])]
    in_a_tested_market = [_leg(matches[0], "ou25", "over", 0.60, 1.60)]  # no value either, but the back-test leads there
    db_session.add_all(likeliest + value + in_a_tested_market)
    await db_session.flush()
    backtest = _overconfident_picks(n_matches=2000).assign(source="backtest", date=date(2020, 1, 1),
                                                           match_id=lambda d: d["match_id"] + 10**6)
    monkeypatch.setattr(picks, "load_backtest_picks", _async(backtest))
    await picks.refresh(db_session, force=True)
    state = await picks.load_state(db_session)
    assert state["backtested"] == ["1x2", "ou25"] and state["sources"]["bets"] == len(value) + 1
    chance = picks.corrected({**state, "active": True}, "ml_ensemble", "btts", "BRS1", 0.60, "yes")
    assert chance < 0.60 and chance * 1.65 - 1 < cfg("strategies.simple.min_leg_value")
    shown = await results_summary(db_session, "picks")  # Results page: "Everything the correction learns from"
    assert shown["totals"]["decided"] == len(value) + 1


def _fake_predictions(match_id: int):
    async def fake(session, model):
        return [{"match_id": match_id, "league": "BRS1", "p": {("ou25", "over"): 0.6}}]
    return fake


def _async(value):
    async def fake(*args, **kwargs):
        return value
    return fake


async def test_retrain_starts_early_once_enough_new_results(db_session, monkeypatch, settings_override) -> None:
    from backend import automation, training

    class Factory:
        def __call__(self):
            return self

        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *exc):
            return False

    db_session.add(TrainingRun(models=["xgb"], status="finished", finished_at=datetime.now(UTC) - timedelta(days=1)))
    await db_session.flush()
    monkeypatch.setattr(automation, "AsyncSessionFactory", Factory())
    monkeypatch.setattr(training, "create_run", lambda models: 99)
    monkeypatch.setattr(training, "launch", lambda run_id: None)
    settings_override({"training": {"retrain_every_days": 7, "retrain_after_new_results": 200}})
    monkeypatch.setattr(automation, "finished_since", _async(12))
    assert (await automation.retrain_cycle())["retrain"].startswith("next after")
    monkeypatch.setattr(automation, "finished_since", _async(250))
    assert "started training run #99" in (await automation.retrain_cycle())["retrain"]


async def test_retrain_starts_once_the_api_football_backfill_is_in(db_session, monkeypatch, settings_override) -> None:
    from backend import automation, training
    from backend.database.models import CollectorTask

    class Factory:
        def __call__(self):
            return self

        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *exc):
            return False

    db_session.add(TrainingRun(models=["xgb"], status="finished", finished_at=datetime.now(UTC) - timedelta(days=1)))
    now = datetime.now(UTC)
    details = [CollectorTask(provider="api_football", kind="fixture_details", endpoint="fixtures",
                             params={"ids": str(i)}, label="d", priority=50, status="done", done_at=now)
               for i in range(3)]
    waiting = CollectorTask(provider="api_football", kind="fixture_details", endpoint="fixtures",
                            params={"ids": "x"}, label="d", priority=150, status="pending")
    db_session.add_all([*details, waiting])
    await db_session.flush()
    monkeypatch.setattr(automation, "AsyncSessionFactory", Factory())
    monkeypatch.setattr(training, "create_run", lambda models: 99)
    monkeypatch.setattr(training, "launch", lambda run_id: None)
    monkeypatch.setattr(automation, "finished_since", _async(0))
    settings_override({"training": {"retrain_every_days": 7, "retrain_after_new_details": 3}})
    assert (await automation.retrain_cycle())["retrain"].startswith("next after")  # a newest-season batch still waits
    waiting.status = "done"
    waiting.done_at = now - timedelta(days=2)  # done before the last run: doesn't count as new
    await db_session.flush()
    assert "back-fill" in (await automation.retrain_cycle())["retrain"]
