"""Phase 12 of the reviews (docs/review-phases.md): the ensemble and the neural net (model review ML 6, ML 7).

The ensemble averages each family's global model, and keeps a family only when it clearly lifts the ensemble: by at
least training.ensemble_min_gain, with the interval of the lift above zero. The neural net warms its learning rate up, stops on the bet markets alone and averages
several seeds.
"""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from backend.core.settings import cfg
from backend.models import ml
from backend.models.features import build_features
from backend.models.uncertainty import targets
from tests.test_review_phase5 import two_leagues

# ----------------------------------------------------------------------------- which families the ensemble keeps


def _backtest(match_ids: np.ndarray, p_home: np.ndarray) -> pd.DataFrame:
    rest = (1 - p_home) / 2
    return pd.DataFrame({"match_id": match_ids, "p_home": p_home, "p_draw": rest, "p_away": rest,
                         "p_over25": 0.5, "p_btts": 0.5, "exp_home_goals": 1.4, "exp_away_goals": 1.1})


def _data(n: int, seed: int = 0) -> tuple[np.ndarray, pd.DataFrame, np.ndarray]:
    rng = np.random.default_rng(seed)
    ids = np.arange(n)
    truth = rng.uniform(0.25, 0.65, n)  # the real chance of a home win
    home = rng.uniform(size=n) < truth
    results = pd.DataFrame({"match_id": ids, "home_goals": np.where(home, 2, 0), "away_goals": np.where(home, 0, 1)})
    return ids, targets(results), truth


def test_a_family_that_adds_nothing_leaves_the_ensemble() -> None:
    ids, data, truth = _data(6000)
    rng = np.random.default_rng(1)
    good = _backtest(ids, np.clip(truth + rng.normal(0, 0.03, len(ids)), 0.05, 0.9))
    same = good.copy()  # a second family that only repeats the first
    kept, info = ml.choose_members({"xgb": good, "nn": same}, data)
    assert len(kept) == 1 and sum(not v["kept"] for v in info.values()) == 1


def test_families_that_help_each_other_both_stay() -> None:
    ids, data, truth = _data(20000, seed=2)
    rng = np.random.default_rng(3)
    a = _backtest(ids, np.clip(truth + rng.normal(0, 0.15, len(ids)), 0.05, 0.9))
    b = _backtest(ids, np.clip(truth + rng.normal(0, 0.15, len(ids)), 0.05, 0.9))  # independent errors
    kept, info = ml.choose_members({"xgb": a, "nn": b}, data)
    assert kept == ["xgb", "nn"]
    assert all(v["gain"]["mean"] >= cfg("training.ensemble_min_gain") and v["gain"]["low"] > 0 for v in info.values())


def test_a_member_stays_only_when_its_lift_is_clear() -> None:
    """2026-12-22: XGBoost's lift (0.0004 [0.0001, 0.0006]) is small but clear, so it stays; a lift of the same size
    whose interval reaches below zero doesn't, and neither does a clear lift under the bar."""
    bar = cfg("training.ensemble_min_gain")
    assert ml.clearly_helps({"mean": 0.00037, "low": 0.000101, "high": 0.000638})
    assert not ml.clearly_helps({"mean": 0.00037, "low": -0.0001, "high": 0.0008})
    assert not ml.clearly_helps({"mean": bar / 2, "low": bar / 4, "high": bar})
    assert not ml.clearly_helps({"mean": None, "low": None, "high": None})


def test_the_ensemble_is_built_from_the_global_models() -> None:
    assert cfg("training.ensemble_variant") == "global"


async def test_live_predictions_use_the_members_training_kept(monkeypatch, tmp_path) -> None:
    from backend import training

    for family in ("xgb", "nn"):
        (tmp_path / family).mkdir()
        (tmp_path / family / "meta.json").write_text("{}")
    monkeypatch.setattr(training, "MODEL_DIR", tmp_path)
    monkeypatch.setattr(training, "save_live_features", lambda upcoming: None)
    seen = []

    def model(p_home):
        class Model:
            @classmethod
            def load(cls, folder):
                return cls()

            def predict(self, rows, variant):
                seen.append(variant)
                return rows[["match_id"]].assign(p_home=p_home, p_draw=0.25, p_away=0.75 - p_home, p_over25=0.5,
                                                 p_btts=0.5, exp_home_goals=1.4, exp_away_goals=1.0)
        return Model

    monkeypatch.setattr(ml, "MODEL_CLASSES", {"xgb": model(0.5), "nn": model(0.3)})
    monkeypatch.setattr(ml, "load_feature_groups", lambda folder: {})
    monkeypatch.setattr(ml, "load_league_choice", lambda folder: {})
    matches = two_leagues(2)
    last = matches["date"].max()
    matches.loc[matches["date"] == last, ["status", "home_goals", "away_goals"]] = ["scheduled", None, None]

    out = await training.ml_live_predictions(matches, last.date(), extra_inputs=None)
    assert np.allclose(out["ml_ensemble"]["p_home"], 0.4)  # no choice saved yet: every family
    ml.save_ensemble(tmp_path, ["xgb"])
    assert json.loads((tmp_path / "ensemble.json").read_text()) == {"members": ["xgb"]}
    out = await training.ml_live_predictions(matches, last.date(), extra_inputs=None)
    assert np.allclose(out["ml_ensemble"]["p_home"], 0.5)  # only the kept family
    assert "nn" in out  # still predicted and shown, just not in the ensemble


# ----------------------------------------------------------------------------- the neural net

def test_the_learning_rate_warms_up_then_falls(settings_override) -> None:
    torch = pytest.importorskip("torch")
    settings_override({"training": {"nn": {"warmup_epochs": 3, "warmup_start_factor": 0.1}}})
    opt = torch.optim.AdamW([torch.nn.Parameter(torch.zeros(1))], lr=0.01)
    schedule = ml.NeuralMatchModel._schedule(opt, 10)
    rates = []
    for _ in range(10):
        rates.append(opt.param_groups[0]["lr"])
        opt.step()
        schedule.step()
    assert rates[0] == pytest.approx(0.001)
    assert rates[0] < rates[1] < rates[2] < rates[3] == pytest.approx(0.01)
    assert rates[-1] < rates[3]


def test_early_stopping_is_judged_on_the_bet_markets_alone() -> None:
    torch = pytest.importorskip("torch")
    outputs = (torch.zeros(4, 3), torch.zeros(4), torch.zeros(4), torch.zeros(4, 2))
    targets_ = (torch.zeros(4, dtype=torch.long), torch.ones(4), torch.zeros(4), torch.full((4, 2), 9.0))
    full = float(ml.NeuralMatchModel._loss(outputs, targets_))
    bet = float(ml.NeuralMatchModel._loss(outputs, targets_, bet_only=True))
    assert bet == pytest.approx(np.log(3) + 2 * np.log(2), rel=1e-5) and full > bet
    assert cfg("training.nn.stop_on_bet_markets") is True


def test_the_net_averages_several_seeds_and_saves_them(settings_override, tmp_path) -> None:
    pytest.importorskip("torch")
    settings_override({"training": {"warmup_days": 30, "nn": {"epochs": 3, "patience": 2, "seeds": 2}}})
    rows = ml.training_rows(build_features(two_leagues(3)))
    model = ml.NeuralMatchModel(device="cpu").fit(rows, per_league=False, refit=True)
    assert len(model.nets) == 2 and len(model.member_epochs) == 2
    sample = rows.tail(20)
    single = [model._run(net, sample) for net in model.nets]
    assert not np.allclose(single[0]["p_home"], single[1]["p_home"])  # different seeds, different nets
    averaged = model.predict(sample)
    assert np.allclose(averaged["p_home"], (single[0]["p_home"] + single[1]["p_home"]) / 2, atol=1e-6)
    assert np.allclose(averaged[["p_home", "p_draw", "p_away"]].sum(axis=1), 1, atol=1e-5)

    model.save(tmp_path)
    loaded = ml.NeuralMatchModel.load(tmp_path)
    assert len(loaded.nets) == 2
    assert np.allclose(loaded.predict(sample)["p_home"], averaged["p_home"], atol=1e-5)


def test_a_net_saved_before_the_seeds_still_loads(settings_override, tmp_path) -> None:
    torch = pytest.importorskip("torch")
    settings_override({"training": {"warmup_days": 30, "nn": {"epochs": 2, "patience": 1, "seeds": 1}}})
    rows = ml.training_rows(build_features(two_leagues(3)))
    model = ml.NeuralMatchModel(device="cpu").fit(rows, per_league=False)
    # the old file layout: one state under "global", no "members" in meta.json
    torch.save({"global": {k: v.cpu() for k, v in model.nets[0].state_dict().items()}}, tmp_path / "nets.pt")
    (tmp_path / "meta.json").write_text(json.dumps({"pre": model.pre.state(), "epochs": model.epochs, "leagues": []}))
    loaded = ml.NeuralMatchModel.load(tmp_path)
    assert len(loaded.nets) == 1
    assert np.allclose(loaded.predict(rows.tail(5))["p_home"], model.predict(rows.tail(5))["p_home"], atol=1e-5)
