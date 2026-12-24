"""Selection offsets in the pick correction (2026-12-19): each side of a market (home / draw / away, over / under,
yes / no) gets its own shrunk offset, because value picks on draws were over-claimed about half as much as home and
away picks, and one map per market cut draws too far."""

import numpy as np
import pandas as pd
import pytest

from backend.evaluation import picks


def _picks(n: int = 3000, seed: int = 3) -> pd.DataFrame:
    """1X2 value picks of one model: draws are honest, away picks win much less often than claimed."""
    rng = np.random.default_rng(seed)
    rows = []
    for m in range(n):
        selection = ("draw", "away")[m % 2]
        p = float(rng.uniform(0.25, 0.35))
        shift = 0.0 if selection == "draw" else -0.6
        truth = 1 / (1 + np.exp(-(np.log(p / (1 - p)) + shift)))
        rows.append({"source": "forward", "model": "nn", "match_id": m, "market": "1x2", "selection": selection,
                     "p": p, "price": 3.4, "won": int(rng.random() < truth), "league": "ENG1", "date": None})
    return pd.DataFrame(rows, columns=picks.COLUMNS)


def test_each_side_of_a_market_gets_its_own_offset() -> None:
    state = picks.fit_all(_picks())
    offsets = state["markets"]["1x2"]["selections"]
    assert set(offsets) == {"draw", "away"} and offsets["draw"]["n"] == offsets["away"]["n"] == 1500
    assert offsets["draw"]["v"] > offsets["away"]["v"]
    draw = picks.corrected(state, "nn", "1x2", "ENG1", 0.30, "draw")
    away = picks.corrected(state, "nn", "1x2", "ENG1", 0.30, "away")
    assert draw > away
    assert draw == pytest.approx(0.30, abs=0.04)  # an honest side is left about where it was
    assert away < 0.25


def test_backtest_folds_apply_the_offsets() -> None:
    frame = _picks()
    state = {**picks.fit_all(frame), "active": True}
    fixed = picks.apply_frame(state, frame)
    won = frame["won"].to_numpy(float)
    for side in ("draw", "away"):
        mask = (frame["selection"] == side).to_numpy()
        assert abs(fixed[mask].mean() - won[mask].mean()) < 0.03


def test_maps_fitted_before_the_offsets_still_work() -> None:
    state = {**picks.fit_all(_picks()), "active": True}
    for market in state["markets"].values():
        market.pop("selections")
    old = picks.corrected(state, "nn", "1x2", "ENG1", 0.3, "draw")
    assert old == picks.corrected(state, "nn", "1x2", "ENG1", 0.3)  # no offsets stored: no offset applied
    assert picks.selection_offset(state, "1x2", "draw") == 0.0
    assert picks.selection_offset({}, None, None) == 0.0


def test_live_picks_count_more_than_backtest_picks(settings_override) -> None:
    """Back-test picks say away picks are honest, the live ones say they are over-claimed: the live ones lead."""
    live = _picks(n=600, seed=5)
    backtest = live.assign(source="backtest", match_id=live["match_id"] + 100_000,
                           won=(np.random.default_rng(9).random(len(live)) < live["p"]).astype(int))
    frame = pd.concat([backtest, live], ignore_index=True)
    settings_override({"picks": {"live_weight": 1}})
    equal = picks.corrected({**picks.fit_all(frame), "active": True}, "nn", "1x2", "ENG1", 0.3, "away")
    settings_override({"picks": {"live_weight": 10}})
    state = {**picks.fit_all(frame), "active": True}
    assert picks.corrected(state, "nn", "1x2", "ENG1", 0.3, "away") < equal
    assert state["markets"]["1x2"]["n"] == len(frame)  # counts picks, not weights


def test_a_live_pick_counts_once_where_there_is_no_backtest_to_outweigh(settings_override) -> None:
    """Both teams score has no back-test picks: ten times one result isn't ten results (2026-12-24)."""
    backtest = _picks(n=600, seed=5).assign(source="backtest")
    legs = _picks(n=60, seed=7).assign(source="bets", market="btts", selection="yes",
                                       match_id=lambda d: d["match_id"] + 100_000)
    both, alone = [], []
    for weight in (1, 10):
        settings_override({"picks": {"live_weight": weight}})
        both.append(picks.fit_all(pd.concat([backtest, legs], ignore_index=True)))
        alone.append(picks.fit_all(legs))
    assert both[0] == both[1] and alone[0] == alone[1]


def test_the_check_is_shown_per_kind_of_live_pick() -> None:
    """Value picks are over-claimed, legs picked as the likeliest are not: the check says so for each."""
    rng = np.random.default_rng(4)
    backtest = _picks(n=3000).assign(source="backtest")
    value = _picks(n=800, seed=6).assign(source="forward", match_id=lambda d: d["match_id"] + 10_000)
    legs = value.assign(source="bets", match_id=value["match_id"] + 10_000,
                        won=(rng.random(len(value)) < value["p"]).astype(int))  # honest raw chances
    checks = picks.judge_by_source(backtest, pd.concat([value, legs], ignore_index=True))
    assert set(checks) == {"forward", "bets"}
    assert checks["forward"]["gain"] > 0 > checks["bets"]["gain"]
