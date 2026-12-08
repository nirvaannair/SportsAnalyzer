"""Phase 3 of the 2026-12-06 code review (docs/review-phases.md): only the dashboard can drive the API.

S1: host check (DNS rebinding). S2: the helper's routes need this install's secret; no token route. S3: path, link and
pattern settings are read-only; data files stay in data/. S4: the helper sends only read-only queries and the pinned
bet request. S5: no cross-site requests; GETs never write. S6: hashed lock file; restart backoff and rollback.
S7: wider secret filter, TheSportsDB key at send time, bounded query parameters, the legacy adapter's odds refusal.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from backend.api import guard, routes_settings
from backend.core.settings import cfg

ROOT = Path(__file__).resolve().parents[1]
APP_HEADER = {"x-requested-by": "sportsanalyzer"}


class _Factory:
    def __init__(self, session):
        self.session = session

    def __call__(self):
        return self

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *args):
        return False


def _client(base_url: str = "http://127.0.0.1") -> AsyncClient:
    from backend.api.main import app

    return AsyncClient(transport=ASGITransport(app=app), base_url=base_url)


@pytest.fixture
def secret(monkeypatch) -> str:
    monkeypatch.setattr(guard, "helper_secret", lambda: "s3cret")
    return "s3cret"


# ----------------------------------------------------------------------------- S1, S2, S5: the guard

async def test_other_hosts_are_refused() -> None:
    async with _client("http://evil.example") as client:
        assert (await client.get("/api/health")).status_code == 403
    async with _client("http://localhost") as client:
        assert (await client.get("/api/health")).status_code == 200


async def test_cross_site_requests_are_refused_gets_included() -> None:
    async with _client() as client:
        assert (await client.get("/api/health", headers={"sec-fetch-site": "cross-site"})).status_code == 403
        assert (await client.get("/api/health", headers={"sec-fetch-site": "same-origin"})).status_code == 200


async def test_writes_need_the_app_header() -> None:
    async with _client() as client:
        assert (await client.post("/api/settings/reset", json={})).status_code == 403


async def test_helper_routes_need_the_secret(secret) -> None:
    async with _client() as client:
        assert (await client.post("/api/stake/helper/next", json={}, headers=APP_HEADER)).status_code == 403
        wrong = {**APP_HEADER, guard.SECRET_HEADER: "nope"}
        assert (await client.post("/api/logs/helper", json={"message": "x"}, headers=wrong)).status_code == 403


async def test_heartbeat_without_the_secret_gets_only_the_self_update_answer(secret) -> None:
    async with _client() as client:
        response = await client.post("/api/stake/helper/heartbeat", json={"version": "0.1.10", "host": "stake.com"},
                                     headers={**APP_HEADER, "sec-fetch-site": "cross-site"})
    assert response.status_code == 200
    body = response.json()
    assert body["execution_enabled"] is False and body["learn_mode"] is False
    assert body["bet_list_request"] is None and body["price_requests"] == [] and body["result_requests"] == []
    assert "latest_version" in body


async def test_the_token_route_is_gone(secret) -> None:
    async with _client() as client:
        response = await client.get("/api/stake/helper/token", headers={guard.SECRET_HEADER: secret})
    assert response.status_code in (404, 405)
    assert not (ROOT / "backend" / "execution" / "stake_client.py").exists()


def test_helper_secret_is_made_once_and_kept(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(guard, "secret_file", lambda: tmp_path / "helper_secret.json")
    first = guard.helper_secret()
    assert len(first) >= 32 and guard.helper_secret() == first
    assert json.loads((tmp_path / "helper_secret.json").read_text())["secret"] == first


def test_helper_secret_file_is_never_committed() -> None:
    assert "extension/helper_secret.json" in (ROOT / ".gitignore").read_text(encoding="utf-8")


# ----------------------------------------------------------------------------- S3: settings and files

def test_paths_links_and_security_keys_are_read_only() -> None:
    defaults = {"startup": {"api_port": 8000}, "app": {"allowed_hosts": ["127.0.0.1"], "day_timezone": "x"},
                "logs": {"spool_file": "data/a", "redact_patterns": ["x"]},
                "collector": {"providers": {"x": {"base_url": "https://a", "min_interval_seconds": 3.0}}},
                "news": {"rss": [{"name": "a", "url": "https://feed"}]},
                "stake": {"bet_operation": "A", "cashout_operation": "B"}}
    locked = set(routes_settings.read_only_keys(defaults))
    assert {"startup", "app.allowed_hosts", "logs.spool_file", "logs.redact_patterns",
            "collector.providers.x.base_url", "news.rss", "stake.bet_operation",
            "stake.cashout_operation"} <= locked
    assert "app.day_timezone" not in locked and "collector.providers.x.min_interval_seconds" not in locked
    with pytest.raises(HTTPException):
        routes_settings._check({"logs": {"spool_file": "C:/elsewhere"}}, defaults)
    routes_settings._check({"app": {"day_timezone": "UTC"}}, defaults)


def test_a_pattern_setting_must_compile() -> None:
    defaults = {"logs": {"noise_pattern": "a"}}
    with pytest.raises(HTTPException):
        routes_settings._check({"logs": {"noise_pattern": "("}}, defaults)
    routes_settings._check({"logs": {"noise_pattern": "b+"}}, defaults)


def test_data_files_stay_inside_data(settings_override) -> None:
    from backend.core.settings import data_file

    settings_override({"logs": {"spool_file": "data/logs/spool.jsonl"}})
    assert data_file("logs.spool_file").is_relative_to((ROOT / "data").resolve())
    settings_override({"logs": {"spool_file": "../outside.jsonl"}})
    with pytest.raises(ValueError):
        data_file("logs.spool_file")


# ----------------------------------------------------------------------------- S4: the helper's gate

def test_allowed_operations_match_the_pinned_bet_request() -> None:
    allowed = json.loads((ROOT / "extension" / "allowed_operations.json").read_text(encoding="utf-8"))
    assert allowed["bet_mutations"] == [cfg("stake.bet_operation")]


def test_cash_out_uses_only_the_pinned_mutation() -> None:
    from backend.execution.stake_requests import is_cashout_mutation

    assert is_cashout_mutation(cfg("stake.cashout_operation"), "mutation")
    assert not is_cashout_mutation("CasinoCashoutAll", "mutation")
    assert not is_cashout_mutation(cfg("stake.cashout_operation"), "query")


_GATE = r"""
const fs = require('fs'), vm = require('vm');
const files = { 'allowed_operations.json': JSON.parse(fs.readFileSync(process.argv[2] + '/allowed_operations.json')) };
const context = {
  chrome: { runtime: { getURL: (n) => n, onMessage: { addListener() {} }, onInstalled: { addListener() {} },
            onStartup: { addListener() {} } }, alarms: { create() {}, onAlarm: { addListener() {} } },
            storage: { local: { get: async () => ({}), set: async () => {} } }, tabs: { query: async () => [] } },
  fetch: async (n) => ({ ok: true, status: 200, json: async () => files[n] }),
  AbortSignal, console, setTimeout, clearTimeout, setInterval, URL,
};
vm.createContext(context);
vm.runInContext(fs.readFileSync(process.argv[2] + '/background.js', 'utf8'), context);
(async () => {
  const r = (q, name) => ({ query: q, operationName: name });
  const out = [
    context.readOnly(r('query Bets { a }')),
    context.readOnly(r('mutation X { a }')),
    context.readOnly(r('query A { a } mutation B { b }')),
    await context.allowedBet(r('mutation BetSlipFooter_SportBet($a: Int) { b }', 'BetSlipFooter_SportBet')),
    await context.allowedBet(r('mutation Withdraw { b }', 'Withdraw')),
    await context.allowedBet(r('mutation BetSlipFooter_SportBet { b } mutation W { c }', 'BetSlipFooter_SportBet')),
  ];
  console.log(JSON.stringify(out));
})();
"""


def test_the_helper_sends_only_read_only_queries_and_the_bet_request(tmp_path) -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    script = tmp_path / "gate.js"
    script.write_text(_GATE, encoding="utf-8")
    result = subprocess.run([node, str(script), str(ROOT / "extension")], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.strip().splitlines()[-1]) == [True, False, False, True, False, False]


def test_the_popup_builds_no_html_from_text() -> None:
    assert "innerHTML" not in (ROOT / "extension" / "popup.js").read_text(encoding="utf-8")


def test_the_stake_tab_never_reads_a_token_from_the_app() -> None:
    content = (ROOT / "extension" / "content.js").read_text(encoding="utf-8")
    background = (ROOT / "extension" / "background.js").read_text(encoding="utf-8")
    assert "helper/token" not in content and "helper/token" not in background


# ----------------------------------------------------------------------------- S5: GETs never write

async def test_dead_runs_show_failed_on_a_get_and_are_saved_by_the_loop(db_session, monkeypatch) -> None:
    from backend.core import runs
    from backend.database.models import ScrapeRun

    monkeypatch.setattr(runs, "pid_alive", lambda pid, started_at=None: False)
    run = ScrapeRun(spider="espn_matches", args={}, status="running", pid=999999, stats={},
                    started_at=datetime.now(UTC))
    db_session.add(run)
    await db_session.flush()
    await runs.show_dead([run])
    assert run.status == "failed" and run.message == runs.DEAD_MESSAGES["scrape_runs"]
    await db_session.refresh(run)  # nothing was saved
    assert run.status == "running"
    assert await runs.reap_dead_runs(db_session) == 1
    assert run.status == "failed"


async def test_listing_strategies_makes_no_starters(db_session, monkeypatch) -> None:
    from backend.api import routes_strategies
    from backend.database.models import Strategy

    monkeypatch.setattr(routes_strategies, "AsyncSessionFactory", _Factory(db_session))
    before = (await db_session.execute(select(func.count()).select_from(Strategy))).scalar_one()
    async with _client() as client:
        assert (await client.get("/api/strategies")).status_code == 200
    assert (await db_session.execute(select(func.count()).select_from(Strategy))).scalar_one() == before


def test_no_get_handler_commits() -> None:
    for name in ("routes_training", "routes_patterns", "routes_scraper"):
        source = (ROOT / "backend" / "api" / f"{name}.py").read_text(encoding="utf-8")
        assert "_mark_dead" not in source


# ----------------------------------------------------------------------------- S6: packages and restarts

def test_start_installs_from_the_hashed_lock_file() -> None:
    start = (ROOT / "start.ps1").read_text(encoding="utf-8")
    assert "--require-hashes -r" in start and "requirements.lock" in start
    lock = (ROOT / "requirements.lock").read_text(encoding="utf-8")
    assert "--hash=sha256:" in lock
    assert "Users" not in lock and "AppData" not in lock  # no local paths in the committed file


def test_servers_restart_with_backoff_and_the_api_can_roll_back() -> None:
    start = (ROOT / "start.ps1").read_text(encoding="utf-8")
    keep = (ROOT / "scripts" / "keep_running.ps1").read_text(encoding="utf-8")
    assert "keep_running.ps1" in start and "'The API' -rollback" in start and "good_commit" in start
    assert "bad_commit" in start and "merge --ff-only --quiet FETCH_HEAD" in start
    assert "[Math]::Pow(2" in keep and "reset --hard" in keep and "status --porcelain" in keep
    for key in ("restart_after_seconds", "restart_max_seconds", "quick_crash_seconds", "rollback_after_crashes"):
        assert cfg(f"startup.{key}") > 0


# ----------------------------------------------------------------------------- S7: smaller items

@pytest.mark.parametrize(("name", "secret_like"), [
    ("accessToken", True), ("x-access-token", True), ("api_key", True), ("apiKey", True), ("tfaEnabled", True),
    ("otp", True), ("pin", True), ("code", True), ("qrCodeUrl", True), ("twoFactorCode", True), ("secret", True),
    ("vipInfo", False), ("pinned", False), ("countryCode", False), ("bonusCodeId", False), ("id", False),
    ("currency", False), ("amount", False), ("fixtureId", False),
])
def test_the_secret_filter(name: str, secret_like: bool) -> None:
    from backend.api.routes_stake import secret_name

    assert secret_name(name) is secret_like


def test_scrub_drops_nested_secrets() -> None:
    from backend.api.routes_stake import _scrub

    data = {"user": {"id": "u1", "tfaSecret": "x", "otp": "1", "balances": [{"currency": "inr", "pin": 4}]}}
    assert _scrub(data) == {"user": {"id": "u1", "balances": [{"currency": "inr"}]}}


def test_the_thesportsdb_key_is_added_only_when_sent(monkeypatch) -> None:
    from backend.collector import providers
    from backend.collector.engine import request_url

    monkeypatch.setenv("THESPORTSDB_API_KEY", "paid-key")
    tasks = providers._thesportsdb_tasks()
    assert tasks and all("paid-key" not in t.endpoint and t.endpoint == "lookup_all_teams.php" for t in tasks)
    provider = providers.PROVIDERS["thesportsdb"]
    assert request_url(provider, tasks[0].endpoint).endswith("/paid-key/lookup_all_teams.php")
    assert request_url(providers.PROVIDERS["openligadb"], "getmatchdata/bl1/2026").endswith("/getmatchdata/bl1/2026")


def test_the_legacy_adapter_refuses_odds_endpoints() -> None:
    from backend.integrations.api_football import ApiFootballAdapter
    from backend.integrations.base import ProviderCapability

    source = (ROOT / "backend" / "integrations" / "api_football.py").read_text(encoding="utf-8")
    assert "check_endpoint(context.endpoint, self.name)" in source
    assert ProviderCapability.ODDS not in ApiFootballAdapter.capabilities.fget(None)


async def test_query_parameters_are_checked(db_session, monkeypatch, settings_override) -> None:
    from backend.api import routes_logs

    monkeypatch.setattr(routes_logs, "AsyncSessionFactory", _Factory(db_session))
    settings_override({"app": {"max_rows": 50, "max_log_lines": 100, "max_days": 30}})
    async with _client() as client:
        assert (await client.get("/api/logs", params={"since": "99999999999999d"})).status_code == 400
        too_long = "a" * (cfg("logs.max_search_chars") + 1)
        assert (await client.get("/api/logs", params={"q": too_long})).status_code == 422
        assert (await client.get("/api/logs", params={"q": "(?P<n>a)", "regex": True})).status_code == 400
        assert (await client.get("/api/matches", params={"league": "ENG1", "season": 2025,
                                                              "offset": -1})).status_code == 422
        assert (await client.get("/api/scraper/items", params={"limit": -5})).status_code == 422
        assert (await client.get("/api/training/runs", params={"limit": 51})).status_code == 422
        assert (await client.get("/api/training/runs/1/log", params={"tail": 101})).status_code == 422
        assert (await client.get("/api/news/teams", params={"days": 31})).status_code == 422
        assert (await client.get("/api/news/sources", params={"days": 0})).status_code == 422


def test_player_search_is_plain_text() -> None:
    source = (ROOT / "backend" / "api" / "routes_players.py").read_text(encoding="utf-8")
    assert 'str.contains(q, case=False, na=False, regex=False)' in source
