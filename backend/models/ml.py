"""Trained machine-learning match models: XGBoost (GPU) and a PyTorch neural net (GPU).

Both learn from backend.models.features only (football data, never odds) and predict
home/draw/away, Over/Under 2.5, both-teams-to-score and each side's expected goals.

Global + per-league
    Each family first trains one GLOBAL model on all leagues (teams from different leagues
    meet, and promoted/relegated teams move between them, so strength must share one scale).
    Then a copy is FINE-TUNED on each league's own matches (XGBoost: extra trees grown on the
    league; neural net: a few more epochs on the league at a lower learning rate).
    The "auto" variant picks, per league, whichever of global/league predicted better on
    earlier seasons (never on the season being predicted).

Validation is walk-forward by season: to predict season S, models are trained only on
seasons before S; inside each training set the latest 15% of matches (by date) are held out
for early stopping, so a model never tunes itself on the future.

Heavy libraries (xgboost, torch) are imported lazily so the rest of the app works without them.
"""

from __future__ import annotations

import copy
import json
import warnings
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from backend.core.settings import cfg
from backend.models.features import FEATURE_COLUMNS, LEAGUE_CODES, assert_features_odds_free
from backend.models.uncertainty import interval, market_match_losses, paired

# Added to training.seed by `seed_offset` (model review ML 3: input groups are judged over several seeds, since the
# seed alone moved the score by as much as the bar for keeping a group).
_offset_var: ContextVar[int] = ContextVar("seed_offset", default=0)


def run_seed() -> int:
    return int(cfg("training.seed")) + _offset_var.get()


@contextmanager
def seed_offset(offset: int) -> Iterator[None]:
    token = _offset_var.set(offset)
    try:
        yield
    finally:
        _offset_var.reset(token)

Progress = Callable[[dict[str, Any]], None]
ML_MODELS = ("xgb", "nn")
VARIANTS = ("global", "league", "auto")
OUTPUT_COLUMNS = ("p_home", "p_draw", "p_away", "p_over25", "p_btts", "exp_home_goals", "exp_away_goals")


def _noop(_: dict[str, Any]) -> None:
    pass


def stored_name(family: str, variant: str) -> str:
    """Name in model_runs: xgb, xgb_league, xgb_auto, nn, ..."""
    return family if variant == "global" else f"{family}_{variant}"


def training_rows(feats: pd.DataFrame) -> pd.DataFrame:
    """Finished matches with enough history behind them to have meaningful features."""
    first = feats["date"].min() + pd.Timedelta(days=cfg("training.warmup_days"))
    return feats[(feats["status"] == "finished") & feats["y_1x2"].notna() & (feats["date"] >= first)]


def time_split(train: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(fit, validation): validation is the latest share (settings: training.validation_share) of the training matches."""
    train = train.sort_values(["date", "match_id"])
    cut = int(len(train) * (1 - cfg("training.validation_share")))
    return train.iloc[:cut], train.iloc[cut:]


def recency_weights(rows: pd.DataFrame, family: str, latest: pd.Timestamp | None = None) -> np.ndarray | None:
    """Weights that make recent matches count more: a match `half_life` days older than the newest one counts half
    (training.<family>.recency_half_life_days; 0 = every match counts the same). Scaled to average 1, so the models'
    regularisation settings keep their meaning. Searched by automatic tuning (backend/models/tuning.py)."""
    half_life = float(cfg(f"training.{family}.recency_half_life_days"))
    if half_life <= 0 or rows.empty:
        return None
    age = ((latest if latest is not None else rows["date"].max()) - rows["date"]).dt.days.to_numpy(dtype=float)
    weights = 0.5 ** (np.clip(age, 0, None) / half_life)
    return weights / weights.mean()


def cuda_available() -> bool:
    try:
        import torch
        return bool(torch.cuda.is_available())
    except ImportError:
        return False


def gpu_name() -> str | None:
    try:
        import torch
        return torch.cuda.get_device_name(0) if torch.cuda.is_available() else None
    except ImportError:
        return None


def _x(frame: pd.DataFrame, columns: list[str] | None = None) -> np.ndarray:
    """The model's input columns (by default all current FEATURE_COLUMNS) as a float matrix."""
    columns = list(columns or FEATURE_COLUMNS)
    assert_features_odds_free(columns)
    return frame[columns].to_numpy(dtype=np.float32)


def known_features(saved: list[str], kind: str) -> list[str]:
    """A saved model's input columns, if today's features still include them all. Models keep the column
    list they were trained on, so adding new features never breaks a saved model: it simply doesn't use
    them until the next retrain."""
    missing = [c for c in saved if c not in FEATURE_COLUMNS]
    if missing:
        raise ValueError(f"Saved {kind} uses features that no longer exist ({', '.join(missing[:3])}); retrain it.")
    return list(saved)


def _tuned_leagues(train: pd.DataFrame) -> list[str]:
    counts = train["league"].value_counts()
    return sorted(str(lg) for lg, n in counts.items() if n >= cfg("training.min_league_rows"))


def _empty_predictions() -> pd.DataFrame:
    return pd.DataFrame(columns=["match_id", *OUTPUT_COLUMNS])


# ---------------------------------------------------------------------------
# XGBoost
# ---------------------------------------------------------------------------

_XGB_TASKS = {
    # task: (objective, eval metric, target column)
    "1x2": ("multi:softprob", "mlogloss", "y_1x2"),
    "over25": ("binary:logistic", "logloss", "y_over25"),
    "btts": ("binary:logistic", "logloss", "y_btts"),
    "home_goals": ("count:poisson", "poisson-nloglik", "home_goals"),
    "away_goals": ("count:poisson", "poisson-nloglik", "away_goals"),
}


def _xgb_reporter(task: str, metric: str, progress: Progress, steps: int):
    """xgboost callback: report the train/validation metric every 10 rounds.

    `epoch` counts from 0 in each xgb.train call (also when continuing from a base model),
    while best_iteration counts the base model's trees too.
    """
    import xgboost as xgb

    class Reporter(xgb.callback.TrainingCallback):
        def after_iteration(self, model, epoch, evals_log) -> bool:
            step = epoch + 1
            if step % cfg("training.xgb.report_every") == 1:
                progress({"task": task, "step": step, "steps": steps,
                          "train_loss": float(evals_log["train"][metric][-1]),
                          "val_loss": float(evals_log["val"][metric][-1])})
            return False

    return Reporter()


class XGBMatchModel:
    name = "xgb"

    def __init__(self, device: str | None = None) -> None:
        self.device = device or ("cuda" if cuda_available() else "cpu")
        self.boosters: dict[str, Any] = {}
        self.rounds: dict[str, int] = {}
        self.league_boosters: dict[str, dict[str, Any]] = {}
        self.league_rounds: dict[str, dict[str, int]] = {}
        self.features: list[str] = list(FEATURE_COLUMNS)

    def _params(self, objective: str, metric: str, **extra: Any) -> dict[str, Any]:
        return {**cfg("training.xgb.params"), "objective": objective, "eval_metric": metric, "device": self.device, "seed": run_seed(),
                **({"num_class": 3} if objective.startswith("multi") else {}), **extra}

    def fit(self, train: pd.DataFrame, progress: Progress = _noop, per_league: bool = True,
            refit: bool = False) -> XGBMatchModel:
        """Early stopping on the latest training.validation_share. With `refit` (the final fit for live predictions,
        code review M7) the models are then grown again on every row with the rounds found, so the newest matches
        are learned from, not only used to decide when to stop."""
        import xgboost as xgb

        fit_part, val_part = time_split(train)
        x_fit, x_val = _x(fit_part, self.features), _x(val_part, self.features)
        w_fit = recency_weights(fit_part, "xgb", train["date"].max())
        for task, (objective, metric, target) in _XGB_TASKS.items():
            d_fit = xgb.DMatrix(x_fit, label=fit_part[target].to_numpy(), weight=w_fit, missing=np.nan)
            d_val = xgb.DMatrix(x_val, label=val_part[target].to_numpy(), missing=np.nan)
            rounds = cfg("training.xgb.rounds")
            booster = xgb.train(self._params(objective, metric), d_fit, rounds,
                                evals=[(d_fit, "train"), (d_val, "val")],
                                early_stopping_rounds=cfg("training.xgb.patience"), verbose_eval=False,
                                callbacks=[_xgb_reporter(f"global · {task}", metric, progress, rounds)])
            self.rounds[task] = int(booster.best_iteration) + 1
            self.boosters[task] = booster[: self.rounds[task]]  # drop the trees grown after the best round

        if per_league:
            for league in _tuned_leagues(train):
                self._fine_tune(league, train[train["league"] == league], progress)
        if refit:
            self._refit(train)
        return self

    def _refit(self, train: pd.DataFrame) -> None:
        import xgboost as xgb

        w_all = recency_weights(train, "xgb")
        d_all = {task: xgb.DMatrix(_x(train, self.features), label=train[target].to_numpy(), weight=w_all,
                                   missing=np.nan)
                 for task, (_, _, target) in _XGB_TASKS.items()}
        for task, (objective, metric, _) in _XGB_TASKS.items():
            self.boosters[task] = xgb.train(self._params(objective, metric), d_all[task], self.rounds[task])
        for league, rounds in self.league_rounds.items():
            rows = train[train["league"] == league]
            x = _x(rows, self.features)
            w_rows = recency_weights(rows, "xgb", train["date"].max())
            for task, (objective, metric, target) in _XGB_TASKS.items():
                extra = rounds[task] - self.rounds[task]  # league rounds count the global trees too
                base = self.boosters[task]
                self.league_boosters[league][task] = base if extra <= 0 else xgb.train(
                    self._params(objective, metric, eta=cfg("training.xgb.tune_eta")),
                    xgb.DMatrix(x, label=rows[target].to_numpy(), weight=w_rows, missing=np.nan), extra,
                    xgb_model=base)
                self.league_rounds[league][task] = self.rounds[task] + max(extra, 0)

    def _fine_tune(self, league: str, rows: pd.DataFrame, progress: Progress) -> None:
        """Grow extra trees on top of the global model using only this league's matches."""
        import xgboost as xgb

        fit_part, val_part = time_split(rows)
        x_fit, x_val = _x(fit_part, self.features), _x(val_part, self.features)
        w_fit = recency_weights(fit_part, "xgb", rows["date"].max())
        self.league_boosters[league], self.league_rounds[league] = {}, {}
        for task, (objective, metric, target) in _XGB_TASKS.items():
            base = self.boosters[task]
            d_fit = xgb.DMatrix(x_fit, label=fit_part[target].to_numpy(), weight=w_fit, missing=np.nan)
            d_val = xgb.DMatrix(x_val, label=val_part[target].to_numpy(), missing=np.nan)
            rounds = cfg("training.xgb.tune_rounds")
            booster = xgb.train(self._params(objective, metric, eta=cfg("training.xgb.tune_eta")), d_fit, rounds,
                                evals=[(d_fit, "train"), (d_val, "val")],
                                early_stopping_rounds=cfg("training.xgb.tune_patience"),
                                verbose_eval=False, xgb_model=base,
                                callbacks=[_xgb_reporter(f"{league} · {task}", metric, progress, rounds)])
            rounds = int(booster.best_iteration) + 1  # counts the global model's trees too
            self.league_rounds[league][task] = rounds
            self.league_boosters[league][task] = booster[:rounds]

    def _run(self, boosters: dict[str, Any], frame: pd.DataFrame) -> pd.DataFrame:
        import xgboost as xgb

        matrix = xgb.DMatrix(_x(frame, self.features), missing=np.nan)
        out = {task: booster.predict(matrix) for task, booster in boosters.items()}
        p1x2 = out["1x2"] / out["1x2"].sum(axis=1, keepdims=True)
        return pd.DataFrame({
            "match_id": frame["match_id"].to_numpy(),
            "p_home": p1x2[:, 0], "p_draw": p1x2[:, 1], "p_away": p1x2[:, 2],
            "p_over25": out["over25"], "p_btts": out["btts"],
            "exp_home_goals": out["home_goals"], "exp_away_goals": out["away_goals"],
        })

    def predict(self, frame: pd.DataFrame, variant: str = "global") -> pd.DataFrame:
        if frame.empty:
            return _empty_predictions()
        if variant == "global":
            return self._run(self.boosters, frame)
        parts = [self._run(self.league_boosters.get(str(league), self.boosters), rows)
                 for league, rows in frame.groupby("league")]
        return pd.concat(parts, ignore_index=True)

    def save(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        for task, booster in self.boosters.items():
            booster.save_model(str(folder / f"{task}.ubj"))
        for league, boosters in self.league_boosters.items():
            (folder / league).mkdir(exist_ok=True)
            for task, booster in boosters.items():
                booster.save_model(str(folder / league / f"{task}.ubj"))
        meta = {"rounds": self.rounds, "league_rounds": self.league_rounds, "features": list(self.features)}
        _merge_meta(folder, meta)

    @classmethod
    def load(cls, folder: Path) -> XGBMatchModel:
        import xgboost as xgb

        meta = json.loads((folder / "meta.json").read_text())
        features = known_features(meta["features"], "XGBoost model")

        def read(path: Path):
            booster = xgb.Booster()
            booster.load_model(str(path))
            booster.set_param({"device": "cpu"})
            return booster

        model = cls(device="cpu")
        model.features = features
        model.rounds, model.league_rounds = meta["rounds"], meta.get("league_rounds", {})
        model.boosters = {task: read(folder / f"{task}.ubj") for task in _XGB_TASKS}
        model.league_boosters = {lg: {task: read(folder / lg / f"{task}.ubj") for task in _XGB_TASKS}
                                 for lg in model.league_rounds}
        return model


# ---------------------------------------------------------------------------
# Neural net (PyTorch)
# ---------------------------------------------------------------------------



class _Preprocessor:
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

    def fit(self, frame: pd.DataFrame) -> _Preprocessor:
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

    def state(self) -> dict[str, Any]:
        return {"medians": self.medians.tolist(), "means": self.means.tolist(), "stds": self.stds.tolist(),
                "flag_columns": self.flag_columns, "numeric": self.numeric, "dead": self.dead}

    @classmethod
    def from_state(cls, state: dict[str, Any]) -> _Preprocessor:
        p = cls(known_features(state["numeric"], "neural net"))
        p.medians, p.means, p.stds = (np.array(state[k]) for k in ("medians", "means", "stds"))
        p.flag_columns = state["flag_columns"]
        p.dead = list(state.get("dead", []))  # models saved before M6 keep their old behaviour
        return p


def net_shape(state: dict[str, Any]) -> dict[str, int]:
    """Width and block count of a saved net, read from its weights. A saved model keeps the shape it was trained with
    even after automatic tuning changes training.nn.width or blocks (backend/models/tuning.py)."""
    blocks = {int(k.split(".")[1]) for k in state if k.startswith("body.") and ".mlp." in k}
    return {"width": int(state["stem.0.weight"].shape[0]), "blocks": len(blocks)}


def _build_net(n_inputs: int, shape: dict[str, int] | None = None):
    import torch
    from torch import nn

    class Block(nn.Module):
        """Residual MLP block: x + MLP(LayerNorm(x))."""

        def __init__(self, width: int, dropout: float) -> None:
            super().__init__()
            self.mlp = nn.Sequential(nn.LayerNorm(width), nn.Linear(width, width * 2), nn.GELU(),
                                     nn.Dropout(dropout), nn.Linear(width * 2, width))

        def forward(self, x: torch.Tensor) -> torch.Tensor:
            return x + self.mlp(x)

    class MatchNet(nn.Module):
        """Shared residual body; one head per market. Goals come out as log Poisson rates."""

        def __init__(self) -> None:
            super().__init__()
            width = (shape or {}).get("width") or cfg("training.nn.width")
            blocks = (shape or {}).get("blocks") or cfg("training.nn.blocks")
            dropout = cfg("training.nn.dropout")
            self.stem = nn.Sequential(nn.Linear(n_inputs, width), nn.GELU(), nn.Dropout(dropout))
            self.body = nn.Sequential(*(Block(width, dropout) for _ in range(blocks)), nn.LayerNorm(width))
            self.outcome = nn.Linear(width, 3)
            self.over25 = nn.Linear(width, 1)
            self.btts = nn.Linear(width, 1)
            self.goals = nn.Linear(width, 2)

        def forward(self, x: torch.Tensor):
            h = self.body(self.stem(x))
            return self.outcome(h), self.over25(h).squeeze(-1), self.btts(h).squeeze(-1), self.goals(h)

    return MatchNet()


class NeuralMatchModel:
    name = "nn"

    def __init__(self, device: str | None = None) -> None:
        self.device = device or ("cuda" if cuda_available() else "cpu")
        self.pre = _Preprocessor()
        # One net per random seed (training.nn.seeds), predictions averaged (model review ML 6)
        self.nets: list[Any] = []
        self.league_nets: dict[str, list[Any]] = {}
        self.epochs: dict[str, int] = {}  # the first seed's best epochs, shown on the Training page
        self.member_epochs: list[dict[str, int]] = []

    def _tensors(self, frame: pd.DataFrame):
        import torch

        dev = torch.device(self.device)
        x = torch.tensor(self.pre.transform(frame), device=dev)
        y = (torch.tensor(frame["y_1x2"].to_numpy(), dtype=torch.long, device=dev),
             torch.tensor(frame["y_over25"].to_numpy(), dtype=torch.float32, device=dev),
             torch.tensor(frame["y_btts"].to_numpy(), dtype=torch.float32, device=dev),
             torch.tensor(frame[["home_goals", "away_goals"]].to_numpy(), dtype=torch.float32, device=dev))
        return x, y

    @staticmethod
    def _loss(outputs, targets, bet_only: bool = False, weights=None):
        """Training loss: the three bet markets plus the goals term. `bet_only`: the three markets alone, the early
        stopping signal (model review ML 6: the sum of four losses decided when to stop). `weights`: one per match
        (recency_weights), for a weighted mean; none = the plain mean."""
        import torch.nn.functional as f

        outcome, over, btts, log_goals = outputs
        y_outcome, y_over, y_btts, y_goals = targets
        per_match = (f.cross_entropy(outcome, y_outcome, reduction="none")
                     + f.binary_cross_entropy_with_logits(over, y_over, reduction="none")
                     + f.binary_cross_entropy_with_logits(btts, y_btts, reduction="none"))
        if not bet_only:
            per_match = per_match + cfg("training.nn.goals_loss_weight") * f.poisson_nll_loss(
                log_goals, y_goals, log_input=True, reduction="none").mean(dim=1)
        return per_match.mean() if weights is None else (per_match * weights).sum() / weights.sum()

    def _weights(self, rows: pd.DataFrame, latest: pd.Timestamp):
        import torch

        w = recency_weights(rows, "nn", latest)
        return None if w is None else torch.tensor(w, dtype=torch.float32, device=torch.device(self.device))

    @staticmethod
    def _schedule(optimiser, epochs: int):
        """Linear warm-up over training.nn.warmup_epochs, then a cosine to the end (model review ML 6)."""
        import torch

        warm = min(int(cfg("training.nn.warmup_epochs")), max(epochs - 1, 0))
        cosine = torch.optim.lr_scheduler.CosineAnnealingLR(optimiser, T_max=max(epochs - warm, 1))
        if not warm:
            return cosine
        start = torch.optim.lr_scheduler.LinearLR(optimiser, start_factor=cfg("training.nn.warmup_start_factor"),
                                                  total_iters=warm)
        return torch.optim.lr_scheduler.SequentialLR(optimiser, [start, cosine], milestones=[warm])

    def _train(self, net, rows: pd.DataFrame, lr: float, epochs: int, patience: int,
               task: str, progress: Progress, fixed_epochs: int | None = None) -> int:
        """Train `net` in place with early stopping; returns the best epoch. With `fixed_epochs`, train on every row
        for exactly that many epochs (same learning-rate schedule) and keep the result."""
        import torch

        if fixed_epochs is not None:
            return self._train_all(net, rows, lr, epochs, fixed_epochs, task, progress)
        fit_part, val_part = time_split(rows)
        x_fit, y_fit = self._tensors(fit_part)
        x_val, y_val = self._tensors(val_part)
        w_fit = self._weights(fit_part, rows["date"].max())
        optimiser = torch.optim.AdamW(net.parameters(), lr=lr, weight_decay=cfg("training.nn.weight_decay"))
        scheduler = self._schedule(optimiser, epochs)
        generator = torch.Generator(device="cpu").manual_seed(run_seed())
        best, best_state, best_epoch, waited = float("inf"), None, 0, 0
        for epoch in range(1, epochs + 1):
            net.train()
            order = torch.randperm(len(x_fit), generator=generator).to(x_fit.device)
            total = 0.0
            for start in range(0, len(order), cfg("training.nn.batch")):
                idx = order[start:start + cfg("training.nn.batch")]
                optimiser.zero_grad()
                loss = self._loss(net(x_fit[idx]), [t[idx] for t in y_fit], weights=None if w_fit is None else w_fit[idx])
                loss.backward()
                torch.nn.utils.clip_grad_norm_(net.parameters(), cfg("training.nn.grad_clip"))
                optimiser.step()
                total += float(loss.detach()) * len(idx)
            scheduler.step()
            net.eval()
            with torch.no_grad():
                val_loss = float(self._loss(net(x_val), y_val, bet_only=cfg("training.nn.stop_on_bet_markets")))
            progress({"task": task, "step": epoch, "steps": epochs,
                      "train_loss": total / len(x_fit), "val_loss": val_loss})
            if val_loss < best - cfg("training.nn.min_improvement"):
                best, best_epoch, waited = val_loss, epoch, 0
                best_state = {k: v.detach().clone() for k, v in net.state_dict().items()}
            else:
                waited += 1
                if waited >= patience:
                    break
        if best_state is not None:
            net.load_state_dict(best_state)
        net.eval()
        return best_epoch

    def _train_all(self, net, rows: pd.DataFrame, lr: float, epochs: int, keep: int, task: str,
                   progress: Progress) -> int:
        import torch

        x_all, y_all = self._tensors(rows)
        w_all = self._weights(rows, rows["date"].max())
        optimiser = torch.optim.AdamW(net.parameters(), lr=lr, weight_decay=cfg("training.nn.weight_decay"))
        scheduler = self._schedule(optimiser, epochs)
        generator = torch.Generator(device="cpu").manual_seed(run_seed())
        for epoch in range(1, keep + 1):
            net.train()
            order = torch.randperm(len(x_all), generator=generator).to(x_all.device)
            total = 0.0
            for start in range(0, len(order), cfg("training.nn.batch")):
                idx = order[start:start + cfg("training.nn.batch")]
                optimiser.zero_grad()
                loss = self._loss(net(x_all[idx]), [t[idx] for t in y_all], weights=None if w_all is None else w_all[idx])
                loss.backward()
                torch.nn.utils.clip_grad_norm_(net.parameters(), cfg("training.nn.grad_clip"))
                optimiser.step()
                total += float(loss.detach()) * len(idx)
            scheduler.step()
            # no held-out part here: the curve shows the training loss on both lines
            progress({"task": task, "step": epoch, "steps": keep, "train_loss": total / len(x_all),
                      "val_loss": total / len(x_all)})
        net.eval()
        return keep

    def _member(self, train: pd.DataFrame, leagues: list[str], progress: Progress, tag: str,
                epochs: dict[str, int] | None = None) -> tuple[Any, dict[str, Any], dict[str, int]]:
        """One seed's global net and league fine-tunes. With `epochs` (the refit), trained on every row for those
        epochs; otherwise with early stopping, returning the epochs found."""
        import torch

        torch.manual_seed(run_seed())
        net = _build_net(self.pre.width).to(torch.device(self.device))
        found = {"global": self._train(
            net, train, cfg("training.nn.learning_rate"), cfg("training.nn.epochs"), cfg("training.nn.patience"),
            f"global · all markets{tag}" if epochs is None else f"refit on every match (no held-out part){tag}",
            progress, fixed_epochs=None if epochs is None else epochs["global"])}
        tuned = {}
        for league in leagues:
            copied = copy.deepcopy(net)
            found[league] = self._train(
                copied, train[train["league"] == league], cfg("training.nn.tune_learning_rate"),
                cfg("training.nn.tune_epochs"), cfg("training.nn.tune_patience"),
                f"{league} · fine-tune{tag}" if epochs is None else f"{league} · refit on every match{tag}", progress,
                fixed_epochs=None if epochs is None else epochs[league])
            tuned[league] = copied
        return net, tuned, found

    def fit(self, train: pd.DataFrame, progress: Progress = _noop, per_league: bool = True,
            refit: bool = False) -> NeuralMatchModel:
        """Early stopping on the latest training.validation_share; with `refit` (the final fit, code review M7) the
        nets are then trained again on every row for the epochs found. Repeated for training.nn.seeds random seeds
        (model review ML 6), whose predictions are averaged."""
        seeds = max(1, int(cfg("training.nn.seeds")))
        self.pre.fit(time_split(train)[0])
        leagues = _tuned_leagues(train) if per_league else []
        self.nets, self.league_nets, self.member_epochs = [], {lg: [] for lg in leagues}, []
        if refit:
            fitting = _Preprocessor(self.pre.numeric).fit(train)
        for k in range(seeds):
            tag = f" · seed {k + 1}/{seeds}" if seeds > 1 else ""
            with seed_offset(k):
                net, tuned, found = self._member(train, leagues, progress, tag)
                if refit:  # every row, with the preprocessing fitted on every row too
                    early = self.pre
                    self.pre = fitting
                    net, tuned, _ = self._member(train, leagues, progress, tag, epochs=found)
                    self.pre = early
            self.nets.append(net)
            for league in leagues:
                self.league_nets[league].append(tuned[league])
            self.member_epochs.append(found)
        if refit:
            self.pre = fitting
        self.epochs = self.member_epochs[0]
        return self

    def _run(self, net, frame: pd.DataFrame) -> pd.DataFrame:
        import torch

        dev = next(net.parameters()).device
        with torch.no_grad():
            outcome, over, btts, log_goals = net(torch.tensor(self.pre.transform(frame), device=dev))
            p1x2 = torch.softmax(outcome, dim=1).cpu().numpy()
            goals = torch.exp(log_goals).cpu().numpy()
            return pd.DataFrame({
                "match_id": frame["match_id"].to_numpy(),
                "p_home": p1x2[:, 0], "p_draw": p1x2[:, 1], "p_away": p1x2[:, 2],
                "p_over25": torch.sigmoid(over).cpu().numpy(), "p_btts": torch.sigmoid(btts).cpu().numpy(),
                "exp_home_goals": goals[:, 0], "exp_away_goals": goals[:, 1],
            })

    def _run_all(self, nets: list[Any], frame: pd.DataFrame) -> pd.DataFrame:
        """The average of the seeds' predictions."""
        parts = [self._run(net, frame) for net in nets]
        if len(parts) == 1:
            return parts[0]
        mean = sum(p.drop(columns="match_id").astype("float64") for p in parts) / len(parts)
        return pd.concat([parts[0][["match_id"]], mean], axis=1)

    def predict(self, frame: pd.DataFrame, variant: str = "global") -> pd.DataFrame:
        if frame.empty:
            return _empty_predictions()
        if variant == "global":
            return self._run_all(self.nets, frame)
        parts = [self._run_all(self.league_nets.get(str(league)) or self.nets, rows)
                 for league, rows in frame.groupby("league")]
        return pd.concat(parts, ignore_index=True)

    def save(self, folder: Path) -> None:
        import torch

        def state(net) -> dict[str, Any]:
            return {k: v.cpu() for k, v in net.state_dict().items()}

        folder.mkdir(parents=True, exist_ok=True)
        torch.save({**{f"{k}:global": state(net) for k, net in enumerate(self.nets)},
                    **{f"{k}:{lg}": state(net) for lg, nets in self.league_nets.items() for k, net in enumerate(nets)}},
                   folder / "nets.pt")
        _merge_meta(folder, {"pre": self.pre.state(), "epochs": self.epochs, "member_epochs": self.member_epochs,
                             "members": len(self.nets), "leagues": sorted(self.league_nets),
                             "features": [*self.pre.numeric, "league_code"]})

    @classmethod
    def load(cls, folder: Path) -> NeuralMatchModel:
        import torch

        meta = json.loads((folder / "meta.json").read_text())
        model = cls(device="cpu")
        model.pre = _Preprocessor.from_state(meta["pre"])
        states = torch.load(folder / "nets.pt", weights_only=True, map_location="cpu")

        def make(state):
            net = _build_net(model.pre.width, net_shape(state))
            net.load_state_dict(state)
            return net.eval()

        members = meta.get("members")
        if members is None:  # saved before model review ML 6: one net per league
            model.nets = [make(states["global"])]
            model.league_nets = {lg: [make(states[lg])] for lg in meta.get("leagues", [])}
        else:
            model.nets = [make(states[f"{k}:global"]) for k in range(members)]
            model.league_nets = {lg: [make(states[f"{k}:{lg}"]) for k in range(members)]
                                 for lg in meta.get("leagues", [])}
        model.epochs = meta.get("epochs", {})
        model.member_epochs = meta.get("member_epochs", [model.epochs])
        return model


MODEL_CLASSES: dict[str, type] = {"xgb": XGBMatchModel, "nn": NeuralMatchModel}


def _merge_meta(folder: Path, values: dict[str, Any]) -> None:
    path = folder / "meta.json"
    meta = json.loads(path.read_text()) if path.exists() else {}
    path.write_text(json.dumps({**meta, **values}))


def save_league_choice(folder: Path, choice: dict[str, str]) -> None:
    _merge_meta(folder, {"league_choice": choice})


def save_feature_groups(folder: Path, groups: dict[str, bool]) -> None:
    _merge_meta(folder, {"feature_groups": groups})


def load_feature_groups(folder: Path) -> dict[str, bool]:
    path = folder / "meta.json"
    return json.loads(path.read_text()).get("feature_groups", {}) if path.exists() else {}


def load_league_choice(folder: Path) -> dict[str, str]:
    path = folder / "meta.json"
    return json.loads(path.read_text()).get("league_choice", {}) if path.exists() else {}


# ---------------------------------------------------------------------------
# Choosing global vs league per league, and the ensemble
# ---------------------------------------------------------------------------

def logloss_1x2(preds: pd.DataFrame, outcomes: pd.Series) -> np.ndarray:
    """Per-row 1X2 log loss; `outcomes` indexed like preds (0 home, 1 draw, 2 away)."""
    p = preds[["p_home", "p_draw", "p_away"]].to_numpy()
    y = outcomes.to_numpy().astype(int)
    return -np.log(np.clip(p[np.arange(len(y)), y], 1e-12, 1))


class LeagueChooser:
    """Keeps each variant's per-match losses per league and picks the league's own model only when it is clearly
    better (model review ML 7): the interval of the paired difference (global - league, same matches) must lie
    above zero, after training.league_switch_min_rows matches. Differences of 0.0002 used to switch a league.

    Both variants are fed the same matches in the same order. Fed fold by fold in season order, so the pick for
    season S only uses seasons before S.
    """

    def __init__(self) -> None:
        self.losses: dict[tuple[str, str], list[np.ndarray]] = {}  # (league, variant) -> per-match losses

    def _pair(self, league: str) -> np.ndarray | None:
        g, lg = self.losses.get((league, "global")), self.losses.get((league, "league"))
        if not g or not lg:
            return None
        g_all, lg_all = np.concatenate(g), np.concatenate(lg)
        return g_all - lg_all if len(g_all) == len(lg_all) else None

    def difference(self, league: str) -> dict[str, Any] | None:
        diff = self._pair(league)
        return None if diff is None else interval(diff)

    def choice(self, league: str) -> str:
        diff = self.difference(league)
        if not diff or diff["n"] < cfg("training.league_switch_min_rows"):
            return "global"
        return "league" if diff["clear"] and diff["mean"] > 0 else "global"

    def update(self, league: str, variant: str, losses: np.ndarray) -> None:
        self.losses.setdefault((league, variant), []).append(np.asarray(losses, dtype=float))

    def all_choices(self) -> dict[str, str]:
        return {league: self.choice(league) for league in sorted({lg for lg, _ in self.losses})}

    def summary(self) -> dict[str, dict[str, Any]]:
        out = {}
        for league in sorted({lg for lg, _ in self.losses}):
            row: dict[str, Any] = {"choice": self.choice(league), "difference": self.difference(league)}
            for variant in ("global", "league"):
                parts = self.losses.get((league, variant))
                values = np.concatenate(parts) if parts else np.array([])
                row[variant] = round(float(values.mean()), 5) if len(values) else None
                row["n"] = int(len(values))
            out[league] = row
        return out


def compose_auto(variant_preds: dict[str, pd.DataFrame], frame: pd.DataFrame,
                 choice: dict[str, str]) -> pd.DataFrame:
    """Per league, take the rows of the chosen variant."""
    if frame.empty:
        return _empty_predictions()
    league_of = frame.set_index("match_id")["league"]
    parts = []
    for variant in ("global", "league"):
        preds = variant_preds[variant]
        chosen = preds["match_id"].map(lambda m, v=variant: choice.get(str(league_of.get(m)), "global") == v)
        parts.append(preds[chosen.to_numpy()])
    return pd.concat(parts, ignore_index=True)


def clearly_helps(gain: dict[str, Any]) -> bool:
    """A family's gain to the ensemble clears the bar: at least training.ensemble_min_gain, interval above zero."""
    mean, low = gain.get("mean"), gain.get("low")
    return bool(mean is not None and low is not None and mean >= cfg("training.ensemble_min_gain") and low > 0)


def choose_members(backtests: dict[str, pd.DataFrame], data: pd.DataFrame
                   ) -> tuple[list[str], dict[str, dict[str, Any]]]:
    """Which families the ensemble averages (model review ML 6). Each round, the member whose removal costs least is
    dropped unless it clearly lifts the ensemble: its gain (mean log loss over training.ensemble_markets, on the
    matches both ensembles cover) must be at least training.ensemble_min_gain AND its interval must lie above zero,
    the bar an input group must clear too. Found 2026-12-22: a fixed 0.001 bar had left XGBoost out since run 17,
    although its lift (0.0004) was clear in every run and it beat the neural net in the forward test.
    `data`: match_id and the y_* targets."""
    markets = cfg("training.ensemble_markets")
    members, info = list(backtests), {}

    def losses(names: list[str]) -> pd.DataFrame:
        return market_match_losses(ensemble([backtests[n] for n in names]), data, markets)

    while len(members) > 1:
        full = losses(members)
        gains = {name: paired(full, losses([m for m in members if m != name])) for name in members}
        weakest = min(members, key=lambda n: gains[n]["mean"] if gains[n]["mean"] is not None else -np.inf)
        for name in members:
            info[name] = {"gain": gains[name], "kept": True}
        if clearly_helps(gains[weakest]):
            break
        info[weakest]["kept"] = False
        members.remove(weakest)
    for name in members:
        info.setdefault(name, {"gain": None, "kept": True})
    return members, info


def save_ensemble(folder: Path, members: list[str]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "ensemble.json").write_text(json.dumps({"members": members}))


def load_ensemble(folder: Path) -> list[str] | None:
    path = folder / "ensemble.json"
    return json.loads(path.read_text()).get("members") if path.exists() else None


def ensemble(parts: list[pd.DataFrame]) -> pd.DataFrame:
    """Average of several models' predictions on the matches they all cover."""
    parts = [p for p in parts if not p.empty]
    if not parts:
        return _empty_predictions()
    common = set(parts[0]["match_id"])
    for p in parts[1:]:
        common &= set(p["match_id"])
    aligned = [p[p["match_id"].isin(common)].set_index("match_id").sort_index()[list(OUTPUT_COLUMNS)]
               for p in parts]
    # float64: XGBoost and torch give float32, and pandas refuses float64 values written into float32 columns
    # later (the pattern corrector's live step, code review M1)
    mean = sum(a.astype("float64") for a in aligned) / len(aligned)
    return mean.reset_index()


# ---------------------------------------------------------------------------
# Walk-forward
# ---------------------------------------------------------------------------

def walk_forward(feats: pd.DataFrame, family: str, first_test_season: int, progress: Progress = _noop,
                 device: str | None = None, per_league: bool = True
                 ) -> tuple[dict[str, pd.DataFrame], LeagueChooser]:
    """Predictions for every finished match from `first_test_season` on, for each variant.

    Each season is predicted by models trained only on earlier seasons. Returns the
    predictions per variant (global, league, auto) and the chooser with per-league scores.
    """
    rows = training_rows(feats)
    seasons = sorted(int(s) for s in rows["season"].unique() if s >= first_test_season)
    chooser = LeagueChooser()
    out: dict[str, list[pd.DataFrame]] = {v: [] for v in VARIANTS}
    for i, season in enumerate(seasons, start=1):
        train, test = rows[rows["season"] < season], rows[rows["season"] == season]
        if len(train) < cfg("training.min_train_rows") or test.empty:
            continue

        def fold_progress(event: dict[str, Any], season=season, i=i) -> None:
            progress({**event, "fold": i, "folds": len(seasons), "season": season})

        model = MODEL_CLASSES[family](device=device).fit(train, fold_progress, per_league=per_league)
        preds = {"global": model.predict(test, "global"),
                 "league": model.predict(test, "league") if per_league else model.predict(test, "global")}
        choice = {lg: chooser.choice(lg) for lg in test["league"].unique()}  # from earlier seasons only
        preds["auto"] = compose_auto(preds, test, choice)
        # Judged on the markets the strategies bet (training.league_switch_markets), since the choice applies to all
        # of them (model review ML 7: it was judged on 1X2 alone), on the same matches for both variants.
        markets = cfg("training.league_switch_markets")
        both = market_match_losses(preds["global"], test, markets)[["match_id", "loss"]].merge(
            market_match_losses(preds["league"], test, markets)[["match_id", "loss"]], on="match_id",
            suffixes=("_global", "_league")).merge(test[["match_id", "league"]], on="match_id")
        for league, part in both.groupby("league"):
            chooser.update(str(league), "global", part["loss_global"].to_numpy())
            chooser.update(str(league), "league", part["loss_league"].to_numpy())
        for variant in VARIANTS:
            out[variant].append(preds[variant])
    return ({v: pd.concat(parts, ignore_index=True) if parts else _empty_predictions() for v, parts in out.items()},
            chooser)


def upcoming_rows(feats: pd.DataFrame, as_of: pd.Timestamp) -> pd.DataFrame:
    """Matches still to be played (including last week's with no result yet)."""
    return feats[(feats["status"] == "scheduled")
                 & (feats["date"] >= as_of - pd.Timedelta(days=cfg("training.upcoming_days_back")))]
