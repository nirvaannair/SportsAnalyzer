"""The background loops (automation, collector) run in one process only, and start again if they ever stop.

Code review D5: a second API process (a preview, a second start) used to run a second collector, at double the pace
and with its own quota pauses, and a second automation loop that settles and places bets. Each loop now holds a
Postgres session advisory lock for as long as it runs; a copy that can't get it waits
(`background.loop_lock_retry_seconds`) and takes over only once the first copy has gone.

Code review L6: a loop task that stopped by an error was only logged. `supervised` logs it and starts the loop
again after `background.loop_restart_seconds`.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from sqlalchemy import func, select

from backend.core.settings import cfg


@asynccontextmanager
async def single_copy(name: str) -> AsyncIterator[bool]:
    """Hold the advisory lock `name` on a connection of its own while the block runs. Yields whether this process
    got it; False = another process holds it."""
    from backend.database.engine import engine

    key = func.hashtext(name)
    async with engine.connect() as connection:
        got = bool(await connection.scalar(select(func.pg_try_advisory_lock(key))))
        await connection.commit()  # a session lock outlives the transaction; don't sit "idle in transaction"
        try:
            yield got
        finally:
            if got:
                try:
                    await connection.execute(select(func.pg_advisory_unlock(key)))
                    await connection.commit()
                except Exception:  # the connection is gone, and with it the lock
                    pass


async def supervised(label: str, component: str, lock: str, body: Callable[[], Awaitable[None]]) -> None:
    """Run `body` (a loop that never returns) for the life of the API, as the only copy, restarting it on errors."""
    log = logging.getLogger(f"sportsanalyzer.{component}")
    waiting_said = False
    while True:
        try:
            async with single_copy(lock) as got:
                if got:
                    waiting_said = False
                    await body()
                    log.error("%s returned; starting it again", label)
                else:
                    if not waiting_said:
                        log.warning("%s is already running in another SportsAnalyzer process; this copy waits and "
                                    "takes over if that one stops", label, extra={"context": {"lock": lock}})
                        waiting_said = True
                    await asyncio.sleep(cfg("background.loop_lock_retry_seconds"))
                    continue
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.critical("%s stopped: %s: %s; starting it again in %s s", label, type(exc).__name__, exc,
                         cfg("background.loop_restart_seconds"), exc_info=True)
        await asyncio.sleep(cfg("background.loop_restart_seconds"))
