"""A Windows notification when a real bet starts waiting for the owner's click (owner, 2026-12-24).

The sidebar's count only shows while the dashboard is open, and a bet nobody answers is lost at kick-off. This loop
looks for waiting bets every approvals.notify_check_seconds and notifies once per bet. Which bets it told about is
kept in app setting `approvals_notified`, so a restart doesn't repeat them; a bet that stops waiting is forgotten, so
one that comes back (the approval limit was lowered) is told again."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core import notify, shutdown
from backend.core.settings import cfg
from backend.database.models import AppSetting, StakeOrder

log = logging.getLogger("sportsanalyzer.stake")
KEY = "approvals_notified"
PAGE = "/approvals"


def rupees(value: float) -> str:
    return f"₹{value:,.2f}".removesuffix(".00")


def when(value: datetime) -> str:
    local = value.astimezone(ZoneInfo(cfg("app.day_timezone")))
    return f"{local:%a} {local.day} {local:%b}, {local.hour % 12 or 12}:{local:%M} {'am' if local.hour < 12 else 'pm'}"


def message(items: list[dict[str, Any]]) -> tuple[str, list[str]]:
    """Title and two lines for the bets that just started waiting (`items` as the Approvals page lists them)."""
    first = items[0]
    decide = f"Decide by {when(first['decide_by'])}." if first.get("decide_by") else ""
    if len(items) > 1:
        total = rupees(sum(i["amount"] for i in items))
        return f"{len(items)} bets need your approval", [f"{total} in all.", f"First one: {decide[0].lower()}{decide[1:]}" if decide else ""]
    matches = " + ".join(leg["match"] for leg in first["legs"]) or first["description"]
    pays = f"Pays {rupees(first['pays'])} if it wins. " if first.get("pays") else ""
    return f"Approve a {rupees(first['amount'])} bet?", [f"{first['strategy'] or 'Test bet'}: {matches}", f"{pays}{decide}".strip()]


async def _save(session: AsyncSession, ids: set[int]) -> None:
    statement = insert(AppSetting).values(key=KEY, value=sorted(ids))
    await session.execute(statement.on_conflict_do_update(index_elements=["key"],
                                                          set_={"value": statement.excluded.value}))


async def check(session: AsyncSession, tries: dict[int, int]) -> list[int]:
    """Notify about bets that started waiting since the last look. Returns the bets told about. `tries` counts failed
    attempts per bet: after approvals.notify_attempts the bet is left to the sidebar's count."""
    waiting = set((await session.execute(select(StakeOrder.id).where(
        StakeOrder.status == "pending_approval", StakeOrder.kind != "cashout"))).scalars())
    row = await session.get(AppSetting, KEY)
    known = set(row.value) if row and isinstance(row.value, list) else set()
    told, new = known & waiting, waiting - known
    for order_id in [i for i in tries if i not in waiting]:
        del tries[order_id]
    shown: list[int] = []
    # Switched off in Windows: nothing could show, so the bet stays untold and is told once the switch is on again.
    if new and not notify.switched_off():
        from backend.approvals import view

        items = [i for i in (await view(session))["waiting"] if i["id"] in new]
        if items:
            title, lines = message(items)
            ok, why = await notify.show(title, lines, PAGE)
            for item in items:
                tries[item["id"]] = tries.get(item["id"], 0) + 1
            if ok:
                shown = [i["id"] for i in items]
                log.info("Notified: %s", title, extra={"context": {"orders": shown}})
            done = shown or [i["id"] for i in items if tries[i["id"]] >= cfg("approvals.notify_attempts")]
            if not ok and done:
                log.warning("Could not show a Windows notification for a bet waiting for approval: %s", why,
                            extra={"context": {"orders": done}})
            told |= set(done)
    if told != known:
        await _save(session, told)
    return shown


async def watch() -> None:
    """Look for new waiting bets for the life of the API."""
    from backend.database.engine import AsyncSessionFactory

    tries: dict[int, int] = {}
    failing = False
    while True:
        await asyncio.sleep(cfg("approvals.notify_check_seconds"))
        if not cfg("approvals.notify") or shutdown.stopping():
            continue
        try:
            async with AsyncSessionFactory() as session:
                await check(session, tries)
                await session.commit()
            failing = False
        except Exception as exc:  # e.g. the database is down: said once, tried again at the next look
            if not failing:
                log.warning("Looking for bets to approve failed: %s: %s", type(exc).__name__, exc)
            failing = True
