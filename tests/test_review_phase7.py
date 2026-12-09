"""Phase 7 of the 2026-12-06 code review (docs/review-phases.md): settings, platform and the no-hard-coded-values rule.

Section 7: settings.local.json is written in one step, pruned of stale keys and set aside when unreadable; the Settings
page checks whole numbers, ranges and list shapes and says which keys need a restart; log search treats % and _ as
text; a mapping can't be answered twice. Section 9: the listed constants live in config/settings.toml. P2: the live
page's source counts and the strategies' predictions are shared instead of recounted. Section 8: unused routes gone.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException

from backend.core import settings as settings_module
from backend.core.settings import cfg

ROOT = Path(__file__).resolve().parents[1]


class _Factory:
    def __init__(self, session):
        self.session = session

    def __call__(self):
        return self

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *args):
        return False


@pytest.fixture
def local_file(tmp_path, monkeypatch):
    """settings.local.json in a temporary folder, with an empty settings cache."""
    path = tmp_path / "settings.local.json"
    monkeypatch.setattr(settings_module, "LOCAL_FILE", path)
    monkeypatch.setattr(settings_module, "_cache", {"data": None, "stamp": None})
    return path


# --------------------------------------------------------------------------- section 7: the settings file

def test_prune_drops_unknown_keys_and_defaults() -> None:
    base = {"a": 1, "group": {"b": 2, "c": "x"}}
    patch = {"a": 1, "gone": 5, "group": {"b": 3, "c": "x", "renamed": 1}}
    assert settings_module.prune(patch, base) == {"group": {"b": 3}}


def test_save_overrides_writes_only_real_changes(local_file) -> None:
    default = cfg("live.sources_cache_seconds")
    saved = settings_module.save_overrides({"live": {"sources_cache_seconds": default + 1},
                                            "stake": {"helper_poll_seconds": cfg("stake.helper_poll_seconds")},
                                            "no_such_section": {"x": 1}})
    assert saved == {"live": {"sources_cache_seconds": default + 1}}
    assert json.loads(local_file.read_text(encoding="utf-8")) == saved
    assert not local_file.with_name(local_file.name + ".tmp").exists()  # written through a temp file, then replaced
    assert cfg("live.sources_cache_seconds") == default + 1


def test_unreadable_local_file_is_set_aside_at_start(local_file) -> None:
    local_file.write_text("{ half written", encoding="utf-8")
    data = settings_module.settings()
    assert data["live"]["sources_cache_seconds"] == settings_module.defaults()["live"]["sources_cache_seconds"]
    assert not local_file.exists()
    assert local_file.with_name(local_file.name + ".bad").read_text(encoding="utf-8") == "{ half written"


def test_unreadable_local_file_later_keeps_last_good_settings(local_file) -> None:
    settings_module.save_overrides({"live": {"sources_cache_seconds": 7}})
    assert cfg("live.sources_cache_seconds") == 7
    local_file.write_text("[1, 2", encoding="utf-8")  # being written right now
    settings_module._cache["stamp"] = None
    settings_module._cache.pop("checked", None)
    assert cfg("live.sources_cache_seconds") == 7
    assert local_file.exists()  # not moved aside while the app is running


def test_a_list_is_not_a_settings_file(local_file) -> None:
    local_file.write_text("[]", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        settings_module.overrides()


# --------------------------------------------------------------------------- section 7: Settings page checks

def _check(patch):
    from backend.api.routes_settings import _check as check

    check(patch, settings_module.defaults())


def test_whole_numbers_nan_and_ranges() -> None:
    with pytest.raises(HTTPException, match="whole number"):
        _check({"live": {"sources_cache_seconds": 2.5}})
    with pytest.raises(HTTPException, match="number"):
        _check({"stake": {"helper_poll_seconds": float("nan")}})
    with pytest.raises(HTTPException):
        _check({"startup": {"api_port": 70000}})
    with pytest.raises(HTTPException):
        _check({"live": {"sources_cache_seconds": -1}})  # a default of 0 or more can't go below 0
    _check({"live": {"sources_cache_seconds": 60}})


def test_list_items_keep_their_shape() -> None:
    with pytest.raises(HTTPException):
        _check({"identity": {"name_noise_words": ["fc", 3]}})
    _check({"identity": {"name_noise_words": ["fc", "cf"]}})


async def test_settings_say_which_keys_need_a_restart() -> None:
    from backend.api.routes_settings import RESTART_KEYS, get_settings

    body = await get_settings()
    assert set(RESTART_KEYS) <= set(body["restart_keys"])


# --------------------------------------------------------------------------- section 7: logs and identity

async def test_log_search_treats_percent_and_underscore_as_text(db_session) -> None:
    from backend.core import logstore
    from backend.database.models import LogEvent

    tag = uuid4().hex[:8]
    now = datetime.now(UTC)
    for message in (f"{tag} stake 50% of bank", f"{tag} stake 500 of bank", f"{tag} a_b", f"{tag} axb"):
        db_session.add(LogEvent(at=now, level="info", level_no=20, component="test", message=message))
    await db_session.flush()
    found = {row["message"] for row in await logstore.events(db_session, search=f"{tag} stake 50%")}
    assert found == {f"{tag} stake 50% of bank"}
    found = {row["message"] for row in await logstore.events(db_session, search=f"{tag} a_b")}
    assert found == {f"{tag} a_b"}


async def test_a_mapping_cannot_be_answered_twice(db_session, monkeypatch) -> None:
    from backend.api import routes_data
    from backend.database.models import ProviderEntityMapping, Team

    team = Team(name=f"Club {uuid4().hex[:6]}", country="Testland")
    db_session.add(team)
    mapping = ProviderEntityMapping(provider_name="espn", entity_type="team", provider_entity_id=uuid4().hex[:8],
                                    provider_label="Some Club", status="active", canonical_id=None)
    db_session.add(mapping)
    await db_session.flush()
    monkeypatch.setattr(routes_data, "AsyncSessionFactory", _Factory(db_session))
    with pytest.raises(HTTPException) as caught:
        await routes_data.resolve(mapping.id, routes_data.ResolveBody(team_id=team.id))
    assert caught.value.status_code == 409


# --------------------------------------------------------------------------- P2: shared work

async def test_live_source_counts_are_cached(monkeypatch, settings_override) -> None:
    from backend.api import routes_live

    calls = []

    async def count(session):
        calls.append(1)
        return [{"n": len(calls)}]

    monkeypatch.setattr(routes_live, "_count_sources", count)
    monkeypatch.setattr(routes_live, "_SOURCES_CACHE", {"at": None, "data": None})
    settings_override({"live": {"sources_cache_seconds": 300}})
    assert await routes_live._sources(None) == [{"n": 1}]
    assert await routes_live._sources(None) == [{"n": 1}]
    settings_override({"live": {"sources_cache_seconds": 0}})
    assert await routes_live._sources(None) == [{"n": 2}]


async def test_predictions_are_loaded_once_per_session(monkeypatch) -> None:
    from types import SimpleNamespace

    from backend.strategies import engine

    calls = []

    async def load(session, model):
        calls.append(model)
        return [{"match_id": 1, "p": {"home": 0.5}}]

    monkeypatch.setattr(engine, "_load_upcoming_predictions", load)
    session = SimpleNamespace(info={})
    first = await engine.upcoming_predictions(session, "xgb_auto")
    first[0]["p"]["home"] = 0.9  # one strategy changing its copy changes nothing for the next
    second = await engine.upcoming_predictions(session, "xgb_auto")
    await engine.upcoming_predictions(session, "elo")
    assert calls == ["xgb_auto", "elo"]
    assert second[0]["p"]["home"] == 0.5
    await engine.upcoming_predictions(SimpleNamespace(info={}), "xgb_auto")  # a new request loads again
    assert calls == ["xgb_auto", "elo", "xgb_auto"]


# --------------------------------------------------------------------------- section 9: constants in settings

def test_resolver_rules_come_from_settings(settings_override) -> None:
    from backend.identity import team_resolver

    assert team_resolver._normalizer(("fc",)).normalize("Arsenal FC").normalized         == team_resolver._normalizer(()).normalize("Arsenal").normalized
    assert {"same_name", "few_results", "close_name"} <= set(cfg("identity.rules"))
    source = (ROOT / "backend" / "identity" / "team_resolver.py").read_text(encoding="utf-8")
    for number in ("0.97", "0.92", "0.34", "0.15"):
        assert number not in source


def test_stake_helper_gets_its_timings_from_the_heartbeat() -> None:
    source = (ROOT / "backend" / "api" / "routes_stake.py").read_text(encoding="utf-8")
    for key in ("helper_poll_seconds", "helper_bet_list_every_seconds", "helper_request_timeout_seconds",
                "helper_watchdog_seconds"):
        assert f'cfg("stake.{key}")' in source
    content = (ROOT / "extension" / "content.js").read_text(encoding="utf-8")
    assert "applyTiming(beat.flags)" in content
    assert "setInterval(tick" not in content  # the poll interval can change while the tab is open
    manifest = json.loads((ROOT / "extension" / "manifest.json").read_text(encoding="utf-8"))
    assert f"const VERSION = '{manifest['version']}'" in content


def test_helper_talks_to_the_configured_api_port() -> None:
    """Chrome needs the helper's address written in the manifest, so it can't come from settings at run time: this
    keeps the two from drifting apart."""
    port = cfg("startup.api_port")
    manifest = json.loads((ROOT / "extension" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["host_permissions"] == [f"http://127.0.0.1:{port}/*"]
    background = (ROOT / "extension" / "background.js").read_text(encoding="utf-8")
    assert re.search(rf"const APP = 'http://127\.0\.0\.1:{port}/api'", background)


def test_no_league_falls_back_to_london_time() -> None:
    assert all(lg.get("timezone") for lg in cfg("leagues"))
    assert "Europe/London" not in (ROOT / "backend" / "core" / "leagues.py").read_text(encoding="utf-8")


# --------------------------------------------------------------------------- section 8: unused code

def test_unused_routes_are_gone() -> None:
    from backend.api.main import app

    paths = {(route.path, method) for route in app.routes for method in getattr(route, "methods", ())}
    for path, method in (("/api/settings/leagues", "GET"), ("/api/teams", "GET"), ("/api/teams/scopes", "GET"),
                         ("/api/teams/{team_id}/players", "GET"), ("/api/scraper/spiders", "GET"),
                         ("/api/patterns/{pattern_id}", "GET"), ("/api/collector/plan", "POST"),
                         ("/api/stake/operations", "GET")):
        assert (path, method) not in paths
    assert not (ROOT / "frontend" / "src" / "pages" / "Placeholder.tsx").exists()
