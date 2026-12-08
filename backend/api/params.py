"""Upper bounds for list sizes and time windows in query parameters (code review S7).

Negative values are refused by `Query(ge=...)` where the parameter is declared; the upper bounds live in
`[app]` of settings.toml and are checked when the request comes in, so a changed setting applies at once.
"""

from __future__ import annotations

from fastapi import HTTPException

from backend.core.settings import cfg


def at_most(value: int, key: str, name: str) -> int:
    """`value`, or a 422 naming the parameter when it is above the setting `key`."""
    top = int(cfg(key))
    if value > top:
        raise HTTPException(422, f"{name} can be at most {top} (setting {key})")
    return value


def rows(value: int, name: str = "limit") -> int:
    return at_most(value, "app.max_rows", name)


def lines(value: int, name: str = "tail") -> int:
    return at_most(value, "app.max_log_lines", name)


def days(value: int, name: str = "days") -> int:
    return at_most(value, "app.max_days", name)
