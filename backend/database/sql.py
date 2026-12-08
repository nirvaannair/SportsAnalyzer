"""Query helpers for long id lists.

`column.in_(ids)` sends one bound parameter per id, and asyncpg refuses a statement with more than 32,767
parameters. Lists that grow with history (every back-test match, every bet ever made) pass that limit sooner or
later, and the query then fails on every run (code review 2026-12-06, L2). These helpers send the whole list as one
array parameter instead: `column = ANY(:ids)` / `column <> ALL(:ids)`, so the statement has the same size however
long the list is.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from sqlalchemy import all_, any_, bindparam
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.sql.elements import ColumnElement


def _array(column: ColumnElement[Any], values: Iterable[Any]):
    # numpy scalars (ids taken from a DataFrame) become plain Python values: the driver's array codec wants those
    items = [v.item() if hasattr(v, "item") else v for v in values]
    return bindparam(None, items, type_=ARRAY(column.type))


def any_of(column: ColumnElement[Any], values: Iterable[Any]) -> ColumnElement[bool]:
    """`column IN values`, as one parameter. An empty list matches nothing."""
    return column == any_(_array(column, values))


def none_of(column: ColumnElement[Any], values: Iterable[Any]) -> ColumnElement[bool]:
    """`column NOT IN values`, as one parameter. An empty list matches every row whose column isn't NULL."""
    return column != all_(_array(column, values))
