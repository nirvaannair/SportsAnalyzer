"""Target-odds multi builder and the match analysis comparison."""

import itertools
import math

from backend.api.routes_analysis import compare, favours
from backend.strategies.core import Candidate, Multi, build_target_multi

OPTS = dict(tolerance=0.15, min_legs=2, max_legs=6, price_step=0.005)


def leg(match_id, p, price, market="1x2", selection="home"):
    return Candidate(match_id, market, selection, p, price, "market_avg", None)


def brute_force(candidates, target, tolerance, min_legs, max_legs):
    by_match = {}
    for c in candidates:
        by_match.setdefault(c.match_id, []).append(c)
    best = None
    matches = list(by_match)
    for n in range(min_legs, max_legs + 1):
        for chosen in itertools.combinations(matches, n):
            for legs in itertools.product(*(by_match[m] for m in chosen)):
                multi = Multi(tuple(legs))
                if target * (1 - tolerance) <= multi.price <= target * (1 + tolerance):
                    if best is None or multi.p * multi.price > best.p * best.price:
                        best = multi
    return best


def test_slip_lands_near_target_and_uses_one_leg_per_match():
    candidates = [leg(1, 0.62, 1.75), leg(1, 0.30, 3.4, selection="away"), leg(2, 0.55, 2.0),
                  leg(3, 0.70, 1.5), leg(4, 0.45, 2.4), leg(5, 0.80, 1.3)]
    multi = build_target_multi(candidates, 5.0, **OPTS)
    assert multi is not None
    assert 5.0 * 0.85 <= multi.price <= 5.0 * 1.15
    assert len({c.match_id for c in multi.legs}) == len(multi.legs)


def test_matches_brute_force_best_expected_value():
    candidates = [leg(i, p, price) for i, (p, price) in enumerate(
        [(0.6, 1.8), (0.5, 2.1), (0.72, 1.45), (0.4, 2.7), (0.85, 1.22), (0.55, 1.95), (0.33, 3.3)])]
    candidates.append(leg(1, 0.28, 3.6, selection="away"))
    multi = build_target_multi(candidates, 5.0, **OPTS)
    best = brute_force(candidates, 5.0, 0.15, 2, 6)
    assert multi is not None and best is not None
    # the search rounds log odds to price_step, so allow a hair of difference
    assert math.isclose(multi.p * multi.price, best.p * best.price, rel_tol=0.02)


def test_none_when_nothing_fits_or_no_value():
    assert build_target_multi([leg(1, 0.5, 1.2), leg(2, 0.5, 1.2)], 50.0, **OPTS) is None
    poor = [leg(1, 0.4, 2.2), leg(2, 0.4, 2.3)]  # fair-ish legs, slip well below 5% value
    assert build_target_multi(poor, 5.0, **OPTS, min_edge=0.05) is None


def test_favours_respects_direction_and_close_margin():
    assert favours(1600, 1500, "higher") == "home"
    assert favours(1.0, 2.0, "lower") == "home"
    assert favours(1.0, 1.01, "higher") == "level"
    assert favours(None, 1.0, "higher") is None
    assert favours(3, 1, "none") is None


def test_standing_is_oriented_so_longer_is_better():
    import pandas as pd

    from backend.api.routes_analysis import standing

    others = pd.Series([1.0, 2.0, 3.0, 4.0])
    assert standing(4.0, others, "higher") > standing(1.0, others, "higher")
    assert standing(1.0, others, "lower") > standing(4.0, others, "lower")
    assert standing(None, others, "higher") is None


def test_compare_skips_missing_metrics():
    rows = compare({"home_elo": 1600.0, "away_elo": 1500.0, "home_att": float("nan"), "away_att": float("nan")})
    assert [r["feature"] for r in rows] == ["elo"]
    assert rows[0]["favours"] == "home"


def test_live_features_round_trip(tmp_path, monkeypatch):
    import pandas as pd

    from backend import training
    from backend.api import routes_analysis

    # data_file() keeps the real file inside data/ (code review S3): the test writes its own to tmp_path
    monkeypatch.setattr(training, "data_file", lambda key: tmp_path / "live_features.pkl")
    monkeypatch.setattr(routes_analysis, "data_file", lambda key: tmp_path / "live_features.pkl")
    training.save_live_features(pd.DataFrame({"match_id": [7], "home_elo": [1600.0], "away_elo": [1500.0]}))
    frame = routes_analysis.live_features()
    row = frame[frame["match_id"] == 7].iloc[0].to_dict()
    assert compare(row)[0]["favours"] == "home"


def test_live_predictions_save_the_inputs():
    import inspect

    from backend import training

    assert "save_live_features" in inspect.getsource(training.ml_live_predictions)
    assert "save_live_features" not in inspect.getsource(training._train)  # training rows are blanked
