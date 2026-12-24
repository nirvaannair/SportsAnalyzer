"""Train the ML models as a background job, with live progress for the dashboard's Training page.

Started by the dashboard (POST /api/training/runs) or by hand:
    .venv/Scripts/python -m backend.training --models xgb,nn            # create and run a job here
    .venv/Scripts/python -m backend.training --run-id 3                 # a job created by the API

For each model: walk-forward backtest by season (scored on real results, like the other
models), then a final fit on every finished match, saved to data/models/<name>/ and used
to predict upcoming matches. The automation loop re-predicts with the saved models every 6 h.

Prices are read here only for evaluate() (simulated bets / market comparison), never by a model.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import subprocess
import sys
import time
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import select, update

from backend.core.config import PROJECT_ROOT
from backend.core.settings import cfg, data_file
from backend.database.models import TrainingRun
from backend.scraping.db import engine

MODEL_DIR = PROJECT_ROOT / "data" / "models"
LOG_DIR = PROJECT_ROOT / "data" / "training"
ACTIVE = ("queued", "running")
log = logging.getLogger("sportsanalyzer.training")


def log_path(run_id: int) -> Path:
    return LOG_DIR / f"run_{run_id}.log"


def _set(run_id: int, **values: Any) -> None:
    with engine().begin() as connection:
        connection.execute(update(TrainingRun).where(TrainingRun.id == run_id).values(**values))


def default_feature_groups() -> dict[str, bool]:
    return {name: bool(g["default"]) for name, g in cfg("training.feature_groups").items()}


def default_first_test_season() -> int:
    """The first season with match data, plus training.first_test_seasons_after_start warm-up seasons."""
    from sqlalchemy import func

    from backend.database.models import Match, Season

    with engine().connect() as connection:
        first = connection.execute(
            select(func.min(Season.start_year)).join(Match, Match.season_id == Season.id)).scalar_one()
    if first is None:
        raise ValueError("No matches in the database yet; import results first.")
    return int(first) + int(cfg("training.first_test_seasons_after_start"))


def create_run(models: list[str], first_test_season: int | None = None,
               feature_groups: dict[str, bool] | None = None, auto_select: bool | None = None,
               tune: bool = False) -> int:
    """Queue a training run. `tune`: tune the model settings in this run even if it isn't due (tuning.every_days)."""
    from backend.models.ml import ML_MODELS

    unknown = [m for m in models if m not in ML_MODELS]
    if unknown or not models:
        raise ValueError(f"Choose models from {', '.join(ML_MODELS)}")
    first_test_season = first_test_season or default_first_test_season()
    groups = feature_groups if feature_groups is not None else default_feature_groups()
    with engine().begin() as connection:
        return connection.execute(
            TrainingRun.__table__.insert().values(
                models=models, status="queued",
                args={"first_test_season": first_test_season, "feature_groups": groups,
                      "auto_select": cfg("training.auto_select") if auto_select is None else auto_select,
                      "tune": bool(tune)},
            ).returning(TrainingRun.id)
        ).scalar_one()


def launch(run_id: int) -> int:
    from backend.core.process import background_flags

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    flags = background_flags()
    if sys.platform == "win32":
        flags |= subprocess.CREATE_NEW_PROCESS_GROUP
    with open(log_path(run_id), "ab") as log:
        process = subprocess.Popen([sys.executable, "-m", "backend.training", "--run-id", str(run_id)],
                                   cwd=PROJECT_ROOT, stdout=log, stderr=subprocess.STDOUT, creationflags=flags)
    _set(run_id, pid=process.pid)
    return process.pid


def stop(run_id: int, message: str = "Stopped from the dashboard") -> bool | None:
    """Stop a queued or running run (code review L11). None = no such run; False = it had already ended, so
    nothing changes (a finished run is never marked "stopped"). The process is killed only if it is still the
    run's own (code review L4)."""
    from backend.core.process import kill_run

    with engine().connect() as connection:
        run = connection.execute(select(TrainingRun.pid, TrainingRun.status, TrainingRun.started_at)
                                 .where(TrainingRun.id == run_id)).one_or_none()
    if run is None:
        return None
    if run.status not in ACTIVE:
        return False
    kill_run(run.pid, run.started_at)
    with engine().begin() as connection:
        connection.execute(update(TrainingRun).where(TrainingRun.id == run_id, TrainingRun.status.in_(ACTIVE))
                           .values(status="stopped", finished_at=datetime.now(UTC), message=message))
    return True


class _Reporter:
    """Collects progress events into a live curve and writes them to the DB at most once a second."""


    def __init__(self, run_id: int, results: dict[str, Any]) -> None:
        self.run_id, self.results = run_id, results
        self.state: dict[str, Any] = {}
        self.key: tuple | None = None
        self.last_write = 0.0

    def stage(self, model: str, stage: str, message: str) -> None:
        self.state = {"model": model, "stage": stage, "message": message, "curve": []}
        self.key = None
        log.info("[%s] %s", model, message, extra={"context": {"model": model, "stage": stage}})
        self._write(force=True)

    def __call__(self, event: dict[str, Any]) -> None:
        key = (event.get("fold"), event.get("task"))
        if key != self.key:
            self._close_curve()
            self.key = key
            self.state["curve"] = []
        curve = self.state["curve"]
        curve.append([event["step"], round(event["train_loss"], 5), round(event["val_loss"], 5)])
        if len(curve) > cfg("training.progress_max_points"):
            del curve[1::2]  # thin out, keeping the shape
        self.state.update({k: v for k, v in event.items() if k not in ("train_loss", "val_loss")})
        self.state["train_loss"], self.state["val_loss"] = event["train_loss"], event["val_loss"]
        self._write()

    def _close_curve(self) -> None:
        """Remember how the finished fold/task ended, for the run's summary table."""
        curve = self.state.get("curve")
        if not curve or self.key is None:
            return
        best = min(curve, key=lambda p: p[2])
        model = self.state["model"]
        entry = {"stage": self.state.get("stage"), "season": self.state.get("season"),
                 "task": self.state.get("task"), "steps": curve[-1][0], "best_step": best[0],
                 "best_val_loss": best[2]}
        self.results.setdefault(model, {}).setdefault("fits", []).append(entry)

    def finish_model(self) -> None:
        self._close_curve()
        self.key = None

    def _write(self, force: bool = False) -> None:
        now = time.monotonic()
        if force or now - self.last_write >= cfg("training.progress_write_seconds"):
            _set(self.run_id, progress=self.state, results=self.results)
            self.last_write = now


def _score(metrics: dict[str, Any]) -> dict[str, Any]:
    return {"n": metrics["n"], "logloss_1x2": metrics["1x2"]["logloss"], "accuracy_1x2": metrics["1x2"]["accuracy"],
            "ou25_logloss": metrics.get("ou25_logloss"), "btts_logloss": metrics.get("btts_logloss")}


def market_loglosses(preds: pd.DataFrame, data: pd.DataFrame) -> dict[str, float]:
    """Held-out log loss per market (1X2, Over/Under 2.5, BTTS) of one set of predictions."""
    from backend.evaluation.metrics import _binary_logloss
    from backend.models.ml import logloss_1x2

    binary = {"ou25": ("p_over25", "y_over25"), "btts": ("p_btts", "y_btts")}
    targets = ["y_1x2", *(y for prob, y in binary.values() if y in data and prob in preds)]
    p = preds.merge(data[["match_id", *targets]], on="match_id")
    out = {"1x2": float(logloss_1x2(p, p["y_1x2"]).mean())}
    for market, (prob, y) in binary.items():  # markets the data has outcomes for
        if y in targets:
            out[market] = _binary_logloss(p[prob].to_numpy(float), p[y].to_numpy(float))
    return out


async def previous_selection(session: Any, run_id: int) -> dict[str, Any] | None:
    """The input-group selection of the newest finished run before this one (model review ML 3: two runs must agree
    before a group is switched)."""
    rows = (await session.execute(select(TrainingRun.results).where(
        TrainingRun.id < run_id, TrainingRun.status == "finished").order_by(TrainingRun.id.desc()).limit(5))).scalars()
    return next(((r or {}).get("feature_selection") for r in rows if (r or {}).get("feature_selection")), None)


def selection_families(models: list[str] | None) -> list[str]:
    """The model families input groups are tested with (training.auto_select_family): "live" = the families the live
    ensemble is made of (the inputs should suit the model that predicts), else that one family. Falls back to the first
    family trained when nothing is saved yet."""
    from backend.models.ml import ML_MODELS, load_ensemble

    trained = list(models or ML_MODELS)
    choice = cfg("training.auto_select_family")
    if choice == "live":
        live = [f for f in (load_ensemble(MODEL_DIR) or []) if f in trained]
        if live:
            return live
    return [choice] if choice in trained else trained[:1]


def select_feature_groups(all_feats: pd.DataFrame, report: Any, proposed: set[str] | None = None,
                          previous: dict[str, Any] | None = None,
                          models: list[str] | None = None) -> tuple[dict[str, bool], dict[str, Any]]:
    """Quick back-test of the global model on the latest seasons, with and without each extra input group, each run
    with training.auto_select_seeds random seeds and averaged per match. It is done with the families of the live
    ensemble (selection_families), their predictions averaged.

    1. Alone: a group helps when its gain over no extra groups (mean over training.auto_select_markets) is at least
       training.auto_select_min_gain AND the interval of the per-match gain lies above zero (model review ML 3).
    2. Together (training.auto_select_stepwise): starting from the groups that helped alone, the group that adds the
       most on top of them is added while it clears the same bar against that set, up to auto_select_max_added. Small
       gains that each look like chance can add up, and a group can matter only next to another.
    3. The live inputs change only when this run's answer for a group matches the previous run's (`previous`, its
       feature_selection); a group whose data stopped arriving is dropped at once.

    Groups listed in patterns.proposal_groups are candidates from the pattern finder: they are only tested when a
    confirmed pattern currently points to them (`proposed`, backend/patterns.py). Groups with report_only in settings
    are tested and reported but never kept (their data isn't there yet when live predictions are made, e.g.
    announced lineups)."""
    from backend.core import settings as settings_module
    from backend.models.features import FEATURE_GROUPS, apply_feature_groups
    from backend.models.ml import ensemble, seed_offset, training_rows, walk_forward
    from backend.models.uncertainty import market_match_losses, paired

    seasons = sorted(training_rows(all_feats)["season"].unique())
    # Pick on seasons before the latest auto_select_holdout_seasons, so the back-test, pattern confirmation and the
    # corrector's test on those seasons aren't scored on the seasons the groups were chosen on (code review M4).
    holdout = int(cfg("training.auto_select_holdout_seasons"))
    usable = seasons[:len(seasons) - holdout] if holdout and len(seasons) > holdout + 1 else seasons  # 0: none
    holdout_from = int(seasons[-holdout]) if usable is not seasons else None
    pick = int(cfg("training.auto_select_seasons"))
    first = int(usable[-pick]) if len(usable) > pick else int(usable[0])
    selection_feats = all_feats if holdout_from is None else all_feats[all_feats["season"] < holdout_from]
    markets = list(cfg("training.auto_select_markets"))
    families = selection_families(models)
    overrides = {"training": {f: v for f, v in (cfg("training.auto_select_overrides") or {}).items()
                              if f in families}}

    seeds = max(1, int(cfg("training.auto_select_seeds")))
    all_markets = ["1x2", "ou25", "btts"]
    min_gain = cfg("training.auto_select_min_gain")

    def score(groups: dict[str, bool], label: str) -> pd.DataFrame:
        """Per match: each market's log loss and the decisive `loss`, averaged over the seeds."""
        data = apply_feature_groups(selection_feats, groups)
        frames = []
        with settings_module.trial(overrides):
            for k in range(seeds):
                report.stage("selection", "selection", f"Testing which data helps: {label}"
                             + (f" (seed {k + 1} of {seeds})" if seeds > 1 else ""))
                with seed_offset(k):
                    parts = [walk_forward(data, family, first, report, per_league=False)[0]["global"]
                             for family in families]
                frames.append(market_match_losses(parts[0] if len(parts) == 1 else ensemble(parts), data,
                                                  all_markets))
        out = pd.concat(frames).groupby("match_id", as_index=False).mean()
        out["loss"] = out[[m for m in markets if m in out]].mean(axis=1)
        return out

    def means(frame: pd.DataFrame) -> dict[str, float]:
        return {m: float(frame[m].mean()) for m in all_markets if m in frame}

    def decisive(frame: pd.DataFrame) -> float:
        return float(frame["loss"].mean())

    def clears(gain: float, interval: dict[str, Any]) -> bool:
        return bool(gain >= min_gain and interval["clear"] and interval["mean"] > 0)

    base_frame = score({}, "without extra groups")
    base, baseline = means(base_frame), decisive(base_frame)
    before = (previous or {}).get("groups") or {}
    tested: dict[str, Any] = {
        "baseline": round(baseline, 5), "first_season": first, "holdout_from": holdout_from, "groups": {},
        "markets": markets, "baseline_markets": {m: round(v, 5) for m, v in base.items()},
        "min_coverage": cfg("training.auto_select_min_coverage"), "seeds": seeds, "families": families}
    chosen: dict[str, bool] = {}
    eligible: list[str] = []
    group_settings = cfg("training.feature_groups")
    for group in FEATURE_GROUPS:
        if group in cfg("patterns.proposal_groups") and group not in (proposed or set()):
            chosen[group] = False
            tested["groups"][group] = {"logloss": None, "gain": None, "kept": False, "coverage": None,
                                       "why": "not proposed by the pattern finder"}
            continue
        share = group_coverage(selection_feats, group, first)
        if share < cfg("training.auto_select_min_coverage"):
            # Too few tested matches have this data: any difference would be chance, so don't test or keep it.
            chosen[group] = False
            tested["groups"][group] = {"logloss": None, "gain": None, "kept": False, "coverage": round(share, 4),
                                       "why": "too little data"}
            continue
        live = live_coverage(all_feats, group)
        # Report-only groups (announced lineups) never arrive before live predictions by design: tested, never kept.
        report_only = bool((group_settings.get(group) or {}).get("report_only"))
        low = {} if report_only else {
            k: v for k, v in live.items() if v is not None and v < share * cfg("training.auto_select_min_live_ratio")}
        if low:
            # The data stopped arriving: a model trained on it would predict on blanks (or frozen values).
            chosen[group] = False
            tested["groups"][group] = {"logloss": None, "gain": None, "kept": False, "coverage": round(share, 4),
                                       "live_coverage": live, "why": "its data no longer arrives for "
                                       + " or ".join({"upcoming": "upcoming matches", "recent": "recent matches"}[k]
                                                     for k in low)}
            continue
        frame = score({group: True}, f"with {group}")
        losses, with_group = means(frame), decisive(frame)
        gain = baseline - with_group
        gain_interval = paired(frame, base_frame)  # base - with, per match: above zero = the group helps
        helps = clears(gain, gain_interval)
        tested["groups"][group] = {
            "logloss": round(with_group, 5), "gain": round(gain, 5), "gain_interval": gain_interval,
            "verdict": helps, "coverage": round(share, 4), "live_coverage": live, "report_only": report_only,
            "why": "helped (clear of chance)" if helps else (
                "did not help" if gain < min_gain else "its gain can't be told from chance"),
            "markets": {m: {"logloss": round(v, 5), "gain": round(base[m] - v, 5)} for m, v in losses.items()}}
        if not report_only:
            eligible.append(group)

    # 2. Together. Forward selection: from the groups that helped alone, add the group that lowers the loss most, while
    # it lowers it at all, up to auto_select_max_added. Then keep the longest run of additions whose gain together,
    # against the groups that helped alone, clears the bar: small gains that each look like chance can add up.
    steps: list[dict[str, Any]] = []
    if cfg("training.auto_select_stepwise"):
        start = [g for g in eligible if tested["groups"][g]["verdict"]]
        candidates = [g for g in eligible if g not in start and (tested["groups"][g]["gain"] or 0) > 0]
        start_frame = base_frame if not start else score(dict.fromkeys(start, True),
                                                         "the groups that helped alone, together")
        current, current_frame = list(start), start_frame
        for _ in range(int(cfg("training.auto_select_max_added"))):
            if not candidates:
                break
            tried = []
            for group in candidates:
                frame = score(dict.fromkeys([*current, group], True), f"adding {group} to {len(current)} kept")
                tried.append((decisive(current_frame) - decisive(frame), group, frame))
            gain, group, frame = max(tried, key=lambda t: t[0])
            if gain <= 0:
                break
            total = decisive(start_frame) - decisive(frame)
            interval = paired(frame, start_frame)  # the whole run of additions against the groups kept alone
            steps.append({"on_top_of": list(current), "tried": {g: round(t, 5) for t, g, _ in tried}, "added": group,
                          "gain": round(gain, 5), "together_gain": round(total, 5), "together_interval": interval,
                          "clears": clears(total, interval)})
            current.append(group)
            candidates.remove(group)
            current_frame = frame
        cleared = [i for i, step in enumerate(steps) if step["clears"]]
        if cleared:
            last = cleared[-1]
            for i, step in enumerate(steps[:last + 1]):
                entry = tested["groups"][step["added"]]
                entry.update({"verdict": True, "added_with": step["on_top_of"], "together_gain": step["gain"],
                              "why": f"helped together with the groups before it (step {i + 1}; together "
                                     f"{steps[last]['together_gain']:+.5f}, clear of chance)"})
            tested["stepwise_kept"] = [step["added"] for step in steps[:last + 1]]
    tested["stepwise"] = steps

    # 3. The live inputs change only when two runs in a row agree (model review ML 3).
    for group, entry in tested["groups"].items():
        if "verdict" not in entry:
            continue
        helps, earlier = bool(entry["verdict"]), before.get(group) or {}
        if entry["report_only"]:
            chosen[group] = False
            entry["why"] = ("helped, but only tested: its data isn't there before live predictions" if helps
                            else "did not help")
        elif "verdict" not in earlier or earlier["verdict"] == helps:
            chosen[group] = helps
        else:  # the answer changed since the previous run: keep the live inputs until the next run agrees
            chosen[group] = bool(earlier.get("kept"))
            entry["why"] = (f"{'helped' if helps else 'did not help'} this time, the previous run said the opposite: "
                            f"{'kept' if chosen[group] else 'left out'} until the next run agrees")
        entry["kept"] = chosen[group]
    report.finish_model()
    return chosen, tested

def live_coverage(feats: pd.DataFrame, group: str) -> dict[str, float | None]:
    """Share of upcoming matches, and of the finished matches of the latest training.auto_select_recent_days, that
    have any value in this input group (None: no such matches)."""
    from backend.models.features import FEATURE_GROUPS

    columns = list(FEATURE_GROUPS[group])
    finished = feats[feats["status"] == "finished"]
    upcoming = feats[feats["status"] == "scheduled"]
    if not finished.empty:  # only what is still to come: last week's matches without a result aren't upcoming
        upcoming = upcoming[upcoming["date"] > finished["date"].max() - pd.Timedelta(days=1)]
        recent = finished[finished["date"] > finished["date"].max()
                          - pd.Timedelta(days=cfg("training.auto_select_recent_days"))]
    else:
        recent = finished

    def share(rows: pd.DataFrame) -> float | None:
        return None if rows.empty else round(float(rows[columns].notna().any(axis=1).mean()), 4)

    return {"upcoming": share(upcoming), "recent": share(recent)}


def stopped_groups(run_results: dict[str, Any], upcoming: pd.DataFrame | None) -> list[str]:
    """Groups the live models were trained with whose data no longer arrives for upcoming matches (model review
    ML 8: retrain without a group when its source stops, instead of predicting on blanks until the weekly run).

    `upcoming` is the saved model input of the upcoming matches (all groups, unblanked). A kept group is stopped when
    its share of those matches with any value is below its coverage in the tested seasons x
    training.auto_select_min_live_ratio: the same bar auto-selection uses, so the retrain drops the group and the
    trigger doesn't fire again. Too few upcoming matches (training.retrain_on_stop_min_upcoming) say nothing."""
    from backend.models.features import FEATURE_GROUPS

    groups = ((run_results or {}).get("feature_selection") or {}).get("groups") or {}
    if upcoming is None or len(upcoming) < cfg("training.retrain_on_stop_min_upcoming"):
        return []
    stopped = []
    for group, tested in groups.items():
        columns = [c for c in FEATURE_GROUPS.get(group, ()) if c in upcoming.columns]
        if not tested.get("kept") or not tested.get("coverage") or not columns:
            continue
        share = float(upcoming[columns].notna().any(axis=1).mean())
        if share < tested["coverage"] * cfg("training.auto_select_min_live_ratio"):
            stopped.append(group)
    return sorted(stopped)


def group_coverage(feats: pd.DataFrame, group: str, first_season: int) -> float:
    """Share of finished matches from `first_season` on that have any value in this input group."""
    from backend.models.features import FEATURE_GROUPS
    from backend.models.ml import training_rows

    rows = training_rows(feats)
    rows = rows[rows["season"] >= first_season]
    if rows.empty:
        return 0.0
    return float(rows[list(FEATURE_GROUPS[group])].notna().any(axis=1).mean())


async def _train(run_id: int, models: list[str], first_test_season: int, as_of: date,
                 feature_groups: dict[str, bool], auto_select: bool = False, tune: bool = False) -> dict[str, Any]:
    from backend.database.engine import AsyncSessionFactory
    from backend.evaluation.metrics import evaluate, load_prices
    from backend.models.chances import load_rated_matches
    from backend.models.data import (
        load_injuries,
        load_lineups,
        load_news_mentions,
        load_news_players,
        load_team_stats,
    )
    from backend.models.features import FEATURE_COLUMNS, apply_feature_groups, build_features
    from backend.models.ml import (
        MODEL_CLASSES,
        choose_members,
        ensemble,
        has_league_models,
        predict_variants,
        save_ensemble,
        save_feature_groups,
        save_league_choice,
        stored_name,
        training_rows,
        upcoming_rows,
        walk_forward,
    )
    from backend.models.uncertainty import targets
    from backend.pipeline import _store

    results: dict[str, Any] = {}
    report = _Reporter(run_id, results)
    report.stage("data", "features", "Loading matches and building point-in-time features")
    async with AsyncSessionFactory() as session:
        from backend.evaluation.picks import evidence

        # How the live models' bets and picks did up to now (kept with the run, for comparison).
        results["evidence"] = await evidence(session)
        matches = await load_rated_matches(session)
        lineups, goal_events = await load_lineups(session)
        news = await load_news_mentions(session)
        news_players = await load_news_players(session)
        team_stats = await load_team_stats(session)
        injuries = await load_injuries(session)
        from backend.collector.fdorg_matches import load_europe

        europe = await load_europe(session)
        from backend.models.extra_inputs import load_extra_inputs

        extra_inputs = await load_extra_inputs(session)
        previous = await previous_selection(session, run_id)
    all_feats = build_features(matches, lineups, goal_events, news, team_stats, injuries, news_players, europe,
                               extra_inputs)
    if auto_select:
        from backend.patterns import proposed_groups

        proposed = await proposed_groups()
        feature_groups, results["feature_selection"] = select_feature_groups(all_feats, report, proposed, previous,
                                                                                 models)
        results["feature_selection"]["proposed"] = sorted(proposed)
        _set(run_id, args={"first_test_season": first_test_season, "feature_groups": feature_groups,
                           "auto_select": True, "tune": tune})
    feats = apply_feature_groups(all_feats, feature_groups)
    # Model settings tuned on the chosen inputs when due (backend/models/tuning.py); the back-tests and the final fit
    # below then use whatever it adopted.
    from backend.models import tuning

    results["tuning"] = await asyncio.to_thread(_tune, tuning, feats, feature_groups, models, report, tune)
    finished = matches[matches["status"] == "finished"][["match_id", "home_goals", "away_goals", "season", "league"]]
    upcoming = upcoming_rows(feats, pd.Timestamp(as_of))
    every_input = upcoming_rows(all_feats, pd.Timestamp(as_of))
    # The pages explain a model's chances from the saved inputs. Until 2026-12-25 only the prediction refresh saved them, so
    # after a run with new inputs the reasons failed until the next refresh.
    await asyncio.to_thread(save_live_features, every_input)
    done = matches.loc[matches["status"] == "finished", "date"]
    results["data"] = {"matches": int(len(matches)), "training_rows": int(len(training_rows(feats))),
                       "latest_result": str(pd.Timestamp(done.max()).date()) if len(done) else None,
                       "features": len(FEATURE_COLUMNS), "upcoming": int(len(upcoming)),
                       "matches_with_lineups": int(lineups["match_id"].nunique()) if not lineups.empty else 0,
                       "news_mentions": int(len(news)), "team_stat_rows": int(len(team_stats)),
                       "injury_rows": int(len(injuries)),
                       "feature_groups": feature_groups}

    async def store(name: str, params: dict[str, Any], backtest: pd.DataFrame | None, live: pd.DataFrame) -> dict[str, Any]:
        """Replace a model's back-test and its chances for upcoming matches in one transaction (`backtest` None: only the
        chances), and return the back-test's scores. The pick correction is learned from the one and applied to the
        other, so a strategy must never see the new one next to the old one."""
        async with AsyncSessionFactory() as session:
            metrics: dict[str, Any] = {}
            if backtest is not None:
                prices = await load_prices(session, [int(m) for m in backtest["match_id"]])
                metrics = evaluate(backtest, finished, prices)
                await _store(session, name, "backtest", backtest, params, metrics, None)
            await _store(session, name, "live", live, params, {}, as_of)
            await session.commit()
        return metrics

    # Model review ML 6/7: the ensemble averages each family's training.ensemble_variant model, from the families that
    # lift it (choose_members).
    member = cfg("training.ensemble_variant")
    members_backtest: dict[str, pd.DataFrame] = {}
    members_live: dict[str, pd.DataFrame] = {}
    for family in models:
        started = time.monotonic()
        what = "global model + per-league fine-tunes" if has_league_models(family) else "one model for all leagues"
        report.stage(family, "backtest", f"Walk-forward backtest from {first_test_season}/"
                     f"{(first_test_season + 1) % 100:02d}: {what}, for every season")
        preds, chooser = walk_forward(feats, family, first_test_season, report)
        report.finish_model()
        members_backtest[family] = preds.get(member, preds["global"])

        report.stage(family, "final", "Final fit on every finished match")
        model = MODEL_CLASSES[family]().fit(training_rows(feats), report, refit=cfg("training.refit_on_all_rows"))
        report.finish_model()
        choice = chooser.all_choices()
        model.save(MODEL_DIR / family)
        save_league_choice(MODEL_DIR / family, choice)
        save_feature_groups(MODEL_DIR / family, feature_groups)
        live = predict_variants(family, model, upcoming, choice)
        scores = {}
        for variant, frame in preds.items():
            metrics = await store(stored_name(family, variant), {"family": family, "variant": variant,
                                                                 "first_test_season": first_test_season},
                                  frame, live[variant])
            scores[variant] = _score(metrics)
        members_live[family] = live.get(member, live["global"])

        results[family] = {**results.get(family, {}), "variants": scores, "leagues": chooser.summary(),
                           "live_predictions": int(len(live["global"])),
                           "seconds": round(time.monotonic() - started, 1)}
        print(f"[{family}] done: " + ", ".join(
            f"{v} {s['logloss_1x2']:.4f}" for v, s in scores.items()), flush=True)
        report.stage(family, "done", f"{family} finished")

    if len(members_backtest) > 1:
        report.stage("ml_ensemble", "ensemble", "Averaging the models into the ensemble")
        kept, membership = await asyncio.to_thread(choose_members, members_backtest, targets(finished))
        save_ensemble(MODEL_DIR, kept)
        params = {"members": kept, "variant": member}
        averaged = ensemble([members_live[f] for f in kept])
        metrics = await store("ml_ensemble", params, ensemble([members_backtest[f] for f in kept]), averaged)
        live_ensemble = {"ml_ensemble": averaged}
        results["ml_ensemble"] = {"variants": {"auto": _score(metrics)}, "members": kept, "variant": member,
                                  "membership": membership}
        results["patterns"] = await _patterns(run_id, all_feats, live_ensemble, every_input, report)
        if live_ensemble["ml_ensemble"] is not averaged:  # the corrector was adopted for a market and changed its chances
            await store("ml_ensemble", params, None, live_ensemble["ml_ensemble"])
    results["statistical"] = await _statistical_backtests(first_test_season, report)
    return results


def _tune(tuning: Any, feats: pd.DataFrame, groups: dict[str, bool], models: list[str], report: Any,
          forced: bool) -> dict[str, Any]:
    try:
        return tuning.run(feats, groups, models, report, forced)
    except Exception as exc:  # a tuning failure keeps the current settings; the run itself goes on
        log.exception("tuning failed: %s: %s", type(exc).__name__, exc)
        report.results.pop(tuning.PROGRESS_KEY, None)
        return {"ran": False, "why": f"failed ({type(exc).__name__}: {exc}); the current settings stay"}


async def _statistical_backtests(first_test_season: int, report: Any) -> dict[str, Any]:
    """Refresh the Elo, Dixon-Coles and blend back-tests with every training run (code review L11: only the CLI ran
    them, so they had been stale since 2026-11-25). Starts at the first match of the first test season, the same
    seasons the ML models are tested on. Never fails the training run."""
    if not cfg("training.refresh_statistical_backtests"):
        return {"status": "off"}
    from sqlalchemy import func

    from backend.database.engine import AsyncSessionFactory
    from backend.database.models import Match, Season
    from backend.pipeline import backtest_and_store

    try:
        report.stage("statistical", "backtest", "Refreshing the Elo, Dixon-Coles and blend back-tests")
        async with AsyncSessionFactory() as session:
            start = (await session.execute(select(func.min(Match.match_date)).join(Season, Season.id == Match.season_id)
                                           .where(Season.start_year == first_test_season))).scalar_one()
            if start is None:
                return {"status": f"no matches in season {first_test_season}"}
            summary = await backtest_and_store(session, start, lambda m: report.stage("statistical", "backtest", m))
            await session.commit()
        return {"start": str(start), **{m: {"n": s["n"], "logloss_1x2": s["1x2"]["logloss"]} for m, s in summary.items()}}
    except Exception as exc:
        log.exception("refreshing the statistical back-tests failed", extra={"component": "training"})
        return {"error": f"{type(exc).__name__}: {exc}"}


async def _patterns(run_id: int, all_feats: pd.DataFrame, live: dict[str, pd.DataFrame], upcoming: pd.DataFrame,
                    report: Any) -> dict[str, Any]:
    """After the new backtest: mine patterns in the betting model's mistakes, test the corrector, and run the
    live ensemble through it (changed only in markets where it was adopted). Never fails the training run."""
    from backend import patterns

    if not cfg("patterns.enabled"):
        return {"status": "off"}
    pattern_run = await asyncio.to_thread(patterns.create_run, "training", run_id)
    try:
        report.stage("patterns", "patterns", "Looking for patterns in the betting model's mistakes")
        summary = await patterns.run(pattern_run, all_feats, progress=lambda m: report.stage("patterns", "patterns", m))
    except Exception as exc:  # the models are trained and stored either way
        log.exception("pattern run #%s after training failed", pattern_run, extra={"component": "patterns"})
        _set_pattern_failed(pattern_run, exc)
        return {"run_id": pattern_run, "error": f"{type(exc).__name__}: {exc}"}
    # The run itself finished: a failure in the live step is that step's problem, and must not mark a finished
    # pattern run failed (latest_run() would then fall back to an older run; code review M1).
    try:
        applied = await patterns.apply_live(live, upcoming) if cfg("patterns.apply_live") else {}
    except Exception as exc:
        log.exception("pattern run #%s: applying the corrector to live predictions failed", pattern_run,
                      extra={"component": "patterns"})
        applied = {"error": f"{type(exc).__name__}: {exc}"}
    return {"run_id": pattern_run, **summary, "live": applied}


def _set_pattern_failed(pattern_run: int, exc: Exception) -> None:
    from backend import patterns

    patterns._set(pattern_run, status="failed", finished_at=datetime.now(UTC), message=f"{type(exc).__name__}: {exc}")


def execute(run_id: int) -> None:
    from backend.models.ml import gpu_name

    with engine().connect() as connection:
        run = connection.execute(select(TrainingRun.models, TrainingRun.args).where(TrainingRun.id == run_id)).one()
    gpu = gpu_name()
    # Claim the run only while it is still queued: one the loop already gave up on (failed) or the owner stopped
    # is left alone, so it can't run next to its replacement (code review L11).
    with engine().begin() as connection:
        claimed = connection.execute(update(TrainingRun).where(TrainingRun.id == run_id, TrainingRun.status == "queued")
                                     .values(status="running", started_at=datetime.now(UTC), pid=os.getpid(),
                                             device=f"GPU: {gpu}" if gpu else "CPU (no CUDA GPU found)")).rowcount
    if not claimed:
        log.warning("training run #%s is no longer queued; not starting it", run_id)
        return
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        first = int((run.args or {}).get("first_test_season") or default_first_test_season())
        groups = dict((run.args or {}).get("feature_groups") or {})
        auto = bool((run.args or {}).get("auto_select"))
        tune = bool((run.args or {}).get("tune"))
        results = asyncio.run(_run_async(run_id, list(run.models), first, groups, auto, tune))
        _set(run_id, status="finished", finished_at=datetime.now(UTC), results=results,
             message="Trained, backtested and predicting upcoming matches")
        log.info("training run #%s finished", run_id)
    except Exception as exc:
        log.exception("training run #%s failed: %s: %s", run_id, type(exc).__name__, exc)
        _set(run_id, status="failed", finished_at=datetime.now(UTC), message=f"{type(exc).__name__}: {exc}")
        raise


async def _run_async(run_id: int, models: list[str], first: int, groups: dict[str, bool],
                     auto: bool = False, tune: bool = False) -> dict[str, Any]:
    from backend.database.engine import dispose_database_engine

    try:
        from backend.core.matchtime import earliest_league_today

        return await _train(run_id, models, first, earliest_league_today(), groups, auto, tune)
    finally:
        await dispose_database_engine()


def save_live_features(upcoming: pd.DataFrame) -> None:
    """Keep the model inputs of upcoming matches for the pages that explain a prediction (all groups, unblanked)."""
    path = data_file("analysis.live_features_file")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    upcoming.reset_index(drop=True).to_pickle(tmp)
    tmp.replace(path)


async def ml_live_predictions(matches: pd.DataFrame, as_of: date,
                              lineups: pd.DataFrame | None = None,
                              goal_events: pd.DataFrame | None = None,
                              news: pd.DataFrame | None = None,
                              team_stats: pd.DataFrame | None = None,
                              injuries: pd.DataFrame | None = None,
                              news_players: pd.DataFrame | None = None,
                              europe: pd.DataFrame | None = None,
                              extra_inputs: dict[str, pd.DataFrame] | None = None) -> dict[str, pd.DataFrame]:
    """Predict upcoming matches with every saved ML model (used by the automation loop)."""
    from backend.models.features import apply_feature_groups, build_features
    from backend.models.ml import (
        MODEL_CLASSES,
        ensemble,
        load_ensemble,
        load_feature_groups,
        load_league_choice,
        predict_variants,
        stored_name,
        upcoming_rows,
    )

    saved = [name for name in MODEL_CLASSES if (MODEL_DIR / name / "meta.json").exists()]
    if not saved:
        return {}
    feats = await asyncio.to_thread(build_features, matches, lineups, goal_events, news, team_stats, injuries,
                                    news_players, europe, extra_inputs)
    upcoming = upcoming_rows(feats, pd.Timestamp(as_of))
    await asyncio.to_thread(save_live_features, upcoming)  # for the match analysis window
    out: dict[str, pd.DataFrame] = {}
    parts: dict[str, pd.DataFrame] = {}
    for family in saved:
        try:
            model = await asyncio.to_thread(MODEL_CLASSES[family].load, MODEL_DIR / family)
        except (ValueError, KeyError, FileNotFoundError, ImportError, OSError) as exc:
            # saved with older features (wait for a retrain), or its library is missing (code review M12)
            log.error("the %s model could not be loaded for live predictions: %s: %s", family, type(exc).__name__,
                      exc, extra={"component": "training"})
            continue
        rows = apply_feature_groups(upcoming, load_feature_groups(MODEL_DIR / family))  # as it was trained
        preds = await asyncio.to_thread(predict_variants, family, model, rows, load_league_choice(MODEL_DIR / family))
        for variant, frame in preds.items():
            out[stored_name(family, variant)] = frame
        parts[family] = preds.get(cfg("training.ensemble_variant"), preds["global"])
    # The families the last training run kept in the ensemble (model review ML 6); every saved one before that
    chosen = load_ensemble(MODEL_DIR)
    members = [f for f in chosen if f in saved] if chosen is not None else saved
    autos = [parts[f] for f in members if f in parts]
    if len(members) > 1 and len(autos) < len(members):
        log.error("ml_ensemble made from %d of %d models: the others could not be loaded", len(autos), len(members),
                  extra={"component": "training"})
    if autos and (chosen is not None or len(saved) > 1):  # one member left still beats yesterday's ensemble
        out["ml_ensemble"] = ensemble(autos)
        if cfg("patterns.apply_live"):
            from backend.patterns import apply_live

            try:  # the pattern corrector, in the markets where it beat the raw model on held-out seasons
                await apply_live(out, upcoming)
            except Exception:
                log.exception("the pattern corrector could not be applied to live predictions",
                              extra={"component": "patterns"})
    return out


def main() -> None:
    from backend.models.ml import ML_MODELS

    parser = argparse.ArgumentParser(description="Train the ML models (regression, XGBoost, neural net) with live progress")
    parser.add_argument("--run-id", type=int, help="run a job created by the API")
    parser.add_argument("--models", default=",".join(ML_MODELS), help=f"comma-separated: {','.join(ML_MODELS)}")
    parser.add_argument("--first-test-season", type=int, help="default: derived from the data (see settings)")
    parser.add_argument("--players", action=argparse.BooleanOptionalAction, help="use the lineup/player features")
    parser.add_argument("--news", action=argparse.BooleanOptionalAction, help="use the news features")
    args = parser.parse_args()
    run_id = args.run_id or create_run([m.strip() for m in args.models.split(",") if m.strip()],
                                       args.first_test_season,
                                       {**default_feature_groups(),
                                        **{k: v for k, v in (("players", args.players), ("news", args.news)) if v is not None}})
    from backend.core import eventlog

    eventlog.setup("training", process=f"training#{run_id}", console="info", run_id=run_id)
    log.info("training run #%s started (pid %s)", run_id, os.getpid())
    execute(run_id)


if __name__ == "__main__":
    main()
