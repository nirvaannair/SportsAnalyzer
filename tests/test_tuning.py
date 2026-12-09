"""Automatic tuning of the model settings (backend/models/tuning.py) and the tuned-settings layer."""

from __future__ import annotations

import json
import math
import random
from types import SimpleNamespace

import numpy as np
import pytest

from backend.core import settings as settings_module
from backend.core.settings import cfg
from backend.models import ml, tuning
from backend.models.features import build_features
from tests.test_ml import two_leagues

BEST_ETA = 0.05


def _report():
    return SimpleNamespace(stage=lambda *a: None, finish_model=lambda: None, results={})


@pytest.fixture
def feats(settings_override):
    settings_override({"training": {"warmup_days": 30, "auto_select_holdout_seasons": 1},
                       "tuning": {"search_seasons": 2, "confirm_seasons": 1, "confirm_seeds": 1, "top_k": 3,
                                  "xgb": {"trials": 16, "max_minutes": 5}, "refine_share": 0.5,
                                  "min_gain": 0.0003}})
    return build_features(two_leagues(5))


def _fake_walk_forward(seen: list, depends_on_eta: bool = True):
    """A stand-in back-test: the better XGBoost's eta is (closest to BEST_ETA, read through cfg like the real model),
    the more probability it puts on what happened. Records the seasons each call saw."""
    def walk_forward(data, family, first, report, per_league=True):
        seen.append((first, int(data["season"].max())))
        eta = cfg("training.xgb.params")["eta"]
        skill = math.exp(-abs(math.log(eta / BEST_ETA))) if depends_on_eta else 0.5
        rows = ml.training_rows(data)
        rows = rows[rows["season"] >= first].reset_index(drop=True)
        noise = np.random.default_rng(len(seen)).normal(0, 0.02, len(rows))
        p_true = np.clip(0.36 + 0.2 * skill + noise, 0.34, 0.9)
        probs = np.repeat(((1 - p_true) / 2)[:, None], 3, axis=1)
        probs[np.arange(len(rows)), rows["y_1x2"].to_numpy(int)] = p_true
        side = 0.5 + 0.2 * skill
        preds = rows[["match_id"]].assign(
            p_home=probs[:, 0], p_draw=probs[:, 1], p_away=probs[:, 2],
            p_over25=np.where(rows["y_over25"] == 1, side, 1 - side),
            p_btts=np.where(rows["y_btts"] == 1, side, 1 - side), exp_home_goals=1.3, exp_away_goals=1.1)
        return {"global": preds}, None
    return walk_forward


def test_tuning_finds_better_settings_and_never_sees_the_held_out_seasons(monkeypatch, feats) -> None:
    seen: list = []
    monkeypatch.setattr(ml, "walk_forward", _fake_walk_forward(seen))
    monkeypatch.setattr(settings_module, "overrides", lambda: {})
    result = tuning.tune_family(feats, "xgb", _report(), random.Random(1))

    seasons = sorted(int(s) for s in ml.training_rows(feats)["season"].unique())
    held_out = seasons[-1]
    assert all(last < held_out for _, last in seen)  # the reported seasons are never used to choose
    search, confirm = result["search_seasons"], result["confirm_seasons"]
    assert max(search) < min(confirm) < held_out
    assert result["tries"][0]["current"] and result["tries"][0]["values"]["params.eta"] == cfg("training.xgb.params")["eta"]
    assert result["adopted"] is True
    adopted = result["adopt"]["params.eta"]
    assert abs(math.log(adopted / BEST_ETA)) < abs(math.log(cfg("training.xgb.params")["eta"] / BEST_ETA))
    assert result["winner"]["gain_interval"]["clear"]


def test_nothing_is_adopted_when_no_setting_helps(monkeypatch, feats) -> None:
    monkeypatch.setattr(ml, "walk_forward", _fake_walk_forward([], depends_on_eta=False))
    monkeypatch.setattr(settings_module, "overrides", lambda: {})
    result = tuning.tune_family(feats, "xgb", _report(), random.Random(1))
    assert result["adopted"] is False and result["adopt"] is None


def test_settings_the_owner_changed_are_never_tuned(monkeypatch, settings_override) -> None:
    monkeypatch.setattr(settings_module, "overrides", lambda: {"training": {"xgb": {"params": {"eta": 0.02}}}})
    assert "params.eta" not in tuning.space("xgb")
    assert "params.max_depth" in tuning.space("xgb")


def test_drawn_values_stay_in_their_ranges() -> None:
    rng = random.Random(3)
    for family in ("xgb", "nn"):
        for key, spec in cfg("tuning.space")[family].items():
            for _ in range(50):
                value = tuning.draw(spec, rng)
                near = tuning.nudge(spec, value, rng, cfg("tuning.refine_scale"))
                for v in (value, near):
                    if "choices" in spec:
                        assert v in spec["choices"], key
                    else:
                        assert spec["low"] <= v <= spec["high"], key
                        assert not spec.get("int") or isinstance(v, int), key


def test_as_patch_nests_dotted_keys() -> None:
    assert tuning.as_patch("xgb", {"params.eta": 0.05, "rounds": 10}) == {
        "training": {"xgb": {"params": {"eta": 0.05}, "rounds": 10}}}


def test_a_trial_changes_settings_only_inside_its_block(settings_override) -> None:
    before = cfg("training.xgb.params")["eta"]
    with settings_module.trial(tuning.as_patch("xgb", {"params.eta": 0.077})):
        assert cfg("training.xgb.params")["eta"] == 0.077
        assert cfg("training.xgb.params")["max_depth"] == settings_module.defaults()["training"]["xgb"]["params"][
            "max_depth"]  # the rest of the table is kept
    assert cfg("training.xgb.params")["eta"] == before


def test_tuned_values_sit_between_the_defaults_and_the_owners_changes(monkeypatch, tmp_path) -> None:
    local = tmp_path / "settings.local.json"
    monkeypatch.setattr(settings_module, "LOCAL_FILE", local)
    settings_module._cache["stamp"] = None
    settings_module.save_tuned({"training": {"xgb": {"params": {"eta": 0.061, "max_depth": 6}},
                                             "gone": {"old": 1}}}, {"at": "2026-12-09T00:00:00+00:00"})
    assert cfg("training.xgb.params")["eta"] == 0.061
    assert "gone" not in settings_module.settings()["training"]  # keys settings.toml no longer has are dropped
    local.write_text(json.dumps({"training": {"xgb": {"params": {"eta": 0.02}}}}), encoding="utf-8")
    settings_module._cache["stamp"] = None
    assert cfg("training.xgb.params")["eta"] == 0.02  # the owner's change wins
    assert cfg("training.xgb.params")["max_depth"] == 6  # tuned values the owner didn't touch stay
    settings_module._cache["stamp"] = None


def test_an_unreadable_tuned_file_means_no_tuning() -> None:
    settings_module.TUNED_FILE.write_text("{not json", encoding="utf-8")
    settings_module._cache["stamp"] = None
    assert settings_module.tuned_values() == {}
    assert cfg("training.xgb.params")["eta"] == settings_module.defaults()["training"]["xgb"]["params"]["eta"]


def test_when_tuning_is_due(settings_override) -> None:
    settings_override({"tuning": {"enabled": True, "every_days": 28, "on_group_change": True}})
    groups = {"af_stats": True, "news": False}
    assert tuning.due(groups, ["xgb"]) == "never tuned"
    from datetime import UTC, datetime, timedelta

    now = datetime.now(UTC)
    settings_module.save_tuned({}, {"at": now.isoformat(), "groups": ["af_stats"], "families": {"xgb": {}}})
    assert tuning.due(groups, ["xgb"]) is None
    assert tuning.due(groups, ["xgb"], forced=True) == "asked for in this run"
    assert "groups changed" in tuning.due({"af_stats": True, "news": True}, ["xgb"])
    assert "nn never tuned" in tuning.due(groups, ["xgb", "nn"])
    settings_module.save_tuned({}, {"at": (now - timedelta(days=30)).isoformat(), "groups": ["af_stats"],
                                    "families": {"xgb": {}}})
    assert "30 days old" in tuning.due(groups, ["xgb"])
    settings_override({"tuning": {"enabled": False}})
    assert tuning.due(groups, ["xgb"], forced=True) is None


def test_run_writes_only_what_was_adopted(monkeypatch, feats) -> None:
    monkeypatch.setattr(ml, "walk_forward", _fake_walk_forward([]))
    monkeypatch.setattr(settings_module, "overrides", lambda: {})
    report = _report()
    out = tuning.run(feats, {"af_stats": True}, ["xgb"], report, forced=True)
    assert out["ran"] and out["families"]["xgb"]["adopted"]
    saved = settings_module.tuned()
    assert "eta" in saved["values"]["training"]["xgb"]["params"]
    assert saved["meta"]["groups"] == ["af_stats"] and saved["meta"]["families"]["xgb"]["adopted"]
    assert tuning.PROGRESS_KEY not in report.results


def test_a_saved_neural_net_loads_with_its_own_shape(settings_override) -> None:
    pytest.importorskip("torch")
    settings_override({"training": {"nn": {"width": 64, "blocks": 3}}})
    net = ml._build_net(10)
    shape = ml.net_shape(net.state_dict())
    assert shape == {"width": 64, "blocks": 3}
    settings_override({"training": {"nn": {"width": 256, "blocks": 1}}})  # tuning changed the settings since
    again = ml._build_net(10, shape)
    again.load_state_dict(net.state_dict())  # would fail on a size mismatch
