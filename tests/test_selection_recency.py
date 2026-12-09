"""Input selection with the live model and forward selection; recency weighting of training matches (2026-12-10)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from backend import training
from backend.models import features, ml

# A stand-in back-test: how much each set of groups lowers the per-match loss. a and b each help too little alone,
# together clearly; c only hurts.
EFFECT = {frozenset(): 0.0, frozenset("a"): 0.0002, frozenset("b"): 0.0002, frozenset("c"): -0.001,
          frozenset("ab"): 0.0012}


def _report():
    return SimpleNamespace(stage=lambda *a: None, finish_model=lambda: None)


def _setup(monkeypatch, settings_override, effect=EFFECT, **training_settings):
    settings_override({"training": {"auto_select_min_gain": 0.0003, "auto_select_seeds": 1,
                                    "auto_select_holdout_seasons": 0, "auto_select_seasons": 1,
                                    "auto_select_family": "xgb", "auto_select_stepwise": True,
                                    "auto_select_max_added": 3, **training_settings}})
    rng = np.random.default_rng(0)
    n = 4000
    feats = pd.DataFrame({"match_id": np.arange(n), "season": 2023, "status": "finished", "y_1x2": 0.0,
                          "date": pd.Timestamp("2023-09-01"), "noise": rng.normal(0, 0.05, n)})
    monkeypatch.setattr(features, "FEATURE_GROUPS", {"a": [], "b": [], "c": []})
    monkeypatch.setattr(features, "apply_feature_groups",
                        lambda data, groups: data.assign(on="".join(sorted(g for g, v in groups.items() if v))))
    monkeypatch.setattr(training, "group_coverage", lambda *a: 1.0)
    monkeypatch.setattr(training, "live_coverage", lambda *a: {})
    monkeypatch.setattr(ml, "training_rows", lambda data: data)
    seen: list[str] = []

    def walk_forward(data, family, first, report, per_league=True):
        seen.append(family)
        return {"global": data[["match_id", "on", "noise"]]}, None

    def losses(preds, data, markets):
        # loss per match = 1 - the set's effect + per-match noise (the same noise for every set: paired differences)
        effect = effect_of(preds["on"].iloc[0])
        out = pd.DataFrame({"match_id": preds["match_id"]})
        for m in markets:
            out[m] = 1.0 - effect + preds["noise"].to_numpy() + np.random.default_rng(len(seen)).normal(0, 0.002, len(out))
        return out

    def effect_of(on: str) -> float:
        return effect.get(frozenset(on), -0.002)

    monkeypatch.setattr(ml, "walk_forward", walk_forward)
    import backend.models.uncertainty as uncertainty

    monkeypatch.setattr(uncertainty, "market_match_losses", losses)
    return feats, seen


def test_groups_that_only_help_together_are_kept(monkeypatch, settings_override) -> None:
    feats, _ = _setup(monkeypatch, settings_override)
    chosen, tested = training.select_feature_groups(feats, _report(), models=["xgb", "nn"])
    assert not tested["groups"]["a"]["gain"] >= 0.0003  # too little alone ...
    assert chosen["a"] and chosen["b"] and not chosen["c"]  # ... but kept together
    assert sorted(tested["stepwise_kept"]) == ["a", "b"]
    assert "together" in tested["groups"]["b"]["why"]


def test_nothing_is_added_when_the_run_of_additions_does_not_clear_the_bar(monkeypatch, settings_override) -> None:
    weak = {**EFFECT, frozenset("ab"): 0.00025}
    feats, _ = _setup(monkeypatch, settings_override, effect=weak)
    chosen, tested = training.select_feature_groups(feats, _report(), models=["xgb"])
    assert not chosen["a"] and not chosen["b"]
    assert tested["stepwise"] and not any(s["clears"] for s in tested["stepwise"])


def test_forward_selection_can_be_switched_off(monkeypatch, settings_override) -> None:
    feats, _ = _setup(monkeypatch, settings_override, auto_select_stepwise=False)
    chosen, tested = training.select_feature_groups(feats, _report(), models=["xgb"])
    assert not chosen["a"] and not chosen["b"] and tested["stepwise"] == []


def test_a_new_verdict_still_waits_for_the_next_run_to_agree(monkeypatch, settings_override) -> None:
    feats, _ = _setup(monkeypatch, settings_override)
    previous = {"groups": {"a": {"verdict": False, "kept": False}}}
    chosen, tested = training.select_feature_groups(feats, _report(), previous=previous, models=["xgb"])
    assert not chosen["a"] and "until the next run agrees" in tested["groups"]["a"]["why"]


def test_groups_are_tested_with_the_live_ensembles_models(monkeypatch, tmp_path, settings_override) -> None:
    monkeypatch.setattr(training, "MODEL_DIR", tmp_path)
    settings_override({"training": {"auto_select_family": "live"}})
    assert training.selection_families(["xgb", "nn"]) == ["xgb"]  # nothing saved yet
    (tmp_path / "ensemble.json").write_text(json.dumps({"members": ["nn"]}))
    assert training.selection_families(["xgb", "nn"]) == ["nn"]
    assert training.selection_families(["xgb"]) == ["xgb"]  # the live family isn't trained in this run
    settings_override({"training": {"auto_select_family": "nn"}})
    assert training.selection_families(["xgb", "nn"]) == ["nn"]


def test_selection_uses_the_live_family(monkeypatch, tmp_path, settings_override) -> None:
    feats, seen = _setup(monkeypatch, settings_override, auto_select_family="live")
    monkeypatch.setattr(training, "MODEL_DIR", tmp_path)
    (tmp_path / "ensemble.json").write_text(json.dumps({"members": ["nn"]}))
    _, tested = training.select_feature_groups(feats, _report(), models=["xgb", "nn"])
    assert set(seen) == {"nn"} and tested["families"] == ["nn"]


# ----------------------------------------------------------------------------- recency weighting


def _rows(days: list[int]) -> pd.DataFrame:
    newest = pd.Timestamp("2026-12-01")
    return pd.DataFrame({"date": [newest - pd.Timedelta(days=d) for d in days]})


def test_recency_weights_halve_per_half_life(settings_override) -> None:
    settings_override({"training": {"xgb": {"recency_half_life_days": 365}}})
    w = ml.recency_weights(_rows([0, 365, 730]), "xgb")
    assert w[1] / w[0] == pytest.approx(0.5) and w[2] / w[0] == pytest.approx(0.25)
    assert w.mean() == pytest.approx(1.0)


def test_recency_weights_off_by_default() -> None:
    assert ml.recency_weights(_rows([0, 400]), "xgb") is None
    assert ml.recency_weights(_rows([0, 400]), "nn") is None


def test_recency_is_relative_to_the_newest_training_match(settings_override) -> None:
    settings_override({"training": {"nn": {"recency_half_life_days": 100}}})
    rows = _rows([100, 200])  # e.g. the fitting part; the newest training match is 100 days newer
    w = ml.recency_weights(rows, "nn", latest=pd.Timestamp("2026-12-01"))
    assert w[1] / w[0] == pytest.approx(0.5)


def test_the_neural_net_loss_is_unchanged_without_weights() -> None:
    torch = pytest.importorskip("torch")
    import torch.nn.functional as f

    torch.manual_seed(0)
    n = 32
    outputs = (torch.randn(n, 3), torch.randn(n), torch.randn(n), torch.randn(n, 2))
    targets = (torch.randint(0, 3, (n,)), torch.randint(0, 2, (n,)).float(), torch.randint(0, 2, (n,)).float(),
               torch.randint(0, 4, (n, 2)).float())
    from backend.core.settings import cfg

    old = (f.cross_entropy(outputs[0], targets[0]) + f.binary_cross_entropy_with_logits(outputs[1], targets[1])
           + f.binary_cross_entropy_with_logits(outputs[2], targets[2])
           + cfg("training.nn.goals_loss_weight") * f.poisson_nll_loss(outputs[3], targets[3], log_input=True))
    new = ml.NeuralMatchModel._loss(outputs, targets)
    assert float(new) == pytest.approx(float(old), rel=1e-6)
    assert float(ml.NeuralMatchModel._loss(outputs, targets, weights=torch.ones(n))) == pytest.approx(float(old), rel=1e-6)
    # weighting only the first half counts only those matches
    w = torch.cat([torch.ones(n // 2), torch.zeros(n // 2)])
    half = ml.NeuralMatchModel._loss(tuple(o[: n // 2] for o in outputs), tuple(t[: n // 2] for t in targets))
    assert float(ml.NeuralMatchModel._loss(outputs, targets, weights=w)) == pytest.approx(float(half), rel=1e-5)


def test_both_models_fit_with_recency_weights(settings_override) -> None:
    pytest.importorskip("xgboost")
    pytest.importorskip("torch")
    from tests.test_ml import two_leagues

    settings_override({"training": {"warmup_days": 30, "xgb": {"recency_half_life_days": 365, "rounds": 20},
                                    "nn": {"recency_half_life_days": 365, "epochs": 2, "seeds": 1}}})
    rows = ml.training_rows(features.build_features(two_leagues(3)))
    for family in ("xgb", "nn"):
        model = ml.MODEL_CLASSES[family](device="cpu").fit(rows, per_league=True, refit=True)
        preds = model.predict(rows.head(20), "league")
        assert len(preds) == 20 and preds[["p_home", "p_draw", "p_away"]].sum(axis=1).round(5).eq(1).all()
