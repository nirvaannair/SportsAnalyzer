"""What the app tells the owner about real bets, in the dashboard's own notifications (backend/notifications.py):

- a bet started waiting for the owner's click: nobody answering loses it at kick-off (owner, 2026-12-24);
- approved bets are stuck because no Stake tab is open (2026-12-25: two waited 25 minutes and nothing said so).

Each is told once while it lasts, also across restarts, and marked done by itself when it has passed."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import notifications
from backend.core import shutdown
from backend.core.settings import cfg
from backend.database.models import AppSetting, StakeOrder

log = logging.getLogger("sportsanalyzer.stake")


def rupees(value: float) -> str:
    return f"₹{value:,.2f}".removesuffix(".00")


def when(value: datetime) -> str:
    local = value.astimezone(ZoneInfo(cfg("app.day_timezone")))
    return f"{local:%a} {local.day} {local:%b}, {local.hour % 12 or 12}:{local:%M} {'am' if local.hour < 12 else 'pm'}"


def message(items: list[dict[str, Any]]) -> tuple[str, str]:
    """Title and text for the bets that just started waiting (`items` as the Approvals page lists them)."""
    first = items[0]
    decide = f"Decide by {when(first['decide_by'])}." if first.get("decide_by") else ""
    if len(items) > 1:
        total = rupees(sum(i["amount"] for i in items))
        return f"{len(items)} bets need your approval", f"{total} in all. {decide.replace('Decide', 'Decide the first', 1)}".strip()
    matches = " + ".join(leg["match"] for leg in first["legs"]) or first["description"]
    pays = f"Pays {rupees(first['pays'])} if it wins. " if first.get("pays") else ""
    return f"Approve a {rupees(first['amount'])} bet?", f"{first['strategy'] or 'Test bet'}: {matches}. {pays}{decide}".strip()


async def _orders(session: AsyncSession, status: str) -> dict[int, StakeOrder]:
    return {o.id: o for o in (await session.execute(select(StakeOrder).where(
        StakeOrder.status == status, StakeOrder.kind != "cashout"))).scalars()}


async def check(session: AsyncSession) -> list[int]:
    """Tell about bets that started waiting for a click since the last look. Returns the bets told about."""
    waiting = set(await _orders(session, "pending_approval"))
    new = waiting - await notifications.settle(session, "approval", waiting)
    if not new:
        return []
    from backend.approvals import view

    items = [i for i in (await view(session))["waiting"] if i["id"] in new]
    if items:
        await notifications.add(session, "approval", *message(items), "/approvals", [i["id"] for i in items])
    return [i["id"] for i in items]


async def _setting(session: AsyncSession, key: str) -> Any:
    row = await session.get(AppSetting, key)
    return row.value if row else None


async def check_stuck(session: AsyncSession) -> list[int]:
    """Tell once per outage when approved real bets wait because the Stake helper is silent. Returns the bets told
    about. The outage is over when none of the bets told about waits any more."""
    waiting = await _orders(session, "approved")
    told = await notifications.settle(session, "stuck", set(waiting))
    limit = cfg("notifications.stuck_after_minutes")
    if told or not waiting or not limit or await _setting(session, "stake_execution_enabled") is not True:
        return []  # with Execution off the bets wait on purpose
    before = datetime.now(UTC) - timedelta(minutes=limit)
    seen = (await _setting(session, "stake_helper") or {}).get("last_seen")
    stuck = [o for o in waiting.values() if (o.approved_at or o.created_at) < before]
    if not stuck or (seen and datetime.fromisoformat(seen) >= before):
        return []
    ids = sorted(o.id for o in stuck)
    await notifications.add(session, "stuck", f"{len(ids)} bet{'s are' if len(ids) > 1 else ' is'} waiting for Stake",
                            f"{rupees(sum(o.amount for o in stuck))} can't go out: no Stake tab is open. Open stake.com "
                            "in Chrome and log in. The rest happens by itself.", "/stake", ids)
    return ids


async def watch() -> None:
    """Look for something to tell for the life of the API."""
    from backend.database.engine import AsyncSessionFactory

    failing = False
    while True:
        await asyncio.sleep(cfg("notifications.check_seconds"))
        if shutdown.stopping():
            continue
        try:
            async with AsyncSessionFactory() as session:
                await check(session)
                await check_stuck(session)
                await session.commit()
            failing = False
        except Exception as exc:  # e.g. the database is down: said once, tried again at the next look
            if not failing:
                log.warning("Looking for something to notify about failed: %s: %s", type(exc).__name__, exc)
            failing = True
