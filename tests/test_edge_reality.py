"""Edge reality check: what bets with a given claimed edge did in the backtest (prices only read, never learned)."""

import pandas as pd

from backend.core.settings import cfg
from backend.evaluation.edge_reality import any_profitable, bets_frame, lookup, summarise


def _preds():
    return pd.DataFrame({"match_id": [1, 2], "p_home": [0.5, 0.2], "p_draw": [0.3, 0.3], "p_away": [0.2, 0.5],
                         "p_over25": [0.6, 0.4], "p_btts": [0.5, 0.5], "home_goals": [2, 0], "away_goals": [1, 0]})


def _prices():
    return pd.DataFrame({"match_id": [1, 2], "1x2_home": [2.4, 4.0], "1x2_draw": [3.2, 3.0],
                         "1x2_away": [3.5, 1.8], "ou25_over": [1.9, 2.1], "ou25_under": [1.9, 1.7]})


def test_bets_frame_wins_and_edges() -> None:
    frame = bets_frame(_preds(), _prices()).set_index(["market", "selection"])
    home = frame.loc[("1x2", "home")]
    assert list(home["won"]) == [1.0, 0.0]  # 2-1 home win, then 0-0
    assert abs(home["edge"].iloc[0] - (0.5 * 2.4 - 1)) < 1e-9
    draw = frame.loc[("1x2", "draw")]
    assert list(draw["won"]) == [0.0, 1.0]
    under = frame.loc[("ou25", "under")]
    assert list(under["p"].round(2)) == [0.4, 0.6]  # 1 - p_over25
    assert list(under["won"]) == [0.0, 1.0]
    assert ("btts", "yes") not in frame.index  # no BTTS prices: no bets


def test_summarise_bands_and_price_range() -> None:
    low, high = cfg("edge_reality.price_range")
    frame = pd.DataFrame({"market": "1x2", "selection": "home", "p": [0.5, 0.5, 0.5, 0.9],
                          "price": [2.24, 2.24, 2.24, high + 1], "won": [1.0, 0.0, 0.0, 1.0]})
    frame["edge"] = frame["p"] * frame["price"] - 1  # 0.12 for the first three; the last is out of the price range
    bands = summarise(frame)
    assert [b["lo"] for b in bands] == cfg("edge_reality.bands")[:-1]
    band = next(b for b in bands if b["lo"] < 0.12 <= b["hi"])
    assert band["n"] == 3 and band["hit"] == round(1 / 3, 4) and band["mean_p"] == 0.5
    assert band["roi"] == round((2.24 - 3) / 3, 4)
    assert sum(b["n"] for b in bands) == 3
    assert all(b["roi"] is None for b in bands if b["n"] == 0)


def test_lookup_needs_enough_bets_and_prefers_the_market() -> None:
    enough = cfg("edge_reality.min_bets")
    state = {"bands": [{"lo": 0.0, "hi": 0.1, "n": enough, "roi": -0.05}],
             "markets": {"1x2": [{"lo": 0.0, "hi": 0.1, "n": enough, "roi": -0.03}],
                         "ou25": [{"lo": 0.0, "hi": 0.1, "n": enough - 1, "roi": 0.2}]}}
    assert lookup(state, "1x2", 0.05)["roi"] == -0.03
    assert lookup(state, "btts", 0.05)["roi"] == -0.05  # no BTTS bands: all markets
    assert lookup(state, "ou25", 0.05) is None  # too few bets to say
    assert lookup(state, "1x2", 0.5) is None and lookup(state, "1x2", None) is None and lookup({}, "1x2", 0.05) is None


def test_any_profitable_ignores_negative_edges_and_small_bands() -> None:
    enough = cfg("edge_reality.min_bets")
    losing = {"bands": [{"lo": -1.0, "hi": 0.0, "n": enough, "roi": 0.1}, {"lo": 0.0, "hi": 0.1, "n": enough, "roi": -0.02},
                        {"lo": 0.1, "hi": 0.2, "n": enough - 1, "roi": 0.3}]}
    assert not any_profitable(losing)
    losing["bands"][1]["roi"] = 0.01
    assert any_profitable(losing)
    assert not any_profitable({})
