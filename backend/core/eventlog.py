"""One log for the whole app: every event from every process goes to the `log_events` table.

Why a Postgres table (not files): the API, the training / pattern / scraper subprocesses, start.ps1 and the Stake
helper all write to one place, and the Logs page, the salog terminal tool and the health checks read it with
plain SQL (filter by level, component, time, run / order / match id), next to the tables they describe
(training_runs, stake_orders...). Retention is a DELETE run by the automation loop.

How it never slows or breaks betting automation:
- `emit` only puts a small dict on an in-memory queue (no I/O). A full queue drops the event and counts it.
- A daemon thread writes batches with its own one-connection engine. Any failure there is caught.
- If the database can't be reached, the batch goes to a spool file (logs.spool_file) and is moved into the
  table on the next successful write. start.ps1 / stop.ps1 append to the same file.
- Secrets are masked before anything is stored (`redact`).

Use: `setup("api")` once per process, then ordinary `logging` calls. Extra fields, all optional:
    log.info("order sent", extra={"component": "stake", "order_id": 5, "match_id": 9, "context": {...}})
"""

from __future__ import annotations

import atexit
import json
import logging
import os
import queue
import re
import sys
import threading
import time
import traceback
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from backend.core.config import ENV_FILE
from backend.core.settings import cfg, data_file

IDS = ("run_id", "order_id", "match_id", "bet_id")
LEVELS = {"debug": logging.DEBUG, "info": logging.INFO, "warning": logging.WARNING,
          "error": logging.ERROR, "critical": logging.CRITICAL}

_state: dict[str, Any] = {"component": "app", "process": "app", "ids": {}, "handler": None}


# ----------------------------------------------------------------------------- secrets

@lru_cache(maxsize=4)
def _secret_values(pattern: str | None = None, min_length: int | None = None) -> tuple[str, ...]:
    """Values of env / .env variables whose name looks secret, longest first (so a URL is masked before its
    password alone would be). Cached per setting value: a changed logs.secret_env_pattern applies without a restart
    (code review section 7)."""
    from urllib.parse import urlparse

    from dotenv import dotenv_values

    names = re.compile(pattern if pattern is not None else cfg("logs.secret_env_pattern"))
    shortest = min_length if min_length is not None else cfg("logs.secret_min_length")
    values: set[str] = set()
    env = {**{k: v for k, v in dotenv_values(ENV_FILE).items() if v}, **os.environ}
    for name, value in env.items():
        if value and names.search(name) and len(value) >= shortest:
            values.add(value)
            if "://" in value:  # a database URL: its password on its own too
                password = urlparse(value).password
                if password and len(password) >= shortest:
                    values.add(password)
    return tuple(sorted(values, key=len, reverse=True))


@lru_cache(maxsize=4)
def _compiled(patterns: tuple[str, ...]) -> tuple[re.Pattern[str], ...]:
    return tuple(re.compile(p) for p in patterns)


def _patterns() -> tuple[re.Pattern[str], ...]:
    """The masking patterns, compiled once per setting value (a changed logs.redact_patterns applies at once)."""
    return _compiled(tuple(cfg("logs.redact_patterns")))


_patterns.cache_clear = _compiled.cache_clear  # type: ignore[attr-defined]


def redact(text: str | None) -> str | None:
    """Mask secrets: known secret values, then anything shaped like `token=...`, `Bearer ...` or a URL password."""
    if not text:
        return text
    for value in _secret_values(cfg("logs.secret_env_pattern"), cfg("logs.secret_min_length")):
        if value in text:
            text = text.replace(value, "***")
    for pattern in _patterns():
        text = pattern.sub(lambda m: m.group(1) + "***" + (m.group(3) if m.lastindex and m.lastindex >= 3 else ""),
                           text)
    return text


# ----------------------------------------------------------------------------- record -> event

def _component(record: logging.LogRecord, conf: dict[str, Any]) -> str:
    explicit = getattr(record, "component", None)
    if explicit:
        return str(explicit)
    name = record.name
    if name.startswith("sportsanalyzer."):
        return name.split(".")[1]
    for prefix, component in conf["components"].items():
        if name == prefix or name.startswith(prefix + "."):
            return component
    return _state["component"]


def _min_level(name: str, conf: dict[str, Any]) -> int:
    level = LEVELS[conf["level"]]
    for prefix, stricter in conf["logger_levels"].items():
        if name == prefix or name.startswith(prefix + "."):
            level = max(level, LEVELS[stricter])
    return level


def _cut(text: str | None, limit: int, keep_end: bool = False) -> str | None:
    if text is None or len(text) <= limit:
        return text
    return "…" + text[-limit:] if keep_end else text[:limit] + "…"


def to_event(record: logging.LogRecord, conf: dict[str, Any] | None = None) -> dict[str, Any]:
    """The stored form of a log record (before masking, which the writer thread does)."""
    conf = conf or cfg("logs")
    try:
        message = record.getMessage()
    except Exception:  # bad %-args must not lose the event
        message = f"{record.msg!r} {record.args!r}"
    exception = None
    if record.exc_info and record.exc_info[0] is not None:
        exception = "".join(traceback.format_exception(*record.exc_info))
    elif record.stack_info:
        exception = record.stack_info
    event = {
        "at": datetime.fromtimestamp(record.created, UTC), "level": record.levelname.lower(),
        "level_no": record.levelno, "component": _component(record, conf)[:40], "message": message,
        "logger": record.name[:120], "process": _state["process"][:60], "pid": os.getpid(),
        "context": getattr(record, "context", None), "exception": exception,
    }
    for key in IDS:
        value = getattr(record, key, None)
        if value is None:
            value = _state["ids"].get(key)
        event[key] = int(value) if value is not None else None
    return event


def clean(event: dict[str, Any]) -> dict[str, Any]:
    """Mask secrets and cut long fields; the context becomes JSON-safe."""
    out = dict(event)
    out["message"] = _cut(redact(str(out.get("message") or "")), cfg("logs.max_message_chars")) or ""
    out["exception"] = _cut(redact(out.get("exception")), cfg("logs.max_traceback_chars"), keep_end=True)
    context = out.get("context")
    if context is not None:
        text = redact(json.dumps(context, default=str)) or "null"
        if len(text) > cfg("logs.max_context_chars"):
            out["context"] = {"truncated": _cut(text, cfg("logs.max_context_chars"))}
        else:
            out["context"] = json.loads(text)
            if not isinstance(out["context"], dict):
                out["context"] = {"value": out["context"]}
    return out


# ----------------------------------------------------------------------------- spool file

def spool_path() -> Path:
    return data_file("logs.spool_file")


def _jsonable(event: dict[str, Any]) -> dict[str, Any]:
    return {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in event.items()}


def spool(events: list[dict[str, Any]]) -> None:
    """Keep events in the spool file until the database is back (rotated above logs.spool_max_mb)."""
    path = spool_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if path.exists() and path.stat().st_size > cfg("logs.spool_max_mb") * 1024 * 1024:
            path.replace(path.with_suffix(".old.jsonl"))
    except OSError:
        pass  # another process is rotating it; appending below still works
    with open(path, "a", encoding="utf-8") as f:
        for event in events:
            f.write(json.dumps(_jsonable(event), default=str) + "\n")


def parse_spool_line(line: str) -> dict[str, Any] | None:
    """One spooled event (from Python or PowerShell) in the table's shape; None for a broken line."""
    line = line.strip().lstrip("﻿")
    if not line:
        return None
    try:
        raw = json.loads(line)
        level = str(raw.get("level") or "info").lower()
        at = datetime.fromisoformat(str(raw["at"]).replace("Z", "+00:00"))
        if at.tzinfo is None:
            at = at.astimezone(UTC)
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    event = {"at": at, "level": level, "level_no": int(raw.get("level_no") or LEVELS.get(level, logging.INFO)),
             "component": str(raw.get("component") or "app")[:40], "message": str(raw.get("message") or ""),
             "logger": raw.get("logger"), "process": raw.get("process"), "pid": raw.get("pid"),
             "context": raw.get("context"), "exception": raw.get("exception")}
    for key in IDS:
        event[key] = raw.get(key)
    return event


def take_spool() -> list[dict[str, Any]]:
    """Move the spool file aside and read it. Empty when there is none or another process holds it."""
    path = spool_path()
    if not path.exists():
        return []
    taken = path.with_name(f"{path.stem}.taking-{os.getpid()}{path.suffix}")
    try:
        path.replace(taken)
    except OSError:  # PowerShell is appending right now: next time
        return []
    with open(taken, encoding="utf-8-sig", errors="replace") as f:
        events = [e for e in (parse_spool_line(line) for line in f) if e]
    taken.unlink(missing_ok=True)
    return events


# ----------------------------------------------------------------------------- writer

class DatabaseHandler(logging.Handler):
    """Queues events; a daemon thread writes them in batches. Never raises, never blocks the caller."""

    def __init__(self, url: str | None = None) -> None:
        super().__init__(level=logging.DEBUG)
        self.url = url
        self.queue: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=cfg("logs.queue_size"))
        self.dropped = 0
        self.failures = 0
        self._engine = None
        self._lock = threading.Lock()  # one writer at a time (thread vs. exit flush)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="eventlog-writer", daemon=True)
        self._thread.start()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            if threading.get_ident() == self._thread.ident:
                return  # the writer's own database chatter would loop back here
            conf = cfg("logs")
            if record.levelno < _min_level(record.name, conf):
                return
            self.queue.put_nowait(to_event(record, conf))
        except queue.Full:
            self.dropped += 1
        except Exception:
            self.dropped += 1

    def handleError(self, record: logging.LogRecord) -> None:  # noqa: N802 - logging's name
        self.dropped += 1  # never print or raise from logging

    def _engine_now(self):
        if self._engine is None:
            from sqlalchemy import create_engine
            from sqlalchemy.pool import NullPool

            from backend.core.config import get_settings
            from backend.scraping.db import sync_url

            url = self.url or sync_url(get_settings().database.url)
            self._engine = create_engine(url, poolclass=NullPool,
                                         connect_args={"connect_timeout": cfg("logs.connect_timeout_seconds")})
        return self._engine

    def write(self, events: list[dict[str, Any]]) -> bool:
        """Insert events (masked first); on failure they go to the spool file. True when they reached the table."""
        if not events:
            return True
        with self._lock:
            cleaned = []
            for event in events:
                try:
                    cleaned.append(clean(event))
                except Exception:
                    self.dropped += 1
            from backend.database.models import LogEvent

            try:
                with self._engine_now().begin() as connection:
                    connection.execute(LogEvent.__table__.insert(), cleaned)
            except Exception:
                self.failures += 1
                try:
                    spool(cleaned)
                except Exception:
                    self.dropped += len(cleaned)
                return False
            waiting = []
            try:  # the database answers again: bring in what waited in the spool file
                waiting = [clean(e) for e in take_spool()]
                if waiting:
                    with self._engine_now().begin() as connection:
                        connection.execute(LogEvent.__table__.insert(), waiting)
            except Exception:
                self.failures += 1
                try:
                    spool(waiting)
                except Exception:
                    self.dropped += len(waiting)
            return True

    def _save(self, batch: list[dict[str, Any]]) -> None:
        try:
            self.write(batch)
        finally:
            for _ in batch:
                self.queue.task_done()

    def _drain(self, first: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        batch = [first] if first is not None else []
        while len(batch) < cfg("logs.batch_size"):
            try:
                batch.append(self.queue.get_nowait())
            except queue.Empty:
                break
        return batch

    def close(self) -> None:
        """Stop the writer thread (whatever is still queued is dropped; call flush first to keep it)."""
        self._stop.set()
        super().close()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                first = self.queue.get(timeout=cfg("logs.flush_seconds"))
            except queue.Empty:
                continue
            except Exception:
                time.sleep(cfg("logs.flush_seconds"))  # an unexpected queue error: wait a flush interval
                continue
            try:
                if self._stop.is_set():
                    break
                self._save(self._drain(first))
                self._stop.wait(cfg("logs.flush_seconds"))  # batch up what arrives meanwhile
            except Exception:
                pass  # the writer must outlive any single failure; write() already spooled the batch

    def flush(self, timeout: float | None = None) -> None:
        """Write what is queued now (used at exit and in tests)."""
        deadline = time.monotonic() + (cfg("logs.exit_flush_seconds") if timeout is None else timeout)
        while self.queue.unfinished_tasks and time.monotonic() < deadline:
            if self.queue.empty():
                time.sleep(cfg("logs.flush_poll_seconds"))  # the writer thread is saving a batch right now
            else:
                self._save(self._drain())


# ----------------------------------------------------------------------------- set-up

def _hooks() -> None:
    log = logging.getLogger("sportsanalyzer.crash")
    previous = sys.excepthook

    def excepthook(kind, value, tb):
        if not issubclass(kind, KeyboardInterrupt):
            log.critical("Uncaught %s: %s", kind.__name__, value, exc_info=(kind, value, tb),
                         extra={"component": _state["component"]})
        previous(kind, value, tb)

    def thread_hook(args):
        if args.exc_type is not SystemExit:
            log.critical("Uncaught %s in thread %s: %s", args.exc_type.__name__,
                         getattr(args.thread, "name", "?"), args.exc_value,
                         exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
                         extra={"component": _state["component"]})

    sys.excepthook = excepthook
    threading.excepthook = thread_hook


def setup(component: str, process: str | None = None, console: str | None = None, url: str | None = None,
          **ids: int | None) -> DatabaseHandler | None:
    """Send this process's logging to the log table. Call once at start; later calls only update the defaults.
    component: default for loggers without their own (e.g. "training"); process: shown with each event;
    console: also print events at this level and above (subprocess logs, the API window); ids: e.g. run_id=12."""
    _state["component"] = component
    _state["process"] = process or component
    _state["ids"] = {k: v for k, v in ids.items() if v is not None}
    if _state["handler"] is not None:
        return _state["handler"]
    try:
        handler = DatabaseHandler(url)
        root = logging.getLogger()
        root.addHandler(handler)
        if root.level != logging.NOTSET:
            root.setLevel(min(root.level, LEVELS[cfg("logs.level")]))
        if console:
            stream = logging.StreamHandler(sys.stderr)
            stream.setLevel(LEVELS[console])
            stream.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
            stream.addFilter(lambda r: r.levelno >= _min_level(r.name, cfg("logs")))
            root.addHandler(stream)
        _hooks()
        atexit.register(handler.flush)
        _state["handler"] = handler
        return handler
    except Exception:  # logging must never stop the app from starting
        return None


def asyncio_handler(loop, context: dict[str, Any]) -> None:
    """For loop.set_exception_handler: errors in tasks nobody awaited become events instead of vanishing."""
    exc = context.get("exception")
    logging.getLogger("sportsanalyzer.api").error(
        "Unhandled error in a background task: %s", context.get("message") or exc,
        exc_info=(type(exc), exc, exc.__traceback__) if exc else None)
    loop.default_exception_handler(context)


def watch_task(task, name: str, component: str) -> None:
    """Log when a long-running background task (automation loop, collector) stops unexpectedly."""
    def done(t) -> None:
        if t.cancelled():
            return
        exc = t.exception()
        if exc is not None:
            logging.getLogger(f"sportsanalyzer.{component}").critical(
                "%s stopped: %s", name, exc, exc_info=(type(exc), exc, exc.__traceback__))
    task.add_done_callback(done)


def handler() -> DatabaseHandler | None:
    return _state["handler"]


# ----------------------------------------------------------------------------- status changes

def _status_change(obj: Any) -> tuple[str | None, str] | None:
    from sqlalchemy import inspect

    history = inspect(obj).attrs.status.history
    if not history.added:
        return None
    before = history.deleted[0] if history.deleted else None
    after = history.added[0]
    return (before, after) if before != after else None


def record_status_changes(session: Any, _context: Any = None) -> None:
    """Session after_flush hook: every Stake order and strategy bet status change becomes an event (with its order /
    bet / match id), wherever in the code it happens. Runs inside the flush, so it only records; it never raises."""
    try:
        from backend.database.models import StakeOrder, StrategyBet

        for obj in list(session.new) + list(session.dirty):
            if isinstance(obj, StakeOrder):
                change = _status_change(obj)
                if change:
                    level = logging.WARNING if change[1] in ("failed", "blocked") else logging.INFO
                    logging.getLogger("sportsanalyzer.stake").log(
                        level, "Stake order #%s %s → %s: %s%s", obj.id, change[0] or "new", change[1],
                        obj.description, f" ({obj.status_detail})" if obj.status_detail else "",
                        extra={"order_id": obj.id, "match_id": obj.match_id, "context": {
                            "kind": obj.kind, "amount": obj.amount, "source": obj.source,
                            "from": change[0], "to": change[1]}})
            elif isinstance(obj, StrategyBet):
                change = _status_change(obj)
                if change:
                    logging.getLogger("sportsanalyzer.strategies").info(
                        "Strategy bet #%s (%s) %s → %s", obj.id, obj.mode, change[0] or "new", change[1],
                        extra={"bet_id": obj.id, "match_id": obj.match_id, "order_id": obj.stake_order_id,
                               "context": {"strategy_id": obj.strategy_id, "stake": obj.stake,
                                           "from": change[0], "to": change[1]}})
    except Exception:
        pass  # recording must never break the transaction that changes an order


def watch_status_changes() -> None:
    """Hook record_status_changes into every database session (once)."""
    from sqlalchemy import event
    from sqlalchemy.orm import Session

    if not event.contains(Session, "after_flush", record_status_changes):
        event.listen(Session, "after_flush", record_status_changes)
