"""The unified log: masking secrets, turning records into events, writing them without ever blocking or raising,
the spool file when the database is away, retention, the health summary and the /api/logs routes."""

import json
import logging
import time
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from backend.core import eventlog, logstore


@pytest.fixture(autouse=True)
def fresh_secrets(monkeypatch, tmp_path, settings_override):
    monkeypatch.setenv("SOME_PROVIDER_API_KEY", "sk-supersecret-1234567")
    monkeypatch.setenv("STAKE_ACCESS_TOKEN", "stake-token-abcdef123456")
    monkeypatch.setenv("THESPORTSDB_API_KEY", "123")  # too short to be a secret
    settings_override({"logs": {"spool_file": str(tmp_path / "spool.jsonl")}})
    # data_file() keeps the real spool inside data/ (code review S3): the tests write theirs to tmp_path
    monkeypatch.setattr(eventlog, "spool_path", lambda: tmp_path / "spool.jsonl")
    eventlog._secret_values.cache_clear()
    eventlog._patterns.cache_clear()
    yield
    eventlog._secret_values.cache_clear()


@pytest.fixture
def make_handler():
    made = []

    def make(url="postgresql+psycopg://nobody:x@127.0.0.1:1/none"):
        made.append(eventlog.DatabaseHandler(url))
        return made[-1]

    yield make
    for handler in made:
        handler.close()


def record(message="hello %s", args=("world",), level=logging.INFO, name="sportsanalyzer.results", exc=None,
           **extra):
    rec = logging.LogRecord(name, level, __file__, 1, message, args, exc)
    for key, value in extra.items():
        setattr(rec, key, value)
    return rec


def test_secrets_are_masked() -> None:
    text_in = ("calling with key sk-supersecret-1234567 and token stake-token-abcdef123456, "
               "headers {'x-access-token': 'abc123xyz789'} Authorization: Bearer eyJ.abc.def "
               "db postgresql+asyncpg://sportsanalyzer:hunter2pass@localhost:5433/sportsanalyzer api_key=zzz999 "
               "TheSportsDB key 123")
    out = eventlog.redact(text_in)
    for secret in ("sk-supersecret-1234567", "stake-token-abcdef123456", "abc123xyz789", "eyJ.abc.def",
                   "hunter2pass", "zzz999"):
        assert secret not in out, secret
    assert "TheSportsDB key 123" in out  # short values aren't secrets
    assert "sportsanalyzer:***@localhost:5433" in out


def test_record_becomes_an_event() -> None:
    try:
        raise ValueError("bad score sk-supersecret-1234567")
    except ValueError:
        import sys

        rec = record("results failed for match %s", (9,), logging.ERROR, exc=sys.exc_info(), match_id=9,
                     context={"source": "espn", "token": "sk-supersecret-1234567"})
    event = eventlog.clean(eventlog.to_event(rec))
    assert event["component"] == "results"  # from the logger name sportsanalyzer.<component>
    assert event["level"] == "error" and event["level_no"] == logging.ERROR
    assert event["message"] == "results failed for match 9"
    assert event["match_id"] == 9 and event["run_id"] is None
    assert "ValueError: bad score ***" in event["exception"] and "Traceback" in event["exception"]
    assert event["context"] == {"source": "espn", "token": "***"}


def test_component_mapping_and_defaults(settings_override) -> None:
    assert eventlog.to_event(record(name="uvicorn.error"))["component"] == "api"
    assert eventlog.to_event(record(name="collector"))["component"] == "collector"
    assert eventlog.to_event(record(name="sportsanalyzer.x", component="stake"))["component"] == "stake"
    eventlog._state["component"] = "training"
    eventlog._state["ids"] = {"run_id": 12}
    try:
        event = eventlog.to_event(record(name="xgboost"))
        assert event["component"] == "training" and event["run_id"] == 12
    finally:
        eventlog._state["component"], eventlog._state["ids"] = "app", {}


def test_long_fields_are_cut(settings_override) -> None:
    settings_override({"logs": {"max_message_chars": 10, "max_context_chars": 20, "max_traceback_chars": 15}})
    event = eventlog.clean({"message": "x" * 50, "context": {"a": "y" * 100}, "exception": "head" + "z" * 40 + "END"})
    assert len(event["message"]) == 11
    assert "truncated" in event["context"]
    assert event["exception"].endswith("END")  # the end of a traceback is where the error is


def test_broken_records_never_raise(make_handler) -> None:
    handler = make_handler()
    handler.emit(record("needs %d", ("not a number",)))  # bad %-args
    handler.handleError(record())
    assert handler.queue.qsize() == 1


def test_emit_is_fast_even_when_the_database_is_away(monkeypatch, make_handler) -> None:
    # Only the caller's side: the writer thread doesn't run here. It takes a batch as soon as the first event arrives,
    # so on a busy PC it had sometimes taken 200 of the 500 before they were counted (2026-12-24).
    monkeypatch.setattr(eventlog.DatabaseHandler, "_run", lambda self: None)
    handler = make_handler()
    started = time.perf_counter()
    for i in range(500):
        handler.emit(record("event %s", (i,)))
    assert time.perf_counter() - started < 5.0  # queueing only; loose, as the full suite keeps every core busy
    assert handler._engine is None  # no database connection was even prepared
    assert handler.queue.qsize() == 500


def test_full_queue_drops_instead_of_blocking(settings_override, make_handler) -> None:
    settings_override({"logs": {"queue_size": 3, "flush_seconds": 60}})
    handler = make_handler()
    for i in range(10):
        handler.emit(record("event %s", (i,)))
    assert handler.queue.qsize() == 3 and handler.dropped >= 6


def test_unreachable_database_goes_to_the_spool_file(settings_override, tmp_path, make_handler) -> None:
    settings_override({"logs": {"flush_seconds": 60, "connect_timeout_seconds": 1}})
    handler = make_handler()
    handler.emit(record("lost connection with key %s", ("sk-supersecret-1234567",), logging.WARNING))
    handler.flush(timeout=5)
    lines = (tmp_path / "spool.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    saved = json.loads(lines[0])
    assert saved["message"] == "lost connection with key ***" and saved["level"] == "warning"
    assert eventlog.parse_spool_line(lines[0])["at"].tzinfo is not None


def test_powershell_spool_lines_are_read() -> None:
    line = '﻿{"at":"2026-12-05T11:00:00.1234567+01:00","level":"warning","component":"startup",' \
           '"message":"Docker is slow","process":"start.ps1"}'
    event = eventlog.parse_spool_line(line)
    assert event["component"] == "startup" and event["level_no"] == logging.WARNING
    assert event["at"] == datetime(2026, 12, 5, 10, 0, 0, 123456, tzinfo=UTC)
    assert eventlog.parse_spool_line("{broken") is None


# ----------------------------------------------------------------------------- with the test database

def _sync(url: str) -> str:
    from backend.scraping.db import sync_url

    return sync_url(url)


@pytest.mark.db
async def test_events_reach_the_table_and_the_spool_is_brought_in(test_database_url, tmp_path, db_session, make_handler) -> None:
    handler = make_handler(_sync(test_database_url))
    eventlog.spool([{"at": datetime.now(UTC), "level": "info", "level_no": 20, "component": "startup",
                     "message": "start.ps1: database up"}])
    try:
        raise RuntimeError("cycle broke")
    except RuntimeError:
        import sys

        handler.emit(record("results step failed", (), logging.ERROR, exc=sys.exc_info(), run_id=4,
                            context={"step": "results", "ok": False}))
    handler.flush(timeout=10)
    with handler._engine_now().begin() as connection:
        rows = connection.execute(text("SELECT component, message, exception, run_id, context FROM log_events "
                                       "WHERE message IN ('results step failed', 'start.ps1: database up')")).all()
        connection.execute(text("DELETE FROM log_events"))
    by_message = {r.message: r for r in rows}
    assert "RuntimeError: cycle broke" in by_message["results step failed"].exception
    assert by_message["results step failed"].run_id == 4
    assert by_message["results step failed"].context == {"step": "results", "ok": False}
    assert by_message["start.ps1: database up"].component == "startup"
    assert not (tmp_path / "spool.jsonl").exists()


async def _add(session, minutes_ago: float, level: str, component: str, message: str, **extra) -> None:
    await session.execute(text("""
        INSERT INTO log_events (at, level, level_no, component, message, run_id, order_id, context, exception)
        VALUES (:at, :level, :level_no, :component, :message, :run_id, :order_id, CAST(:context AS jsonb), :exception)
    """), {"at": datetime.now(UTC) - timedelta(minutes=minutes_ago), "level": level,
           "level_no": eventlog.LEVELS[level], "component": component, "message": message,
           "run_id": extra.get("run_id"), "order_id": extra.get("order_id"),
           "context": json.dumps(extra["context"]) if "context" in extra else None,
           "exception": extra.get("exception")})


@pytest.mark.db
async def test_filters_summary_and_retention(db_session, settings_override) -> None:
    from backend.database.models import TrainingRun

    settings_override({"logs": {"keep_days": 14, "keep_error_days": 90, "max_rows": 1000}})
    await _add(db_session, 50, "info", "automation", "automation cycle finished in 3s",
               context={"step": "cycle", "ok": True})
    await _add(db_session, 50, "info", "results", "results step ok", context={"step": "results", "ok": True})
    await _add(db_session, 49, "error", "results", "results step failed: Timeout",
               context={"step": "results", "ok": False}, exception="Traceback...\nTimeoutError")
    await _add(db_session, 10, "warning", "stake", "Stake order #5 sent → failed", order_id=5)
    await _add(db_session, 20 * 24 * 60, "info", "api", "old info")
    await _add(db_session, 20 * 24 * 60, "error", "api", "old error")
    await _add(db_session, 100 * 24 * 60, "error", "api", "ancient error")
    db_session.add(TrainingRun(models=["xgb"], status="running", pid=999999))
    await db_session.flush()

    errors = await logstore.events(db_session, errors_only=True, since=datetime.now(UTC) - timedelta(days=1))
    assert [e["message"] for e in errors] == ["results step failed: Timeout"]
    assert (await logstore.events(db_session, order_id=5))[0]["component"] == "stake"
    assert len(await logstore.events(db_session, search="timeout")) == 1  # message or traceback
    assert len(await logstore.events(db_session, search=r"order #\d+", regex=True)) == 1
    assert {e["component"] for e in await logstore.events(db_session, components=["api"])} == {"api"}

    report = await logstore.summary(db_session)
    problems = {p["what"]: p for p in report["problems"]}
    assert problems["automation"]["level"] == "error"  # last cycle 50 min ago > 2 x 15 min
    assert "results" in problems  # its last run failed
    assert "pid 999999" in problems["training_run"]["detail"]
    results_component = next(c for c in report["components"] if c["component"] == "results")
    assert results_component["errors"] == 1 and results_component["last_error"] == "results step failed: Timeout"

    deleted = await logstore.prune(db_session)
    assert deleted == {"deleted_info": 1, "deleted_old": 1, "deleted_over_cap": 0}
    left = {e["message"] for e in await logstore.events(db_session)}
    assert "old error" in left and "old info" not in left and "ancient error" not in left
    settings_override({"logs": {"max_rows": 2}})
    assert (await logstore.prune(db_session))["deleted_over_cap"] == len(left) - 2


@pytest.mark.db
async def test_logs_routes(db_session, monkeypatch) -> None:
    from backend.api import routes_logs
    from backend.api.main import app

    class Factory:
        def __call__(self):
            return self

        async def __aenter__(self):
            return db_session

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(routes_logs, "AsyncSessionFactory", Factory())
    await _add(db_session, 5, "error", "stake", "helper timeout", order_id=3)
    await _add(db_session, 200, "info", "api", "API started")
    headers = {"x-requested-by": "sportsanalyzer"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        body = (await client.get("/api/logs", params={"since": "2h", "level": "warning"})).json()
        assert [e["message"] for e in body["events"]] == ["helper timeout"]
        both = (await client.get("/api/logs", params={"component": "api,stake"})).json()["events"]
        assert {e["component"] for e in both} == {"api", "stake"} and 3 in {e["order_id"] for e in both}
        assert (await client.get("/api/logs", params={"since": "soon"})).status_code == 400
        assert (await client.get("/api/logs", params={"q": "(", "regex": True})).status_code == 400
        assert (await client.get("/api/logs", params={"level": "loud"})).status_code == 400
        assert "problems" in (await client.get("/api/logs/summary")).json()
        assert set((await client.get("/api/logs/components")).json()) >= {"api", "stake"}
        assert (await client.post("/api/logs/helper", json={"message": "x"})).status_code == 403  # no app header
        sent = []
        monkeypatch.setattr(routes_logs.helper_log, "log", lambda *a, **k: sent.append((a, k)))
        assert (await client.post("/api/logs/helper", headers=headers, json={"message": "x"})).status_code == 403
        from backend.api import (
            guard,  # the helper's routes need this install's helper secret (code review S1)
        )

        monkeypatch.setattr(guard, "helper_secret", lambda: "test-helper-secret")
        ok = await client.post("/api/logs/helper", headers={**headers, "x-helper-secret": "test-helper-secret"},
                               json={"level": "error", "message": "price refresh: HTTP 403"})
        assert ok.json() == {"ok": True} and sent[0][0][0] == logging.ERROR
        crashed = []
        monkeypatch.setattr(routes_logs.dashboard_log, "error", lambda *a, **k: crashed.append((a, k)))
        assert (await client.post("/api/logs/dashboard", json={"message": "x", "page": "/"})).status_code == 403
        ok = await client.post("/api/logs/dashboard", headers=headers,
                               json={"message": 'Setting "a.b" is missing', "page": "/value", "stack": "at X"})
        assert ok.json() == {"ok": True} and crashed[0][0][1] == "/value"
        assert crashed[0][1]["extra"]["context"]["stack"] == "at X"


def test_parse_when() -> None:
    now = datetime(2026, 12, 5, 12, tzinfo=UTC)
    assert logstore_parse("2h", now) == datetime(2026, 12, 5, 10, tzinfo=UTC)
    assert logstore_parse("1d", now) == datetime(2026, 12, 4, 12, tzinfo=UTC)
    assert logstore_parse("2026-12-05T09:00:00+00:00", now) == datetime(2026, 12, 5, 9, tzinfo=UTC)
    assert logstore_parse(None, now) is None


def logstore_parse(value, now):
    from backend.api.routes_logs import parse_when

    return parse_when(value, now)


def test_open_window_command_runs_the_salog_wrapper() -> None:
    from backend.api.routes_logs import window_command

    command = window_command()
    assert command[0] == "powershell.exe" and command[-1] == "follow"
    assert command[command.index("-File") + 1].endswith("salog.ps1")


async def test_automation_step_records_success_and_failure(caplog) -> None:
    from backend import automation

    async def fine():
        return {"settled": 2}

    async def broken():
        raise RuntimeError("no scores")

    with caplog.at_level(logging.INFO, logger="sportsanalyzer.automation"):
        assert await automation.step("results", fine) == {"settled": 2}
        with pytest.raises(RuntimeError):
            await automation.step("results", broken)
    ok, failed = caplog.records[-2:]
    assert ok.context["ok"] is True and ok.context["result"] == {"settled": 2} and ok.component == "results"
    assert failed.levelno == logging.ERROR and failed.context["ok"] is False and failed.exc_info


def test_status_changes_of_orders_become_events(caplog) -> None:
    from sqlalchemy.orm import Session

    from backend.database.models import StakeOrder

    order = StakeOrder(id=7, source="strategy:x", kind="bet", outcome_id="o", description="Arsenal win",
                       amount=1.0, currency="inr", status="approved", match_id=9)
    session = Session()
    session.add(order)
    with caplog.at_level(logging.INFO, logger="sportsanalyzer.stake"):
        eventlog.record_status_changes(session)
    rec = next(r for r in caplog.records if r.name == "sportsanalyzer.stake")
    assert "Stake order #7 new → approved: Arsenal win" in rec.getMessage()
    assert rec.order_id == 7 and rec.match_id == 9
