"""Bring the database schema up to date when the API starts (alembic upgrade heads).

start.ps1 runs the migrations when the app is started, but the API also restarts by itself after an update
(automation.restart_if_new_code) without going through start.ps1, and an update can bring a migration with it. The
alembic Config is built without alembic.ini's file name so env.py doesn't re-configure logging (fileConfig would
switch off the API's own log handlers)."""

from __future__ import annotations

from backend.core.config import PROJECT_ROOT


def upgrade_database() -> None:
    """alembic upgrade heads (blocking: run it in a thread; env.py runs its own event loop)."""
    from alembic.config import Config

    from alembic import command

    config = Config()
    config.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    command.upgrade(config, "heads")
