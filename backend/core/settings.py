"""Central settings: config/settings.toml, overridden by config/settings.local.json (dashboard edits).

Use `cfg("training.xgb.rounds")` or `cfg("players")["half_life_days"]` at the point of use, so
edits apply without restarting (the files are re-read when they change).
"""

from __future__ import annotations

import copy
import json
import logging
import os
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


_log = logging.getLogger("sportsanalyzer.settings")


def overrides() -> dict[str, Any]:
    if not LOCAL_FILE.exists():
        return {}
    data = json.loads(LOCAL_FILE.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise json.JSONDecodeError("settings.local.json must hold an object", "", 0)
    return data


def _set_aside_bad_file() -> None:
    """A settings.local.json that can't be read at start-up is moved to settings.local.json.bad (the newest bad copy)
    and the app starts on the defaults (code review section 7): it used to stop the API, and the Reset button is
    on the page that then can't load."""
    bad = LOCAL_FILE.with_name(LOCAL_FILE.name + ".bad")
    try:
        os.replace(LOCAL_FILE, bad)
        _log.error("config/settings.local.json could not be read; it was moved to %s and the defaults are used",
                   bad.name)
    except OSError:
        _log.exception("config/settings.local.json could not be read or moved aside")


def _write_local(data: dict[str, Any]) -> None:
    """Write settings.local.json in one step (a temporary file, then os.replace), so a crash or a reader never
    sees it half-written."""
    LOCAL_FILE.parent.mkdir(parents=True, exist_ok=True)
    temp = LOCAL_FILE.with_name(LOCAL_FILE.name + ".tmp")
    temp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, LOCAL_FILE)


def prune(patch: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    """Overrides minus the keys settings.toml no longer has (renamed or removed) and the values equal to the
    default (code review section 7): those froze a default, and a renamed key failed every later save."""
    out: dict[str, Any] = {}
    for key, value in patch.items():
        if key not in base:
            continue
        if isinstance(value, dict) and isinstance(base[key], dict):
            inner = prune(value, base[key])
            if inner:
                out[key] = inner
        elif value != base[key]:
            out[key] = value
    return out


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
                try:
                    local = overrides()
                except json.JSONDecodeError:
                    if _cache["data"] is not None:
                        raise  # maybe being written right now: keep the last good settings this time
                    _set_aside_bad_file()
                    local = {}
                data = deep_merge(defaults(), local)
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
    """Merge `patch` into config/settings.local.json (what the Settings page edits); overrides equal to the default
    or no longer in settings.toml are dropped."""
    with _lock:
        merged = prune(deep_merge(overrides(), patch), defaults())
        _write_local(merged)
        _cache["stamp"] = None
    return merged


def reset_overrides(section: str | None = None) -> None:
    with _lock:
        if section is None:
            LOCAL_FILE.unlink(missing_ok=True)
        else:
            data = overrides()
            data.pop(section, None)
            _write_local(prune(data, defaults()))
        _cache["stamp"] = None


def data_file(key: str) -> Path:
    """The file a setting names, which must stay inside the project's data/ folder (code review S3): a setting can
    never make the app read, overwrite or delete a file elsewhere, or load a pickle planted somewhere else."""
    data = (PROJECT_ROOT / "data").resolve()
    path = (PROJECT_ROOT / cfg(key)).resolve()
    if not path.is_relative_to(data):
        raise ValueError(f"{key} must name a file inside data/, not {cfg(key)!r}")
    return path
