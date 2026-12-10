"""Database watchdog: start Docker Desktop and the database container again when the database stops answering.

The database runs in Docker Desktop. start.ps1 starts both at log-on, but nothing brought them back when Docker
Desktop stopped later: on 2026-12-09 it quit at 22:35, the database was gone for over an hour, training run #13
failed, and the automation loop could do nothing. This loop checks the database every
`database_watchdog.check_seconds`. After `failures_before_restart` failed checks in a row it starts Docker Desktop
(if `docker info` fails) and then the database service (`docker compose up -d --wait`), as start.ps1 does. A restart
that doesn't bring the database back is tried again after `retry_minutes`, doubling, at most `max_retry_minutes`.

It runs without the database (no advisory lock): a second API process would only repeat the same harmless commands.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import Path
from typing import Any

from backend.core import shutdown
from backend.core.config import PROJECT_ROOT
from backend.core.settings import cfg

log = logging.getLogger("sportsanalyzer.database")


async def database_answers() -> bool:
    """One `SELECT 1` within database_watchdog.check_timeout_seconds."""
    from sqlalchemy import text

    from backend.database.engine import engine

    async def ping() -> None:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))

    try:
        await asyncio.wait_for(ping(), timeout=cfg("database_watchdog.check_timeout_seconds"))
        return True
    except Exception:
        return False


async def _run(*command: str, timeout: float) -> bool:
    """Run a program in the project folder; True when it exits with 0 within `timeout` seconds."""
    try:
        process = await asyncio.create_subprocess_exec(
            *command, cwd=str(PROJECT_ROOT), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    except OSError:  # the program isn't installed or isn't on PATH
        return False
    try:
        return await asyncio.wait_for(process.wait(), timeout=timeout) == 0
    except TimeoutError:
        process.kill()
        return False


def docker_desktop() -> Path | None:
    """Docker Desktop's program, under Program Files (None when it isn't there, e.g. not Windows)."""
    base = os.environ.get("ProgramFiles")
    path = Path(base) / cfg("database_watchdog.docker_desktop") if base else None
    return path if path and path.exists() else None


async def restart_database() -> dict[str, Any]:
    """Start Docker Desktop if its engine doesn't answer, then the database service. Returns what was done."""
    check = float(cfg("database_watchdog.check_timeout_seconds"))
    done: dict[str, Any] = {"docker_started": False}
    if not await _run("docker", "info", timeout=check * 3):
        program = docker_desktop()
        if program is None:
            return {**done, "ok": False, "why": "Docker Desktop is not installed where settings say"}
        await asyncio.create_subprocess_exec(str(program), cwd=str(program.parent))
        done["docker_started"] = True
        deadline = time.monotonic() + float(cfg("startup.docker_wait_seconds"))
        while not await _run("docker", "info", timeout=check * 3):
            if time.monotonic() > deadline:
                return {**done, "ok": False, "why": "Docker Desktop did not start in time"}
            await asyncio.sleep(cfg("startup.poll_seconds"))
    up = await _run("docker", "compose", "up", "-d", "--wait", cfg("database_watchdog.compose_service"),
                    timeout=float(cfg("startup.docker_wait_seconds")))
    return {**done, "ok": up, "why": None if up else "the database container did not start"}


def retry_minutes(attempts: int) -> float:
    """Minutes to wait after `attempts` restarts in a row that didn't bring the database back."""
    return min(cfg("database_watchdog.retry_minutes") * 2 ** max(attempts - 1, 0),
               cfg("database_watchdog.max_retry_minutes"))


async def watch() -> None:
    """Check the database for the life of the API; restart Docker and the database when it stays down."""
    failures, attempts, next_try = 0, 0, 0.0
    down_since: float | None = None
    while True:
        await asyncio.sleep(cfg("database_watchdog.check_seconds"))
        if not cfg("database_watchdog.enabled") or shutdown.stopping():  # Stop everything: Docker stays stopped
            continue
        if await database_answers():
            if down_since is not None:
                log.info("The database answers again after %d min", round((time.monotonic() - down_since) / 60),
                         extra={"context": {"restarts": attempts}})
            failures, attempts, next_try, down_since = 0, 0, 0.0, None
            continue
        failures += 1
        down_since = down_since or time.monotonic()
        if failures < cfg("database_watchdog.failures_before_restart") or time.monotonic() < next_try:
            continue
        attempts += 1
        log.error("The database does not answer (%d checks in a row): starting Docker and the database again",
                  failures, extra={"context": {"attempt": attempts}})
        try:
            result = await restart_database()
        except Exception as exc:  # never let the watchdog itself stop
            result = {"ok": False, "why": f"{type(exc).__name__}: {exc}"}
        if result["ok"] and await database_answers():
            log.info("The database is back after a restart", extra={"context": result})
            failures, attempts, next_try, down_since = 0, 0, 0.0, None
        else:
            wait = retry_minutes(attempts)
            next_try = time.monotonic() + wait * 60
            log.error("Starting the database again did not work (%s); trying again in %d min",
                      result.get("why") or "it still does not answer", wait, extra={"context": result})
