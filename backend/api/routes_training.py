"""Training page: start/stop ML training jobs and follow their live progress."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from backend import training
from backend.api import params
from backend.core.runs import show_dead
from backend.core.settings import cfg
from backend.database.engine import AsyncSessionFactory
from backend.database.models import TrainingRun

router = APIRouter(prefix="/api/training")

MODEL_INFO = {
    "reg": {"label": "Regression",
            "description": "Two simple regressions held back firmly, averaged: one straight to each market's chance, one through each side's expected goals. Trains in seconds on the processor."},
    "xgb": {"label": "XGBoost (gradient-boosted trees)",
            "description": "Five boosted-tree models (home/draw/away, Over/Under 2.5, BTTS, home and away goals). GPU via CUDA."},
    "nn": {"label": "Neural net (PyTorch)",
           "description": "One shared network with a head per market; goals as Poisson rates. GPU via CUDA."},
}


class StartTraining(BaseModel):
    models: list[str] = Field(default_factory=lambda: list(MODEL_INFO))
    first_test_season: int | None = None  # default: derived from the data
    feature_groups: dict[str, bool] | None = None  # default: training.feature_groups.*.default in settings
    auto_select: bool | None = None  # default: training.auto_select (test each group, keep what helps)
    tune: bool = False  # tune the model settings in this run even when it isn't due (tuning.every_days)


def _json(run: TrainingRun, full: bool = True) -> dict[str, Any]:
    data = {
        "id": run.id, "models": run.models, "args": run.args, "status": run.status, "device": run.device,
        "message": run.message, "created_at": run.created_at, "started_at": run.started_at,
        "finished_at": run.finished_at,
    }
    if full:
        data["results"], data["progress"] = run.results, run.progress
    else:  # the runs list only needs the headline; fold histories and curves stay on the detail call
        data["results"] = {}
        data["progress"] = {k: v for k, v in (run.progress or {}).items() if k != "curve"}
    return data


@router.get("/info")
async def info() -> dict[str, Any]:
    from backend.models.ml import gpu_name

    try:
        import xgboost  # noqa: F401
        has_xgb = True
    except ImportError:
        has_xgb = False
    try:
        import torch  # noqa: F401
        has_torch = True
    except ImportError:
        has_torch = False
    gpu = await asyncio.to_thread(gpu_name)
    saved = {name: (training.MODEL_DIR / name / "meta.json").exists() for name in MODEL_INFO}
    try:
        first = await asyncio.to_thread(training.default_first_test_season)
    except ValueError:
        first = None
    return {"gpu": gpu, "libraries": {"xgboost": has_xgb, "torch": has_torch},
            "default_first_test_season": first,
            "default_feature_groups": training.default_feature_groups(),
            "auto_select": cfg("training.auto_select"),
            "feature_groups": [{"name": n, "label": g["label"], "about": g["about"]}
                               for n, g in cfg("training.feature_groups").items()],
            "models": [{"name": n, **i, "saved": saved[n]} for n, i in MODEL_INFO.items()],
            "tuning": tuning_state()}


def tuning_state() -> dict[str, Any]:
    """What automatic tuning last did and the model settings in use now, each marked tuned, yours or default."""
    from backend.core import settings as settings_module
    from backend.models.tuning import _get, current

    meta = settings_module.tuned().get("meta") or {}
    tuned = settings_module.tuned_values().get("training", {})
    owner = settings_module.overrides().get("training", {})
    out: dict[str, Any] = {"enabled": cfg("tuning.enabled"), "every_days": cfg("tuning.every_days"),
                           "last": meta.get("at"), "groups": meta.get("groups"), "families": {}}
    for family, specs in (cfg("tuning.space") or {}).items():
        now = current(family, list(specs))
        out["families"][family] = {
            "result": (meta.get("families") or {}).get(family),
            "settings": [{"key": k, "value": v, "default": _get(settings_module.defaults()["training"][family], k),
                          "source": "yours" if _get(owner.get(family, {}), k) is not None else
                          "tuned" if _get(tuned.get(family, {}), k) is not None else "default"}
                         for k, v in now.items()]}
    return out


@router.get("/runs")
async def runs(limit: int = Query(20, ge=1)) -> list[dict[str, Any]]:
    params.rows(limit)
    async with AsyncSessionFactory() as session:
        rows = (await session.execute(
            select(TrainingRun).order_by(TrainingRun.id.desc()).limit(limit))).scalars().all()
        await show_dead(list(rows))  # shown, not saved (S5)
    return [_json(r, full=False) for r in rows]


@router.get("/runs/{run_id}")
async def run(run_id: int) -> dict[str, Any]:
    async with AsyncSessionFactory() as session:
        row = await session.get(TrainingRun, run_id)
        if row is None:
            raise HTTPException(404, "No such training run")
        await show_dead([row])
        return _json(row)


@router.get("/runs/{run_id}/log")
async def run_log(run_id: int, tail: int = Query(80, ge=1)) -> dict[str, Any]:
    params.lines(tail)
    path = training.log_path(run_id)
    if not path.exists():
        return {"lines": []}
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return {"lines": lines[-tail:]}


@router.post("/runs")
async def start(body: StartTraining) -> dict[str, Any]:
    unknown = [m for m in body.models if m not in MODEL_INFO]
    if unknown or not body.models:
        raise HTTPException(400, f"Choose models from {', '.join(MODEL_INFO)}")
    async with AsyncSessionFactory() as session:
        busy = (await session.execute(select(func.count()).select_from(TrainingRun).where(
            TrainingRun.status.in_(training.ACTIVE)))).scalar_one()
    if busy:
        raise HTTPException(409, "A training run is already going. Stop it or wait for it to finish.")
    run_id = await asyncio.to_thread(training.create_run, body.models, body.first_test_season,
                                     body.feature_groups, body.auto_select, body.tune)
    await asyncio.to_thread(training.launch, run_id)
    return {"id": run_id}


@router.post("/runs/{run_id}/stop")
async def stop(run_id: int) -> dict[str, Any]:
    stopped = await asyncio.to_thread(training.stop, run_id)
    if stopped is None:
        raise HTTPException(404, "No such training run")
    return {"ok": True, "stopped": stopped}  # False: it had already ended, so it keeps its status
