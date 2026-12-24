"""What a training run stores, and in which order (2026-12-25). A model's back-test and its chances for upcoming matches
change in one step: the pick correction is learned from the one and applied to the other, so a strategy that bets while a
run ends must never see the new one next to the old one. And the inputs the pages explain the chances from are saved before
the first new model."""

from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from backend import pipeline, training
from backend.collector import fdorg_matches
from backend.database import engine
from backend.evaluation import metrics, picks
from backend.models import chances, data, extra_inputs, features, ml, uncertainty

_steps: list = []
MATCHES = pd.DataFrame({"match_id": [1, 2], "date": pd.to_datetime(["2026-12-01", "2026-12-30"]), "season": 2026,
                        "status": ["finished", "scheduled"], "league": "ENG1", "home_goals": [1, None], "away_goals": [0, None]})


def _preds(p_home: float) -> pd.DataFrame:
    return pd.DataFrame({"match_id": [1], "p_home": [p_home]})


class _Model:
    def fit(self, rows, progress=None, refit=False):
        return self

    def save(self, folder) -> None:
        _steps.append(f"{folder.name} model")


class _BreaksInTheFinalFit(_Model):
    def fit(self, rows, progress=None, refit=False):
        raise RuntimeError("out of memory")


class _Chooser:
    def all_choices(self) -> dict:
        return {}

    summary = all_choices


class _Reporter:
    def __init__(self, run_id, results) -> None:
        self.results = results

    def stage(self, *what) -> None:
        pass

    def finish_model(self) -> None:
        pass


@pytest.fixture
def run(monkeypatch, tmp_path):
    """Runs `_train` with stand-ins for the data and the models. Gives the steps other programs can see: saved files, what
    each transaction stored, and the pattern search."""
    steps = _steps
    steps.clear()

    class Session:
        def __init__(self) -> None:
            self.stored: list[str] = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *error) -> bool:
            return False

        async def commit(self) -> None:
            steps.append(self.stored)

    async def store(session, name, kind, preds, params, scores, trained_until) -> int:
        session.stored.append(f"{name} {kind}")
        return 1

    def gives(value):
        async def load(*args):
            return value
        return load

    nothing = pd.DataFrame()
    monkeypatch.setattr(engine, "AsyncSessionFactory", Session)
    monkeypatch.setattr(pipeline, "_store", store)
    monkeypatch.setattr(picks, "evidence", gives({}))
    monkeypatch.setattr(chances, "load_rated_matches", gives(MATCHES))
    monkeypatch.setattr(data, "load_lineups", gives((nothing, None)))
    for name in ("load_news_mentions", "load_news_players", "load_team_stats", "load_injuries"):
        monkeypatch.setattr(data, name, gives(nothing))
    monkeypatch.setattr(fdorg_matches, "load_europe", gives(nothing))
    monkeypatch.setattr(extra_inputs, "load_extra_inputs", gives({}))
    monkeypatch.setattr(metrics, "load_prices", gives(nothing))
    monkeypatch.setattr(metrics, "evaluate", lambda *args: {})
    monkeypatch.setattr(features, "build_features", lambda *args: MATCHES)
    monkeypatch.setattr(features, "apply_feature_groups", lambda frame, groups: frame.assign(blanked=True))
    monkeypatch.setattr(uncertainty, "targets", lambda frame: frame)
    monkeypatch.setattr(ml, "training_rows", lambda frame: frame)
    monkeypatch.setattr(ml, "upcoming_rows", lambda frame, day: frame)
    monkeypatch.setattr(ml, "walk_forward", lambda *args: ({"global": _preds(0.4)}, _Chooser()))
    monkeypatch.setattr(ml, "predict_variants", lambda *args: {"global": _preds(0.5)})
    monkeypatch.setattr(ml, "choose_members", lambda *args: (["reg"], {}))
    monkeypatch.setattr(ml, "ensemble", lambda frames: frames[0].copy())
    for name in ("save_ensemble", "save_feature_groups", "save_league_choice"):
        monkeypatch.setattr(ml, name, lambda *args: None)
    monkeypatch.setattr(training, "MODEL_DIR", tmp_path)
    monkeypatch.setattr(training, "_Reporter", _Reporter)
    monkeypatch.setattr(training, "_score", lambda scores: {"logloss_1x2": 1.0})
    monkeypatch.setattr(training, "_tune", lambda *args: {})
    monkeypatch.setattr(training, "save_live_features",
                        lambda frame: steps.append("blanked inputs" if "blanked" in frame else "every input"))
    monkeypatch.setattr(training, "previous_selection", gives(None))
    monkeypatch.setattr(training, "_statistical_backtests", gives({}))

    async def train(adopted: bool = False, xgb: type = _Model) -> list:
        async def patterns(run_id, feats, live, upcoming, report) -> dict:
            steps.append("pattern search")
            if adopted:
                live["ml_ensemble"] = _preds(0.45)
            return {}

        monkeypatch.setattr(training, "_patterns", patterns)
        monkeypatch.setattr(ml, "MODEL_CLASSES", {"reg": _Model, "xgb": xgb})
        await training._train(1, ["reg", "xgb"], 2025, date(2026, 12, 25), {})
        return steps

    train.steps = steps
    return train


async def test_each_back_test_and_its_chances_change_in_one_transaction(run) -> None:
    assert await run() == ["every input", "reg model", ["reg backtest", "reg live"], "xgb model", ["xgb backtest", "xgb live"],
                           ["ml_ensemble backtest", "ml_ensemble live"], "pattern search"]


async def test_chances_changed_by_an_adopted_corrector_are_stored_again(run) -> None:
    assert (await run(adopted=True))[-2:] == ["pattern search", ["ml_ensemble live"]]


async def test_a_model_that_fails_in_its_final_fit_keeps_its_old_back_test_and_chances(run) -> None:
    with pytest.raises(RuntimeError, match="out of memory"):
        await run(xgb=_BreaksInTheFinalFit)
    assert run.steps == ["every input", "reg model", ["reg backtest", "reg live"]]
