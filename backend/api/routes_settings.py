"""Settings page: read and change config/settings.toml values (changes go to config/settings.local.json)."""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from backend.core import settings as store
from backend.core.settings import cfg

router = APIRouter(prefix="/api/settings")

# Sections that only take effect after a restart (they are read once at start-up).
RESTART_SECTIONS = ("leagues", "collector")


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
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                raise HTTPException(400, f"{where!r} must be a number")
        elif isinstance(current, str) and not isinstance(value, str):
            raise HTTPException(400, f"{where!r} must be text")
        elif isinstance(current, list) and not isinstance(value, list):
            raise HTTPException(400, f"{where!r} must be a list")


@router.get("")
async def get_settings() -> dict[str, Any]:
    return {"effective": store.settings(), "defaults": store.defaults(), "overrides": store.overrides(),
            "restart_sections": list(RESTART_SECTIONS), "read_only": read_only_keys(store.defaults())}


@router.patch("")
async def change(body: Patch) -> dict[str, Any]:
    _check(body.values, store.defaults())
    store.save_overrides(body.values)
    return await get_settings()


@router.post("/reset")
async def reset(section: str | None = None) -> dict[str, Any]:
    store.reset_overrides(section)
    return await get_settings()


@router.get("/leagues")
async def leagues() -> list[dict[str, Any]]:
    return [{"code": lg["code"], "name": lg["name"], "country": lg["country"], "tier": lg["tier"]}
            for lg in cfg("leagues")]
