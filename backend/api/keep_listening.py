"""Windows: keep the API listening when a client drops its connection before it is accepted.

Python 3.12's proactor event loop (the default on Windows) closes the listening socket on ANY accept error
(asyncio/proactor_events.py, `_start_serving`). On 2026-12-05 a client connection dropped mid-accept
(WinError 64, "The specified network name is no longer available") 40 seconds after start-up: the API process
kept running, but nothing could reach it, so the dashboard showed nothing until it was restarted.

`install()` wraps the proactor's `accept` so a dropped connection just means "accept the next one": the error never
reaches `_start_serving`, so the listening socket stays open. Any other error behaves exactly as before.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from typing import Any

log = logging.getLogger("sportsanalyzer.api")

try:  # Windows' "the client went away" code (WinError 64), as asyncio itself names it
    from _overlapped import ERROR_NETNAME_DELETED as NETNAME_DELETED
except ImportError:  # not Windows
    NETNAME_DELETED = None


def dropped(exc: BaseException | None) -> bool:
    """A client that went away before its connection was accepted: not the listener's fault. (A cancelled accept,
    ERROR_OPERATION_ABORTED, is not this: that one is real.)"""
    if isinstance(exc, ConnectionResetError | ConnectionAbortedError):
        return True
    return isinstance(exc, OSError) and NETNAME_DELETED is not None and getattr(exc, "winerror", None) == NETNAME_DELETED


def install(proactor: Any = None) -> bool:
    """Patch `accept` on the proactor class (default: asyncio's IocpProactor, Windows only). Idempotent."""
    if proactor is None:
        if sys.platform != "win32":
            return False
        from asyncio import windows_events

        proactor = windows_events.IocpProactor
    original = proactor.accept
    if getattr(original, "_keeps_listening", False):
        return False

    def accept(self, listener):
        outer: asyncio.Future = self._loop.create_future()
        current: list[asyncio.Future] = []

        def start(retries: int = 0) -> None:
            try:
                inner = original(self, listener)
            except BaseException as exc:
                # The retried accept can fail straight away, inside the callback below: before, that exception was
                # lost and the listener stopped silently with the process still up (code review section 7). A
                # dropped client is retried up to app.accept_retry_limit times in a row; anything else fails the
                # accept as asyncio itself would.
                from backend.core.settings import cfg

                if dropped(exc) and listener.fileno() != -1 and retries < int(cfg("app.accept_retry_limit")):
                    log.warning("a client dropped its connection before it was accepted (%s); still listening", exc)
                    start(retries + 1)
                elif not outer.done():
                    outer.set_exception(exc)
                return
            current[:] = [inner]

            def done(f: asyncio.Future) -> None:
                if outer.done():
                    return
                if f.cancelled():
                    outer.cancel()
                    return
                exc = f.exception()
                if dropped(exc) and listener.fileno() != -1:
                    log.warning("a client dropped its connection before it was accepted (%s); still listening", exc)
                    start()
                elif exc is not None:
                    outer.set_exception(exc)
                else:
                    outer.set_result(f.result())

            inner.add_done_callback(done)

        def cancel_inner(f: asyncio.Future) -> None:  # stop serving: cancel the pending accept as before
            if f.cancelled() and current and not current[0].done():
                current[0].cancel()

        outer.add_done_callback(cancel_inner)
        start()
        return outer

    accept._keeps_listening = True  # type: ignore[attr-defined]
    proactor.accept = accept
    return True
