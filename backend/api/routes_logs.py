"""Logs page: every event from every part of the app (backend/core/eventlog.py), the health strip, events the
Stake helper reports, and a button that opens the salog log window in a normal terminal on this PC."""

from __future__ import annotations

import logging
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.exc import DBAPIError

from backend.core import logstore
from backend.core.config import PROJECT_ROOT
from backend.core.settings import cfg
from backend.database.engine import AsyncSessionFactory

router = APIRouter(prefix="/api/logs")
helper_log = logging.getLogger("sportsanalyzer.helper")
dashboard_log = logging.getLogger("sportsanalyzer.dashboard")

UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days", "w": "weeks"}


def parse_when(value: str | None, now: datetime | None = None) -> datetime | None:
    """`2h`, `30m`, `1d`, `90s`, `1w` (that long ago) or an ISO date/time."""
    if not value:
        return None
    now = now or datetime.now(UTC)
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smhdw])\s*", value.lower())
    try:
        if match:
            return now - timedelta(**{UNITS[match.group(2)]: float(match.group(1))})
        when = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except (ValueError, OverflowError) as exc:  # 9999999999d is past the calendar (S7)
        raise HTTPException(400, f"Can't read the time {value!r}: use e.g. 2h, 30m, 1d or 2026-12-05T10:00") from exc
    return when if when.tzinfo else when.astimezone(UTC)


@router.get("")
async def list_events(level: str | None = None, component: str | None = None, since: str | None = None,
                      until: str | None = None, q: str | None = None, regex: bool = False, errors: bool = False,
                      run_id: int | None = None, order_id: int | None = None, match_id: int | None = None,
                      after_id: int | None = None, before_id: int | None = None,
                      limit: int | None = Query(None, ge=1)) -> dict[str, Any]:
    if level and level not in logstore.eventlog.LEVELS:
        raise HTTPException(400, f"level must be one of {', '.join(logstore.eventlog.LEVELS)}")
    if q and len(q) > cfg("logs.max_search_chars"):
        raise HTTPException(422, f"The search can be at most {cfg('logs.max_search_chars')} characters")
    if q and regex:
        try:
            re.compile(q)
        except re.error as exc:
            raise HTTPException(400, f"Bad pattern: {exc}") from exc
    comps = [c.strip() for c in (component or "").split(",") if c.strip()] or None
    since_at, until_at = parse_when(since), parse_when(until)
    async with AsyncSessionFactory() as session:
        try:
            rows = await logstore.events(session, level=level, components=comps, since=since_at, until=until_at,
                                         search=q, regex=regex, errors_only=errors, run_id=run_id,
                                         order_id=order_id, match_id=match_id, after_id=after_id,
                                         before_id=before_id, limit=limit)
        except DBAPIError as exc:  # a pattern Python takes but Postgres doesn't, or one too slow to finish (S7)
            raise HTTPException(400, "The database could not run this search: simplify the pattern") from exc
    return {"events": rows, "limit": cfg("logs.cli.page_limit")}


@router.get("/summary")
async def summary() -> dict[str, Any]:
    async with AsyncSessionFactory() as session:
        return await logstore.summary(session)


@router.get("/components")
async def components() -> list[str]:
    async with AsyncSessionFactory() as session:
        return await logstore.components(session)


class HelperEvent(BaseModel):
    level: Literal["info", "warning", "error"] = "warning"
    message: str = Field(min_length=1)
    context: dict[str, Any] | None = None


@router.post("/helper")
async def helper_event(body: HelperEvent) -> dict[str, bool]:
    """Something the Stake helper (Chrome extension) wants on record: a failed Stake request, a price refresh that
    didn't answer... Masked and cut like every other event."""
    helper_log.log(logging.getLevelName(body.level.upper()), "Stake helper: %s", body.message,
                   extra={"context": body.context})
    return {"ok": True}


class DashboardError(BaseModel):
    message: str = Field(min_length=1)
    page: str
    stack: str | None = None


@router.post("/dashboard")
async def dashboard_error(body: DashboardError) -> dict[str, bool]:
    """A dashboard page that crashed while drawing (its error boundary caught it), e.g. a setting key that is
    missing: on record under component "dashboard", so it shows on the Logs page without anyone opening the
    browser console."""
    dashboard_log.error("Dashboard page %s crashed: %s", body.page, body.message,
                        extra={"context": {"page": body.page, "stack": body.stack}})
    return {"ok": True}


def window_command() -> list[str]:
    """The log window: salog in its own PowerShell console (salog.ps1 builds it first if needed)."""
    return ["powershell.exe", "-NoLogo", "-NoProfile", "-ExecutionPolicy", "Bypass", "-NoExit", "-File",
            str(PROJECT_ROOT / "salog.ps1"), "-Window", *str(cfg("logs.window.command")).split()]


@router.post("/open-window")
async def open_window() -> dict[str, Any]:
    """Open the log window on this PC (a normal console window, like the API's)."""
    if sys.platform != "win32":
        raise HTTPException(400, "The log window opens on Windows only; run ./salog.ps1 follow in a terminal.")
    try:
        subprocess.Popen(window_command(), cwd=PROJECT_ROOT, creationflags=subprocess.CREATE_NEW_CONSOLE)
    except OSError as exc:
        logging.getLogger("sportsanalyzer.logs").exception("could not open the log window")
        raise HTTPException(500, f"Could not open the log window: {exc}") from exc
    return {"ok": True, "title": cfg("logs.window.title")}
