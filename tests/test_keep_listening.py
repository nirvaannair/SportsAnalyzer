"""The API keeps listening when a client drops its connection mid-accept (WinError 64 on 2026-12-05 left it deaf)."""

import asyncio
import sys

import pytest

from backend.api import keep_listening


class FakeListener:
    def __init__(self) -> None:
        self.open = True

    def fileno(self) -> int:
        return 5 if self.open else -1


def _proactor(results: list):
    """A proactor class whose accept() resolves with the next scripted result (an exception or a value)."""

    class Proactor:
        calls = 0

        def __init__(self, loop) -> None:
            self._loop = loop
            self.pending: list[asyncio.Future] = []

        def accept(self, listener):
            type(self).calls += 1
            fut = self._loop.create_future()
            if results:
                outcome = results.pop(0)
                if isinstance(outcome, BaseException):
                    fut.set_exception(outcome)
                else:
                    fut.set_result(outcome)
            else:
                self.pending.append(fut)
            return fut

    return Proactor


def _winerror(code: int) -> OSError:
    exc = OSError(22, "dropped")
    exc.winerror = code
    return exc


@pytest.mark.skipif(keep_listening.NETNAME_DELETED is None, reason="Windows only")
async def test_dropped_connection_retries_instead_of_failing() -> None:
    cls = _proactor([_winerror(keep_listening.NETNAME_DELETED), ConnectionAbortedError(), ("conn", "addr")])
    assert keep_listening.install(cls) and not keep_listening.install(cls)  # idempotent
    proactor = cls(asyncio.get_running_loop())
    assert await proactor.accept(FakeListener()) == ("conn", "addr")
    assert cls.calls == 3


async def test_other_errors_still_reach_the_server_loop() -> None:
    cls = _proactor([OSError(9, "bad listener")])
    keep_listening.install(cls)
    with pytest.raises(OSError):
        await cls(asyncio.get_running_loop()).accept(FakeListener())


async def test_closed_listener_is_not_retried() -> None:
    listener = FakeListener()
    listener.open = False
    cls = _proactor([ConnectionResetError()])
    keep_listening.install(cls)
    with pytest.raises(OSError):
        await cls(asyncio.get_running_loop()).accept(listener)
    assert cls.calls == 1


async def test_cancel_reaches_the_pending_accept() -> None:
    cls = _proactor([])
    keep_listening.install(cls)
    proactor = cls(asyncio.get_running_loop())
    outer = proactor.accept(FakeListener())
    outer.cancel()
    await asyncio.sleep(0)
    assert proactor.pending[0].cancelled()


@pytest.mark.skipif(sys.platform != "win32", reason="the proactor event loop is Windows only")
def test_real_proactor_server_still_serves() -> None:
    from asyncio import windows_events

    keep_listening.install()
    assert getattr(windows_events.IocpProactor.accept, "_keeps_listening", False)

    async def main() -> bytes:
        async def echo(reader, writer):
            writer.write(await reader.read(5))
            await writer.drain()
            writer.close()

        server = await asyncio.start_server(echo, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        answers = []
        for _ in range(3):  # several connections in a row: the accept loop keeps going
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(b"hello")
            await writer.drain()
            answers.append(await reader.read(5))
            writer.close()
        server.close()
        await server.wait_closed()
        return b"".join(answers)

    loop = windows_events.ProactorEventLoop()
    try:
        assert loop.run_until_complete(main()) == b"hello" * 3
    finally:
        loop.close()
