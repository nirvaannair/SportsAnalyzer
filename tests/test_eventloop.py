"""Nothing written to the database gets lost on the way (backend/core/eventloop.py).

Until 2026-12-25 training, the prediction refresh, the pattern search, the scraper and the command line ran on Windows'
older event loop, which forgets a packet when the connection is busy: a back-test was stored 203 rows short, four times.
"""

import asyncio
import re

from backend.core import eventloop
from backend.core.config import PROJECT_ROOT

GROUPS, PIECES, PIECE = 200, 4, 32 * 1024  # 25 MB, far more than a connection holds while nobody reads


async def send_to_a_busy_connection() -> tuple[bytes, bytes]:
    """Write in groups, as asyncpg sends many rows, while the other end reads nothing. Then let it read the rest."""
    received = bytearray()
    finished = asyncio.Event()

    async def other_end(reader, writer) -> None:
        while chunk := await reader.read(1 << 20):
            received.extend(chunk)
        writer.close()
        finished.set()

    server = await asyncio.start_server(other_end, "127.0.0.1", 0)
    _, writer = await asyncio.open_connection("127.0.0.1", server.sockets[0].getsockname()[1])
    sent = bytearray()
    for group in range(GROUPS):  # no await in here: the other end doesn't get a turn until everything is handed over
        pieces = [bytes([group]) * PIECE for _ in range(PIECES)]
        writer.transport.writelines(pieces)
        sent.extend(b"".join(pieces))
    writer.write_eof()
    await asyncio.wait_for(finished.wait(), 30)
    writer.close()
    server.close()
    return bytes(sent), bytes(received)


def test_a_busy_connection_still_gets_everything():
    sent, received = eventloop.run(send_to_a_busy_connection())
    assert len(received) == len(sent) == GROUPS * PIECES * PIECE
    assert received == sent  # and in the right order


def test_every_program_starts_its_work_there():
    own = re.compile(r"\basyncio\.run\(|SelectorEventLoop")
    files = [p for folder in ("backend", "scripts") for p in (PROJECT_ROOT / folder).rglob("*.py")]
    assert len(files) > 50
    found = {p.relative_to(PROJECT_ROOT).as_posix() for p in files if own.search(p.read_text(encoding="utf-8"))}
    # The three scripts are checks started by hand, and leave the choice to Python: that is the safe loop too.
    assert found == {"backend/core/eventloop.py", "scripts/inspect_api_football.py",
                     "scripts/test_api_football_adapter.py", "scripts/test_database_connection.py"}
