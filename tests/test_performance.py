"""Performance report (backend/evaluation/performance.py): live predictions and bets judged with intervals."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from backend.evaluation import performance as perf

# ----------------------------------------------------------------------------- the pieces


def _results(goals: list[tuple[int, int]]) -> pd.DataFrame:
    frame = pd.DataFrame({"match_id": range(1, len(goals) + 1), "home_goals": [h for h, _ in goals],
                          "away_goals": [a for _, a in goals]})
    return perf.outcomes(frame)


def test_outcomes_and_model_losses() -> None:
    results = _results([(2, 1), (1, 1), (0, 3)])
    assert results["result"].tolist() == [0, 1, 2]
    assert results["over"].tolist() == [1.0, 0.0, 1.0] and results["btts"].tolist() == [1.0, 1.0, 0.0]
    preds = pd.DataFrame({"match_id": [1, 2, 3], "p_home": [0.5, 0.3, 0.2], "p_draw": [0.3, 0.4, 0.3],
                          "p_away": [0.2, 0.3, 0.5], "p_over25": [0.6, 0.5, np.nan], "p_btts": [0.5, 0.5, 0.5]})
    losses = perf.model_losses(preds, results)
    assert losses["1x2"].tolist() == pytest.approx([-math.log(0.5), -math.log(0.4), -math.log(0.5)])
    assert losses["ou25"].iloc[0] == pytest.approx(-math.log(0.6)) and np.isnan(losses["ou25"].iloc[2])
    assert losses["hit"].tolist() == [1.0, 1.0, 1.0]


def test_market_losses_remove_the_margin(settings_override) -> None:
    settings_override({"evaluation": {"margin_method": "proportional"}})
    results = _results([(1, 0), (0, 0)])
    prices = pd.DataFrame({"match_id": [1, 2], "1x2_home": [1.9, np.nan], "1x2_draw": [3.8, 3.0],
                           "1x2_away": [3.8, 2.5], "ou25_over": [2.0, 2.0], "ou25_under": [2.0, 2.0]})
    out = perf.market_losses(prices, results)
    fair_home = (1 / 1.9) / (1 / 1.9 + 2 / 3.8)
    assert out["1x2"].iloc[0] == pytest.approx(-math.log(fair_home))
    assert np.isnan(out["1x2"].iloc[1])  # a missing price: not scored
    assert out["ou25"].tolist() == pytest.approx([math.log(2), math.log(2)])


def test_compare_is_positive_when_the_model_is_closer() -> None:
    model = pd.Series([0.9, 1.0, 1.1, np.nan, 0.95] * 20)
    market = pd.Series([1.0, 1.1, 1.2, 1.0, np.nan] * 20)
    gap = perf.compare(model, market)
    assert gap["n"] == 60 and gap["mean"] == pytest.approx(0.1) and gap["clear"]


def test_against_backtest() -> None:
    live = {"low": 1.00, "high": 1.04}
    assert perf.against_backtest(live, 0.98) == "worse"
    assert perf.against_backtest(live, 1.02) == "in_line"
    assert perf.against_backtest(live, 1.06) == "better"
    assert perf.against_backtest(live, None) is None


def test_backtest_scores_from_a_run() -> None:
    results = {
        "nn": {"variants": {"global": {"n": 10, "logloss_1x2": 1.02, "ou25_logloss": 0.68, "btts_logloss": 0.69},
                            "league": {"n": 10, "logloss_1x2": 1.03}}},
        "ml_ensemble": {"variant": "global", "members": ["nn"], "variants": {"auto": {"n": 10, "logloss_1x2": 1.01}}},
        "statistical": {"elo": {"n": 10, "logloss_1x2": 1.027}, "start": {}},
        "tuning": {"ran": False},
    }
    out = perf.backtest_scores(results)
    assert out["nn"]["1x2"] == 1.02 and out["nn"]["ou25"] == 0.68 and out["nn_league"]["1x2"] == 1.03
    assert out["ml_ensemble"]["1x2"] == 1.01  # the run's one stored ensemble entry
    assert out["elo"]["1x2"] == 1.027 and "start" not in out and "tuning" not in out
    assert perf.backtest_scores(None) == {}


def test_calibration_flags_only_clear_gaps() -> None:
    rng = np.random.default_rng(1)
    p = np.repeat([0.25, 0.75], 400)
    happened = np.concatenate([np.repeat([1.0, 0.0, 0.0, 0.0], 100), np.repeat([1.0, 1.0, 1.0, 0.0], 100)])
    honest = perf.calibration(p, happened)  # exactly a quarter and three quarters happen
    assert honest["n"] == 800 and honest["clear_bins"] == 0 and honest["error"] < 0.05
    bold = perf.calibration(p, (rng.random(800) < 0.5).astype(float))  # says 25% / 75%, both happen half the time
    assert bold["clear_bins"] == 2
    assert all(b["low"] <= b["happened"] <= b["high"] for b in bold["bins"])


def test_wilson_stays_inside_zero_and_one() -> None:
    assert perf.wilson(0, 5)[0] == 0.0 and perf.wilson(5, 5)[1] == 1.0
    low, high = perf.wilson(50, 100)
    assert low < 0.5 < high
    assert perf.wilson(0, 0) == (None, None)


def test_bet_stats_claimed_against_got() -> None:
    frame = pd.DataFrame({"stake": [1.0] * 4, "profit": [1.5, -1.0, -1.0, -1.0], "p": [0.5] * 4, "price": [2.5] * 4})
    stats = perf.bet_stats(frame)
    assert stats["n"] == 4 and stats["profit"] == -1.5 and stats["won"] == 1
    assert stats["claimed_roi"] == pytest.approx(0.25)  # 0.5 x 2.5 - 1
    assert stats["roi"]["mean"] == pytest.approx(-0.375)
    assert stats["roi"]["low"] >= -1.0  # a bet can't lose more than its stake
    assert stats["said"] == 0.5 and stats["hit_rate"] == 0.25
    assert perf.bet_stats(frame.iloc[:0]) == {"n": 0}


def test_what_bets_were_worth_at_the_closing_price(settings_override) -> None:
    settings_override({"performance": {"min_group": 3}})
    frame = pd.DataFrame({"league": ["A"] * 4 + ["B"] * 4, "stake": 1.0, "profit": [1.0, -1.0] * 4, "p": 0.5, "price": 2.0,
                          "at_close": [-0.05, -0.06, -0.07, np.nan, -0.05, -0.06, np.nan, np.nan]})
    worth = perf.bet_stats(frame)["at_close"]
    assert worth["n"] == 5 and worth["mean"] == pytest.approx(-0.058) and worth["clear"]  # only bets with a closing price
    rows = {r["key"]: r["at_close"] for r in perf.breakdown(frame, "league")["rows"]}
    assert rows["A"]["clear"] and rows["B"]["n"] == 2 and not rows["B"]["clear"]  # two are too few to call clear
    assert "at_close" not in perf.bet_stats(frame.drop(columns="at_close"))


def test_needed_grows_with_the_spread(settings_override) -> None:
    settings_override({"evaluation": {"interval_z": 2.0}})
    assert perf.needed(1.0, 0.1) == 400 and perf.needed(2.0, 0.1) == 1600
    assert perf.needed(None, 0.1) is None and perf.needed(1.0, 0) is None


def test_breakdown_marks_small_groups(settings_override) -> None:
    settings_override({"performance": {"min_group": 3}})
    frame = pd.DataFrame({"league": ["A", "A", "A", "B"], "stake": 1.0, "profit": [1.0, -1.0, -1.0, 1.0],
                          "p": 0.5, "price": 2.0})
    split = perf.breakdown(frame, "league")
    rows = {r["key"]: r for r in split["rows"]}
    assert rows["A"]["enough"] and not rows["B"]["enough"]
    assert split["family"]["groups"] == 2 and split["family"]["z"] > split["family"]["plain_z"]


def test_a_small_group_with_no_spread_is_never_clear(settings_override) -> None:
    # 4 bets that all lost: no spread, so the range is a single point; too few to call it clear.
    settings_override({"performance": {"min_group": 20}})
    frame = pd.DataFrame({"league": ["A"] * 4 + ["B"] * 30, "stake": 1.0, "p": 0.5, "price": 2.0,
                          "profit": [-1.0] * 4 + [-1.0] * 30})
    rows = {r["key"]: r for r in perf.breakdown(frame, "league")["rows"]}
    assert rows["A"]["roi"]["low"] == rows["A"]["roi"]["high"] == -1.0 and not rows["A"]["roi"]["clear"]
    assert rows["B"]["roi"]["clear"]  # enough bets: a real loss is still shown as one


def test_family_z_widens_with_the_number_of_groups() -> None:
    plain = perf.family_z(1)
    assert plain == pytest.approx(1.96)
    assert perf.family_z(2) == pytest.approx(2.24, abs=0.01)  # Bonferroni: 5% / 2 each
    assert perf.family_z(25) == pytest.approx(3.09, abs=0.01)
    assert plain < perf.family_z(5) < perf.family_z(25)


def test_a_lucky_group_among_many_is_not_clear(settings_override) -> None:
    # 20 groups of break-even bets; the luckiest one looks clear on its own range but not once widened for 20.
    rng = np.random.default_rng(7)
    frame = pd.DataFrame({"league": np.repeat([f"L{i}" for i in range(20)], 60), "stake": 1.0, "p": 0.5, "price": 2.0})
    frame["profit"] = np.where(rng.random(len(frame)) < 0.5, 1.0, -1.0)
    alone = [perf.bet_stats(part)["roi"]["clear"] for _, part in frame.groupby("league")]
    together = [r["roi"]["clear"] for r in perf.breakdown(frame, "league")["rows"]]
    assert sum(together) <= sum(alone) and sum(together) == 0


# ----------------------------------------------------------------------------- the whole report


async def _world(session, n: int = 80) -> dict:
    from backend.database.models import (
        Competition,
        ForwardPrediction,
        Match,
        MockBet,
        OddsQuote,
        Season,
        Strategy,
        StrategyBet,
        Team,
    )

    comp = Competition(code="PRF1", name="Performance League", country="Testland", tier=1)
    session.add(comp)
    await session.flush()
    season = Season(competition_id=comp.id, start_year=2026, label="2026/27")
    home, away = Team(name="Perf Home", country="Testland"), Team(name="Perf Away", country="Testland")
    session.add_all([season, home, away])
    await session.flush()
    start = datetime(2026, 11, 23, 15, tzinfo=UTC)
    rng = np.random.default_rng(3)
    now = datetime.now(UTC)
    ids = []
    for i in range(n):
        kickoff = start + timedelta(days=i)
        hg, ag = [(2, 0), (1, 1), (0, 1), (3, 1)][i % 4]
        match = Match(competition_id=comp.id, season_id=season.id, match_date=kickoff.date(), kickoff_at=kickoff,
                      home_team_id=home.id, away_team_id=away.id, status="finished", home_goals=hg, away_goals=ag)
        session.add(match)
        await session.flush()
        ids.append(match.id)
        result = 0 if hg > ag else 1 if hg == ag else 2
        # "sharp" knows the result well; "dull" says the same for every match. The bookmakers sit in between.
        sharp = [0.1, 0.1, 0.1]
        sharp[result] = 0.8
        for model, probs in (("sharp", sharp), ("dull", [0.4, 0.3, 0.3])):
            fp = ForwardPrediction(match_id=match.id, model=model, kickoff_at=kickoff, first_seen_at=now, updated_at=now,
                                   locked=True, p_home=probs[0], p_draw=probs[1], p_away=probs[2], p_over25=0.5,
                                   p_btts=0.5, outcome=["home", "draw", "away"][result], settled_at=now)
            session.add(fp)
            await session.flush()
            won = bool(rng.random() < 0.5)
            session.add(MockBet(prediction_id=fp.id, rule="value", market="1x2", selection="home", p_model=0.5,
                                price=2.2, stake=1.0, status="won" if won else "lost", profit=1.2 if won else -1.0))
        for selection, price in zip(("home", "draw", "away"), (2.3, 3.3, 3.3), strict=True):
            session.add(OddsQuote(match_id=match.id, source="fdcuk", bookmaker="avg", market="1x2",
                                  selection=selection, price=price, is_closing=True, captured_at=kickoff))
    strategy = Strategy(name="Perf strategy", kind="value", bankroll_start=100.0, model="sharp")
    session.add(strategy)
    await session.flush()
    for i, status in enumerate(("won", "lost", "lost")):
        session.add(StrategyBet(strategy_id=strategy.id, match_id=ids[i], market="1x2", selection="home",
                                mode="paper" if i else "auto", p_model=0.4, price=2.0, price_source="stake",
                                edge=-0.2, stake=1.0, status=status, profit=1.0 if status == "won" else -1.0,
                                settled_at=now))
    await session.flush()
    return {"n": n}


async def test_report_on_a_small_season(db_session, settings_override) -> None:
    settings_override({"strategies": {"default_model": "sharp"}, "performance": {"min_group": 5}})
    world = await _world(db_session)
    report = await perf.report(db_session)
    assert report["primary"] == "sharp" and report["settled_matches"] == world["n"]
    assert [m["model"] for m in report["models"]][0] == "sharp"  # the strategies' model first
    sharp = next(m for m in report["models"] if m["model"] == "sharp")
    dull = next(m for m in report["models"] if m["model"] == "dull")
    assert sharp["markets"]["1x2"]["vs_market"]["clear"] and sharp["markets"]["1x2"]["vs_market"]["mean"] > 0
    assert dull["markets"]["1x2"]["vs_market"]["mean"] < sharp["markets"]["1x2"]["vs_market"]["mean"]
    assert report["verdict"]["vs_market_1x2"]["state"] == "better"
    # the table checks both models together (wider); the headline's own range stays plain
    together, alone = sharp["markets"]["1x2"]["vs_market"], sharp["markets"]["1x2"]["vs_market_alone"]
    assert report["models_family"]["groups"] == 2
    assert together["high"] - together["low"] > alone["high"] - alone["low"]
    assert report["calibration"]["1x2"]["family"]["groups"] == len(report["calibration"]["1x2"]["bins"])
    assert report["value_bets"]["all"]["n"] == world["n"]
    assert report["verdict"]["value_roi"]["claimed"] == pytest.approx(0.1)  # 0.5 x 2.2 - 1
    assert sum(w["matches"] for w in report["weekly"]) == world["n"]
    assert report["weekly"][-1]["value_cumulative"] == pytest.approx(report["value_bets"]["all"]["profit"])
    assert report["calibration"]["1x2"]["n"] == world["n"] * 3
    assert report["slips"]["paper"]["all"]["n"] == 2 and report["slips"]["real"]["all"]["n"] == 1
    assert report["slips"]["real"]["all"]["profit"] == 1.0


async def test_bets_are_judged_by_the_closing_price(db_session, settings_override) -> None:
    """The same price is worth more or less depending on where the market closed; a slip multiplies its matches, needs a
    closing price for each of them, and counts once however many strategies made it."""
    from sqlalchemy import select

    from backend.database.models import BetLeg, ForwardPrediction, OddsQuote, Strategy, StrategyBet

    settings_override({"strategies": {"default_model": "sharp"}, "performance": {"min_group": 2}})
    await _world(db_session, 8)
    matches = list(dict.fromkeys((await db_session.execute(select(ForwardPrediction.match_id)
                                                           .order_by(ForwardPrediction.id))).scalars()))
    closing = {matches[0]: 2.0, matches[1]: 2.5}  # home; the others have no closing price
    for match_id, home in closing.items():
        away = 1 / (1 - 1 / home)  # no margin, so the fair chance is 1 / price
        for selection, price in (("home", home), ("draw", 2 * away), ("away", 2 * away)):
            db_session.add(OddsQuote(match_id=match_id, source="odds_api", bookmaker="avg", market="1x2",
                                     selection=selection, price=price, is_closing=True, captured_at=datetime.now(UTC)))
    names = {}
    for name in ("One", "Two"):
        names[name] = Strategy(name=name, kind="value", bankroll_start=100.0, model="sharp")
        db_session.add(names[name])
    await db_session.flush()
    for name, picks in (("One", matches[:2]), ("Two", matches[:2]), ("Two", matches[1:3])):
        slip = StrategyBet(strategy_id=names[name].id, match_id=picks[0], market="multi", selection="multi",
                           mode="paper", p_model=0.2, price=4.84, price_source="stake", edge=0.0, stake=1.0, status="lost", profit=-1.0,
                           settled_at=datetime.now(UTC))
        db_session.add(slip)
        await db_session.flush()
        for i, match_id in enumerate(picks):
            db_session.add(BetLeg(strategy_bet_id=slip.id, leg_index=i, legs_total=2, label="Home", mode="paper",
                                  match_id=match_id, market="1x2", selection="home", price=2.2, p_model=0.5,
                                  status="lost", slip_status="lost"))
    await db_session.flush()

    report = await perf.report(db_session)
    worth = report["value_bets"]["all"]["at_close"]  # pretend bets on home at 2.2 in every match
    assert worth["n"] == 2 and worth["mean"] == pytest.approx((2.2 / 2.0 - 1 + 2.2 / 2.5 - 1) / 2, abs=1e-3)
    assert report["value_bets"]["all"]["beat_close"] == 0.5
    assert report["verdict"]["at_close"]["n"] == 2 and report["verdict"]["at_close"]["state"] == "unclear"
    slip = 2.2 / 2.0 * 2.2 / 2.5 - 1
    rows = {r["key"]: r for r in report["slips"]["paper"]["strategies"]["rows"]}
    assert rows["Two"]["n"] == 2 and rows["Two"]["at_close"]["n"] == 1  # one of its slips has a match without a price
    assert rows["Two"]["at_close"]["mean"] == pytest.approx(slip, abs=1e-3)  # prices are stored rounded
    together = report["slips"]["paper"]["all"]["at_close"]
    assert together["n"] == 1 and together["mean"] == pytest.approx(slip, abs=1e-3)  # the same slip twice


async def test_report_with_nothing_settled(db_session) -> None:
    report = await perf.report(db_session)
    assert report["settled_matches"] == 0 and report["models"] == []
