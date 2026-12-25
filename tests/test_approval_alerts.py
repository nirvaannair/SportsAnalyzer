"""A Windows notification when a real bet starts waiting for the owner's click (owner, 2026-12-24)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from xml.etree import ElementTree

import pytest

from backend import approval_alerts, approvals
from backend.core import notify
from backend.core.settings import cfg
from backend.database.models import AppSetting
from tests.test_approvals import _waiting, fine  # noqa: F401


@pytest.fixture
def shown(monkeypatch):
    """Notifications that would have been shown; `answer` is what Windows says."""
    calls: list = []
    answer = {"value": (True, None)}

    async def show(title, lines, path):
        calls.append((title, lines, path))
        return answer["value"]

    monkeypatch.setattr(approval_alerts.notify, "show", show)
    monkeypatch.setattr(approval_alerts.notify, "switched_off", lambda: False)
    return calls, answer


async def test_a_waiting_bet_is_told_once(db_session, fine, shown) -> None:  # noqa: F811
    calls, _ = shown
    _, order, _ = await _waiting(db_session)
    assert await approval_alerts.check(db_session, {}) == [order.id]
    title, lines, path = calls[0]
    assert title == "Approve a ₹3,500 bet?" and path == "/approvals"
    assert "Elche v Osasuna" in lines[0] and lines[1].startswith("Pays ₹7,350 if it wins. Decide by ")
    assert await approval_alerts.check(db_session, {}) == []  # a restart (no memory of its own) doesn't repeat it
    assert len(calls) == 1


async def test_a_bet_that_waits_again_is_told_again(db_session, fine, shown) -> None:  # noqa: F811
    calls, _ = shown
    _, order, _ = await _waiting(db_session)
    await approval_alerts.check(db_session, {})
    order.status = "approved"
    await db_session.flush()
    await approval_alerts.check(db_session, {})
    order.status = "pending_approval"  # the approval limit was lowered before it went out
    await db_session.flush()
    assert await approval_alerts.check(db_session, {}) == [order.id] and len(calls) == 2


async def test_a_failing_notification_is_tried_a_few_times_only(db_session, fine, shown) -> None:  # noqa: F811
    calls, answer = shown
    answer["value"] = (False, "notifications are switched off in Windows")
    await _waiting(db_session)
    tries: dict[int, int] = {}
    for _ in range(cfg("approvals.notify_attempts") + 3):
        assert await approval_alerts.check(db_session, tries) == []
    assert len(calls) == cfg("approvals.notify_attempts")


async def test_nothing_waiting_shows_nothing(db_session, shown) -> None:
    assert await approval_alerts.check(db_session, {}) == [] and shown[0] == []


def test_several_bets_at_once_are_one_notification() -> None:
    item = {"amount": 4000.0, "decide_by": datetime(2026, 12, 26, 12, 20, tzinfo=UTC), "legs": [], "strategy": "A"}
    title, lines = approval_alerts.message([item, {**item, "amount": 5000.5}])
    assert title == "2 bets need your approval" and lines[0] == "₹9,000.50 in all."
    assert lines[1] == "First one: decide by Sat 26 Dec, 5:50 pm."  # the owner's time zone


def test_the_notification_only_opens_the_page_and_its_text_cannot_break_out() -> None:
    root = ElementTree.fromstring(notify.toast_xml('A "B" <c> & $(d)', ["Brighton & Hove"], "http://localhost:5173/approvals"))
    assert root.get("scenario") == "reminder" and root.get("launch") == "http://localhost:5173/approvals"
    assert [t.text for t in root.iter("text")] == ['A "B" <c> & $(d)', "Brighton & Hove"]
    assert [(a.get("content"), a.get("activationType")) for a in root.iter("action")] == [("Open", "protocol"), ("Dismiss", "system")]
    assert "SA_TOAST_XML" in notify.SCRIPT  # the text reaches PowerShell as data, never inside the command


def test_windows_saying_no_is_passed_on(monkeypatch) -> None:
    class Done:
        returncode, stdout, stderr = 0, "setting=DisabledForApplication\n", ""

    monkeypatch.setattr(notify.subprocess, "run", lambda *a, **k: Done())
    monkeypatch.setattr(notify.subprocess, "CREATE_NO_WINDOW", 0, raising=False)
    ok, why = notify._show("<toast/>")
    assert not ok and "switched off in Windows" in why


async def test_the_page_says_whether_notifications_are_on(db_session, fine, settings_override) -> None:  # noqa: F811
    assert (await approvals.view(db_session))["notify"] is True
    settings_override({"approvals": {"notify": False}})
    assert (await approvals.view(db_session))["notify"] is False


async def test_switched_off_in_windows_waits_until_it_is_on(db_session, fine, shown, monkeypatch) -> None:  # noqa: F811
    calls, _ = shown
    _, order, _ = await _waiting(db_session)
    monkeypatch.setattr(approval_alerts.notify, "switched_off", lambda: True)
    for _ in range(5):
        assert await approval_alerts.check(db_session, {}) == []
    assert calls == []  # nothing could show, and the bet isn't written off as told
    monkeypatch.setattr(approval_alerts.notify, "switched_off", lambda: False)
    assert await approval_alerts.check(db_session, {}) == [order.id]


# ----------------------------------------------------------------------------- approved bets stuck without a Stake tab

async def _stuck(session, *, silent_minutes: float, execution: bool = True):
    _, order, _ = await _waiting(session)
    now = datetime.now(UTC)
    order.status, order.approved_at = "approved", now - timedelta(minutes=30)
    for key, value in (("stake_execution_enabled", execution),
                       ("stake_helper", {"last_seen": (now - timedelta(minutes=silent_minutes)).isoformat()})):
        await session.merge(AppSetting(key=key, value=value))
    await session.flush()
    return order


async def test_bets_stuck_without_a_stake_tab_are_told_once_per_outage(db_session, fine, shown) -> None:  # noqa: F811
    calls, _ = shown
    order = await _stuck(db_session, silent_minutes=25)
    assert await approval_alerts.check_stuck(db_session, {}) == [order.id]
    title, lines, path = calls[0]
    assert title == "1 bet is waiting for Stake" and "no Stake tab is open" in lines[0] and path == "/stake"
    assert await approval_alerts.check_stuck(db_session, {}) == [] and len(calls) == 1
    order.status = "placed"  # the tab was opened
    await db_session.flush()
    assert await approval_alerts.check_stuck(db_session, {}) == []
    order.status = "approved"  # the next outage
    await db_session.flush()
    assert await approval_alerts.check_stuck(db_session, {}) == [order.id] and len(calls) == 2


@pytest.mark.parametrize("case", [{"silent_minutes": 0.5}, {"silent_minutes": 25, "execution": False}])
async def test_no_warning_while_the_helper_answers_or_execution_is_off(db_session, fine, shown, case) -> None:  # noqa: F811
    await _stuck(db_session, **case)
    assert await approval_alerts.check_stuck(db_session, {}) == [] and shown[0] == []


async def test_a_bet_just_approved_is_not_stuck_yet(db_session, fine, shown) -> None:  # noqa: F811
    order = await _stuck(db_session, silent_minutes=25)
    order.approved_at = datetime.now(UTC)
    await db_session.flush()
    assert await approval_alerts.check_stuck(db_session, {}) == [] and shown[0] == []
