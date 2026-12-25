"""The app's own notifications: a quiet list inside the dashboard (owner, 2026-12-25: "I dont want to be sent any windows
notifications ... it should be quiet and not come over any other work").

Whatever the app wants to tell the owner goes through `add`. It shows as a number beside Notifications in the sidebar
and as a line on that page: no pop-up, no sound, nothing outside the dashboard. A notification is `done` when what it
was about has passed (`settle`); a done one no longer counts as unread. Kept in app setting `notifications`, newest first."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.settings import cfg
from backend.database.models import AppSetting

KEY = "notifications"


def _now() -> str:
    return datetime.now(UTC).isoformat()


async def items(session: AsyncSession) -> list[dict[str, Any]]:
    value = (await session.execute(select(AppSetting.value).where(AppSetting.key == KEY))).scalar_one_or_none()
    return list(value or [])


async def _locked(session: AsyncSession) -> AppSetting:
    """The list's row, held until the commit: the app adds to it while the dashboard marks it read."""
    await session.execute(insert(AppSetting).values(key=KEY, value=[]).on_conflict_do_nothing())
    return (await session.execute(select(AppSetting).where(AppSetting.key == KEY).with_for_update()
                                  .execution_options(populate_existing=True))).scalar_one()


async def add(session: AsyncSession, kind: str, title: str, body: str, page: str, about: Iterable[int] = ()) -> int:
    """Tell the owner something. `page` is the dashboard page it opens, `about` the ids (e.g. Stake orders) it is about."""
    row = await _locked(session)
    new_id = max((n["id"] for n in row.value), default=0) + 1
    note = {"id": new_id, "kind": kind, "title": title, "body": body, "page": page, "about": sorted(about),
            "at": _now(), "read_at": None, "done_at": None}
    rest = sorted(row.value, key=lambda n: n["id"], reverse=True)
    keep = cfg("notifications.keep") - 1
    # one that still needs the owner is never pushed out by newer ones
    row.value = [note, *(n for i, n in enumerate(rest) if i < keep or not n["done_at"])]
    await session.flush()
    return new_id


async def settle(session: AsyncSession, kind: str, waiting: set[int]) -> set[int]:
    """Mark the notifications of a kind done when nothing they are about waits any more. Returns the ids that the
    ones still open are about."""
    still = [n for n in await items(session) if n["kind"] == kind and not n["done_at"]]
    over = {n["id"] for n in still if not waiting & set(n["about"])}
    if over:
        row = await _locked(session)
        row.value = [{**n, "done_at": _now()} if n["id"] in over else n for n in row.value]
        await session.flush()
    return {i for n in still if n["id"] not in over for i in n["about"]}


async def mark_read(session: AsyncSession, up_to: int) -> None:
    """Everything up to this notification has been seen; one that came in meanwhile stays unread."""
    row = await _locked(session)
    row.value = [{**n, "read_at": _now()} if n["id"] <= up_to and not n["read_at"] else n for n in row.value]
    await session.flush()


async def view(session: AsyncSession) -> dict[str, Any]:
    """GET /api/notifications."""
    found = await items(session)
    return {"unread": sum(not n["read_at"] and not n["done_at"] for n in found), "items": found}
