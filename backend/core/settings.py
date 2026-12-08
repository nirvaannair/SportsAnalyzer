"""Central settings: config/settings.toml, overridden by config/settings.local.json (dashboard edits).

Use `cfg("training.xgb.rounds")` or `cfg("players")["half_life_days"]` at the point of use, so
edits apply without restarting (the files are re-read when they change).
"""

from __future__ import annotations

import copy
import json
import threading
import time
import tomllib
from pathlib import Path
from typing import Any

from backend.core.config import PROJECT_ROOT

BASE_FILE = PROJECT_ROOT / "config" / "settings.toml"
LOCAL_FILE = PROJECT_ROOT / "config" / "settings.local.json"

_lock = threading.Lock()
_cache: dict[str, Any] = {"stamp": None, "data": None}


def _stamp() -> tuple[float, float]:
    def mtime(p: Path) -> float:
        return p.stat().st_mtime if p.exists() else 0.0
    return mtime(BASE_FILE), mtime(LOCAL_FILE)


def deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def overrides() -> dict[str, Any]:
    return json.loads(LOCAL_FILE.read_text(encoding="utf-8")) if LOCAL_FILE.exists() else {}


def defaults() -> dict[str, Any]:
    with open(BASE_FILE, "rb") as f:
        return tomllib.load(f)


def _recently_checked() -> bool:
    """The files were checked less than app.settings_recheck_seconds ago (and are the same files). cfg() is called
    in row loops: checking two file timestamps on every call cost seconds per request and froze the API (code
    review P1). A save from the Settings page clears the stamp, so it still applies at once."""
    data, checked = _cache["data"], _cache.get("checked")
    if data is None or _cache["stamp"] is None or checked is None:
        return False
    at, files = checked
    if files != (BASE_FILE, LOCAL_FILE):
        return False
    every = (data.get("app") or {}).get("settings_recheck_seconds") or 0
    return time.monotonic() - at < every


def settings() -> dict[str, Any]:
    """The effective settings (a fresh deep copy is not made; treat it as read-only)."""
    if _recently_checked():
        return _cache["data"]
    stamp = _stamp()
    with _lock:
        if _cache["stamp"] != stamp:
            try:
                data = deep_merge(defaults(), overrides())
            except (OSError, tomllib.TOMLDecodeError, json.JSONDecodeError):
                # The file is being replaced (git pull, editor save): it can be missing or half-written for a
                # moment. Keep the last good settings and read again on the next call, so a long training run
                # or the automation loop never crashes on it (2026-12-04, training run #8).
                if _cache["data"] is None:
                    raise
                return _cache["data"]
            _cache["data"], _cache["stamp"] = data, stamp
        _cache["checked"] = (time.monotonic(), (BASE_FILE, LOCAL_FILE))
        return _cache["data"]


def cfg(path: str, default: Any = KeyError) -> Any:
    """Dotted lookup, e.g. cfg("scraper.rate_limit.first_wait_seconds")."""
    node: Any = settings()
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            if default is KeyError:
                raise KeyError(f"Setting {path!r} is missing from config/settings.toml")
            return default
        node = node[part]
    return node


def save_overrides(patch: dict[str, Any]) -> dict[str, Any]:
    """Merge `patch` into config/settings.local.json (what the Settings page edits)."""
    with _lock:
        merged = deep_merge(overrides(), patch)
        LOCAL_FILE.parent.mkdir(parents=True, exist_ok=True)
        LOCAL_FILE.write_text(json.dumps(merged, indent=2, ensure_ascii=False), encoding="utf-8")
        _cache["stamp"] = None
    return merged


def reset_overrides(section: str | None = None) -> None:
    with _lock:
        if section is None:
            LOCAL_FILE.unlink(missing_ok=True)
        else:
            data = overrides()
            data.pop(section, None)
            LOCAL_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        _cache["stamp"] = None


def data_file(key: str) -> Path:
    """The file a setting names, which must stay inside the project's data/ folder (code review S3): a setting can
    never make the app read, overwrite or delete a file elsewhere, or load a pickle planted somewhere else."""
    data = (PROJECT_ROOT / "data").resolve()
    path = (PROJECT_ROOT / cfg(key)).resolve()
    if not path.is_relative_to(data):
        raise ValueError(f"{key} must name a file inside data/, not {cfg(key)!r}")
    return path
