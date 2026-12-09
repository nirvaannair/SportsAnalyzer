"""The database watchdog starts Docker and the database again when the database stops answering (2026-12-09)."""

from __future__ import annotations

import asyncio

import pytest

from backend.core import db_watchdog


class _Stop(Exception):
    pass


def _run_watch(monkeypatch, answers: list[bool], restart_ok: bool = True) -> list[int]:
    """Run watch() over a scripted sequence of health checks; returns the check numbers a restart happened after."""
    checks = iter(answers)
    seen = {"n": 0}
    restarts: list[int] = []

    sleeps = {"n": 0}

    async def no_sleep(_seconds):
        sleeps["n"] += 1
        if sleeps["n"] > len(answers) + 1:  # also ends the loop when the watchdog is switched off
            raise _Stop

    async def answers_now():
        try:
            value = next(checks)
        except StopIteration:
            raise _Stop from None
        seen["n"] += 1
        return value

    async def restart():
        restarts.append(seen["n"])
        return {"ok": restart_ok, "why": None if restart_ok else "the database container did not start"}

    monkeypatch.setattr(db_watchdog.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(db_watchdog, "database_answers", answers_now)
    monkeypatch.setattr(db_watchdog, "restart_database", restart)
    with pytest.raises(_Stop):
        asyncio.run(db_watchdog.watch())
    return restarts


def test_one_failed_check_does_not_restart(monkeypatch, settings_override):
    settings_override({"database_watchdog": {"failures_before_restart": 2}})
    assert _run_watch(monkeypatch, [True, False, True, False, True]) == []


def test_restarts_after_failures_in_a_row(monkeypatch, settings_override):
    settings_override({"database_watchdog": {"failures_before_restart": 2}})
    # down, down -> restart; the check right after the restart answers
    assert _run_watch(monkeypatch, [True, False, False, True, True]) == [3]


def test_a_failed_restart_waits_before_trying_again(monkeypatch, settings_override):
    settings_override({"database_watchdog": {"failures_before_restart": 2, "retry_minutes": 5}})
    clock = {"t": 0.0}
    monkeypatch.setattr(db_watchdog.time, "monotonic", lambda: clock["t"])
    # Every check fails and the clock stands still: only the first restart happens (the retry wait never ends).
    assert _run_watch(monkeypatch, [False] * 6, restart_ok=False) == [2]


def test_switched_off(monkeypatch, settings_override):
    settings_override({"database_watchdog": {"enabled": False}})
    assert _run_watch(monkeypatch, [False] * 5) == []


def test_retry_wait_doubles_up_to_the_cap(settings_override):
    settings_override({"database_watchdog": {"retry_minutes": 5, "max_retry_minutes": 60}})
    assert [db_watchdog.retry_minutes(n) for n in (1, 2, 3, 4, 5)] == [5, 10, 20, 40, 60]


def test_docker_desktop_is_started_only_when_its_engine_is_down(monkeypatch, tmp_path, settings_override):
    settings_override({"startup": {"docker_wait_seconds": 1, "poll_seconds": 0}})
    calls: list[tuple[str, ...]] = []

    async def run(*command, timeout):
        calls.append(command)
        return True  # docker info answers, compose works

    monkeypatch.setattr(db_watchdog, "_run", run)
    result = asyncio.run(db_watchdog.restart_database())
    assert result == {"docker_started": False, "ok": True, "why": None}
    assert calls[0] == ("docker", "info") and calls[-1][:4] == ("docker", "compose", "up", "-d")


def test_missing_docker_desktop_is_reported(monkeypatch, settings_override):
    async def run(*command, timeout):
        return False  # docker info fails

    monkeypatch.setattr(db_watchdog, "_run", run)
    monkeypatch.setattr(db_watchdog, "docker_desktop", lambda: None)
    result = asyncio.run(db_watchdog.restart_database())
    assert result["ok"] is False and "not installed" in result["why"]
