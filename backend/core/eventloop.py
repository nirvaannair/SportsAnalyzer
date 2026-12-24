"""How every program of the app starts its database work: `eventloop.run(work())`, never `asyncio.run(work())`.

Python has two ways ("event loops") to drive connections on Windows, and the older one, "selector", can lose data. When
many rows are written at once, asyncpg hands them over in packets (`transport.writelines`). If the connection is busy at
that moment, the older loop takes the next packet off its list, fails to send it and forgets it: no error, about 200
rows missing. Training, the prediction refresh, the pattern search, the scraper and the command line all used it. The
training logs have four such cases, 203 rows of a back-test each, once 406 (found by the count in
backend/pipeline._store, which wrote them again). On a test table (2026-12-25) 7 of 800 writes of 3,000 rows came up short, and none of 800 with the
other loop, "proactor", which the API has always used.

The loop is named here instead of left to the default, because Scrapy changes the default of the process it runs in.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Coroutine
from typing import Any


def run[T](work: Coroutine[Any, Any, T]) -> T:
    """`asyncio.run` on the loop that sends everything it is given."""
    return asyncio.run(work, loop_factory=asyncio.ProactorEventLoop if sys.platform == "win32" else None)
