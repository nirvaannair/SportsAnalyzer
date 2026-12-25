"""The dashboard's own quiet notifications (owner, 2026-12-25: no Windows notifications, nothing over other work)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from backend import approval_alerts, notifications
from backend.core.settings import cfg
from backend.database.models import AppSetting
from tests.test_approvals import _waiting, fine  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]


async def test_a_waiting_bet_is_told_once_and_done_when_answered(db_session, fine) -> None:  # noqa: F811
    _, order, _ = await _waiting(db_session)
    assert await approval_alerts.check(db_session) == [order.id]
    assert await approval_alerts.check(db_session) == []  # nothing is remembered in memory, so a restart doesn't repeat it
    view = await notifications.view(db_session)
    [note] = view["items"]
    assert view["unread"] == 1 and note["title"] == "Approve a ₹3,500 bet?" and note["page"] == "/approvals"
    assert "Elche v Osasuna. Pays ₹7,350 if it wins. Decide by " in note["body"]
    order.status = "approved"
    await db_session.flush()
    await approval_alerts.check(db_session)
    view = await notifications.view(db_session)
    assert view["unread"] == 0 and view["items"][0]["done_at"]  # never read, but nothing to do any more
    order.status = "pending_approval"  # the approval limit was lowered before it went out
    await db_session.flush()
    assert await approval_alerts.check(db_session) == [order.id]
    assert len((await notifications.view(db_session))["items"]) == 2


async def test_nothing_waiting_tells_nothing(db_session) -> None:
    assert await approval_alerts.check(db_session) == [] and await approval_alerts.check_stuck(db_session) == []
    assert await notifications.view(db_session) == {"unread": 0, "items": []}


def test_several_bets_at_once_are_one_notification() -> None:
    item = {"amount": 4000.0, "decide_by": datetime(2026, 12, 26, 12, 20, tzinfo=UTC), "legs": [], "strategy": "A"}
    title, body = approval_alerts.message([item, {**item, "amount": 5000.5}])
    assert title == "2 bets need your approval"
    assert body == "₹9,000.50 in all. Decide the first by Sat 26 Dec, 5:50 pm."  # the owner's time zone


async def test_reading_leaves_what_came_in_meanwhile_unread(db_session) -> None:
    first = await notifications.add(db_session, "a", "One", "", "/")
    await notifications.add(db_session, "a", "Two", "", "/")
    await notifications.mark_read(db_session, first)
    view = await notifications.view(db_session)
    assert view["unread"] == 1 and [(n["title"], bool(n["read_at"])) for n in view["items"]] == [("Two", False), ("One", True)]


async def test_the_list_stays_short_but_keeps_what_still_needs_the_owner(db_session, settings_override) -> None:
    settings_override({"notifications": {"keep": 2}})
    await notifications.add(db_session, "open", "Needs you", "", "/", [1])
    for i in range(4):
        await notifications.add(db_session, "passed", f"P{i}", "", "/", [i])
        await notifications.settle(db_session, "passed", set())
    assert [n["title"] for n in (await notifications.view(db_session))["items"]] == ["P3", "P2", "Needs you"]


def test_nothing_in_the_app_can_raise_a_windows_or_browser_notification() -> None:
    files = [p for folder, kinds in (("backend", ("*.py",)), ("frontend/src", ("*.ts", "*.tsx")), ("extension", ("*.js", "*.json")))
             for kind in kinds for p in (ROOT / folder).rglob(kind) if "node_modules" not in p.parts]
    assert len(files) > 50
    for word in ("ToastNotification", "new Notification(", "chrome.notifications", "requestPermission("):
        assert not [p.name for p in files if word in p.read_text(encoding="utf-8")], word


# ----------------------------------------------------------------------------- approved bets stuck without a Stake tab

async def _stuck(session, *, silent_minutes: float, execution: bool = True):
    _, order, _ = await _waiting(session)
    now = datetime.now(UTC)
    order.status, order.approved_at = "approved", now - timedelta(minutes=cfg("notifications.stuck_after_minutes") * 3)
    for key, value in (("stake_execution_enabled", execution),
                       ("stake_helper", {"last_seen": (now - timedelta(minutes=silent_minutes)).isoformat()})):
        await session.merge(AppSetting(key=key, value=value))
    await session.flush()
    return order


async def test_bets_stuck_without_a_stake_tab_are_told_once_per_outage(db_session, fine) -> None:  # noqa: F811
    order = await _stuck(db_session, silent_minutes=25)
    assert await approval_alerts.check_stuck(db_session) == [order.id]
    [note] = (await notifications.view(db_session))["items"]
    assert note["title"] == "1 bet is waiting for Stake" and "no Stake tab is open" in note["body"] and note["page"] == "/stake"
    assert await approval_alerts.check_stuck(db_session) == []
    order.status = "placed"  # the tab was opened
    await db_session.flush()
    assert await approval_alerts.check_stuck(db_session) == []
    assert (await notifications.view(db_session))["unread"] == 0
    order.status = "approved"  # the next outage
    await db_session.flush()
    assert await approval_alerts.check_stuck(db_session) == [order.id]


@pytest.mark.parametrize("case", [{"silent_minutes": 0.5}, {"silent_minutes": 25, "execution": False}])
async def test_nothing_is_told_while_the_helper_answers_or_execution_is_off(db_session, fine, case) -> None:  # noqa: F811
    await _stuck(db_session, **case)
    assert await approval_alerts.check_stuck(db_session) == []


async def test_a_bet_just_approved_is_not_stuck_yet(db_session, fine) -> None:  # noqa: F811
    order = await _stuck(db_session, silent_minutes=25)
    order.approved_at = datetime.now(UTC)
    await db_session.flush()
    assert await approval_alerts.check_stuck(db_session) == []
