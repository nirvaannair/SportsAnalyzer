"""football-data.org match lists (final scores, European matches as model inputs) and the Live analysis page."""

import numpy as np
import pandas as pd

from backend.collector import providers
from backend.collector.fdorg_matches import parse_matches
from backend.core.settings import cfg
from backend.models.features import (
    EUROPE_FEATURES,
    FEATURE_COLUMNS,
    FEATURE_GROUPS,
    _europe_features,
    build_features,
)
from tests.test_models import synthetic_league

PAYLOAD = {"matches": [{
    "id": 1, "utcDate": "2026-09-08T16:45:00Z", "status": "FINISHED", "stage": "LEAGUE_STAGE",
    "odds": {"msg": "Activate Odds-Package in User-Panel to retrieve odds."},
    "score": {"duration": "REGULAR", "fullTime": {"home": 2, "away": 3}},
    "homeTeam": {"id": 851, "name": "Club Brugge KV", "shortName": "Club Brugge"},
    "awayTeam": {"id": 58, "name": "Aston Villa FC", "shortName": "Aston Villa"},
}, {"id": 2, "utcDate": "not a date"}]}


def test_parse_matches_reads_scores_and_never_odds() -> None:
    rows = parse_matches(PAYLOAD)
    assert len(rows) == 1  # the unreadable date is skipped
    row = rows[0]
    assert (row["home_goals"], row["away_goals"], row["status"]) == (2, 3, "FINISHED")
    assert row["home"]["id"] == 851 and "Aston Villa" in row["away"]["names"]
    assert not any("odd" in key for key in row)
    assert parse_matches(None) == [] and parse_matches({"matches": None}) == []


def _europe(rows):
    return pd.DataFrame(rows, columns=["team_id", "date", "competition", "status", "gf", "ga"])


def test_europe_features_are_point_in_time_and_capped() -> None:
    cap, window = cfg("features.europe.days_cap"), cfg("features.europe.recent_days")
    matches = pd.DataFrame({
        "match_id": [1, 2, 3],
        "date": pd.to_datetime(["2026-09-13", "2026-09-27", "2025-01-01"]),
        "home_id": [10, 10, 10], "away_id": [20, 20, 20],
    })
    europe = _europe([
        (10, pd.Timestamp("2026-09-10"), "CL", "finished", 2.0, 0.0),   # 3 days before match 1
        (10, pd.Timestamp("2026-09-16"), "CL", "finished", 1.0, 1.0),   # 3 days after match 1
        (10, pd.Timestamp("2026-10-30"), "CL", "scheduled", None, None),
        (30, pd.Timestamp("2026-09-01"), "CL", "finished", 0.0, 1.0),
    ])
    out = _europe_features(matches, europe).set_index("match_id")
    m1 = out.loc[1]
    assert m1["home_eu_days_since"] == 3 and m1["home_eu_days_until"] == 3
    assert m1["home_eu_n_recent"] == 1  # the game on match day + 3 is not counted yet
    assert m1["home_eu_pts_recent"] == 3 and m1["home_eu_gd_recent"] == 2
    # Team 20 never plays in Europe: inside the covered period that is "none near", not unknown.
    assert m1["away_eu_days_since"] == cap and m1["away_eu_days_until"] == cap and m1["away_eu_n_recent"] == 0
    assert np.isnan(m1["away_eu_pts_recent"])
    m2 = out.loc[2]
    assert m2["home_eu_pts_recent"] == 2  # (3 + 1) / 2, both games now in the past
    assert m2["home_eu_days_until"] == min(33, cap) and m2["home_eu_n_recent"] == (2 if window >= 17 else 1)
    # Before the European data starts: unknown.
    assert out.loc[3, ["home_eu_days_since", "away_eu_n_recent"]].isna().all()


def test_europe_group_is_switchable_and_reaches_build_features() -> None:
    assert set(FEATURE_GROUPS["europe"]) == {f"{s}_{f}" for s in ("home", "away") for f in EUROPE_FEATURES}
    assert set(FEATURE_GROUPS["europe"]) <= set(FEATURE_COLUMNS)
    assert "europe" in cfg("training.feature_groups")
    matches = synthetic_league(1)
    team = int(matches["home_id"].iloc[0])
    europe = _europe([(team, matches["date"].iloc[5] - pd.Timedelta(days=2), "CL", "finished", 1.0, 0.0),
                      (team, matches["date"].iloc[-1], "CL", "scheduled", None, None)])
    with_eu = build_features(matches, europe=europe)
    without = build_features(matches)
    assert with_eu[list(FEATURE_GROUPS["europe"])].notna().any().any()
    assert without[list(FEATURE_GROUPS["europe"])].isna().all().all()


def test_current_season_match_lists_refresh_often(monkeypatch) -> None:
    monkeypatch.setattr(providers, "_season_start", lambda today=None: 2026)
    tasks = providers._football_data_tasks()
    current = [t for t in tasks if t.endpoint.endswith("/matches") and t.params["season"] == 2026]
    older = [t for t in tasks if t.endpoint.endswith("/matches") and t.params["season"] < 2026]
    assert current and all(t.kind == "current_matches" for t in current)
    assert older and all(t.kind == "matches" for t in older)
    refresh = cfg("collector.providers.football_data_org.refresh_days")
    assert refresh["current_matches"] < 1 and "matches" not in refresh  # finished seasons are never re-fetched


def test_data_sources_card_uses_the_collectors_provider_names() -> None:
    names = {s["name"] for s in cfg("app.data_sources")}
    collector = set(cfg("collector.providers"))
    assert {"football_data_org", "openligadb"} <= names  # stored under these names in the raw store
    assert "football_data" not in names
    assert collector <= names | {"api_football", "thesportsdb"}


def test_live_page_describes_inputs_in_plain_words() -> None:
    from backend.api.routes_live import describe

    assert describe("home_gf_l5") == {"side": "home", "base": "gf_l5", "label": "goals scored per game, last 5",
                                      "kind": "Recent form"}
    assert describe("away_venue_pts_l5")["kind"] == "Home / away form"
    assert describe("home_eu_days_until")["kind"] == "European games"
    assert describe("elo_diff")["side"] is None and describe("elo_diff")["kind"] == "Team strength"
    assert describe("away_ts_af_expected_goals_against")["label"].startswith("xG")
    assert describe("home_news_out_impact")["kind"] == "News"
    # Every model input gets a label and a kind.
    for feature in FEATURE_COLUMNS:
        d = describe(feature)
        assert d["label"] and d["kind"]


def test_settings_for_the_live_page_exist() -> None:
    for key in ("lookahead_days", "max_matches", "top_inputs", "news_days", "refresh_seconds", "stage_seconds"):
        assert cfg(f"live.{key}") is not None
