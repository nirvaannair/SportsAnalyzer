"""Stop everything from the dashboard (owner, 2026-12-11: "a stop button in the app to stop all the processes
including Docker").

The API can't stop the processes itself (it is one of them, and its window starts it again after a crash), so it
starts stop.ps1 -Everything in a window of its own, through a short-lived PowerShell that exits at once: the stop
window's parent is then gone, so stop.ps1 ending the API's process tree (taskkill /T) never ends the stop window
too. Until the API is gone, `stopping()` tells the database watchdog not to start Docker again and the Stake helper's
queue not to hand out new bets.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from backend.core.config import PROJECT_ROOT
from backend.core.settings import cfg

_stopping = False


def stopping() -> bool:
    """True once the owner pressed Stop everything (until this API process ends)."""
    return _stopping


def begin() -> None:
    global _stopping
    _stopping = True


def stop_script() -> Path:
    return PROJECT_ROOT / "stop.ps1"


def stop_command() -> list[str]:
    """The command that opens the stop window (stop.ps1 -Everything, minimised) and exits."""
    script = str(stop_script()).replace("'", "''")
    delay = cfg("stop_button.script_delay_seconds")
    inner = (f"Start-Process powershell -WindowStyle Minimized -ArgumentList "
             f"'-NoProfile','-ExecutionPolicy','Bypass','-File','\"{script}\"','-Everything','-DelaySeconds','{delay}'")
    return ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", inner]


def launch() -> None:
    """Start the stop window (Windows only: the app runs on the owner's Windows laptop)."""
    if sys.platform != "win32":
        raise RuntimeError("Stop everything works on Windows only (it runs stop.ps1)")
    if not stop_script().exists():
        raise RuntimeError(f"{stop_script()} is missing")
    subprocess.Popen(stop_command(), cwd=str(PROJECT_ROOT), creationflags=subprocess.CREATE_NO_WINDOW,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
