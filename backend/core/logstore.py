"""Reading the log table: filtered event lists, the health summary, and retention (see eventlog.py for writing).

The salog terminal tool (tools/salog) runs the same queries in Rust; keep the two in step.
"""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core import eventlog
from backend.core.settings import cfg

FIELDS = ("id", "at", "level", "level_no", "component", "message", "logger", "process", "pid",
          "run_id", "order_id", "match_id", "bet_id", "context", "exception")

# Runs that live in their own process: (table, label, statuses that mean "should be alive")
RUN_TABLES = (("training_runs", "Training run", ("running",)),
              ("pattern_runs", "Pattern run", ("running",)),
              ("scrape_runs", "Scrape run", ("running", "loading")))


def _row(row: Any) -> dict[str, Any]:
    out = dict(row._mapping)
    if isinstance(out.get("at"), datetime):
        out["at"] = out["at"].isoformat()
    return out


async def events(session: AsyncSession, *, level: str | None = None, components: list[str] | None = None,
                 since: datetime | None = None, until: datetime | None = None, search: str | None = None,
                 regex: bool = False, errors_only: bool = False, run_id: int | None = None,
                 order_id: int | None = None, match_id: int | None = None, after_id: int | None = None,
                 before_id: int | None = None, limit: int | None = None) -> list[dict[str, Any]]:
    """Newest first (or oldest first after `after_id`, for following)."""
    where, params = ["true"], {}
    if errors_only:
        where.append("level_no >= :min_level")
        params["min_level"] = eventlog.LEVELS["error"]
    elif level:
        where.append("level_no >= :min_level")
        params["min_level"] = eventlog.LEVELS[level]
    if components:
        where.append("component = ANY(:components)")
        params["components"] = components
    for name, value in (("since", since), ("until", until)):
        if value is not None:
            where.append(f"at {'>=' if name == 'since' else '<='} :{name}")
            params[name] = value
    for name, value in (("run_id", run_id), ("order_id", order_id), ("match_id", match_id)):
        if value is not None:
            where.append(f"{name} = :{name}")
            params[name] = value
    if search:
        if regex:
            re.compile(search)  # a bad pattern is the caller's error, not the database's
            where.append("(message ~* :search OR coalesce(exception, '') ~* :search)")
            params["search"] = search
        else:
            # %, _ and \ are plain text, as in salog (code review section 7): "50%" finds "50%", not "50" + anything.
            where.append(r"(message ILIKE :search ESCAPE '\' OR coalesce(exception, '') ILIKE :search ESCAPE '\')")
            escaped = search.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_")
            params["search"] = f"%{escaped}%"
    order = "id DESC"
    if after_id is not None:
        where.append("id > :after_id")
        params["after_id"] = after_id
        order = "id ASC"
    if before_id is not None:
        where.append("id < :before_id")
        params["before_id"] = before_id
    params["limit"] = min(limit or cfg("logs.cli.page_limit"), cfg("logs.cli.page_limit"))
    if search:  # a search can't tie up the database (code review S7)
        await session.execute(text(f"SET LOCAL statement_timeout = {int(cfg('logs.search_timeout_ms'))}"))
    rows = await session.execute(text(f"SELECT {', '.join(FIELDS)} FROM log_events WHERE {' AND '.join(where)} "
                                      f"ORDER BY {order} LIMIT :limit"), params)
    return [_row(r) for r in rows]


async def components(session: AsyncSession) -> list[str]:
    since = datetime.now(UTC) - timedelta(days=cfg("logs.keep_error_days"))
    rows = await session.execute(text("SELECT DISTINCT component FROM log_events WHERE at >= :since "
                                      "ORDER BY component"), {"since": since})
    return [r[0] for r in rows]


def _ago_text(when: datetime, now: datetime) -> str:
    """"45 min", "5 h", "3 d" (like salog)."""
    minutes = (now - when).total_seconds() / 60
    if minutes < 120:
        return f"{minutes:.0f} min"
    return f"{minutes / 60:.0f} h" if minutes < 48 * 60 else f"{minutes / 1440:.0f} d"


async def summary(session: AsyncSession, now: datetime | None = None) -> dict[str, Any]:
    """Errors per component, the last success of every automation step, and stalled things."""
    from backend.scraping.run import pid_alive

    now = now or datetime.now(UTC)
    hours = cfg("logs.summary_hours")
    since = now - timedelta(hours=hours)
    per_component = [dict(r._mapping) for r in await session.execute(text("""
        SELECT component,
               count(*) FILTER (WHERE level_no >= 40) AS errors,
               count(*) FILTER (WHERE level_no = 30) AS warnings,
               count(*) AS events,
               max(at) FILTER (WHERE level_no >= 40) AS last_error_at,
               (array_agg(message ORDER BY id DESC) FILTER (WHERE level_no >= 40))[1] AS last_error
        FROM log_events WHERE at >= :since GROUP BY component
        ORDER BY count(*) FILTER (WHERE level_no >= 40) DESC, component"""), {"since": since})]
    for row in per_component:
        row["last_error_at"] = row["last_error_at"].isoformat() if row["last_error_at"] else None
    steps = [dict(r._mapping) for r in await session.execute(text("""
        SELECT context->>'step' AS step, max(component) AS component,
               max(at) FILTER (WHERE context->>'ok' = 'true') AS last_ok,
               max(at) FILTER (WHERE context->>'ok' = 'false') AS last_failed,
               (array_agg(message ORDER BY id DESC) FILTER (WHERE context->>'ok' = 'false'))[1] AS last_error
        FROM log_events
        WHERE at >= :keep AND context ? 'step' AND component <> 'startup'
        GROUP BY context->>'step' ORDER BY max(at) DESC"""),
        {"keep": now - timedelta(days=cfg("logs.keep_days"))})]
    problems: list[dict[str, Any]] = []
    cycle = next((s for s in steps if s["step"] == "cycle"), None)
    last_cycle = max((t for t in ((cycle or {}).get("last_ok"), (cycle or {}).get("last_failed")) if t), default=None)
    stall = cfg("logs.stall_cycles") * cfg("automation.cycle_minutes")
    if last_cycle is None:
        problems.append({"level": "warning", "what": "automation",
                         "detail": "No automation cycle recorded yet (the API may be off)."})
    elif now - last_cycle > timedelta(minutes=stall):
        problems.append({"level": "error", "what": "automation",
                         "detail": f"No automation cycle for {_ago_text(last_cycle, now)} "
                                   f"(expected every {cfg('automation.cycle_minutes')} min)."})
    for step in steps:
        if step["step"] != "cycle" and step["last_failed"] and (not step["last_ok"]
                                                               or step["last_failed"] > step["last_ok"]):
            problems.append({"level": "error", "what": step["step"],
                             "detail": f"Last {step['step']} step failed: {step['last_error']}"})
    for table, label, alive in RUN_TABLES:
        rows = (await session.execute(text(f"SELECT id, pid, status, started_at FROM {table} WHERE status = ANY(:alive)"),
                                      {"alive": list(alive)})).all()
        for row in rows:
            if not await asyncio.to_thread(pid_alive, row.pid, row.started_at):
                problems.append({"level": "error", "what": table.removesuffix("s"), "run_id": row.id,
                                 "detail": f"{label} #{row.id} is marked {row.status} but its process "
                                           f"(pid {row.pid}) is gone."})
    from backend.execution.reconcile import HELD_PREFIX

    stuck = (await session.execute(text("""
        SELECT id, status, approved_at, sent_at, status_detail FROM stake_orders
        WHERE (status = 'approved' AND approved_at < :before) OR (status = 'sent' AND sent_at < :before)
        ORDER BY id"""), {"before": now - timedelta(minutes=cfg("logs.order_stuck_minutes"))})).all()
    for row in stuck:
        if row.status == "sent":  # the next strategy cycle makes it "unknown" and matches it (code review R13)
            detail = (f"Stake order #{row.id} was sent {_ago_text(row.sent_at, now)} ago and the helper hasn't "
                      "answered yet.")
        elif (row.status_detail or "").startswith(HELD_PREFIX):  # approved by you, waiting for Stake (R13)
            detail = f"Stake order #{row.id}: {row.status_detail}"
        else:
            detail = (f"Stake order #{row.id} approved {_ago_text(row.approved_at, now)} ago "
                      "but not sent (is Execution on and the helper connected?).")
        problems.append({"level": "warning", "what": "stake", "order_id": row.id, "detail": detail})
    unknown = (await session.execute(text(
        "SELECT id, sent_at FROM stake_orders WHERE status = 'unknown' ORDER BY id"))).all()
    for row in unknown:  # sent, no answer: matched against your Stake bets as they are read (code review R1)
        problems.append({"level": "warning", "what": "stake", "order_id": row.id,
                         "detail": f"Stake order #{row.id} was sent {_ago_text(row.sent_at, now)} ago with no answer: "
                                   "its slip stays open until it shows up in your Stake bets (keep a Stake tab open)."})
    settings = dict((await session.execute(text(
        "SELECT key, value FROM app_settings WHERE key IN ('stake_helper', 'stake_execution_enabled')"))).all())
    seen = (settings.get("stake_helper") or {}).get("last_seen")
    if settings.get("stake_execution_enabled"):
        last_seen = datetime.fromisoformat(seen) if seen else None
        if last_seen is None or now - last_seen > timedelta(minutes=cfg("logs.helper_silent_minutes")):
            problems.append({"level": "warning", "what": "helper",
                             "detail": "Execution is on but the Stake helper "
                                       + (f"last called in {_ago_text(last_seen, now)} ago." if last_seen
                                          else "hasn't called in yet.")})
    spool = eventlog.spool_path()
    if spool.exists() and spool.stat().st_size:
        problems.append({"level": "info", "what": "logs",
                         "detail": "Some events wait in the spool file (the database was unreachable); "
                                   "they are moved into the log on the next write."})
    handler = eventlog.handler()
    if handler is not None and handler.dropped:
        problems.append({"level": "warning", "what": "logs",
                         "detail": f"{handler.dropped} log events were dropped in this API process."})
    for step in steps:
        for key in ("last_ok", "last_failed"):
            step[key] = step[key].isoformat() if step[key] else None
    return {"hours": hours, "now": now.isoformat(), "components": per_component, "steps": steps,
            "problems": problems, "last_cycle_at": last_cycle.isoformat() if last_cycle else None,
            "stall_minutes": stall}


async def prune(session: AsyncSession, now: datetime | None = None) -> dict[str, int]:
    """Retention: info/debug after logs.keep_days, everything after logs.keep_error_days, and never more than
    logs.max_rows events (oldest first)."""
    now = now or datetime.now(UTC)
    info = await session.execute(text("DELETE FROM log_events WHERE at < :before AND level_no < 30"),
                                 {"before": now - timedelta(days=cfg("logs.keep_days"))})
    old = await session.execute(text("DELETE FROM log_events WHERE at < :before"),
                                {"before": now - timedelta(days=cfg("logs.keep_error_days"))})
    cut = (await session.execute(text("SELECT id FROM log_events ORDER BY id DESC OFFSET :n LIMIT 1"),
                                 {"n": cfg("logs.max_rows")})).scalar_one_or_none()
    over = await session.execute(text("DELETE FROM log_events WHERE id <= :cut"), {"cut": cut}) if cut else None
    return {"deleted_info": info.rowcount, "deleted_old": old.rowcount, "deleted_over_cap": over.rowcount if over else 0}
