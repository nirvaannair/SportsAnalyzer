"""Patterns page: what the pattern finder found in the betting model's mistakes, whether the corrector was
adopted (with the held-out numbers), and how that changed over time.

  * GET  /api/patterns: latest run, run history (held-out log loss raw vs corrected per market), every
    remembered pattern (confirmed / candidate / faded) with its history, and the proposed inputs;
  * GET  /api/patterns/{pattern_id}: one pattern's numbers in every run that measured it;
  * POST /api/patterns/runs: start a pattern run now (own process, like a training run).
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException
from sqlalchemy import select

from backend import patterns
from backend.core.settings import cfg
from backend.database.engine import AsyncSessionFactory
from backend.database.models import AppSetting, Pattern, PatternFinding, PatternRun
from backend.scraping.run import pid_alive

router = APIRouter(prefix="/api/patterns")
STATUSES = ("confirmed", "candidate", "faded", "dropped")  # display order


def _run(run: PatternRun) -> dict[str, Any]:
    return {"id": run.id, "status": run.status, "trigger": run.trigger, "training_run_id": run.training_run_id,
            "model": run.model, "created_at": run.created_at, "started_at": run.started_at,
            "finished_at": run.finished_at, "summary": run.summary, "evaluation": run.evaluation,
            "decision": run.decision, "message": run.message,
            "corrector_patterns": {m: len(c.get("patterns", [])) for m, c in (run.correctors or {}).items()}}


def _pattern(p: Pattern) -> dict[str, Any]:
    return {"id": p.id, "key": p.key, "market": p.market, "selection": p.selection, "labels": p.labels,
            "text": p.text, "status": p.status, "times_found": p.times_found, "times_confirmed": p.times_confirmed,
            "first_found_at": p.first_found_at, "first_confirmed_at": p.first_confirmed_at,
            "last_seen_at": p.last_seen_at, "latest": p.latest, "in_corrector": p.in_corrector,
            "acted_on": p.acted_on, "weight": p.weight, "columns": p.columns}


async def _mark_dead(session, rows: list[PatternRun]) -> None:
    for run in rows:
        if run.status == "running" and not await asyncio.to_thread(pid_alive, run.pid, run.started_at):
            run.status, run.finished_at = "failed", datetime.now(UTC)
            run.message = run.message or "The pattern process ended unexpectedly (see data/patterns/run_N.log)."
    await session.commit()


@router.get("")
async def overview() -> dict[str, Any]:
    async with AsyncSessionFactory() as session:
        runs = (await session.execute(select(PatternRun).order_by(PatternRun.id.desc())
                                      .limit(cfg("patterns.history_runs")))).scalars().all()
        await _mark_dead(session, list(runs))
        rows = (await session.execute(select(Pattern))).scalars().all()
        proposals = await session.get(AppSetting, patterns.PROPOSALS_KEY)
        live = await patterns.live_record(session)
    finished = [r for r in runs if r.status == "finished"]
    listed = sorted(rows, key=lambda p: (STATUSES.index(p.status) if p.status in STATUSES else len(STATUSES), -abs((p.latest or {}).get("discovery", {}).get("gap", 0))))
    live_matches = live.get("matches") or {}
    return {
        "model": patterns.target_model(),
        "settings": {k: cfg(f"patterns.{k}") for k in ("confirm_seasons", "min_matches", "min_confirm_matches", "fdr",
                                                          "confirm_fdr", "min_gap", "eval_seasons", "enabled",
                                                          "apply_live", "remine_every_days", "remine_after_new_results")}
                    | {"adopt": cfg("patterns.adopt")},
        "latest": _run(finished[0]) if finished else None,
        "active": next((_run(r) for r in runs if r.status in patterns.ACTIVE), None),
        "runs": [_run(r) for r in runs],
        "patterns": [_pattern(p) for p in listed],
        "counts": {s: sum(p.status == s for p in rows) for s in STATUSES},
        "proposals": (proposals.value or {}).get("proposals", []) if proposals and isinstance(proposals.value, dict) else [],
        "live": {"at": live.get("at"), "run_id": live.get("run_id"), "adopted": live.get("adopted", []),
                 "matches": len(live_matches),
                 "with_patterns": sum(bool(m.get("patterns")) for m in live_matches.values())},
    }


@router.get("/{pattern_id}")
async def pattern(pattern_id: int) -> dict[str, Any]:
    async with AsyncSessionFactory() as session:
        row = await session.get(Pattern, pattern_id)
        if row is None:
            raise HTTPException(404, "No such pattern")
        history = (await session.execute(
            select(PatternFinding, PatternRun.finished_at).join(PatternRun, PatternRun.id == PatternFinding.run_id)
            .where(PatternFinding.pattern_id == pattern_id).order_by(PatternFinding.run_id))).all()
    return {**_pattern(row), "history": [
        {"run_id": f.run_id, "at": at, "confirmed": f.confirmed, "discovery": f.discovery,
         "confirmation": f.confirmation, "weight": f.weight} for f, at in history]}


@router.post("/runs")
async def start() -> dict[str, Any]:
    async with AsyncSessionFactory() as session:
        current = await patterns.latest_run(session, finished=False)
        if current is not None and current.status in patterns.ACTIVE:
            if current.status == "queued" or await asyncio.to_thread(pid_alive, current.pid, current.started_at):
                raise HTTPException(409, f"Pattern run #{current.id} is still running.")
            current.status, current.finished_at = "failed", datetime.now(UTC)
            await session.commit()
    run_id = await asyncio.to_thread(patterns.create_run, "manual")
    await asyncio.to_thread(patterns.launch, run_id)
    return {"id": run_id}
