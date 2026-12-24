"""What the trained models share: their output columns, the input preprocessing and how a model is described on disk."""

from __future__ import annotations

import json
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from backend.core.settings import cfg
from backend.models.features import FEATURE_COLUMNS, LEAGUE_CODES

Progress = Callable[[dict[str, Any]], None]
OUTPUT_COLUMNS = ("p_home", "p_draw", "p_away", "p_over25", "p_btts", "exp_home_goals", "exp_away_goals")


def noop(_: dict[str, Any]) -> None:
    pass


def known_features(saved: list[str], kind: str) -> list[str]:
    """A saved model's input columns, if today's features still include them all. Models keep the column
    list they were trained on, so adding new features never breaks a saved model: it simply doesn't use
    them until the next retrain."""
    missing = [c for c in saved if c not in FEATURE_COLUMNS]
    if missing:
        raise ValueError(f"Saved {kind} uses features that no longer exist ({', '.join(missing[:3])}); retrain it.")
    return list(saved)


def empty_predictions() -> pd.DataFrame:
    return pd.DataFrame(columns=["match_id", *OUTPUT_COLUMNS])


def merge_meta(folder: Path, values: dict[str, Any]) -> None:
    path = folder / "meta.json"
    meta = json.loads(path.read_text()) if path.exists() else {}
    path.write_text(json.dumps({**meta, **values}))


class Preprocessor:
    """Median-impute, add missing flags, standardise; one-hot the league. Fitted on training data only."""

    def __init__(self, numeric: list[str] | None = None) -> None:
        self.numeric = list(numeric) if numeric is not None else [c for c in FEATURE_COLUMNS if c != "league_code"]
        self.medians: np.ndarray | None = None
        self.means: np.ndarray | None = None
        self.stds: np.ndarray | None = None
        self.flag_columns: list[int] = []
        self.dead: list[int] = []  # no spread in the fitting part: always 0 (code review M6)

    @property
    def width(self) -> int:
        return len(self.numeric) + len(self.flag_columns) + len(LEAGUE_CODES) + 1

    def fit(self, frame: pd.DataFrame) -> Preprocessor:
        x = frame[self.numeric].to_numpy(dtype=np.float64)
        with warnings.catch_warnings():  # all-NaN columns (stats a league never had) -> 0
            warnings.simplefilter("ignore", RuntimeWarning)
            self.medians = np.nan_to_num(np.nanmedian(x, axis=0), nan=0.0)
        self.flag_columns = [i for i in range(x.shape[1]) if np.isnan(x[:, i]).any()]
        filled = np.where(np.isnan(x), self.medians, x)
        spread = filled.std(axis=0)
        # A column with no spread in the fitting part (all missing, e.g. an early walk-forward fold before
        # lineups or xG start, or constant): its weights never learned anything, so any later value would only be
        # noise scaled to the clip limit. It is fed as 0; the missing-value flag still says whether it was there.
        self.dead = [i for i in range(x.shape[1]) if spread[i] <= cfg("training.nn.min_std")]
        self.means, self.stds = filled.mean(axis=0), np.where(spread > cfg("training.nn.min_std"), spread, 1.0)
        return self

    def transform(self, frame: pd.DataFrame) -> np.ndarray:
        x = frame[self.numeric].to_numpy(dtype=np.float64)
        flags = np.isnan(x[:, self.flag_columns]).astype(np.float64)
        clip = cfg("training.nn.clip_std")
        filled = np.clip((np.where(np.isnan(x), self.medians, x) - self.means) / self.stds, -clip, clip)
        filled[:, self.dead] = 0.0
        league = frame["league_code"].to_numpy()
        onehot = np.zeros((len(frame), len(LEAGUE_CODES) + 1))
        onehot[np.arange(len(frame)), np.where(league >= 0, league, len(LEAGUE_CODES)).astype(int)] = 1
        return np.hstack([filled, flags, onehot]).astype(np.float32)

    def sources(self) -> list[str]:
        """The input each column of `transform` comes from: a missing flag belongs to its own input."""
        return [*self.numeric, *(self.numeric[i] for i in self.flag_columns), *["league_code"] * (len(LEAGUE_CODES) + 1)]

    def state(self) -> dict[str, Any]:
        return {"medians": self.medians.tolist(), "means": self.means.tolist(), "stds": self.stds.tolist(),
                "flag_columns": self.flag_columns, "numeric": self.numeric, "dead": self.dead}

    @classmethod
    def from_state(cls, state: dict[str, Any]) -> Preprocessor:
        p = cls(state["numeric"])
        p.medians, p.means, p.stds = (np.array(state[k]) for k in ("medians", "means", "stds"))
        p.flag_columns = state["flag_columns"]
        p.dead = list(state.get("dead", []))  # models saved before M6 keep their old behaviour
        return p
