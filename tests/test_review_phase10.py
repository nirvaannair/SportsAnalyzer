"""Phase 10 of the reviews (docs/review-phases.md): the pick correction is used only when it wins out of sample.

ML 2: the map rests on the walk-forward back-test's value picks and is switched on only while the map fitted on the
earlier back-test picks lowers the log loss of the live picks. ML 12: the chance it is fitted on and applied to is
the model's own, before the pattern corrector and the forward-test temperature, so the layers don't stack.
"""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd

from backend.core.settings import cfg
from backend.database.models import (
    Competition,
    Match,
    ModelRun,
    OddsQuote,
    Prediction,
    Season,
    Team,
)
from backend.evaluation import picks


def _picks(n: int, p: float, win_rate: float, start: date, source: str, seed: int = 0) -> pd.DataFrame:
    """n picks (one per match) the model gives chance p, of which win_rate win."""
    rng = np.random.default_rng(seed)
    won = (rng.random(n) < win_rate).astype(int)
    return pd.DataFrame({
        "source": source, "model": "ml_ensemble", "match_id": np.arange(n) + (0 if source == "backtest" else 10**6),
        "market": "1x2", "selection": "home", "p": p, "price": 1 / p + 0.3, "won": won, "league": "ENG1",
        "date": [start + timedelta(days=i // 10) for i in range(n)]})


# ----------------------------------------------------------------------------- ML 2: the gate

def test_an_over_confident_model_gets_the_correction_once_live_picks_confirm_it() -> None:
    backtest = _picks(4000, 0.40, 0.30, date(2020, 1, 1), "backtest")
    live = _picks(400, 0.40, 0.30, date(2026, 11, 20), "live", seed=1)
    check = picks.judge(backtest, live)
    assert check["passed"] and check["gain"] >= cfg("picks.min_logloss_gain")
    assert check["method"].startswith("fitted on the back-test")


def test_the_correction_stays_off_when_it_doesnt_help_live_picks() -> None:
    """The back-test says 'shrink', but the live picks win as often as the model says: shrinking them hurts."""
    backtest = _picks(4000, 0.40, 0.30, date(2020, 1, 1), "backtest")
    live = _picks(400, 0.40, 0.40, date(2026, 11, 20), "live", seed=1)
    check = picks.judge(backtest, live)
    assert not check["passed"] and check["gain"] < 0
    assert "doesn't help" in check["why"]


def test_too_few_live_picks_confirm_nothing() -> None:
    backtest = _picks(4000, 0.40, 0.30, date(2020, 1, 1), "backtest")
    live = _picks(cfg("picks.min_picks") - 1, 0.40, 0.30, date(2026, 11, 20), "live")
    check = picks.judge(backtest, live)
    assert not check["passed"] and "needed" in check["why"]


def test_the_check_fits_only_on_back_test_picks_before_the_live_ones() -> None:
    """Back-test picks dated on or after the first live pick never help score the live picks."""
    live = _picks(400, 0.40, 0.30, date(2026, 11, 20), "live", seed=1)
    earlier = _picks(2000, 0.40, 0.40, date(2020, 1, 1), "backtest")  # says: no change needed
    overlap = _picks(2000, 0.40, 0.30, date(2026, 11, 20), "backtest", seed=2)  # would say: shrink
    overlap["match_id"] += 50_000
    check = picks.judge(pd.concat([earlier, overlap], ignore_index=True), live)
    assert check["n_backtest"] == len(earlier)
    assert check == picks.judge(earlier, live) | {"n_backtest": len(earlier)}


def test_without_a_back_test_the_live_picks_decide_by_themselves() -> None:
    live = _picks(600, 0.40, 0.30, date(2026, 11, 1), "live", seed=1)
    check = picks.judge(pd.DataFrame(columns=picks.COLUMNS), live)
    assert check["method"] == "time-ordered check on the live picks"


async def test_refresh_switches_the_correction_on_only_after_the_check(db_session, monkeypatch) -> None:
    live = _picks(400, 0.40, 0.30, date(2026, 11, 20), "live", seed=1)

    async def load_live(session, backtested):
        return live

    async def load_backtest(session):
        return backtest

    monkeypatch.setattr(picks, "load_picks", load_live)
    monkeypatch.setattr(picks, "load_backtest_picks", load_backtest)
    backtest = _picks(4000, 0.40, 0.40, date(2020, 1, 1), "backtest")  # no change needed: the live picks disagree
    await picks.refresh(db_session, force=True)
    state = await picks.load_state(db_session)
    assert not state["active"] and not state["check"]["passed"]
    assert state["sources"] == {"backtest": 4000, "live": 400}

    backtest = _picks(4000, 0.40, 0.30, date(2020, 1, 1), "backtest")
    await picks.refresh(db_session, force=True)
    state = await picks.load_state(db_session)
    assert state["active"] and state["check"]["passed"]
    assert picks.corrected(state, "ml_ensemble", "1x2", "ENG1", 0.40) < 0.36


# ----------------------------------------------------------------------------- ML 2: the back-test's value picks

async def test_back_test_value_picks_follow_the_forward_value_rule(db_session, settings_override) -> None:
    settings_override({"picks": {"backtest_models": ["phase10"]}})
    comp = Competition(code="PH10", name="Phase 10 League", country="Testland", tier=1)
    db_session.add(comp)
    await db_session.flush()
    season = Season(competition_id=comp.id, start_year=2024, label="2024/25")
    teams = [Team(name=f"Club {i}", country="Testland") for i in range(4)]
    db_session.add_all([season, *teams])
    await db_session.flush()
    value = Match(competition_id=comp.id, season_id=season.id, match_date=date(2024, 9, 1), status="finished",
                  home_team_id=teams[0].id, away_team_id=teams[1].id, home_goals=0, away_goals=2)
    none = Match(competition_id=comp.id, season_id=season.id, match_date=date(2024, 9, 1), status="finished",
                 home_team_id=teams[2].id, away_team_id=teams[3].id, home_goals=1, away_goals=1)
    run = ModelRun(model="phase10", kind="backtest")
    db_session.add_all([value, none, run])
    await db_session.flush()
    for match in (value, none):
        db_session.add(Prediction(run_id=run.id, match_id=match.id, p_home=0.5, p_draw=0.25, p_away=0.25,
                                  p_over25=0.5, p_btts=0.5))
    source = cfg("evaluation.backtest_price_source")
    edge = cfg("forward.value_min_edge")
    for selection, price in (("home", (1 + edge) / 0.5 + 0.1), ("draw", 3.5), ("away", 3.5)):
        db_session.add(OddsQuote(match_id=value.id, source=source, bookmaker="avg", market="1x2", selection=selection,
                                 price=price, is_closing=True))
    for selection, price in (("home", 1.8), ("draw", 3.5), ("away", 3.6)):  # p x price - 1 < edge everywhere
        db_session.add(OddsQuote(match_id=none.id, source=source, bookmaker="avg", market="1x2", selection=selection,
                                 price=price, is_closing=True))
    await db_session.flush()
    found = await picks.load_backtest_picks(db_session)
    rows = {(r.match_id, r.market, r.selection): r for r in found.itertuples()}
    assert set(rows) == {(value.id, "1x2", "home")}
    pick = rows[(value.id, "1x2", "home")]
    assert pick.p == 0.5 and pick.won == 0 and pick.source == "backtest" and pick.league == "PH10"


def test_goal_line_results() -> None:
    assert picks._won("ou25", "over", 2, 1) == 1 and picks._won("ou25", "under", 2, 1) == 0
    assert picks._won("1x2", "draw", 1, 1) == 1 and picks._won("1x2", "away", 1, 1) == 0


# ----------------------------------------------------------------------------- ML 12: one chance, no stacking

def test_forward_picks_use_the_chance_before_the_pattern_corrector() -> None:
    raw = {"p_home": 0.55, "pattern_raw": {"p_home": 0.6, "p_draw": 0.2, "p_away": 0.2, "p_over25": 0.7, "p_btts": 0.4}}
    assert picks.own_chance(raw, "1x2", "home", 0.5) == 0.6
    assert abs(picks.own_chance(raw, "ou25", "under", 0.25) - 0.3) < 1e-9
    assert abs(picks.own_chance(raw, "btts", "no", 0.5) - 0.6) < 1e-9
    assert picks.own_chance({"p_home": 0.55}, "1x2", "home", 0.5) == 0.55  # no pattern: before the temperature
    assert picks.own_chance({}, "ou25", "over", 0.62) == 0.62  # nothing stored: the pick's own chance


async def test_strategies_apply_the_correction_to_the_chance_before_the_pattern_corrector(monkeypatch) -> None:
    from backend import patterns
    from backend.strategies import engine

    async def record(session):
        return {"model": "ml_ensemble", "adopted": ["ou25"],
                "matches": {"7": {"raw": {"p_home": 0.5, "p_draw": 0.3, "p_away": 0.2, "p_over25": 0.6, "p_btts": 0.5}}}}

    monkeypatch.setattr(patterns, "live_record", record)
    own = await engine._before_patterns(SimpleNamespace(), "ml_ensemble")
    assert own == {7: {("ou25", "over"): 0.6, ("ou25", "under"): 0.4}}  # only the market the corrector changed
    assert await engine._before_patterns(SimpleNamespace(), "xgb_auto") == {}  # the corrector is for one model
