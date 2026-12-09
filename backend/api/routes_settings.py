"""Settings page: read and change config/settings.toml values (changes go to config/settings.local.json)."""

from __future__ import annotations

import fnmatch
import re
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from backend.core import settings as store
from backend.core.settings import cfg

router = APIRouter(prefix="/api/settings")

# Sections and single settings that only take effect after a restart (they are read once at start-up).
RESTART_SECTIONS = ("leagues", "collector", "startup")
RESTART_KEYS = ("logs.queue_size",)


class Patch(BaseModel):
    values: dict[str, Any]


# Settings the dashboard may not change (code review S3): what start.ps1 runs and opens, the API's own trusted host
# names, the log masking, and the pinned Stake bet request. Edit config/settings.toml by hand for these.
READ_ONLY_SECTIONS = ("startup",)
READ_ONLY_KEYS = ("app.allowed_hosts", "logs.secret_env_pattern", "logs.redact_patterns", "stake.bet_operation",
                  "stake.cashout_operation", "stake.bet_options")
_PATH_OR_LINK_KEY = re.compile(r"(^|_)(file|log|url|dir|path)$")


def _has_link(value: Any) -> bool:
    if isinstance(value, str):
        return "://" in value
    if isinstance(value, dict):  # a group's own keys are judged one by one, not the whole group at once
        return False
    if isinstance(value, list):  # e.g. news.rss, a list of feeds with their addresses
        return any(_has_link(v) or (isinstance(v, dict) and any(_has_link(x) for x in v.values())) for v in value)
    return False


def read_only(where: str, default: Any) -> bool:
    """A file path, a web address (API keys are sent there), or a key listed above: not changeable from the API."""
    key = where.rsplit(".", 1)[-1]
    return (where.split(".", 1)[0] in READ_ONLY_SECTIONS
            or any(where == k or where.startswith(k + ".") for k in READ_ONLY_KEYS)
            or bool(_PATH_OR_LINK_KEY.search(key)) or _has_link(default))


def read_only_keys(defaults: dict[str, Any], path: str = "") -> list[str]:
    """Every read-only setting (the highest level that is read-only), for the Settings page."""
    out = []
    for key, value in defaults.items():
        where = f"{path}{key}"
        if read_only(where, value):
            out.append(where)
        elif isinstance(value, dict):
            out += read_only_keys(value, f"{where}.")
    return out


def _patterns(where: str, value: Any) -> None:
    """A pattern setting must be a valid regular expression before it is saved (a bad one breaks every read)."""
    if "pattern" not in where.rsplit(".", 1)[-1]:
        return
    for text in value if isinstance(value, list) else [value]:
        try:
            re.compile(text)
        except (re.error, TypeError) as exc:
            raise HTTPException(400, f"{where!r}: not a valid pattern ({exc})") from exc


def _check(patch: dict[str, Any], defaults: dict[str, Any], path: str = "") -> None:
    """Only existing keys may be changed, only to a value of the same kind, and never a read-only one."""
    for key, value in patch.items():
        where = f"{path}{key}"
        if key not in defaults:
            raise HTTPException(400, f"Unknown setting {where!r}")
        current = defaults[key]
        if read_only(where, current):
            raise HTTPException(400, f"{where!r} can't be changed from the dashboard (edit config/settings.toml)")
        _patterns(where, value)
        if isinstance(current, dict):
            if not isinstance(value, dict):
                raise HTTPException(400, f"{where!r} is a group of settings")
            _check(value, current, f"{where}.")
        elif isinstance(current, bool) != isinstance(value, bool):
            raise HTTPException(400, f"{where!r} must be true or false")
        elif isinstance(current, (int, float)) and not isinstance(current, bool):
            if not isinstance(value, (int, float)) or isinstance(value, bool) or value != value:
                raise HTTPException(400, f"{where!r} must be a number")
            if isinstance(current, int) and not float(value).is_integer():
                raise HTTPException(400, f"{where!r} must be a whole number")
            _range(where, current, value)
        elif isinstance(current, str) and not isinstance(value, str):
            raise HTTPException(400, f"{where!r} must be text")
        elif isinstance(current, list):
            if not isinstance(value, list):
                raise HTTPException(400, f"{where!r} must be a list")
            _items(where, current, value)


def _range(where: str, default: float, value: float) -> None:
    """Ranges (code review section 7): those in app.setting_ranges (shell-style patterns on the dotted name, first
    match wins), and a setting whose default is 0 or more can't go below 0."""
    for pattern, bounds in cfg("app.setting_ranges").items():
        low, high = ([*bounds, None, None])[:2]  # [low] alone: no upper limit
        if fnmatch.fnmatchcase(where, pattern):
            if (low is not None and value < low) or (high is not None and value > high):
                raise HTTPException(400, f"{where!r} must be between {low} and {high}" if high is not None
                                    else f"{where!r} must be at least {low}")
            return
    if default >= 0 and value < 0:
        raise HTTPException(400, f"{where!r} can't be negative")


def _items(where: str, default: list[Any], value: list[Any]) -> None:
    """List items keep the shape of the default's items (code review section 7): a leagues entry without `code`
    crashed the API at start-up. Group items need every key all default items have, each of the same kind; plain
    items the same kind as the default's."""
    if not default:
        return
    if all(isinstance(d, dict) for d in default):
        required = set.intersection(*(set(d) for d in default))
        for i, item in enumerate(value):
            if not isinstance(item, dict):
                raise HTTPException(400, f"{where!r} item {i + 1} must be a group of settings")
            missing = sorted(required - set(item))
            if missing:
                raise HTTPException(400, f"{where!r} item {i + 1} is missing {', '.join(missing)}")
            for key in required:
                _same_kind(f"{where}[{i + 1}].{key}", default[0][key], item[key])
        return
    for i, item in enumerate(value):
        _same_kind(f"{where}[{i + 1}]", default[0], item)


def _same_kind(where: str, default: Any, value: Any) -> None:
    number = (int, float)
    if isinstance(default, bool) or isinstance(value, bool):
        ok = isinstance(default, bool) == isinstance(value, bool)
    elif isinstance(default, number):
        ok = isinstance(value, number)
    else:
        ok = isinstance(value, type(default))
    if not ok:
        raise HTTPException(400, f"{where!r} must be like {default!r}")


@router.get("")
async def get_settings() -> dict[str, Any]:
    return {"effective": store.settings(), "defaults": store.defaults(), "overrides": store.overrides(),
            "restart_sections": list(RESTART_SECTIONS), "restart_keys": list(RESTART_KEYS),
            "read_only": read_only_keys(store.defaults())}


@router.patch("")
async def change(body: Patch) -> dict[str, Any]:
    _check(body.values, store.defaults())
    store.save_overrides(body.values)
    return await get_settings()


@router.post("/reset")
async def reset(section: str | None = None) -> dict[str, Any]:
    store.reset_overrides(section)
    return await get_settings()

