"""Regression model: two ridge regressions on every input, averaged. Football data only, never odds.

A football result is mostly luck, so a simple model that is held back firmly (ridge: every weight is pulled towards
zero) predicts better than trees and nets given the same inputs. Both halves cover home/draw/away, Over/Under 2.5 and
both teams to score:

1. Outcomes: one logistic regression per market, from the inputs straight to the chance.
2. Goals: a Poisson regression of each side's chances created (backend/models/chances.py) gives the goals to expect
   from each side, those give the chance of every score, and one small logistic regression per market, fitted on the
   same matches, makes the chances honest. Chances created say more than goals, which are few and partly luck.

Next to the inputs both halves see what the team ratings on their own would say (`_design`): a regression can't work
out by itself that a goal more or less matters most when the sides are level.

One model for all leagues; the league is an input. No random numbers and no early stopping: the same matches always
give the same model, trained in seconds on the processor.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from scipy.special import expit, softmax
from scipy.stats import poisson

from backend.core.settings import cfg
from backend.models.data import CREATED_COLUMNS
from backend.models.features import FEATURE_COLUMNS, assert_features_odds_free
from backend.models.ml_base import (
    OUTPUT_COLUMNS,
    Preprocessor,
    Progress,
    empty_predictions,
    known_features,
    merge_meta,
    noop,
)

_OUTCOMES = {"1x2": "y_1x2", "over25": "y_over25", "btts": "y_btts"}  # market -> what it learns
_SCORES = {"1x2": ("win", "draw"), "over25": ("over25",), "btts": ("btts",)}  # market -> the score numbers it needs


def score_numbers(home: np.ndarray, away: np.ndarray) -> dict[str, np.ndarray]:
    """What two sides' expected goals say about each market, as log odds: win against defeat, draw against either,
    Over 2.5 and both teams to score. Each side's goals follow a Poisson distribution."""
    home, away = np.asarray(home, dtype=float), np.asarray(away, dtype=float)
    goals = np.arange(cfg("dixon_coles.max_goals") + 1)
    h, a = poisson.pmf(goals, home[:, None]), poisson.pmf(goals, away[:, None])
    draw = (h * a).sum(axis=1)
    win, defeat = (h * (a.cumsum(axis=1) - a)).sum(axis=1), (a * (h.cumsum(axis=1) - h)).sum(axis=1)
    both = -np.expm1(-home) * -np.expm1(-away)
    low = cfg("training.reg.min_chance")

    def logit(p: np.ndarray) -> np.ndarray:
        p = np.clip(p, low, 1 - low)
        return np.log(p) - np.log1p(-p)

    win, draw, defeat = (np.maximum(p, low) for p in (win, draw, defeat))
    return {"win": np.log(win / defeat), "draw": np.log(draw) - (np.log(win) + np.log(defeat)) / 2,
            "over25": logit(poisson.sf(2, home + away)), "btts": logit(both)}


class RegressionMatchModel:
    name = "reg"
    variants = ("global",)

    def __init__(self, device: str | None = None) -> None:
        """`device`: accepted like the other models, not used (it runs on the processor)."""
        self.features: list[str] = []  # the inputs with any value in the training matches
        self.centre: dict[str, float] = {}
        self.pre = Preprocessor([])
        self.linear: dict[str, tuple[np.ndarray, np.ndarray]] = {}  # part -> weights and constant

    def _gaps(self, frame: pd.DataFrame) -> dict[str, np.ndarray]:
        """How far apart the two sides are, and how many goals to expect in all, by the ratings."""
        first = next(iter(cfg("features.created_ratings")))
        total = np.log((frame[f"rating_{first}_home"] + frame[f"rating_{first}_away"]).to_numpy(dtype=float))
        return {"gap": frame[f"rating_{first}_gap"].to_numpy(dtype=float), "elo": frame["elo_diff"].to_numpy(dtype=float),
                "total": total}

    def _design(self, frame: pd.DataFrame) -> pd.DataFrame:
        """The inputs, what each set of ratings says about each market, and the size of the gaps between the sides."""
        extra: dict[str, np.ndarray] = {}
        for name in cfg("features.created_ratings"):
            says = score_numbers(frame[f"rating_{name}_home"], frame[f"rating_{name}_away"])
            extra.update({f"{name}: {market}": value for market, value in says.items()})
        for name, value in self._gaps(frame).items():
            away_from_usual = value - self.centre[name]
            extra[f"{name} squared"] = away_from_usual**2
            extra[f"{name} size"] = value if name == "total" else np.abs(away_from_usual)
        return pd.concat([frame[[*self.features, "league_code"]], pd.DataFrame(extra, index=frame.index)], axis=1)

    def _logistic(self, part: str, x: np.ndarray, y: np.ndarray, ridge: float) -> None:
        from sklearn.linear_model import LogisticRegression

        model = LogisticRegression(C=1 / (ridge * len(y)), max_iter=cfg("training.reg.max_iter"),
                                   tol=cfg("training.reg.tolerance")).fit(x, y)
        self.linear[part] = (model.coef_.astype(float), np.atleast_1d(model.intercept_).astype(float))

    def _poisson(self, part: str, x: np.ndarray, y: np.ndarray, ridge: float) -> None:
        from sklearn.linear_model import PoissonRegressor

        model = PoissonRegressor(alpha=ridge, max_iter=cfg("training.reg.max_iter"),
                                 tol=cfg("training.reg.goals_tolerance")).fit(x, y)
        self.linear[part] = (model.coef_[None].astype(float), np.atleast_1d(model.intercept_).astype(float))

    def _raw(self, part: str, x: np.ndarray) -> np.ndarray:
        weights, constant = self.linear[part]
        return x @ weights.T + constant

    def _chances(self, part: str, x: np.ndarray) -> np.ndarray:
        """One column per outcome of home/draw/away, or the one chance of a yes/no market."""
        raw = self._raw(part, x)
        return softmax(raw, axis=1) if raw.shape[1] > 1 else expit(raw)

    def _expected_goals(self, x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        home, away = (np.exp(self._raw(f"goals {side}", x)[:, 0]) for side in ("home", "away"))
        return home, away

    @staticmethod
    def _score_inputs(market: str, numbers: dict[str, np.ndarray]) -> np.ndarray:
        return np.column_stack([numbers[name] for name in _SCORES[market]])

    def fit(self, train: pd.DataFrame, progress: Progress = noop, per_league: bool = True,
            refit: bool = False) -> RegressionMatchModel:
        """`per_league` and `refit` are accepted like the other models: there are no league copies, and every match is
        always learned from."""
        self.features = [c for c in FEATURE_COLUMNS if c != "league_code" and train[c].notna().any()]
        assert_features_odds_free(self.features)
        self.centre = {name: float(value.mean()) for name, value in self._gaps(train).items()}
        design = self._design(train)
        self.pre = Preprocessor([c for c in design.columns if c != "league_code"]).fit(design)
        x = self.pre.transform(design)
        ridge = cfg("training.reg.ridge")

        def report(task: str, loss: float) -> None:  # nothing is held out: the training loss on both lines
            progress({"task": f"global · {task}", "step": 1, "steps": 1, "train_loss": loss, "val_loss": loss})

        for market, target in _OUTCOMES.items():
            y = train[target].to_numpy(dtype=int)
            self._logistic(market, x, y, ridge[market])
            report(market, _logloss(self._chances(market, x), y))
        for side, created in zip(("home", "away"), CREATED_COLUMNS, strict=True):
            y = train[created].fillna(train[f"{side}_goals"]).to_numpy(dtype=float)
            self._poisson(f"goals {side}", x, y, ridge["goals"])
        numbers = score_numbers(*self._expected_goals(x))
        for market, target in _OUTCOMES.items():
            y, says = train[target].to_numpy(dtype=int), self._score_inputs(market, numbers)
            self._logistic(f"score {market}", says, y, cfg("training.reg.calibration_ridge"))
            report(f"{market} from goals", _logloss(self._chances(f"score {market}", says), y))
        return self

    def predict(self, frame: pd.DataFrame, variant: str = "global") -> pd.DataFrame:
        if frame.empty:
            return empty_predictions()
        x = self.pre.transform(self._design(frame))
        home, away = self._expected_goals(x)
        numbers = score_numbers(home, away)
        chance = {m: (self._chances(m, x) + self._chances(f"score {m}", self._score_inputs(m, numbers))) / 2
                  for m in _OUTCOMES}
        values = np.column_stack([chance["1x2"], chance["over25"], chance["btts"], home, away])
        return pd.concat([frame[["match_id"]].reset_index(drop=True),
                          pd.DataFrame(values, columns=list(OUTPUT_COLUMNS))], axis=1)

    def _made_from(self, column: str) -> list[str]:
        """The inputs a column of `_design` is worked out from."""
        name, _, says = column.partition(": ")
        if says:  # what one set of ratings says about a market
            return [f"rating_{name}_gap"] if says in _SCORES["1x2"] else [f"rating_{name}_home", f"rating_{name}_away"]
        first = next(iter(cfg("features.created_ratings")))
        return {"gap": [f"rating_{first}_gap"], "elo": ["elo_diff"],
                "total": [f"rating_{first}_home", f"rating_{first}_away"]}.get(column.split(" ")[0], [column])

    def contributions(self, row: pd.DataFrame, league_choice: dict[str, str] | None = None) -> tuple[
            str, list[str], dict[str, np.ndarray]]:
        """How far each input moves one match away from the average match, in log odds, averaged over the two halves:
        ("global", input names, market -> one column per input and a last one for the average match). The rows of
        "1x2" are home, draw and away. The columns of a market add up to what the model says about it."""
        x = self.pre.transform(self._design(row)).astype(float)[0]
        columns = self.pre.sources()
        names = [*self.features, "league_code"]
        share = np.zeros((len(columns), len(names)))
        for i, column in enumerate(columns):
            made_from = self._made_from(column)
            share[i, [names.index(name) for name in made_from]] = 1 / len(made_from)
        (home, base_home), (away, base_away) = ((weights[0], constant[0]) for weights, constant in (
            self.linear["goals home"], self.linear["goals away"]))
        moved = {"home": float(x @ home), "away": float(x @ away)}

        def from_goals(market: str, by_home: float, by_away: float) -> np.ndarray:
            numbers = score_numbers(np.exp([base_home + by_home]), np.exp([base_away + by_away]))
            return self._raw(f"score {market}", self._score_inputs(market, numbers))[0]

        out = {}
        for market in _OUTCOMES:
            weights, constant = self.linear[market]
            level, one, other, both = (from_goals(market, h, a) for h in (0.0, moved["home"]) for a in (0.0, moved["away"]))
            # Each side's share of what the goals say: what it adds alone and on top of the other side, averaged.
            by_away, by_home = ((one - level) + (both - other)) / 2, ((other - level) + (both - one)) / 2
            pushes = weights * x
            for total, side, slopes in ((by_home, "home", home), (by_away, "away", away)):
                if moved[side]:
                    pushes = pushes + np.outer(total / moved[side], slopes * x)
            result = np.column_stack([pushes @ share, constant + level]) / 2
            out[market] = result if len(result) > 1 else result[0]
        return "global", names, out

    def save(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        merge_meta(folder, {
            "features": [*self.features, "league_code"], "centre": self.centre, "pre": self.pre.state(),
            "linear": {part: [weights.tolist(), constant.tolist()] for part, (weights, constant) in self.linear.items()}})

    @classmethod
    def load(cls, folder: Path) -> RegressionMatchModel:
        meta: dict[str, Any] = json.loads((folder / "meta.json").read_text())
        model = cls()
        model.features = [c for c in known_features(meta["features"], "regression model") if c != "league_code"]
        model.centre, model.pre = meta["centre"], Preprocessor.from_state(meta["pre"])
        model.linear = {part: (np.array(weights), np.array(constant)) for part, (weights, constant) in meta["linear"].items()}
        return model


def _logloss(chance: np.ndarray, y: np.ndarray) -> float:
    hit = chance[np.arange(len(y)), y] if chance.shape[1] > 1 else np.where(y == 1, chance[:, 0], 1 - chance[:, 0])
    return float(-np.log(np.maximum(hit, cfg("training.reg.min_chance"))).mean())
