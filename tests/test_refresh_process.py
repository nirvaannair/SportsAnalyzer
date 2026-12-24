"""The prediction refresh in a process of its own, the players table read from its file, and training runs that wait while
the computer is busy (2026-12-25)."""

import asyncio
import json
import os
import re
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from backend import automation, refresh
from backend.api import routes_players
from backend.core import process
from backend.core.process import (
    computer_busy,  # the real one: conftest switches it off for the tests
)
from backend.core.settings import cfg
from backend.database.models import TrainingRun


def test_matrix_calculations_use_the_set_number_of_threads() -> None:
    """numpy reads the number when it is first imported, so this asks a new process, as the app starts it."""
    ask = ("import json, backend, numpy, scipy.linalg; from threadpoolctl import threadpool_info; "
           "print(json.dumps([pool['num_threads'] for pool in threadpool_info() if pool['internal_api'] == 'openblas']))")
    env = {name: value for name, value in os.environ.items() if name != "OPENBLAS_NUM_THREADS"}
    out = subprocess.run([sys.executable, "-c", ask], env=env, capture_output=True, text=True, check=True, timeout=60)
    assert set(json.loads(out.stdout)) == {cfg("background.matrix_threads")}


async def test_a_module_runs_by_itself_and_its_last_line_is_the_report() -> None:
    assert await process.run_module("tests.report_module") == {"fixtures": 3, "predicted": {"reg": 74}}


async def test_a_module_that_fails_says_why() -> None:
    with pytest.raises(RuntimeError, match="json.tool stopped with exit code 1: Expecting value"):
        await process.run_module("json.tool")  # nothing to read


async def test_a_step_that_takes_too_long_stops_its_program(monkeypatch) -> None:
    stopped: list[int] = []
    real = process.kill_run
    monkeypatch.setattr(process, "kill_run", lambda pid, started: stopped.append(pid) or real(pid, started))
    began = time.monotonic()
    with pytest.raises(TimeoutError):  # http.server never ends by itself
        await asyncio.wait_for(process.run_module("http.server"), timeout=2)
    assert len(stopped) == 1 and time.monotonic() - began < 30
    if sys.platform == "win32":
        assert not process.run_alive(stopped[0])


async def test_the_loop_refreshes_in_another_process(monkeypatch) -> None:
    asked: list[str] = []

    async def run(module: str) -> dict:
        asked.append(module)
        return {"fixtures": 1}

    monkeypatch.setattr(process, "run_module", run)
    assert await automation.refresh_fixtures_and_predictions() == {"fixtures": 1}
    assert asked == ["backend.refresh"]


async def test_a_second_refresh_does_not_start(monkeypatch) -> None:
    @asynccontextmanager
    async def taken(name: str):
        assert name == refresh.LOCK
        yield False

    async def must_not_run() -> dict:
        raise AssertionError("ran next to another refresh")

    monkeypatch.setattr("backend.core.supervisor.single_copy", taken)
    monkeypatch.setattr(refresh, "refresh", must_not_run)
    with pytest.raises(RuntimeError, match="another refresh is still running"):
        await refresh.alone()


async def test_pages_read_the_newest_saved_player_table_and_never_build_it(monkeypatch, tmp_path) -> None:
    async def must_not_build() -> pd.DataFrame:
        raise AssertionError("a page started a rebuild inside the API")

    file = tmp_path / "players.pkl"
    monkeypatch.setattr(routes_players, "_table_path", lambda: file)
    monkeypatch.setattr(routes_players, "_cache", {"saved_at": None, "table": None, "task": None, "divisions": None})
    monkeypatch.setattr(routes_players, "build_table", must_not_build)

    def save(name: str, at: float) -> None:
        pd.DataFrame([{c: name for c in routes_players.TABLE_COLUMNS}]).to_pickle(file)
        os.utime(file, (at, at))

    save("first", 1_000_000)  # years old, and still served
    assert (await routes_players._table())["name"].tolist() == ["first"]
    save("second", 1_000_600)
    assert (await routes_players._table())["name"].tolist() == ["second"]
    file.unlink()
    assert (await routes_players._table())["name"].tolist() == ["second"]  # what it has, until there is a new one


async def test_the_very_first_table_is_built_on_demand(monkeypatch, tmp_path) -> None:
    async def build() -> pd.DataFrame:
        return pd.DataFrame({"name": ["built"]})

    monkeypatch.setattr(routes_players, "_table_path", lambda: tmp_path / "none.pkl")
    monkeypatch.setattr(routes_players, "_cache", {"saved_at": None, "table": None, "task": None, "divisions": None})
    monkeypatch.setattr(routes_players, "build_table", build)
    assert (await routes_players._table())["name"].tolist() == ["built"]


@pytest.mark.parametrize(("memory", "gpu", "says"), [
    (12.0, 3.0, None), (None, None, None), (12.0, 41.0, "another program uses 41% of the graphics card"),
    (3.0, 0.0, "3 GB of memory free, a run needs 8")])
def test_a_game_or_little_memory_holds_a_training_run(monkeypatch, settings_override, memory, gpu, says) -> None:
    settings_override({"training": {"wait": {"max_gpu_percent": 20, "min_free_memory_gb": 8.0}}})
    monkeypatch.setattr(process, "free_memory_gb", lambda: memory)
    monkeypatch.setattr(process, "gpu_in_use", lambda: gpu)
    assert computer_busy() == says


def test_the_computer_can_be_asked() -> None:
    free, gpu = process.free_memory_gb(), process.gpu_in_use()
    assert free is None or free > 0
    assert gpu is None or 0 <= gpu <= 100


def test_the_stop_script_ends_every_background_program() -> None:
    root = Path(__file__).resolve().parents[1]
    started = set()
    for file in (root / "backend").rglob("*.py"):
        started |= set(re.findall(r'"-m",\s*"(backend[\w.]+)"|run_module\("(backend[\w.]+)"\)', file.read_text(encoding="utf-8")))
    modules = {a or b for a, b in started}
    assert {"backend.refresh", "backend.training", "backend.patterns"} <= modules
    line = next(x for x in (root / "stop.ps1").read_text(encoding="utf-8").splitlines() if "backend\\.api\\.main" in x)
    missing = [m for m in modules if not re.search(line.split("'")[1], m)]
    assert not missing, f"stop.ps1 would leave these running: {missing}"


@pytest.mark.parametrize(("finished_days_ago", "says"), [
    (8, "waiting until the computer is free: a game is on"), (9.5, "started training run #99"),
    (None, "started training run #99 (first run)")])
async def test_a_due_run_waits_for_a_game_but_not_for_ever(db_session, monkeypatch, settings_override,
                                                           finished_days_ago, says) -> None:
    from backend import training

    @asynccontextmanager
    async def factory():
        yield db_session

    async def none(*_) -> int:
        return 0

    if finished_days_ago is not None:
        db_session.add(TrainingRun(models=["reg"], status="finished",
                                   finished_at=datetime.now(UTC) - timedelta(days=finished_days_ago)))
        await db_session.flush()
    monkeypatch.setattr(automation, "AsyncSessionFactory", factory)
    monkeypatch.setattr(automation, "finished_since", none)
    monkeypatch.setattr(training, "create_run", lambda models: 99)
    monkeypatch.setattr(training, "launch", lambda run_id: None)
    monkeypatch.setattr(process, "computer_busy", lambda: "a game is on")
    settings_override({"training": {"retrain_every_days": 7, "wait": {"longest_days": 2}}})
    assert says in (await automation.retrain_cycle())["retrain"]
