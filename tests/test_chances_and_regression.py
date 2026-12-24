"""Chances created, the team ratings on them, and the regression model that learns from them (2026-12-24)."""

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from fastapi import HTTPException
from scipy.stats import poisson

from backend.api import routes_live
from backend.models import chances, ml, regression, tuning
from backend.models.data import CREATED_COLUMNS, OddsLeakError
from backend.models.dixon_coles import DixonColesModel
from backend.models.features import FEATURE_COLUMNS, _strength_ratings, build_features
from tests.test_ml import two_leagues
from tests.test_models import synthetic_league

CREATED = list(CREATED_COLUMNS)


def with_shots(seasons: int = 3, seed: int = 1) -> pd.DataFrame:
    """A league with shots on target that say more about the sides than the goals do."""
    rng = np.random.default_rng(seed)
    league = synthetic_league(seasons, seed=seed).assign(league="ENG1", country="England")
    skill = np.linspace(0.5, -0.5, 10)
    for side, other in (("home", "away"), ("away", "home")):
        mean = 4.5 * np.exp(skill[league[f"{side}_id"]] - np.linspace(0.4, -0.4, 10)[league[f"{other}_id"]])
        league[f"{side}_shots_target"] = rng.poisson(mean)
        league[f"{side}_goals"] = rng.binomial(league[f"{side}_shots_target"], 0.3)
    return league


@pytest.fixture
def few_rows(settings_override):
    settings_override({"features": {"chances": {"min_rows": 50}}, "training": {
        "min_league_rows": 100, "min_train_rows": 100, "warmup_days": 30}})


# ----------------------------------------------------------------------------------------------- chances created

def test_a_shot_on_target_is_worth_what_earlier_seasons_say(few_rows) -> None:
    league = with_shots()
    out = chances.add_created(league)
    first, later = out[out["season"] == 2020], out[out["season"] == 2022]
    assert (first["home_created"] == first["home_goals"]).all()  # nothing earlier to learn from: the goals
    slope = np.polyfit(later["home_shots_target"], (later["home_created"] - 0.3 * later["home_goals"]) / 0.7, 1)[0]
    assert slope == pytest.approx(0.3, abs=0.03)  # 30% of shots on target went in


def test_created_never_depends_on_later_seasons(few_rows) -> None:
    league = with_shots()
    changed = league.copy()
    last = changed["season"] == 2022
    changed.loc[last, ["home_goals", "away_goals"]] = 9
    before, after = chances.add_created(league), chances.add_created(changed)
    pd.testing.assert_frame_equal(before.loc[~last, CREATED], after.loc[~last, CREATED])


def test_without_match_stats_the_goals_count_and_unplayed_matches_have_none() -> None:
    league = synthetic_league(2)
    league.loc[league.index[-5:], "status"] = "scheduled"
    out = chances.add_created(league)
    played = out["status"] == "finished"
    assert (out.loc[played, "home_created"] == out.loc[played, "home_goals"]).all()
    assert out.loc[~played, CREATED].isna().all().all()


def test_provider_stats_fill_gaps_and_measured_xg_is_averaged_in(few_rows) -> None:
    league = with_shots(2)
    late = league.index[league["season"] == 2021][:3]
    league.loc[late, "home_shots_target"] = None
    rows = [{"match_id": league.loc[i, "match_id"], "team_id": league.loc[i, "home_id"], "on_target": on, "big_chances": np.nan,
             "xg": xg} for i, on, xg in zip(late, (8, 8, np.nan), (np.nan, 3.0, 3.0), strict=True)]
    out = chances.add_created(league, pd.DataFrame(rows)).loc[late]
    goals = league.loc[late, "home_goals"].astype(float)
    worth = ((out["home_created"] - 0.3 * goals) / 0.7).tolist()
    assert worth[0] == pytest.approx(8 * 0.3, abs=0.4)        # the provider's count where football-data has none
    assert worth[1] == pytest.approx((worth[0] + 3.0) / 2)    # shots and xG count the same
    assert worth[2] == pytest.approx(3.0)                     # xG alone where nothing else is known


async def test_the_first_provider_with_a_value_wins(monkeypatch) -> None:
    raw = pd.DataFrame({"match_id": [1, 2], "team_id": [10, 10], "af_shots_on_goal": [5.0, np.nan],
                        "bz_shots_on_target": [6.0, 7.0], "bz_big_chances": [1.0, np.nan], "bz_xg": [np.nan, 1.5],
                        "af_expected_goals": [1.1, 1.2]})

    async def stats(session, keys):
        assert set(keys) == set(raw.columns) - {"match_id", "team_id"}
        return raw

    monkeypatch.setattr("backend.models.extra_inputs.load_team_stats", stats)
    out = await chances.load_attempts(None)
    assert out["on_target"].tolist() == [5.0, 7.0] and out["xg"].tolist() == [1.1, 1.5]


# ------------------------------------------------------------------------------------------- ratings and goals model

def test_ratings_on_chances_use_earlier_matches_only(few_rows) -> None:
    league = with_shots()
    target = league.index[league["season"] == 2022][20]
    changed = league.copy()
    changed.loc[target, ["home_goals", "away_goals", "home_shots_target", "away_shots_target"]] = [9, 0, 20, 0]
    base, after = (build_features(m).set_index("match_id") for m in (league, changed))
    upto = league.loc[league["date"] <= league.loc[target, "date"], "match_id"]
    columns = [c for c in FEATURE_COLUMNS if "cre" in c]
    assert len(columns) == 21  # three speeds: attack and defence of both sides, both expected, and the gap
    pd.testing.assert_frame_equal(base.loc[upto, columns], after.loc[upto, columns])
    assert not base[columns].equals(after[columns])


def test_a_new_season_pulls_ratings_back_to_the_start() -> None:
    league = with_shots()
    first = league[league["season"] == 2021].drop_duplicates("home_id").iloc[0]
    kept, pulled = (_strength_ratings(league, "home_goals", "away_goals", "x_", label="x", start_level=1.3, k=0.03,
                                      summer_pull=pull).set_index("match_id") for pull in (0.0, 1.0))
    assert abs(kept.loc[first["match_id"], "home_x_att"]) > 0.01
    assert pulled.loc[first["match_id"], "home_x_att"] == 0.0  # pulled all the way


def test_dixon_coles_learns_from_chances_created(few_rows) -> None:
    league = chances.add_created(with_shots())
    end = league["date"].max() + pd.Timedelta(days=1)
    lucky = league.copy()  # the same goals, but side 9 creates far more
    lucky.loc[lucky["home_id"] == 9, "home_created"] += 2
    base, after = (DixonColesModel().fit(m, as_of=end) for m in (league, lucky))
    assert after.attack[after.teams[9]] > base.attack[base.teams[9]] + 0.2


# ------------------------------------------------------------------------------------------------- the regression

def test_score_numbers_are_the_poisson_chances() -> None:
    says = regression.score_numbers([1.6, 1.3], [1.1, 1.3])
    goals = np.arange(11)
    grid = np.outer(poisson.pmf(goals, 1.6), poisson.pmf(goals, 1.1))
    win, draw, defeat = np.tril(grid, -1).sum(), np.trace(grid), np.triu(grid, 1).sum()
    total = goals[:, None] + goals[None, :]
    assert says["win"][0] == pytest.approx(np.log(win / defeat))
    assert says["draw"][0] == pytest.approx(np.log(draw / np.sqrt(win * defeat)))
    assert 1 / (1 + np.exp(-says["over25"][0])) == pytest.approx(grid[total >= 3].sum(), abs=1e-4)
    assert 1 / (1 + np.exp(-says["btts"][0])) == pytest.approx(grid[1:, 1:].sum(), abs=1e-4)
    assert says["win"][1] == pytest.approx(0)  # level sides


def test_regression_predicts_saves_and_loads(few_rows, tmp_path) -> None:
    feats = build_features(two_leagues(4))
    events: list[dict] = []
    preds, chooser = ml.walk_forward(feats, "reg", 2022, events.append)
    assert set(preds) == {"global"} and chooser.summary() == {}  # one model for all leagues
    frame = preds["global"]
    assert len(frame) == (feats["season"] >= 2022).sum()
    assert np.allclose(frame[["p_home", "p_draw", "p_away"]].sum(axis=1), 1)
    assert frame[["p_over25", "p_btts"]].gt(0).all().all() and frame[["p_over25", "p_btts"]].lt(1).all().all()
    assert events and {"fold", "season", "step", "train_loss", "val_loss"} <= set(events[-1])

    model = ml.MODEL_CLASSES["reg"]().fit(ml.training_rows(feats))
    again = ml.MODEL_CLASSES["reg"]().fit(ml.training_rows(feats))
    model.save(tmp_path / "reg")
    sample = feats.tail(30)
    expected = model.predict(sample)
    pd.testing.assert_frame_equal(expected, again.predict(sample))  # no random numbers
    pd.testing.assert_frame_equal(expected, ml.MODEL_CLASSES["reg"].load(tmp_path / "reg").predict(sample))
    assert model.predict(sample.iloc[:0]).empty


def test_regression_beats_guessing_and_ranks_the_sides(few_rows) -> None:
    feats = build_features(with_shots(4))
    frame = ml.walk_forward(feats, "reg", 2022)[0]["global"].merge(feats[["match_id", "y_1x2", "home_id"]] if "home_id" in feats
                                                                  else feats[["match_id", "y_1x2"]], on="match_id")
    loss = ml.logloss_1x2(frame, frame["y_1x2"]).mean()
    share = feats.loc[feats["season"] < 2022, "y_1x2"].value_counts(normalize=True)
    assert loss < -np.log(frame["y_1x2"].map(share)).mean() - 0.02


def test_regression_skips_blank_inputs_and_refuses_odds(few_rows, monkeypatch) -> None:
    feats = build_features(two_leagues(3))
    model = regression.RegressionMatchModel().fit(ml.training_rows(feats))
    assert "home_coach_days" not in model.features and "home_cre_att" in model.features
    monkeypatch.setattr(regression, "FEATURE_COLUMNS", (*FEATURE_COLUMNS, "implied_home"))
    with pytest.raises(OddsLeakError):
        regression.RegressionMatchModel().fit(ml.training_rows(feats).assign(implied_home=0.5))


def test_the_regression_explains_what_it_says(few_rows) -> None:
    from backend.api.routes_live import describe

    feats = build_features(two_leagues(4))
    model = regression.RegressionMatchModel().fit(ml.training_rows(feats))
    row = feats.tail(1)
    variant, names, push = model.contributions(row)
    x = model.pre.transform(model._design(row))
    numbers = regression.score_numbers(*model._expected_goals(x))
    assert variant == "global" and len(names) == push["btts"].size - 1
    for market, pushes in push.items():  # the pushes of all inputs plus the average match = what the model says
        said = (model._raw(market, x) + model._raw(f"score {market}", model._score_inputs(market, numbers)))[0] / 2
        assert np.atleast_1d(pushes.sum(axis=-1)) == pytest.approx(said, abs=1e-5)
    assert describe("home_cre_slow_att") == {"side": "home", "base": "cre_slow_att", "kind": "Team strength",
                                             "label": "attack rating, chances created, long run"}


def test_inputs_older_than_the_model_say_so_instead_of_failing(monkeypatch) -> None:
    """Seen on 2026-12-25: the first run with the new ratings, explained from inputs saved before they existed."""
    model = SimpleNamespace(features=["elo_diff", "rating_cre_home"])
    monkeypatch.setattr(routes_live, "_explainer", lambda: {"family": "reg", "model": model, "groups": {}, "choice": {}})
    with pytest.raises(HTTPException, match="older than the trained model"):
        routes_live.explain_row(pd.DataFrame({"match_id": [1], "elo_diff": [120.0]}))


def test_a_model_without_league_copies_has_one_set_of_predictions(few_rows) -> None:
    feats = build_features(two_leagues(3))
    model = ml.MODEL_CLASSES["reg"]().fit(ml.training_rows(feats))
    assert set(ml.predict_variants("reg", model, feats.tail(5), {})) == {"global"}
    assert ml.has_league_models("xgb") and not ml.has_league_models("reg")


# ----------------------------------------------------------------------------------------------------------- tuning

def test_a_new_family_is_tuned_alone(monkeypatch, tmp_path) -> None:
    from backend.core import settings as settings_module

    saved: dict = {}
    before = {"at": pd.Timestamp.now(tz="UTC").isoformat(), "groups": ["af_stats"],
              "families": {"xgb": {"adopted": True, "gain": 0.001}, "nn": {"adopted": False, "gain": None}}}
    monkeypatch.setattr(settings_module, "tuned", lambda: {"meta": before, "values": {}})
    monkeypatch.setattr(settings_module, "save_tuned", lambda values, meta: saved.update(meta))
    asked: list[str] = []
    monkeypatch.setattr(tuning, "tune_family", lambda feats, family, report: asked.append(family) or {"adopted": False})

    class Report:
        results: dict = {}

    out = tuning.run(pd.DataFrame(), {"af_stats": True}, ["reg", "xgb", "nn"], Report())
    assert asked == ["reg"] and out["why"] == "reg never tuned"
    assert saved["at"] == before["at"] and set(saved["families"]) == {"reg", "xgb", "nn"}  # the others keep their turn
    asked.clear()
    tuning.run(pd.DataFrame(), {"news": True}, ["reg", "xgb", "nn"], Report())  # the inputs changed: everyone
    assert asked == ["reg", "xgb", "nn"]
