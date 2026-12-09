"""Phase 11 of the reviews (docs/review-phases.md): uncertainty on every model comparison, used in decisions.

ML 9: the Models page compares every model with the betting model on the same matches, with an interval. ML 3: an
input group is kept only when the interval of its gain lies above zero, over several seeds, and the live inputs
change only when two runs agree. ML 5: the forward-test temperature is shrunk towards 1 and used only when its
interval excludes 1. ML 7: a league gets its own model only when the paired interval favours it.
"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from backend.core.settings import cfg
from backend.models import ml
from backend.models.uncertainty import interval, market_match_losses, paired
from tests.test_review_phase9 import busy_leagues

# ----------------------------------------------------------------------------- the interval


def test_interval_says_when_a_difference_is_clear() -> None:
    rng = np.random.default_rng(0)
    noise = rng.normal(0.0002, 0.5, 300)  # the size of difference that used to switch a league
    assert not interval(noise)["clear"]
    clear = interval(rng.normal(0.05, 0.1, 2000))
    assert clear["clear"] and clear["low"] > 0 and clear["low"] < clear["mean"] < clear["high"]
    assert interval([1.0])["clear"] is False


def test_paired_losses_per_market_and_on_common_matches() -> None:
    data = pd.DataFrame({"match_id": [1, 2, 3], "y_1x2": [0, 1, 2], "y_over25": [1, 0, 1], "y_btts": [1, 1, 0]})
    good = pd.DataFrame({"match_id": [1, 2, 3], "p_home": [0.6, 0.2, 0.2], "p_draw": [0.2, 0.6, 0.2],
                         "p_away": [0.2, 0.2, 0.6], "p_over25": [0.7, 0.3, 0.7], "p_btts": [0.7, 0.7, 0.3]})
    flat = good.assign(p_home=1 / 3, p_draw=1 / 3, p_away=1 / 3, p_over25=0.5, p_btts=0.5)
    a = market_match_losses(good, data, ["1x2", "ou25", "btts"])
    b = market_match_losses(flat[flat["match_id"] != 3], data, ["1x2", "ou25", "btts"])
    assert list(a.columns) == ["match_id", "1x2", "ou25", "btts", "loss"]
    result = paired(a, b)
    assert result["n"] == 2 and result["mean"] > 0  # the sharper model is better on the matches both have


# ----------------------------------------------------------------------------- ML 7: the league chooser

def test_a_league_keeps_the_global_model_on_a_difference_chance_explains() -> None:
    rng = np.random.default_rng(1)
    chooser = ml.LeagueChooser()
    global_loss = rng.normal(1.0, 0.5, 400)
    chooser.update("ENG1", "global", global_loss)
    chooser.update("ENG1", "league", global_loss - 0.0003 + rng.normal(0, 0.3, 400))  # "better" by noise
    chooser.update("ESP1", "global", global_loss)
    chooser.update("ESP1", "league", global_loss - 0.05 + rng.normal(0, 0.05, 400))  # clearly better
    assert chooser.all_choices() == {"ENG1": "global", "ESP1": "league"}
    summary = chooser.summary()
    assert summary["ESP1"]["difference"]["clear"] and not summary["ENG1"]["difference"]["clear"]
    assert summary["ENG1"]["n"] == 400


def test_the_chooser_judges_every_market_the_strategies_bet() -> None:
    assert set(cfg("training.league_switch_markets")) == {"1x2", "ou25", "btts"}


# ----------------------------------------------------------------------------- ML 3: input groups

def test_the_seed_offset_changes_the_seed_and_comes_back() -> None:
    base = ml.run_seed()
    with ml.seed_offset(2):
        assert ml.run_seed() == base + 2
    assert ml.run_seed() == base


def _fake_selection(monkeypatch, settings_override):
    """Selection with a fake back-test: af_stats clearly helps, coach only adds seed-dependent noise, the rest
    change nothing. Returns the list of (groups, seed) back-tests run."""
    from backend import training
    from backend.models import features

    feats = features.build_features(busy_leagues())
    calls: list[tuple[str, int]] = []

    def apply(frame, enabled):
        on = ",".join(sorted(g for g, v in enabled.items() if v))
        return frame.assign(_groups=on)

    def walk_forward(data, family, first, report, per_league=False):
        on, offset = data["_groups"].iloc[0], ml.run_seed() - cfg("training.seed")
        calls.append((on, offset))
        rows = data[(data["status"] == "finished") & (data["season"] >= first)]
        y = rows["y_1x2"].to_numpy().astype(int)
        p = np.full((len(rows), 3), 1 / 3)
        if on == "af_stats":
            p[np.arange(len(rows)), y] += 0.06
        elif on == "coach":
            rng = np.random.default_rng(100 + offset)
            p[np.arange(len(rows)), y] += rng.normal(0, 0.05, len(rows))
        p = np.clip(p, 0.01, None)
        p = p / p.sum(axis=1, keepdims=True)
        preds = pd.DataFrame({"match_id": rows["match_id"].to_numpy(), "p_home": p[:, 0], "p_draw": p[:, 1],
                              "p_away": p[:, 2], "p_over25": 0.5, "p_btts": 0.5})
        return {"global": preds}, None

    monkeypatch.setattr(features, "apply_feature_groups", apply)
    monkeypatch.setattr(ml, "walk_forward", walk_forward)
    monkeypatch.setattr(training, "group_coverage", lambda frame, group, first: 1.0)
    monkeypatch.setattr(training, "live_coverage", lambda frame, group: {"upcoming": None, "recent": None})
    settings_override({"training": {"auto_select_seeds": 2, "auto_select_holdout_seasons": 0, "warmup_days": 0}})
    report = SimpleNamespace(stage=lambda *a, **k: None, finish_model=lambda: None)
    return feats, report, calls


def test_a_group_is_kept_only_when_its_gain_is_clear_of_chance(monkeypatch, settings_override) -> None:
    from backend.training import select_feature_groups

    feats, report, calls = _fake_selection(monkeypatch, settings_override)
    chosen, tested = select_feature_groups(feats, report)
    assert chosen["af_stats"] and tested["groups"]["af_stats"]["gain_interval"]["clear"]
    assert not chosen["coach"] and not tested["groups"]["coach"]["verdict"]
    assert not chosen["news"]
    assert tested["seeds"] == 2
    assert {offset for _, offset in calls} == {0, 1}  # every back-test ran with both seeds
    assert len(calls) % 2 == 0


def test_the_live_inputs_change_only_when_two_runs_agree(monkeypatch, settings_override) -> None:
    from backend.training import select_feature_groups

    feats, report, _ = _fake_selection(monkeypatch, settings_override)
    previous = {"groups": {"af_stats": {"verdict": False, "kept": False}, "coach": {"verdict": True, "kept": True},
                           "news": {"verdict": False, "kept": False}}}
    chosen, tested = select_feature_groups(feats, report, previous=previous)
    assert not chosen["af_stats"] and "until the next run agrees" in tested["groups"]["af_stats"]["why"]
    assert chosen["coach"]  # the previous run kept it; this one disagrees, so it stays for now
    assert not chosen["news"]  # both runs agree
    again, _ = select_feature_groups(feats, report, previous=tested)
    assert again["af_stats"] and not again["coach"]  # the second run in a row agrees: now it changes


async def test_selection_reads_the_previous_finished_run(db_session) -> None:
    from backend.database.models import TrainingRun
    from backend.training import previous_selection

    old = TrainingRun(models=["xgb"], status="finished", results={"feature_selection": {"groups": {"news": {}}}})
    failed = TrainingRun(models=["xgb"], status="failed", results={"feature_selection": {"groups": {"x": {}}}})
    db_session.add_all([old, failed])
    await db_session.flush()
    assert await previous_selection(db_session, failed.id + 1) == {"groups": {"news": {}}}


# ----------------------------------------------------------------------------- ML 5: the temperature

def _forward(n: int, sharpen: float, seed: int = 0) -> tuple[np.ndarray, np.ndarray]:
    """n 1X2 predictions; the truth is drawn from the stated chances softened by 1/sharpen (sharpen > 1:
    the model is over-confident)."""
    from backend.forward import apply_temperature

    rng = np.random.default_rng(seed)
    probs = rng.dirichlet([2, 1.5, 1.5], n)
    truth = apply_temperature(probs, sharpen)
    outcome = np.array([rng.choice(3, p=row) for row in truth])
    return probs, outcome


def test_a_temperature_chance_explains_is_not_used(settings_override) -> None:
    from backend.forward import judge_temperature

    settings_override({"forward": {"calibration_min_matches": 100}})
    probs, outcome = _forward(200, 1.0)
    result = judge_temperature(probs, outcome)
    low, high = result["interval"]
    assert low < 1 < high and not result["active"]


def test_a_clear_temperature_is_used_and_shrunk_towards_one(settings_override) -> None:
    from backend.forward import judge_temperature

    settings_override({"forward": {"calibration_min_matches": 100}})
    probs, outcome = _forward(3000, 1.6, seed=1)
    result = judge_temperature(probs, outcome)
    assert result["interval"][0] > 1 and result["active"]
    assert 1 < result["temperature"] < result["fitted"]  # pulled towards 1 by the prior


# ----------------------------------------------------------------------------- ML 9: the Models page

def test_every_model_is_compared_with_the_betting_model_on_the_same_matches() -> None:
    from backend.evaluation.comparison import compare

    rng = np.random.default_rng(2)
    ids = np.arange(1000)
    base = pd.DataFrame({"match_id": ids, "1x2": rng.normal(1.0, 0.3, 1000), "ou25": rng.normal(0.68, 0.1, 1000),
                         "btts": rng.normal(0.69, 0.1, 1000)})
    worse = base.assign(**{"1x2": base["1x2"] + 0.02})
    noisy = base.assign(**{"1x2": base["1x2"] + rng.normal(0, 0.3, 1000)}).iloc[:800]
    result = compare({"ml_ensemble": base, "elo": worse, "nn": noisy}, "ml_ensemble")
    assert result["reference"] == "ml_ensemble" and set(result["models"]) == {"elo", "nn"}
    assert result["models"]["elo"]["1x2"]["clear"] and result["models"]["elo"]["1x2"]["mean"] == pytest.approx(0.02)
    assert not result["models"]["nn"]["1x2"]["clear"] and result["models"]["nn"]["1x2"]["n"] == 800
    assert compare({"elo": worse}, "ml_ensemble")["models"] == {}
