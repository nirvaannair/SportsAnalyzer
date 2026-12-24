from __future__ import annotations

import asyncio
import os
import socket
from collections.abc import AsyncIterator
from urllib.parse import urlparse

import asyncpg
import pytest
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from backend.core.config import get_settings
from backend.database.engine import AsyncSessionFactory
from backend.database.models import Base

# Every test runs in an event loop of its own, and a pooled connection belongs to the loop that opened it: with the
# app's pool a test could be handed one from an earlier test's closed loop ("Event loop is closed"), depending on the
# order the files ran in. Without a pool each test opens its own connections.
AsyncSessionFactory.configure(bind=create_async_engine(get_settings().database.url, poolclass=NullPool))


@pytest.fixture(autouse=True)
def _no_tuned_settings(tmp_path_factory, monkeypatch):
    """Tests run on settings.toml alone: never on model settings an automatic tuning chose on this machine."""
    from backend.core import settings as settings_module

    monkeypatch.setattr(settings_module, "TUNED_FILE", tmp_path_factory.mktemp("tuned") / "tuned_settings.json")
    settings_module._cache["stamp"] = None


@pytest.fixture(autouse=True)
def _computer_is_free(monkeypatch):
    """A training run that is due waits while a game runs or memory is short (core/process.computer_busy): tests of the
    retraining must not depend on what this computer is doing."""
    from backend.core import process

    monkeypatch.setattr(process, "computer_busy", lambda: None)


def _database_reachable(url: str) -> bool:
    parsed = urlparse(url.replace("+asyncpg", ""))
    try:
        with socket.create_connection((parsed.hostname or "127.0.0.1", parsed.port or 5432), 1):
            return True
    except OSError:
        return False


def _test_url() -> str | None:
    """Same server as the app, separate database: <name>_test. Real data is never touched.
    scripts/run_tests.py runs parts of the suite side by side: SA_TEST_PART gives each part its own database."""
    url = get_settings().database.url
    if not url or not _database_reachable(url):
        return None
    app_url = make_url(url)
    part = os.environ.get("SA_TEST_PART")
    name = f"{app_url.database}_test" + (f"_{part}" if part else "")
    return app_url.set(database=name).render_as_string(hide_password=False)


async def _recreate_test_database(test_url: str) -> None:
    url = make_url(test_url)
    admin = await asyncpg.connect(
        host=url.host, port=url.port, user=url.username, password=url.password, database="postgres"
    )
    try:
        exists = await admin.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", url.database)
        if not exists:
            await admin.execute(f'CREATE DATABASE "{url.database}"')
    finally:
        await admin.close()

    engine = create_async_engine(test_url, poolclass=NullPool)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
        await connection.run_sync(Base.metadata.create_all)
    await engine.dispose()


@pytest.fixture(scope="session")
def test_database_url() -> str | None:
    url = _test_url()
    if url is not None:
        asyncio.run(_recreate_test_database(url))
    return url


@pytest.fixture
async def db_session(test_database_url: str | None) -> AsyncIterator[AsyncSession]:
    """A session on the empty test database, inside a transaction that is always rolled back."""
    if test_database_url is None:
        pytest.skip("Docker Postgres is not running (docker compose up -d db)")

    engine = create_async_engine(test_database_url, poolclass=NullPool)
    async with engine.connect() as connection:
        transaction = await connection.begin()
        session = AsyncSession(bind=connection, expire_on_commit=False)
        try:
            yield session
        finally:
            await session.close()
            await transaction.rollback()
    await engine.dispose()


@pytest.fixture
def settings_override(monkeypatch):
    """Override values from config/settings.toml for one test, e.g.
    settings_override({"training": {"xgb": {"rounds": 60}}})."""
    from backend.core import settings as settings_module

    def apply(patch):
        merged = settings_module.deep_merge(settings_module.settings(), patch)
        monkeypatch.setattr(settings_module, "settings", lambda: merged)

    return apply
