"""Bzzoiro Sports Data: what is requested (raw data only), how answers are read, and the bz_stats / bz_xg inputs."""

from datetime import date

import httpx
import numpy as np
import pandas as pd

from backend.collector import bzzoiro
from backend.collector.engine import _remaining, classify
from backend.collector.providers import PROVIDERS, check_endpoint
from backend.core.settings import cfg
from backend.models.extra_inputs import EXTRA_GROUPS, _bz_form_features

FORBIDDEN = ("odds", "predict", "polymarket", "metadata", "lineups", "rating", "projection", "bestxi", "mcp")


def test_provider_asks_only_for_seasons_matches_and_stats_never_model_outputs() -> None:
    provider = PROVIDERS[bzzoiro.PROVIDER]
    tasks = provider.planner()
    assert {t.endpoint for t in tasks} == {bzzoiro.seasons_endpoint(i) for i in bzzoiro.leagues()}
    assert len(bzzoiro.leagues()) == len(cfg("leagues"))  # every league we bet on
    paths = [*(t.endpoint for t in tasks), bzzoiro.EVENTS_ENDPOINT, bzzoiro.stats_endpoint(1)]
    for path in paths:
        check_endpoint(path, bzzoiro.PROVIDER)
        assert not any(word in path.lower() for word in FORBIDDEN), path


def test_key_is_sent_as_token_header_never_in_params(monkeypatch) -> None:
    monkeypatch.setenv("BZZOIRO_API_KEY", "abc123")
    assert PROVIDERS[bzzoiro.PROVIDER].headers() == {"Authorization": "Token abc123"}


def test_seasons_answer_queues_every_page_of_each_season_from_first_season() -> None:
    first = cfg("collector.providers.bzzoiro.first_season")
    size = cfg("collector.providers.bzzoiro.events.page_size")
    payload = {"league_id": 1, "seasons": [
        {"id": 10, "name": "26/27", "year": first + 3, "is_current": True, "stages": [{"matches": 2 * size}]},
        {"id": 9, "name": "25/26", "year": first + 2, "is_current": False, "stages": [{"matches": size - 1}]},
        {"id": 1, "name": "old", "year": first - 1, "is_current": False, "stages": [{"matches": 380}]},
    ]}
    rows = bzzoiro.event_pages(payload, 1)
    current = [r for r in rows if r["params"]["season_id"] == 10]
    assert [r["params"]["offset"] for r in current] == [0, size, 2 * size]
    assert {r["kind"] for r in current} == {"current_events"}
    last = [r for r in rows if r["params"]["season_id"] == 9]
    assert [r["params"]["offset"] for r in last] == [0, size] and last[0]["kind"] == "events"
    assert not [r for r in rows if r["params"]["season_id"] == 1]  # before our history: never asked for
    assert all(r["params"]["status"] == "finished" for r in rows)
    assert max(r["priority"] for r in current) < min(r["priority"] for r in last)  # newest season first


def test_stats_keep_measured_figures_and_drop_estimated_xg() -> None:
    payload = {"xg_estimated": False, "stats": {
        "home": {"total_shots": 12, "ball_possession": 40, "crosses": {"value": 5, "total": 16, "pct": 31},
                 "xg": {"actual": 0.81, "estimated": False}, "expected_goals": 0.8, "red_cards": None},
        "away": {"total_shots": 20, "xg": {"actual": 2.1, "estimated": True}}}}
    parsed = bzzoiro.parse_stats(payload)
    assert parsed["home"]["bz_total_shots"] == 12 and parsed["home"]["bz_crosses_total"] == 16
    assert parsed["home"]["bz_crosses"] == 5 and parsed["home"]["bz_crosses_pct"] == 31
    assert parsed["home"]["bz_xg"] == 0.81 and "bz_red_cards" not in parsed["home"]
    assert "bz_xg" not in parsed["away"]  # its own estimate: never used
    estimated = bzzoiro.parse_stats({**payload, "xg_estimated": True})
    assert not any(k in estimated["home"] for k in ("bz_xg", "bz_expected_goals"))
    assert estimated["home"]["bz_total_shots"] == 12  # the counted stats stay


def test_events_are_read_for_ids_dates_and_clubs_only() -> None:
    events = bzzoiro.parse_events({"results": [
        {"id": 5, "event_date": "2025-08-16T14:00:00+00:00", "status": "finished", "home_team_id": 1,
         "home_team": "Arsenal", "away_team_id": 2, "away_team": "Leeds", "home_score": 2, "away_score": 0,
         "head_to_head": {"home_wins": 9}, "realtime_odds": True},
        {"id": None, "event_date": "2025-08-16T14:00:00+00:00"}]})
    assert len(events) == 1 and set(events[0]) == {"id", "when", "status", "home", "away", "home_goals", "away_goals"}


def test_matches_are_linked_only_when_certain() -> None:
    day = date(2025, 8, 16)
    candidates = [(100, day, 1, 2), (101, day, 3, 4), (102, date(2025, 8, 17), 1, 5)]
    assert bzzoiro.pick_match(1, 2, day, candidates) == (100, 1, 2)
    assert bzzoiro.pick_match(1, 2, date(2025, 8, 15), candidates) == (100, 1, 2)  # kick-off in UTC, a day apart
    assert bzzoiro.pick_match(None, 4, day, candidates) == (101, 3, 4)  # the other club learnt from the match
    assert bzzoiro.pick_match(9, 2, day, candidates) is None
    assert bzzoiro.pick_match(None, None, day, candidates) is None


def test_quota_and_burst_answers_and_remaining_header() -> None:
    assert classify("bzzoiro", 429, {"code": "taster_exhausted"})[0] == "quota"
    assert classify("bzzoiro", 429, {"code": "rate_limited"})[0] == "retry"
    assert classify("bzzoiro", 401, {"code": "authentication_required"})[0] == "auth"
    headers = httpx.Headers({"RateLimit": '"football";r=7213;t=52800'})
    assert _remaining("bzzoiro", headers) == 7213


def _matches(n: int = 12) -> pd.DataFrame:
    days = pd.date_range("2024-08-10", periods=n, freq="7D")
    return pd.DataFrame({"match_id": range(1, n + 1), "date": days, "home_id": [1 if i % 2 == 0 else 2 for i in range(n)],
                         "away_id": [2 if i % 2 == 0 else 1 for i in range(n)], "home_goals": 1, "away_goals": 0})


def test_bz_groups_registered_off_and_read_only_bz_stats() -> None:
    for group in ("bz_stats", "bz_xg"):
        assert group in EXTRA_GROUPS and cfg(f"training.feature_groups.{group}.default") is False
    assert all(v.startswith(bzzoiro.STAT_PREFIX) for v in cfg("features.bz_stats.stats").values())


def test_bz_form_uses_only_earlier_matches_and_ignores_api_football_figures() -> None:
    matches = _matches()
    keys = list(cfg("features.bz_stats.stats").values())
    rows = []
    for m in matches.itertuples():
        for team in (m.home_id, m.away_id):
            rows.append({"match_id": m.match_id, "team_id": team, **{k: float(m.match_id) for k in keys},
                         "bz_xg": 1.0 if m.match_id < 6 else np.nan})
    stats = pd.DataFrame(rows)
    out = _bz_form_features(matches, stats).set_index(["match_id", "side"]).sort_index()
    col = f"bzs_{next(iter(cfg('features.bz_stats.stats')))}_for"
    assert np.isnan(out.loc[(1, "home"), col])  # nothing before the first match
    changed = stats.copy()
    changed.loc[changed["match_id"] >= 6, keys] = 999.0  # later stats never change earlier inputs
    again = _bz_form_features(matches, changed).set_index(["match_id", "side"]).sort_index()
    pd.testing.assert_series_equal(out.loc[(slice(1, 6), slice(None)), col],
                                   again.loc[(slice(1, 6), slice(None)), col])
    assert out.loc[(5, "home"), "bzx_xg_for"] == 1.0
    # only af_ figures: the Bzzoiro groups stay blank
    af_only = stats.rename(columns={k: k.replace("bz_", "af_") for k in [*keys, "bz_xg"]})
    assert _bz_form_features(matches, af_only).drop(columns=["match_id", "side"]).isna().all().all()


def test_settings_carry_league_ids_and_raw_data_promise() -> None:
    s = cfg("collector.providers.bzzoiro")
    assert s["key_env"] == "BZZOIRO_API_KEY" and s["enabled_by_default"] is True
