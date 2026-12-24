"""Background loop inside the API server: keeps fixtures, predictions and strategies moving.

Every 15 minutes: load final scores (ESPN; football-data.co.uk every few hours; Stake via the
helper, backend/results.py), settle finished bets, apply drawdown stops, let enabled strategies place bets.
Every 6 hours (and at start-up): refresh upcoming fixtures and re-predict them (backend/refresh.py, own process);
sooner, in the same cycle, once
automation.refresh_after_new_results new final scores are in, so strategies never bet on form, ratings, tables or
stakes from before the latest results.
Every cycle: retrain the ML models if the last run is older than training.retrain_every_days, or
sooner once training.retrain_after_new_results matches have finished since it (new results), or once the
API-Football back-fill of the newest seasons has finished (training.retrain_after_new_details).
Every cycle: forward test (mock bets on upcoming matches, settle finished ones, re-learn calibration),
then refit the selected-pick correction from every settled pick and bet leg (backend/evaluation/picks.py).
Every 15 minutes: keep the ESPN scraper going (backend/scraping/auto.py), if its switch is on.
Every cycle: re-mine patterns in the betting model's mistakes when due (backend/patterns.py, own process);
when a pattern run finishes, live predictions are refreshed so an adopted corrector is used at once.

New code on disk (a git pull, or start.ps1's update) is loaded by itself: between cycles, once the checked-out commit
differs from the one the API started on, no training or pattern run is active and no package list changed, the API
exits and its keep-running window starts it again on the new code (automation.restart_on_new_code).

Nothing here can send a real bet by itself: real orders only go out through the Stake
helper while Execution is ON on the Stake page, and within the .env caps.
"""

from __future__ import annotations

import asyncio
import logging
import math
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.dialects.postgresql import insert

from backend.core.settings import cfg
from backend.database.engine import AsyncSessionFactory
from backend.database.models import AppSetting

log = logging.getLogger("sportsanalyzer.automation")



PACKAGE_FILES = ("requirements.lock", "pyproject.toml", "frontend/package-lock.json", "frontend/package.json")


def _git(*args: str) -> tuple[int, str]:
    import subprocess
    from pathlib import Path

    try:
        done = subprocess.run(["git", *args], cwd=Path(__file__).resolve().parents[1], capture_output=True,
                              text=True, timeout=cfg("automation.git_timeout_seconds"))
    except (OSError, subprocess.SubprocessError):
        return -1, ""
    return done.returncode, done.stdout.strip()


def code_version() -> str | None:
    """The checked-out commit, or None without git."""
    code, out = _git("rev-parse", "HEAD")
    return (out or None) if code == 0 else None


def packages_changed(old: str, new: str) -> bool:
    """Did a package list change between two commits? Then only start.ps1 (which installs them) may restart."""
    code, _ = _git("diff", "--quiet", old, new, "--", *PACKAGE_FILES)
    return code != 0  # 1 = changed; anything else (unknown commit, no git) counts as changed: be careful


def restart_reason(started_on: str | None, now: str | None, packages: bool, active_runs: list[str]) -> str | None:
    """Why the API should restart itself now (None = keep running): new code is checked out and it is safe."""
    if not cfg("automation.restart_on_new_code") or not started_on or not now or now == started_on:
        return None
    if packages or active_runs:
        return None
    return f"new code {now[:7]} (running {started_on[:7]})"


async def active_runs() -> list[str]:
    """Training and pattern runs in progress: a restart waits for them."""
    from sqlalchemy import select

    from backend.database.models import PatternRun, TrainingRun

    async with AsyncSessionFactory() as session:
        training = (await session.execute(select(TrainingRun.id).where(
            TrainingRun.status.in_(("queued", "running"))))).scalars().all()
        patterns = (await session.execute(select(PatternRun.id).where(
            PatternRun.status.in_(("queued", "running"))))).scalars().all()
    return [f"training run #{i}" for i in training] + [f"pattern run #{i}" for i in patterns]


async def restart_if_new_code(started_on: str | None, warned: set[str]) -> None:
    """Exit for the keep-running window to start the API again on new code (see the module docstring)."""
    import os

    now = await asyncio.to_thread(code_version)
    if not started_on or not now or now == started_on or not cfg("automation.restart_on_new_code"):
        return
    packages = await asyncio.to_thread(packages_changed, started_on, now)
    runs = await active_runs()
    reason = restart_reason(started_on, now, packages, runs)
    if reason is None:
        why = ("its package lists changed: restart the app with the desktop shortcut so start.ps1 installs them"
               if packages else f"waiting for {', '.join(runs)}")
        if f"{now}:{why}" not in warned:
            warned.add(f"{now}:{why}")
            log.warning("new code %s is checked out but not loaded yet: %s", now[:7], why)
        return
    log.warning("restarting the API to load %s", reason, extra={"context": {"step": "restart"}})
    logging.shutdown()  # flush the event log before leaving
    os._exit(cfg("automation.restart_exit_code"))


async def _save(state: dict[str, Any]) -> None:
    async with AsyncSessionFactory() as session:
        statement = insert(AppSetting).values(key="automation", value=state)
        await session.execute(statement.on_conflict_do_update(index_elements=["key"],
                                                              set_={"value": statement.excluded.value}))
        await session.commit()


async def refresh_fixtures_and_predictions() -> dict[str, Any]:
    """Minutes of heavy work, so in a process of its own (backend/refresh.py): the pages stay fast meanwhile."""
    from backend.core.process import run_module

    return await run_module("backend.refresh")


async def results_cycle() -> dict[str, Any]:
    from backend.results import cycle

    return await cycle(AsyncSessionFactory)


async def strategy_cycle() -> dict[str, Any]:
    from backend.strategies.engine import run_cycle

    async with AsyncSessionFactory() as session:
        report = await run_cycle(session)
        await session.commit()
    return report


async def backfill_finished_since(since: datetime) -> str | None:
    """A reason to retrain now if the API-Football match details of the newest seasons are all in and at least
    training.retrain_after_new_details detail requests arrived since the last run (new xG, player ratings)."""
    from sqlalchemy import text

    enough = cfg("training.retrain_after_new_details")
    if not enough:
        return None
    settings = cfg("collector.providers.api_football")
    async with AsyncSessionFactory() as session:
        row = (await session.execute(text("""
            SELECT count(*) FILTER (WHERE status = 'pending' AND priority < :older),
                   count(*) FILTER (WHERE status = 'done' AND done_at > :since)
            FROM collector_tasks WHERE provider = 'api_football' AND kind = :kind
        """), {"older": settings["older_seasons_after"], "since": since, "kind": settings["details"]["kind"]})).one()
    pending, done = int(row[0]), int(row[1])
    if pending == 0 and done >= enough:
        return f"API-Football back-fill of the newest seasons finished ({done} match-detail batches since the last run)"
    return None


async def fail_dead_training_runs(session) -> list[int]:
    """Self-healing: a training run whose process is gone (app restart, crash, PC switched off) would otherwise stay
    "running" for ever and block every later retrain. Mark it failed so the loop starts a new one; same for a run
    that never left the queue (training.queued_timeout_minutes) and one still running after training.max_hours
    (hung: its process is stopped first). A process id reused by another program after a restart doesn't count
    as the run's (code review L4)."""
    from sqlalchemy import select

    from backend import training
    from backend.core.process import kill_run
    from backend.database.models import TrainingRun
    from backend.scraping.run import pid_alive

    now = datetime.now(UTC)
    rows = (await session.execute(select(TrainingRun).where(TrainingRun.status.in_(training.ACTIVE)))).scalars().all()
    failed = []
    for run in rows:
        if run.status == "running" and not await asyncio.to_thread(pid_alive, run.pid, run.started_at):
            run.message = "The training process stopped (app restart or crash); the automation loop starts it again."
        elif run.status == "running" and now - (run.started_at or run.created_at) > timedelta(
                hours=cfg("training.max_hours")):
            await asyncio.to_thread(kill_run, run.pid, run.started_at)
            run.message = (f"Still running after {cfg('training.max_hours')} h (hung); stopped, and the automation "
                           "loop starts it again.")
        elif run.status == "queued" and now - run.created_at > timedelta(minutes=cfg("training.queued_timeout_minutes")):
            run.message = "Never started; the automation loop starts it again."
        else:
            continue
        run.status, run.finished_at = "failed", now
        failed.append(run.id)
    if failed:
        await session.commit()
    return failed


def retry_wait(runs: list, days: float, base_key: str = "training.retry_after_failed_minutes") -> datetime | None:
    """After failed runs in a row (newest first), when to try again: `base_key` minutes (training's
    retry_after_failed_minutes unless given), doubling per failure, at most `days`. None = no failure to wait for (or
    the wait is over). Pattern runs use it too (code review L10)."""
    failures = 0
    for run in runs:
        if run.status != "failed":
            break
        failures += 1
    if not failures:
        return None
    minutes = min(cfg(base_key) * 2 ** (failures - 1), days * 24 * 60)
    again = (runs[0].finished_at or runs[0].created_at) + timedelta(minutes=minutes)
    return again if datetime.now(UTC) < again else None


async def retrain_cycle() -> dict[str, Any]:
    """Start a training run (all models, auto-selected data) when the last one is older than
    training.retrain_every_days, or earlier once training.retrain_after_new_results matches have
    finished since it. Runs in its own process; one at a time. It waits while the computer is needed for something else
    (training.wait), but never longer than training.wait.longest_days after the weekly date."""
    from sqlalchemy import select

    from backend import training
    from backend.database.models import TrainingRun

    days = cfg("training.retrain_every_days")
    if not days:
        return {"retrain": "off"}
    async with AsyncSessionFactory() as session:
        dead = await fail_dead_training_runs(session)
        runs = (await session.execute(select(TrainingRun).order_by(TrainingRun.id.desc()).limit(20))).scalars().all()
    if any(r.status in training.ACTIVE for r in runs):
        return {"retrain": "a run is in progress"}
    wait = retry_wait(runs, days)
    if wait is not None:
        return {"retrain": f"run #{runs[0].id} stopped{' (process gone)' if dead else ''}; "
                           f"starting it again after {wait:%Y-%m-%d %H:%M} UTC"}
    last = next((r for r in runs if r.status == "finished"), None)
    reason, can_wait = "first run", False  # without a trained model there is nothing to bet with
    if last:
        since = last.finished_at or last.created_at
        can_wait = datetime.now(UTC) - since < timedelta(days=days + cfg("training.wait.longest_days"))
        new_results = await finished_since(since)
        enough = cfg("training.retrain_after_new_results")
        new_data = await backfill_finished_since(since)
        if not new_data and cfg("training.retrain_on_stopped_groups"):
            from backend.api.routes_analysis import live_features

            stopped = training.stopped_groups(last.results, await asyncio.to_thread(live_features))
            if stopped:
                new_data = f"the data of {', '.join(stopped)} stopped arriving for upcoming matches"
        quiet = not (enough and new_results >= enough) and not new_data
        if datetime.now(UTC) - since < timedelta(days=days) and quiet:
            return {"retrain": f"next after {(since + timedelta(days=days)).date()}"
                               f" ({new_results} new results since the last run)"}
        reason = new_data or f"{new_results} new results since run #{last.id}"
    from backend.core.process import computer_busy
    from backend.models.ml import ML_MODELS

    if can_wait and (busy := await asyncio.to_thread(computer_busy)):
        return {"retrain": f"due ({reason}), waiting until the computer is free: {busy}", "retrain_waits_for": busy}
    run_id = await asyncio.to_thread(training.create_run, list(ML_MODELS))
    await asyncio.to_thread(training.launch, run_id)
    return {"retrain": f"started training run #{run_id} ({reason})"}


async def finished_count() -> int:
    """Matches with a final score, all told: when it grows, there are new results to predict with."""
    from sqlalchemy import func, select

    from backend.database.models import Match

    async with AsyncSessionFactory() as session:
        return int((await session.execute(select(func.count()).select_from(Match).where(
            Match.status == "finished", Match.home_goals.is_not(None)))).scalar_one())


async def finished_since(since: datetime) -> int:
    """Matches with a final score that kicked off after `since` (each one is a new training row)."""
    from sqlalchemy import func, select

    from backend.database.models import Match

    async with AsyncSessionFactory() as session:
        return int((await session.execute(select(func.count()).select_from(Match).where(
            Match.status == "finished", Match.home_goals.is_not(None),
            Match.match_date >= since.date()))).scalar_one())


async def forward_cycle() -> dict[str, Any]:
    from backend.evaluation.picks import refresh
    from backend.forward import cycle

    async with AsyncSessionFactory() as session:
        report = await cycle(session)
        await session.commit()
    async with AsyncSessionFactory() as session:  # settled picks -> the correction strategies bet with
        report["picks"] = await refresh(session)
        await session.commit()
    return report


async def patterns_cycle() -> dict[str, Any]:
    from backend.patterns import cycle

    return await cycle()


async def scraper_cycle() -> dict[str, Any]:
    from backend.scraping.auto import cycle

    async with AsyncSessionFactory() as session:
        report = await cycle(session)
        await session.commit()
    return report


# Each step's own component in the log (Logs page, salog), so "errors per component" points at the right part.
STEP_COMPONENTS = {"refresh": "predictions", "results": "results", "strategies": "strategies",
                   "retrain": "training", "forward": "forward", "patterns": "patterns",
                   "edge_reality": "evaluation", "scraper": "scraper", "log_retention": "logs"}


def _summary(result: Any) -> Any:
    """A short, readable version of a step's report for its log event."""
    if isinstance(result, dict):
        return {k: v for k, v in result.items() if not isinstance(v, (list, dict)) or len(str(v)) < 300}
    return result


async def step(name: str, call) -> Any:
    """Run one automation step and record it as an event: success with its summary and duration, or the error
    with its traceback (then re-raised, so the caller decides what the cycle does next)."""
    import time

    started = time.monotonic()
    component = STEP_COMPONENTS.get(name, "automation")
    try:  # a hung source or a database lock wait can no longer freeze the loop (code review L6)
        result = await asyncio.wait_for(call(), timeout=step_timeout(name))
    except Exception as exc:
        log.exception("%s step failed: %s: %s", name, type(exc).__name__, exc,
                      extra={"component": component,
                             "context": {"step": name, "ok": False,
                                         "seconds": round(time.monotonic() - started, 2)}})
        raise
    log.info("%s step ok", name, extra={"component": component, "context": {
        "step": name, "ok": True, "seconds": round(time.monotonic() - started, 2), "result": _summary(result)}})
    return result


def step_timeout(name: str) -> float:
    """Seconds a step may take before it is cancelled and recorded as failed (automation.step_timeout_minutes)."""
    limits = cfg("automation.step_timeout_minutes")
    return float(limits.get(name, limits["default"])) * 60


def cycle_seconds() -> float:
    """Seconds between cycles: automation.cycle_minutes, never below automation.min_cycle_minutes (0 used to make a
    tight loop; code review L11)."""
    return max(float(cfg("automation.cycle_minutes")), float(cfg("automation.min_cycle_minutes"))) * 60


def refresh_due(now: datetime, last_refresh: datetime | None, failed_at: datetime | None, failures: int,
                new_results: int = 0) -> bool:
    """Is the fixtures + predictions refresh due? Every automation.refresh_hours after the last good one, or as soon
    as automation.refresh_after_new_results final scores have come in since it (0 = off), at most once per
    automation.refresh_after_results_gap_minutes; after failures in a row,
    again after automation.refresh_retry_minutes, doubling per failure, at most refresh_hours (a source that is down
    is not retried first thing in every cycle, and never blocks the rest of it)."""
    every = timedelta(hours=cfg("automation.refresh_hours"))
    if failures and failed_at is not None:
        minutes = min(cfg("automation.refresh_retry_minutes") * 2 ** (failures - 1), every.total_seconds() / 60)
        return now - failed_at >= timedelta(minutes=minutes)
    after = cfg("automation.refresh_after_new_results")
    gap = timedelta(minutes=cfg("automation.refresh_after_results_gap_minutes"))  # a refresh takes minutes
    if after and new_results >= after and (last_refresh is None or now - last_refresh >= gap):
        return True
    return last_refresh is None or now - last_refresh >= every


async def reap_runs() -> dict[str, Any]:
    """Save training, pattern and scraper runs whose process died as failed (the pages only show them so)."""
    from backend.core.runs import reap_dead_runs

    async with AsyncSessionFactory() as session:
        count = await reap_dead_runs(session)
        await session.commit()
    return {"dead_runs": count}


async def prune_logs() -> dict[str, Any]:
    from backend.core.logstore import prune

    async with AsyncSessionFactory() as session:
        report = await prune(session)
        await session.commit()
    return report


async def loop() -> None:
    """The automation loop, as the only copy across processes and restarted if it ever stops (code review D5, L6)."""
    from backend.core.supervisor import supervised

    await supervised("The automation loop", "automation", "sportsanalyzer.automation_loop", cycles)


async def cycles() -> None:
    import time

    state: dict[str, Any] = {"started_at": datetime.now(UTC).isoformat()}
    last_refresh: datetime | None = None
    refresh_failed_at: datetime | None = None
    refresh_failures = 0
    finished_at_refresh: int | None = None  # final scores in the database at the last good refresh
    last_prune: datetime | None = None
    last_stats_repair: datetime | None = None
    started_on = await asyncio.to_thread(code_version)  # new code on disk later: restart_if_new_code
    warned: set[str] = set()
    await asyncio.sleep(cfg("automation.startup_delay_seconds"))  # let the server finish starting
    log.info("automation loop started", extra={"context": {"step": "loop"}})
    while True:
        now = datetime.now(UTC)
        started = time.monotonic()
        failed: list[str] = []
        try:
            try:  # a finished pattern run may have changed the corrector: predict again with it
                from backend.patterns import finished_since

                if await finished_since(last_refresh):
                    last_refresh, refresh_failed_at, refresh_failures = None, None, 0
            except Exception:
                log.exception("pattern run check failed", extra={"component": "patterns"})
            try:
                await reap_runs()
            except Exception:
                log.exception("dead run check failed")
            try:  # scores first, so this cycle's settling sees them
                results = await step("results", results_cycle)
            except Exception as exc:
                failed.append("results")
                results = {"error": f"{type(exc).__name__}: {exc}"}
            state["last_cycle"] = {"at": datetime.now(UTC).isoformat(), "results": results}
            # After the scores, so new results go into the predictions before strategies bet on them.
            try:
                finished = await finished_count()
            except Exception:
                log.exception("finished-match count failed")
                finished = finished_at_refresh
            new_results = finished - finished_at_refresh if finished_at_refresh is not None else 0
            if refresh_due(now, last_refresh, refresh_failed_at, refresh_failures, new_results):
                try:  # a failed refresh (a source down, a model that raises) must not stop settling and betting
                    state["last_refresh"] = {"at": now.isoformat(), "new_results": new_results,
                                             **(await step("refresh", refresh_fixtures_and_predictions))}
                    last_refresh, refresh_failed_at, refresh_failures = now, None, 0
                    finished_at_refresh = finished
                    state.pop("last_refresh_error", None)
                except Exception as exc:
                    failed.append("refresh")
                    refresh_failed_at, refresh_failures = now, refresh_failures + 1
                    state["last_refresh_error"] = {"at": now.isoformat(), "failures": refresh_failures,
                                                   "error": f"{type(exc).__name__}: {exc}"}
            try:  # settling and strategies; a failure here must not skip retraining, the forward test or the scraper
                state["last_cycle"].update(await step("strategies", strategy_cycle))
            except Exception as exc:
                failed.append("strategies")
                state["last_cycle"]["strategies_error"] = f"{type(exc).__name__}: {exc}"
            try:
                state["last_cycle"].update(await step("retrain", retrain_cycle))
            except Exception as exc:
                failed.append("retrain")
                state["last_cycle"]["retrain"] = f"error: {type(exc).__name__}: {exc}"
            try:
                state["last_cycle"]["forward"] = await step("forward", forward_cycle)
            except Exception as exc:
                failed.append("forward")
                state["last_cycle"]["forward"] = f"error: {type(exc).__name__}: {exc}"
            try:
                state["last_cycle"].update(await step("patterns", patterns_cycle))
            except Exception as exc:
                failed.append("patterns")
                state["last_cycle"]["patterns"] = f"error: {type(exc).__name__}: {exc}"
            try:  # what bets with each claimed edge really did in the backtest (Live analysis page)
                from backend.evaluation.edge_reality import refresh as refresh_edge_reality

                async def edge_reality() -> dict[str, Any]:
                    async with AsyncSessionFactory() as session:
                        report = await refresh_edge_reality(session)
                        await session.commit()
                    return report

                state["last_cycle"].update(await step("edge_reality", edge_reality))
            except Exception as exc:
                failed.append("edge_reality")
                state["last_cycle"]["edge_reality"] = f"error: {type(exc).__name__}: {exc}"
            try:
                state["last_cycle"].update(await step("scraper", scraper_cycle))
            except Exception as exc:  # the scraper must never stop betting automation
                failed.append("scraper")
                state["last_cycle"]["scraper"] = f"error: {type(exc).__name__}: {exc}"
            if last_stats_repair is None or now - last_stats_repair >= timedelta(
                    hours=cfg("collector.stats_repair_every_hours")):
                try:  # team stats another write wiped are rebuilt from the stored answers (collector/stats_repair.py)
                    from backend.collector.stats_repair import restore_wiped_stats

                    async def stats_repair() -> dict[str, Any]:
                        async with AsyncSessionFactory() as session:
                            report = await restore_wiped_stats(session)
                            await session.commit()
                        return report

                    state["last_cycle"]["stats_repair"] = await step("stats_repair", stats_repair)
                    last_stats_repair = now
                except Exception as exc:
                    failed.append("stats_repair")
                    state["last_cycle"]["stats_repair"] = f"error: {type(exc).__name__}: {exc}"
            if last_prune is None or now - last_prune >= timedelta(hours=cfg("logs.prune_every_hours")):
                try:  # retention of the log itself
                    state["last_cycle"]["log_retention"] = await step("log_retention", prune_logs)
                    last_prune = now
                except Exception:
                    failed.append("log_retention")
            state["last_error"] = None
        except Exception as exc:  # keep the loop alive; show the problem on the dashboard
            log.exception("automation cycle failed", extra={"context": {"step": "cycle", "ok": False}})
            failed.append("cycle")
            state["last_error"] = {"at": datetime.now(UTC).isoformat(), "error": f"{type(exc).__name__}: {exc}"}
        seconds = round(time.monotonic() - started, 1)
        if failed:
            log.warning("automation cycle finished in %ss with failed steps: %s", seconds, ", ".join(failed),
                        extra={"context": {"step": "cycle", "ok": False, "failed": failed, "seconds": seconds}})
        else:
            log.info("automation cycle finished in %ss", seconds,
                     extra={"context": {"step": "cycle", "ok": True, "seconds": seconds}})
        state["next_cycle_at"] = (datetime.now(UTC) + timedelta(seconds=cycle_seconds())).isoformat()
        try:
            await _save(state)
        except Exception:
            log.exception("could not save automation state")
        wait = cycle_seconds()
        chunk = min(wait, float(cfg("automation.new_code_check_seconds")))
        for _ in range(max(1, math.ceil(wait / chunk))):  # look for new code every minute while waiting
            try:
                await restart_if_new_code(started_on, warned)
            except Exception:
                log.exception("new-code check failed")
            await asyncio.sleep(chunk)
