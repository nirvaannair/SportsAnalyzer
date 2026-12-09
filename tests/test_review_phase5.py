"""Phase 5 of the 2026-12-06 code review (docs/review-phases.md): the code review's model findings.

M2 expected XI in training, real XI report-only. M4 input groups chosen before the reported seasons. M5 stoppage
time in player impact. M6 unseen inputs fed as 0. M7 final fit refit on every row. M8 no same-day leak in strength
ratings. M9 forward temperature tested on matches it wasn't fitted on. M10 player features built quickly. M11 wider
odds firewall (tests/test_odds_firewall.py). M12 smaller items.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from backend.core.settings import cfg
from backend.models import ml
from backend.models.features import FEATURE_GROUPS, build_features
from backend.models.players import PlayerRatings, player_features
from tests.test_ml import two_leagues

# ----------------------------------------------------------------------------- M2


def test_the_real_xi_is_a_report_only_group() -> None:
    assert set(FEATURE_GROUPS["players_lineup"]) == {f"{s}_lu_{f}" for s in ("home", "away")
                                                     for f in ("xi_impact", "xi_minutes", "regulars_out",
                                                               "regulars_out_impact")}
    assert cfg("training.feature_groups.players_lineup.report_only") is True


def test_played_and_upcoming_matches_get_the_same_expected_xi() -> None:
    """A played match and the same match still to come give the 'players' inputs the same values."""
    from tests.test_players import league_with_a_star

    matches, lineups, goals = league_with_a_star()
    played = player_features(matches, lineups, goals).set_index("match_id")
    last = int(matches["match_id"].max())
    upcoming = matches.copy()
    upcoming.loc[upcoming["match_id"] == last, ["status", "home_goals", "away_goals"]] = ["scheduled", None, None]
    ahead = player_features(upcoming, lineups[lineups["match_id"] != last], goals[goals["match_id"] != last])
    ahead = ahead.set_index("match_id")
    cols = [f"home_{f}" for f in ("xi_impact", "xi_minutes", "regulars_out", "regulars_out_impact")]
    pd.testing.assert_series_equal(played.loc[last, cols], ahead.loc[last, cols], check_names=False)
    assert ahead.loc[last, ["home_lu_xi_impact"]].isna().all()  # no announced XI yet


# ----------------------------------------------------------------------------- M5


def _one_match(goal_minute: float, last_minute: int):
    matches = pd.DataFrame([{"match_id": 1, "date": pd.Timestamp("2024-01-06"), "home_id": 1, "away_id": 2,
                             "status": "finished", "home_goals": 1, "away_goals": 0}])
    rows = [(1, 1, p, True, None, last_minute) for p in range(100, 111)]
    rows += [(1, 2, p, True, None, last_minute) for p in range(200, 211)]
    lineups = pd.DataFrame(rows, columns=["match_id", "team_id", "player_id", "started", "minute_on", "minute_off"])
    goals = pd.DataFrame([(1, 1, goal_minute, "goal")], columns=["match_id", "team_id", "minute", "kind"])
    return matches, lineups, goals


def test_a_last_minute_winner_counts_for_the_players_on_the_pitch() -> None:
    matches, lineups, goals = _one_match(goal_minute=95.0, last_minute=95)
    ratings = PlayerRatings()
    player_features(matches, lineups, goals, ratings)
    scorer_side = ratings.players[100]
    assert scorer_side.on_gd == 1 and scorer_side.off_gd == 0
    assert scorer_side.off_90s == 0  # stoppage time never makes "time off the pitch" negative
    assert ratings.players[200].on_gd == -1


# ----------------------------------------------------------------------------- M6


def test_inputs_with_no_spread_in_training_are_fed_as_zero() -> None:
    frame = pd.DataFrame({"home_elo": [1.0, 2.0, 3.0, 4.0], "away_elo": [np.nan] * 4, "league_code": [0.0] * 4})
    pre = ml._Preprocessor(["home_elo", "away_elo"]).fit(frame)
    assert pre.dead == [1]
    later = pd.DataFrame({"home_elo": [2.5], "away_elo": [1000.0], "league_code": [0.0]})
    x = pre.transform(later)
    assert x[0, 1] == 0.0  # not scaled to the clip limit
    restored = ml._Preprocessor.from_state(pre.state())
    assert restored.dead == [1] and np.allclose(restored.transform(later), x)


# ----------------------------------------------------------------------------- M7


def test_the_final_xgboost_fit_learns_from_every_row(settings_override) -> None:
    pytest.importorskip("xgboost")
    settings_override({"training": {"warmup_days": 30, "xgb": {"rounds": 60, "patience": 10}}})
    feats = build_features(two_leagues(3))
    rows = ml.training_rows(feats)
    split = ml.XGBMatchModel(device="cpu").fit(rows, per_league=False)
    full = ml.XGBMatchModel(device="cpu").fit(rows, per_league=False, refit=True)
    assert full.rounds == split.rounds  # same number of trees, found by early stopping
    newest = rows.sort_values("date").tail(30)
    assert not np.allclose(split.predict(newest)["p_home"], full.predict(newest)["p_home"])


def test_the_final_neural_net_fit_learns_from_every_row(settings_override) -> None:
    pytest.importorskip("torch")
    settings_override({"training": {"warmup_days": 30, "nn": {"epochs": 6, "patience": 2}}})
    rows = ml.training_rows(build_features(two_leagues(3)))
    model = ml.NeuralMatchModel(device="cpu").fit(rows, per_league=False, refit=True)
    assert 1 <= model.epochs["global"] <= 6
    assert model.pre.medians is not None and len(model.pre.numeric) > 0
    preds = model.predict(rows.tail(20))
    assert np.allclose(preds[["p_home", "p_draw", "p_away"]].sum(axis=1), 1, atol=1e-5)


def test_training_uses_the_refit_for_live_models() -> None:
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "backend" / "training.py").read_text(encoding="utf-8")
    assert 'refit=cfg("training.refit_on_all_rows")' in source
    assert cfg("training.refit_on_all_rows") is True


# ----------------------------------------------------------------------------- M8


def test_a_same_day_result_doesnt_move_another_same_day_match() -> None:
    from backend.models.features import _strength_ratings

    day, next_day = pd.Timestamp("2024-03-02"), pd.Timestamp("2024-03-09")
    matches = pd.DataFrame([
        {"match_id": 1, "date": day, "league": "ENG1", "tier": 1, "home_id": 1, "away_id": 2, "status": "finished",
         "home_goals": 0, "away_goals": 0},
        {"match_id": 2, "date": day, "league": "ENG1", "tier": 1, "home_id": 3, "away_id": 4, "status": "finished",
         "home_goals": 1, "away_goals": 1},
        {"match_id": 3, "date": next_day, "league": "ENG1", "tier": 1, "home_id": 3, "away_id": 1,
         "status": "finished", "home_goals": 1, "away_goals": 0},
    ])
    base = _strength_ratings(matches, "home_goals", "away_goals", prefix="").set_index("match_id")
    changed = matches.copy()
    changed.loc[0, ["home_goals", "away_goals"]] = [7, 0]  # match 1 (same day as match 2) changes
    after = _strength_ratings(changed, "home_goals", "away_goals", prefix="").set_index("match_id")
    pd.testing.assert_series_equal(base.loc[2], after.loc[2])
    assert base.loc[3, "rating_xg_home"] != after.loc[3, "rating_xg_home"]  # the next day does see it


# ----------------------------------------------------------------------------- M4


def test_input_groups_are_chosen_before_the_reported_seasons(monkeypatch, settings_override) -> None:
    from backend import training

    settings_override({"training": {"auto_select_holdout_seasons": 2, "auto_select_seasons": 1, "warmup_days": 30,
                                    "auto_select_min_coverage": 0.0}})
    feats = build_features(two_leagues(5))
    seen: list[set[int]] = []

    def fake_walk_forward(data, family, first, report, per_league=True):
        seen.append(set(data["season"].unique()))
        rows = ml.training_rows(data)
        rows = rows[rows["season"] >= first]
        preds = rows[["match_id"]].assign(p_home=0.4, p_draw=0.3, p_away=0.3, p_over25=0.5, p_btts=0.5,
                                         exp_home_goals=1.3, exp_away_goals=1.1)
        return {"global": preds}, None

    monkeypatch.setattr(ml, "walk_forward", fake_walk_forward)
    report = SimpleNamespace(stage=lambda *a: None, finish_model=lambda: None)
    _, tested = training.select_feature_groups(feats, report)
    seasons = sorted(ml.training_rows(feats)["season"].unique())
    assert tested["holdout_from"] == seasons[-2]
    assert all(max(s) < seasons[-2] for s in seen)


# ----------------------------------------------------------------------------- M9


def test_the_temperature_is_judged_on_matches_it_wasnt_fitted_on(settings_override) -> None:
    from backend.forward import judge_temperature

    settings_override({"forward": {"calibration_min_matches": 10, "calibration_test_share": 0.5}})
    rng = np.random.default_rng(0)
    probs = rng.dirichlet([2, 2, 2], size=400)
    outcome = np.array([rng.choice(3, p=p) for p in probs])  # calibrated: T should not help on new matches
    result = judge_temperature(probs, outcome)
    assert result["n_test"] == 200
    sharp = np.clip(probs ** 3, 1e-9, None)
    sharp /= sharp.sum(axis=1, keepdims=True)  # over-confident: softening helps on the newest half too
    over = judge_temperature(sharp, outcome)
    assert over["active"] and over["temperature"] > 1 and over["logloss_after"] < over["logloss_before"]


# ----------------------------------------------------------------------------- M10


def test_player_features_are_built_in_one_pass() -> None:
    rng = np.random.default_rng(1)
    n = 3000
    days = pd.date_range("2020-08-01", periods=n, freq="D")
    teams = rng.integers(1, 40, size=(n, 2))
    teams[:, 1] = np.where(teams[:, 1] == teams[:, 0], teams[:, 0] % 39 + 1, teams[:, 1])
    matches = pd.DataFrame({"match_id": range(1, n + 1), "date": days, "home_id": teams[:, 0], "away_id": teams[:, 1],
                            "status": "finished", "home_goals": rng.integers(0, 4, n), "away_goals": rng.integers(0, 4, n)})
    rows = [(m, t, t * 100 + p, True, None, 90) for m, (h, a) in enumerate(teams, start=1) for t in (h, a)
            for p in range(11)]
    lineups = pd.DataFrame(rows, columns=["match_id", "team_id", "player_id", "started", "minute_on", "minute_off"])
    goals = pd.DataFrame(columns=["match_id", "team_id", "minute", "kind"])
    started = time.perf_counter()
    feats = player_features(matches, lineups, goals)
    assert len(feats) == n
    assert time.perf_counter() - started < 30  # 66k lineup rows; per-match pandas filtering took minutes


# ----------------------------------------------------------------------------- M12


def test_injuries_are_zero_where_the_lists_run_and_unknown_elsewhere() -> None:
    matches = two_leagues(2)
    first = matches.iloc[200]
    injuries = pd.DataFrame([{"match_id": int(first["match_id"]), "team_id": int(first["home_id"]),
                              **{k: 1.0 for k in cfg("features.injury_types")}}])
    feats = build_features(matches, injuries=injuries).set_index("match_id")
    kind = next(iter(cfg("features.injury_types")))
    assert feats.loc[int(first["match_id"]), f"home_injured_{kind}"] == 1
    assert feats.loc[int(first["match_id"]), f"away_injured_{kind}"] == 0  # listed league, nobody out
    earlier = matches[(matches["date"] < first["date"]) & (matches["league"] == first["league"])]
    assert feats.loc[earlier["match_id"], f"home_injured_{kind}"].isna().all()  # before any list: unknown


async def test_a_model_that_cant_load_doesnt_leave_the_ensemble_stale(monkeypatch, tmp_path) -> None:
    from backend import training

    for family in ("xgb", "nn"):
        (tmp_path / family).mkdir()
        (tmp_path / family / "meta.json").write_text("{}")
    monkeypatch.setattr(training, "MODEL_DIR", tmp_path)
    monkeypatch.setattr(training, "save_live_features", lambda upcoming: None)

    class Works:
        @classmethod
        def load(cls, folder):
            return cls()

        def predict(self, rows, variant):
            return rows[["match_id"]].assign(p_home=0.5, p_draw=0.3, p_away=0.2, p_over25=0.5, p_btts=0.5,
                                            exp_home_goals=1.4, exp_away_goals=1.0)

    class Broken:
        @classmethod
        def load(cls, folder):
            raise ImportError("torch is not installed")

    monkeypatch.setattr(ml, "MODEL_CLASSES", {"xgb": Works, "nn": Broken})
    monkeypatch.setattr(ml, "load_feature_groups", lambda folder: {})
    monkeypatch.setattr(ml, "load_league_choice", lambda folder: {})
    matches = two_leagues(2)
    last = matches["date"].max()
    matches.loc[matches["date"] == last, ["status", "home_goals", "away_goals"]] = ["scheduled", None, None]
    out = await training.ml_live_predictions(matches, last.date(), extra_inputs=None)
    assert "xgb_auto" in out and "ml_ensemble" in out and "nn_auto" not in out


def test_pattern_runs_build_features_with_the_extra_inputs() -> None:
    from pathlib import Path

    source = (Path(__file__).resolve().parents[1] / "backend" / "patterns.py").read_text(encoding="utf-8")
    assert "load_extra_inputs" in source and "news_players, europe, extra_inputs)" in source
