"""Stop everything (the dashboard's Stop button): the API, the dashboard, the automation loop, any training run,
the Stake helper's work, the log window, the database and Docker Desktop. See backend/core/shutdown.py."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select

from backend.core import shutdown
from backend.core.settings import cfg
from backend.database.engine import AsyncSessionFactory
from backend.database.models import StakeOrder

router = APIRouter(prefix="/api/system")
log = logging.getLogger("sportsanalyzer.api")


class StopBody(BaseModel):
    confirm: bool = False  # the dashboard sends it only after the owner confirmed


async def orders_being_placed() -> int:
    """Orders the Stake helper took and is placing right now (sent, no answer yet, not yet given up on)."""
    since = datetime.now(UTC) - timedelta(minutes=cfg("stake.sent_timeout_minutes"))
    async with AsyncSessionFactory() as session:
        return (await session.execute(select(func.count()).select_from(StakeOrder).where(
            StakeOrder.status == "sent", StakeOrder.sent_at >= since))).scalar_one()


async def wait_for_helper() -> int:
    """Wait up to stop_button.helper_wait_seconds for bets being placed to finish; returns how many still aren't."""
    deadline = time.monotonic() + cfg("stop_button.helper_wait_seconds")
    while True:
        try:
            left = await orders_being_placed()
        except Exception:  # no database: nothing can be checked, and nothing is waited for
            return 0
        if left == 0 or time.monotonic() >= deadline:
            return left
        await asyncio.sleep(cfg("startup.poll_seconds"))


@router.post("/stop")
async def stop_everything(body: StopBody) -> dict[str, Any]:
    if not body.confirm:
        raise HTTPException(400, "Stopping everything needs confirm: true")
    shutdown.begin()  # from now on: no new bets to the helper, the watchdog starts nothing
    log.warning("Stop everything pressed on the dashboard: stopping the app, the database and Docker Desktop")
    unfinished = await wait_for_helper()
    if unfinished:
        log.warning("%d Stake bet(s) still being placed after %s s: stopping anyway (matched against your Stake bets "
                    "at the next start)", unfinished, cfg("stop_button.helper_wait_seconds"))
    try:
        shutdown.launch()
    except Exception as exc:
        log.error("Stop everything could not start stop.ps1: %s", exc)
        raise HTTPException(500, f"Could not start the stop script: {exc}") from exc
    return {"stopping": True, "unfinished_orders": unfinished}
