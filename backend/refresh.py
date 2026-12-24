"""Upcoming fixtures, predictions and the players table, refreshed in a process of its own.

    .venv/Scripts/python -m backend.refresh

The automation loop starts it (backend/automation.py), waits for it and reads its report. Until 2026-12-24 this ran
inside the API: about seven minutes, several times a day, in which every page was slow (Bet slips took 2 to 10 seconds
instead of under one) and after which the API kept the 2 GB it had needed. It runs at low priority, so the pages and
whatever else the computer is doing come first.

One at a time: a second copy (the API restarted while the first was still busy) stops at once, and the loop tries again
after automation.refresh_retry_minutes.
"""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import date
from typing import Any

LOCK = "sportsanalyzer.refresh"


async def refresh() -> dict[str, Any]:
    from backend.api.routes_players import build_table
    from backend.database.engine import AsyncSessionFactory
    from backend.ingestion.fdcuk import import_fixtures
    from backend.pipeline import predict_and_store

    counts = await import_fixtures(AsyncSessionFactory)
    async with AsyncSessionFactory() as session:
        predicted = await predict_and_store(session, date.today())
        await session.commit()
    players = await build_table()  # the Players page and the match analysis window read it from players.table_file
    return {"fixtures": sum(counts.values()), "predicted": predicted, "players": int(len(players))}


async def alone() -> dict[str, Any]:
    """`refresh`, unless another process is already at it."""
    from backend.core.supervisor import single_copy
    from backend.database.engine import dispose_database_engine

    try:
        async with single_copy(LOCK) as got:
            if not got:
                raise RuntimeError("another refresh is still running")
            return await refresh()
    finally:
        await dispose_database_engine()


def main() -> None:
    from backend.core import eventlog

    eventlog.setup("predictions", process="refresh", console="warning")
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    print(json.dumps(asyncio.run(alone())), flush=True)  # the last line is the report (core/process.run_module)


if __name__ == "__main__":
    main()
