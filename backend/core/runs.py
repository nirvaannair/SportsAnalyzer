"""Training, pattern and scraper runs whose process died without reporting back.

The dashboard's GET routes only *show* such a run as failed (nothing is written on a GET: code review S5); the
automation loop saves it (`reap_dead_runs`), so the record is right even when nobody opens the page.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.scraping.run import pid_alive

DEAD_MESSAGES = {
    "training_runs": "The training process ended unexpectedly (see the log).",
    "pattern_runs": "The pattern process ended unexpectedly (see data/patterns/run_N.log).",
    "scrape_runs": "The scraper process ended unexpectedly (see log).",
}
ALIVE = {"training_runs": ("running",), "pattern_runs": ("running",), "scrape_runs": ("running", "loading")}


async def show_dead(rows: list[Any]) -> None:
    """Mark dead runs failed on these objects only (the caller doesn't commit: a GET never writes)."""
    for run in rows:
        table = run.__tablename__
        if run.status in ALIVE[table] and not await asyncio.to_thread(pid_alive, run.pid,
                                                                       run.started_at):
            run.status, run.finished_at = "failed", run.finished_at or datetime.now(UTC)
            run.message = run.message or DEAD_MESSAGES[table]


async def reap_dead_runs(session: AsyncSession) -> int:
    """Save every dead run as failed. Returns how many."""
    from backend.database.models import PatternRun, ScrapeRun, TrainingRun

    count = 0
    for model in (TrainingRun, PatternRun, ScrapeRun):
        rows = (await session.execute(select(model).where(model.status.in_(ALIVE[model.__tablename__]))))\
            .scalars().all()
        await show_dead(list(rows))
        count += sum(1 for r in rows if r.status == "failed")
    return count
