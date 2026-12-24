"""Is a training, pattern or scraper run's process still the one we started? (code review L4)

A bare process id is not enough: after the laptop restarts, Windows hands out the same ids again, so a run that
died with the machine looked alive for ever (and Stop would have killed an unrelated program). Each run's process
writes its own `started_at` once it is running, so the real process was created *before* that moment; a process
that took the id over later was created after it. `run_alive` compares the two, with
`runs.pid_clock_slack_seconds` for clock rounding.

No extra package: Windows is asked through its own API (OpenProcess / GetProcessTimes), other systems through
/proc. Neither starts a program, so this can't hang the loop (code review L6: `tasklist` had no timeout).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from typing import Any

from backend.core.config import PROJECT_ROOT
from backend.core.settings import cfg

log = logging.getLogger("sportsanalyzer.runs")

# Windows API constants (names from the Windows SDK, not tunables).
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259
_FILETIME_EPOCH = datetime(1601, 1, 1, tzinfo=UTC)


def _windows_started_at(pid: int) -> datetime | None:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None  # no such process (or one we may not look at: not ours)
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != _STILL_ACTIVE:
            return None
        created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if not kernel32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel),
                                        ctypes.byref(user)):
            return None
        ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime  # 100-nanosecond steps since 1601
        return _FILETIME_EPOCH + timedelta(microseconds=ticks // 10)
    finally:
        kernel32.CloseHandle(handle)


def _proc_started_at(pid: int) -> datetime | None:
    try:
        with open(f"/proc/{pid}/stat") as f:
            fields = f.read().rsplit(")", 1)[1].split()
        with open("/proc/stat") as f:
            boot = next(int(line.split()[1]) for line in f if line.startswith("btime"))
    except (OSError, StopIteration, IndexError, ValueError):
        return None
    if fields[0] == "Z":  # a zombie has finished
        return None
    ticks = os.sysconf("SC_CLK_TCK")
    return datetime.fromtimestamp(boot + int(fields[19]) / ticks, tz=UTC)


def started_at(pid: int | None) -> datetime | None:
    """When the running process with this id was created; None if there is none."""
    if not pid:
        return None
    try:
        return _windows_started_at(pid) if sys.platform == "win32" else _proc_started_at(pid)
    except OSError:
        return None


def run_alive(pid: int | None, run_started: datetime | None = None) -> bool:
    """The run's own process is still running: one with this id exists and, when the run's start is known, it was
    created before that start (a process that reused the id after a restart was created later)."""
    created = started_at(pid)
    if created is None:
        return False
    if run_started is None:
        return True
    if run_started.tzinfo is None:
        run_started = run_started.replace(tzinfo=UTC)
    return created <= run_started + timedelta(seconds=cfg("runs.pid_clock_slack_seconds"))


def kill_run(pid: int | None, run_started: datetime | None) -> bool:
    """Stop the run's process and its children, but only if it is still the run's own process (never an
    unrelated program that took the id over). Returns whether something was stopped."""
    if not run_alive(pid, run_started):
        return False
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False,
                           timeout=cfg("runs.kill_timeout_seconds"))
        else:
            os.kill(pid, 15)  # SIGTERM
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("could not stop process %s: %s: %s", pid, type(exc).__name__, exc)
        return False
    return True


# --------------------------------------------------------------------------- heavy work beside the pages

def background_flags() -> int:
    """How long jobs are started: no window, and at low priority, so the pages (and a game) come first."""
    return subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS if sys.platform == "win32" else 0


async def run_module(module: str) -> Any:
    """Run `python -m module` in the background, wait for it and return the JSON on its last line. It is stopped with
    the task that waits for it (a step that takes too long). Raises when it fails, with the last line it wrote."""
    process = subprocess.Popen([sys.executable, "-m", module], cwd=PROJECT_ROOT, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=background_flags())
    try:
        out, errors = await asyncio.to_thread(process.communicate)
    except asyncio.CancelledError:
        await asyncio.to_thread(kill_run, process.pid, None)  # ends the thread that waits for it too
        raise
    if process.returncode:
        said = errors.decode(errors="replace").strip().splitlines()
        raise RuntimeError(f"{module} stopped with exit code {process.returncode}: {said[-1] if said else 'no message'}")
    return json.loads(out.decode().strip().splitlines()[-1])


def gpu_in_use() -> float | None:
    """How busy the graphics card is in percent, averaged over a few looks (one look can catch a pause). None without
    an NVIDIA card."""
    looks, pause = cfg("training.wait.gpu_looks"), cfg("training.wait.gpu_look_seconds")
    try:
        done = subprocess.run(["nvidia-smi", "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits",
                               f"--loop={pause}"], capture_output=True, text=True, timeout=looks * pause,
                              creationflags=background_flags(), check=False)
        out = done.stdout
    except subprocess.TimeoutExpired as exc:  # --loop runs until it is stopped: this is the normal end
        out = exc.stdout.decode() if isinstance(exc.stdout, bytes) else exc.stdout or ""
    except OSError:
        return None
    seen = [float(line) for line in out.split() if line.replace(".", "", 1).isdigit()]
    return sum(seen) / len(seen) if seen else None


def free_memory_gb() -> float | None:
    """Memory a new program can still get, page file included. None where Windows can't be asked."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    class Status(ctypes.Structure):
        _fields_ = [("length", wintypes.DWORD), ("load", wintypes.DWORD), *(
            (name, ctypes.c_ulonglong) for name in ("total", "free", "total_page", "free_page", "total_virtual",
                                                    "free_virtual", "free_extended"))]

    status = Status(length=ctypes.sizeof(Status))
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return None
    return status.free_page / 1024**3


def computer_busy() -> str | None:
    """Why a training run should wait: a game or another program is using the graphics card, or memory is short (the run
    would slow the game down, or fail). None = go ahead."""
    limits = cfg("training.wait")
    memory = free_memory_gb()
    if memory is not None and memory < limits["min_free_memory_gb"]:
        return f"{memory:.0f} GB of memory free, a run needs {limits['min_free_memory_gb']:g}"
    gpu = gpu_in_use()
    if gpu is not None and gpu >= limits["max_gpu_percent"]:
        return f"another program uses {gpu:.0f}% of the graphics card"
    return None
