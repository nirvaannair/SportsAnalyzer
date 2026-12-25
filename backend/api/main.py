"""FastAPI application: the local HTTP API the dashboard talks to.

Run with:  .venv/Scripts/uvicorn backend.api.main:app --reload --port 8000
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import func, select, text

from backend.api import keep_listening
from backend.api.guard import guard, helper_secret
from backend.api.routes_analysis import router as analysis_router
from backend.api.routes_approvals import router as approvals_router
from backend.api.routes_bet_results import router as bet_results_router
from backend.api.routes_collector import router as collector_router
from backend.api.routes_data import router as data_router
from backend.api.routes_flows import router as flows_router
from backend.api.routes_forward import router as forward_router
from backend.api.routes_live import router as live_router
from backend.api.routes_logs import router as logs_router
from backend.api.routes_news import router as news_router
from backend.api.routes_notifications import router as notifications_router
from backend.api.routes_patterns import router as patterns_router
from backend.api.routes_performance import router as performance_router
from backend.api.routes_players import router as players_router
from backend.api.routes_scraper import router as scraper_router
from backend.api.routes_settings import router as settings_router
from backend.api.routes_slips import router as slips_router
from backend.api.routes_stake import router as stake_router
from backend.api.routes_strategies import router as strategies_router
from backend.api.routes_system import router as system_router
from backend.api.routes_training import router as training_router
from backend.api.routes_value import router as value_router
from backend.core.config import ENV_FILE
from backend.core.settings import cfg
from backend.database.engine import AsyncSessionFactory, dispose_database_engine
from backend.database.models import RawProviderObservation

# Provider adapters read os.environ directly, so expose .env to them.
load_dotenv(ENV_FILE)

# Windows: a client dropping its connection mid-accept must not close the API's listening socket (keep_listening).
keep_listening.install()



@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    from backend.automation import loop
    from backend.collector.engine import loop as collector_loop
    from backend.core import eventlog

    # Every event from here on goes to the log table (Logs page, salog); the API window keeps printing warnings.
    eventlog.setup("api", console=cfg("logs.console_level"))
    asyncio.get_running_loop().set_exception_handler(eventlog.asyncio_handler)
    eventlog.watch_status_changes()  # every Stake order / strategy bet status change becomes an event
    log = logging.getLogger("sportsanalyzer.api")
    helper_secret()  # written into the extension folder for the Stake helper to read (backend/api/guard.py)
    # SA_BACKGROUND=0 starts a second, read-only API (e.g. to preview a branch) without the loops,
    # so it never settles, bets, scrapes or collects alongside the main one.
    background = os.getenv("SA_BACKGROUND", "1") != "0"
    log.info("API started (pid %s)%s", os.getpid(), "" if background else " without background jobs",
             extra={"context": {"background": background}})
    tasks = []
    if background and cfg("automation.migrate_on_start"):
        from backend.database.migrate import upgrade_database

        try:  # an update the API restarted onto by itself may bring a migration (start.ps1 isn't run then)
            await asyncio.to_thread(upgrade_database)
        except Exception:
            log.exception("could not bring the database schema up to date; the API goes on with the one it has",
                          extra={"component": "database"})
    if background:
        from backend.api.routes_strategies import ensure_starters

        try:
            await ensure_starters()
        except Exception:
            log.exception("could not make the starter strategies")
        from backend.approval_alerts import watch as approval_alerts
        from backend.core.db_watchdog import watch as database_watchdog

        tasks = [asyncio.create_task(loop()),  # fixtures, predictions, strategies (see backend/automation.py)
                 asyncio.create_task(collector_loop()),  # free-plan API collector
                 asyncio.create_task(database_watchdog()),  # starts Docker and the database again if they stop
                 asyncio.create_task(approval_alerts())]  # tells about waiting bets on the Notifications page
        eventlog.watch_task(tasks[0], "The automation loop", "automation")
        eventlog.watch_task(tasks[1], "The collector loop", "collector")
        eventlog.watch_task(tasks[2], "The database watchdog", "database")
        eventlog.watch_task(tasks[3], "The notifications loop", "stake")
    yield
    log.info("API stopping")
    for task in tasks:
        task.cancel()
    await dispose_database_engine()
    handler = eventlog.handler()
    if handler is not None:
        handler.flush()


app = FastAPI(title="SportsAnalyzer API", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[f"http://{host}:{cfg('startup.dashboard_port')}" for host in cfg("app.allowed_hosts")],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(data_router)
app.include_router(scraper_router)
app.include_router(stake_router)
app.include_router(strategies_router)
app.include_router(training_router)
app.include_router(collector_router)
app.include_router(players_router)
app.include_router(news_router)
app.include_router(settings_router)
app.include_router(forward_router)
app.include_router(performance_router)
app.include_router(analysis_router)
app.include_router(value_router)
app.include_router(bet_results_router)
app.include_router(live_router)
app.include_router(patterns_router)
app.include_router(slips_router)
app.include_router(flows_router)
app.include_router(approvals_router)
app.include_router(notifications_router)
app.include_router(logs_router)
app.include_router(system_router)


# Only the dashboard and the Stake helper may drive the API: this computer's host name, no cross-site requests,
# the custom header on writes, the helper secret on the helper's routes (backend/api/guard.py, code review S1/S5).
app.middleware("http")(guard)


@app.get("/api/health")
async def health() -> dict[str, object]:
    """Liveness plus a real database round-trip."""
    database_ok = True
    database_error: str | None = None
    try:
        async with AsyncSessionFactory() as session:
            await session.execute(text("SELECT 1"))
    except Exception as exc:  # report, don't crash the endpoint
        database_ok = False
        database_error = type(exc).__name__

    return {
        "status": "ok" if database_ok else "degraded",
        "database": {"ok": database_ok, "error": database_error},
        "time": datetime.now(UTC).isoformat(),
    }


@app.get("/api/providers")
async def providers() -> list[dict[str, object]]:
    """Which providers have keys configured, and how much raw data each has stored."""
    counts: dict[str, int] = {}
    last_seen: dict[str, str] = {}
    async with AsyncSessionFactory() as session:
        rows = await session.execute(
            select(
                RawProviderObservation.provider_name,
                func.count(),
                func.max(func.coalesce(RawProviderObservation.confirmed_at, RawProviderObservation.received_at)),
            ).group_by(RawProviderObservation.provider_name)
        )
        for name, count, latest in rows:
            counts[name] = count
            last_seen[name] = latest.isoformat() if latest else None

    return [
        {
            "name": p["name"],
            "label": p["label"],
            "configured": not p["key_env"] or bool(os.getenv(p["key_env"], "").strip()),
            "observations": counts.get(p["name"], 0),
            "last_received_at": last_seen.get(p["name"]),
        }
        for p in cfg("app.data_sources")
    ]
