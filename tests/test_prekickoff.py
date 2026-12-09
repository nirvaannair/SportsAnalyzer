"""Pre-kickoff inputs (backend/models/prekickoff.py): squad strength, squad changes and last season's quality.

Each group is point in time: a later transfer, squad list or season total never changes an earlier match's inputs,
and a match's inputs are the same while it is upcoming and after it is played."""

import ast
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from backend.core.settings import cfg
from backend.models.prekickoff import (
    PREKICKOFF_GROUPS,
    SQUAD_CHANGE_FEATURES,
    SQUAD_STRENGTH_FEATURES,
    TEAM_QUALITY_FEATURES,
    XG_KEY,
    prekickoff_features,
)

ROOT = Path(__file__).resolve().parents[1]


def _matches() -> pd.DataFrame:
    """ENG1 (teams 1-4) and ENG2 (teams 5-6). Season 2020 finished on 2021-05-20; 2021 starts in August.
    Team 5 is promoted for 2021 (plays ENG1), team 4 relegated (plays ENG2)."""
    rows = []
    mid = 1
    for day, home, away, league, tier in (
            ("2020-09-12", 1, 2, "ENG1", 1), ("2020-09-12", 3, 4, "ENG1", 1), ("2021-05-20", 2, 1, "ENG1", 1),
            ("2021-05-20", 4, 3, "ENG1", 1), ("2020-09-12", 5, 6, "ENG2", 2), ("2021-05-08", 6, 5, "ENG2", 2)):
        rows.append((mid, day, 2020, league, tier, home, away, 1, 0, "finished"))
        mid += 1
    for day, home, away, league, tier in (
            ("2021-08-20", 1, 3, "ENG1", 1), ("2021-08-20", 5, 2, "ENG1", 1), ("2021-09-10", 1, 5, "ENG1", 1),
            ("2021-09-10", 4, 6, "ENG2", 2), ("2021-10-02", 2, 1, "ENG1", 1)):
        rows.append((mid, day, 2021, league, tier, home, away, 2, 1, "finished"))
        mid += 1
    frame = pd.DataFrame(rows, columns=["match_id", "date", "season", "league", "tier", "home_id", "away_id",
                                        "home_goals", "away_goals", "status"])
    frame["date"] = pd.to_datetime(frame["date"])
    return frame


def _player_seasons(season: int = 2020) -> pd.DataFrame:
    rows = []
    for team, league, tier in ((1, "ENG1", 1), (2, "ENG1", 1), (3, "ENG1", 1), (4, "ENG1", 1), (5, "ENG2", 2),
                               (6, "ENG2", 2)):
        for k in range(4):
            rows.append({"player": team * 100 + k, "team_id": team, "league": league, "tier": tier, "season": season,
                         "minutes": 3000 - 500 * k, "rating": 6.5 + team * 0.1, "goals": k, "assists": 1})
    return pd.DataFrame(rows)


def _inputs() -> dict[str, pd.DataFrame]:
    fetched = pd.Timestamp("2021-06-30")
    return {
        "player_seasons": _player_seasons(),
        "player_season_fetches": pd.DataFrame({"league": ["ENG1", "ENG2"], "season": [2020, 2020],
                                               "fetched": [fetched, fetched]}),
        # 201 (team 2's best player last season) joins team 1 on 2021-09-01
        "transfers": pd.DataFrame({"player": [201], "date": pd.to_datetime(["2021-09-01"]), "team_id": [1]}),
        "transfer_lists": pd.DataFrame({"team_id": [1, 2, 3, 4, 5, 6], "fetched": pd.Timestamp("2021-10-15")}),
        "squad_lists": pd.DataFrame(columns=["player", "team_id", "received"]),
        "standings": pd.DataFrame([
            {"league": "ENG1", "tier": 1, "country": "England", "season": 2020, "group": "", "team_id": t,
             "rank": t, "points": 10 - t, "played": 2, "goal_diff": 3 - t, "home_points": 3, "home_played": 1,
             "away_points": 7 - t, "away_played": 1, "updated": pd.Timestamp("2021-05-23")} for t in (1, 2, 3, 4)]
            + [{"league": "ENG2", "tier": 2, "country": "England", "season": 2020, "group": "", "team_id": t,
                "rank": t - 4, "points": 9 - t, "played": 2, "goal_diff": 6 - t, "home_points": 3, "home_played": 1,
                "away_points": 6 - t, "away_played": 1, "updated": pd.Timestamp("2021-05-10")} for t in (5, 6)]),
    }


def _wide(matches: pd.DataFrame, inputs: dict[str, pd.DataFrame]) -> pd.DataFrame:
    out = prekickoff_features(matches, inputs)
    return out.set_index(["match_id", "side"])


def _row(frame: pd.DataFrame, match_id: int, side: str) -> pd.Series:
    return frame.loc[(match_id, side)]


EARLY, LATER = 7, 9  # team 1 at home on 2021-08-20 and on 2021-09-10 (match ids in _matches)


def test_groups_are_registered_off_by_default_and_odds_free() -> None:
    from backend.models.features import FEATURE_COLUMNS, FEATURE_GROUPS, assert_features_odds_free

    for group, names in (("squad_strength", SQUAD_STRENGTH_FEATURES), ("squad_change", SQUAD_CHANGE_FEATURES),
                         ("team_quality", TEAM_QUALITY_FEATURES)):
        settings = cfg(f"training.feature_groups.{group}")
        assert settings["default"] is False and settings["label"] and settings["about"]
        assert set(FEATURE_GROUPS[group]) == {f"{side}_{n}" for side in ("home", "away") for n in names}
        assert set(FEATURE_GROUPS[group]) <= set(FEATURE_COLUMNS)
        assert_features_odds_free(FEATURE_GROUPS[group])
    assert set(PREKICKOFF_GROUPS) == {"squad_strength", "squad_change", "team_quality"}


def test_raw_endpoints_read_are_allow_listed_and_never_predictions() -> None:
    """The module reads squads, transfers and the players answers' fetch times, all allow-listed; never API-Football's
    predictions (stored only) or any price."""
    tree = ast.parse((ROOT / "backend/models/prekickoff.py").read_text(encoding="utf-8"))
    used = {c.value for node in ast.walk(tree) if isinstance(node, ast.Compare)
            and isinstance(node.left, ast.Attribute) and node.left.attr == "endpoint"
            for c in node.comparators if isinstance(c, ast.Constant)}
    assert used == {"players", "transfers", "players/squads"}
    assert used <= set(cfg("features.raw_input_endpoints"))
    text = (ROOT / "backend/models/prekickoff.py").read_text(encoding="utf-8")
    for word in ("predictions", "odds_quotes", "OddsQuote", "stake_outcomes"):
        assert word not in text


def test_squad_is_last_seasons_players_moved_by_transfers_up_to_the_day() -> None:
    out = _wide(_matches(), _inputs())
    early, later = _row(out, EARLY, "home"), _row(out, LATER, "home")
    assert early["sqc_in_n"] == 0 and later["sqc_in_n"] == 1  # 201 joined on 2021-09-01
    assert later["sq_rating"] > early["sq_rating"]  # a better-rated player came in
    assert early["sqc_kept_share"] == pytest.approx(1.0)
    away = _row(out, 11, "home")  # team 2 on 2021-10-02 lost 201
    assert away["sqc_out_n"] == 1 and away["sqc_kept_share"] < 1.0
    # four known players, squad of `players` places: games per place = known minutes / 90 / players
    assert early["sq_games"] == pytest.approx((3000 + 2500 + 2000 + 1500) / 90 / cfg("features.squad.players"))


def test_squad_strength_later_data_never_changes_an_earlier_match() -> None:
    matches, inputs = _matches(), _inputs()
    base = _wide(matches, inputs)
    later = dict(inputs)
    # a transfer after the early match, a squad list first seen after it, and this season's (end-of-season) totals
    later["transfers"] = pd.concat([inputs["transfers"], pd.DataFrame(
        {"player": [301], "date": pd.to_datetime(["2021-08-25"]), "team_id": [1]})], ignore_index=True)
    later["squad_lists"] = pd.DataFrame({"player": [401], "team_id": [1], "received": [pd.Timestamp("2021-08-30 10:00")]})
    later["player_seasons"] = pd.concat([inputs["player_seasons"], _player_seasons(2021).assign(rating=9.9)],
                                        ignore_index=True)
    after = _wide(matches, later)
    columns = [*SQUAD_STRENGTH_FEATURES, *SQUAD_CHANGE_FEATURES]
    pd.testing.assert_series_equal(base.loc[(EARLY, "home"), columns], after.loc[(EARLY, "home"), columns])
    assert after.loc[(LATER, "home"), "sqc_in_n"] == 3  # 201, 301 and 401 by 2021-09-10
    # season 2021's totals never reach 2021 matches
    for name in ("sq_rating", "sq_ga90"):
        assert after.loc[(LATER, "away"), name] == pytest.approx(base.loc[(LATER, "away"), name])


def test_squad_list_counts_from_the_day_after_it_was_first_seen() -> None:
    matches, inputs = _matches(), _inputs()
    inputs["squad_lists"] = pd.DataFrame({"player": [301], "team_id": [1], "received": [pd.Timestamp("2021-08-20 09:00")]})
    out = _wide(matches, inputs)
    assert _row(out, EARLY, "home")["sqc_in_n"] == 0  # seen on the match day: not yet
    assert _row(out, LATER, "home")["sqc_in_n"] == 2


def test_squad_change_window_from_settings(monkeypatch) -> None:
    from backend.core import settings as store

    real = store.cfg

    def fake(path: str):
        if path == "features.squad":
            return {**real(path), "change_window_days": 5}
        return real(path)

    monkeypatch.setattr("backend.models.prekickoff.cfg", fake)
    out = _wide(_matches(), _inputs())
    # 201 joined 2021-09-01: more than 5 days before 2021-09-10, so not a change in that window
    assert _row(out, LATER, "home")["sqc_in_n"] == 0


def test_squad_unknown_when_totals_not_final_or_transfer_list_stale() -> None:
    matches, inputs = _matches(), _inputs()
    partial = dict(inputs, player_season_fetches=inputs["player_season_fetches"].assign(
        fetched=pd.Timestamp("2021-03-01")))  # fetched mid-season: the totals aren't final
    out = _wide(matches, partial)
    assert out[[*SQUAD_STRENGTH_FEATURES, *SQUAD_CHANGE_FEATURES]].isna().all().all()
    stale = dict(inputs, transfer_lists=inputs["transfer_lists"].assign(fetched=pd.Timestamp("2021-06-01")))
    out = _wide(matches, stale)
    max_age = cfg("features.squad.transfers_max_age_days")
    assert pd.Timestamp("2021-06-01") + pd.Timedelta(days=max_age) < pd.Timestamp("2021-08-20")
    assert out[list(SQUAD_STRENGTH_FEATURES)].isna().all().all()


def test_team_quality_uses_only_final_previous_season() -> None:
    matches, inputs = _matches(), _inputs()
    base = _wide(matches, inputs)
    early = _row(base, EARLY, "home")
    assert early["tq_ppg"] == pytest.approx(9 / 2) and early["tq_gd_pg"] == pytest.approx(2 / 2)
    assert early["tq_rank_share"] == 0.0 and early["tq_venue_ppg"] == pytest.approx(3.0)
    assert _row(base, EARLY, "away")["tq_venue_ppg"] == pytest.approx((7 - 3) / 1)  # team 3's away record
    assert early["tq_division_change"] == 0
    assert _row(base, 8, "home")["tq_division_change"] == 1  # team 5 promoted
    assert _row(base, 10, "home")["tq_division_change"] == -1  # team 4 relegated
    # this season's table (later data) changes nothing
    later = dict(inputs, standings=pd.concat([inputs["standings"], inputs["standings"].assign(
        season=2021, points=99, updated=pd.Timestamp("2022-05-30"))], ignore_index=True))
    pd.testing.assert_frame_equal(base[list(TEAM_QUALITY_FEATURES)], _wide(matches, later)[list(TEAM_QUALITY_FEATURES)])
    # a table last updated before the season's last match is not final: unknown
    partial = dict(inputs, standings=inputs["standings"].assign(updated=pd.Timestamp("2021-04-01")))
    out = _wide(matches, partial)
    assert out["tq_ppg"].isna().all()


def test_team_quality_xg_from_last_season_only(monkeypatch) -> None:
    matches, inputs = _matches(), _inputs()
    # last season: the home side 1.5, the away side 0.5; this season 9.0 (must never be used)
    rows = [{"match_id": m, "team_id": t, XG_KEY: (1.5 if t == h else 0.5) if s == 2020 else 9.0} for m, s, h, a in
            matches[["match_id", "season", "home_id", "away_id"]].itertuples(index=False) for t in (h, a)]
    inputs["af_team_stats"] = pd.DataFrame(rows)
    assert _wide(matches, inputs)["tq_xg_pg"].isna().all()  # 2 matches last season: fewer than xg_min_matches
    from backend.core import settings as store

    real = store.cfg
    monkeypatch.setattr("backend.models.prekickoff.cfg",
                        lambda path: 2 if path == "features.team_quality.xg_min_matches" else real(path))
    out = _wide(matches, inputs)
    team1 = _row(out, EARLY, "home")  # team 1 last season: home 1.5 v 0.5, away 0.5 v 1.5
    assert team1["tq_xg_pg"] == pytest.approx(1.0) and team1["tq_xga_pg"] == pytest.approx(1.0)
    assert out["tq_xg_pg"].max() < 9.0


def test_inputs_are_the_same_upcoming_and_after_played() -> None:
    matches, inputs = _matches(), _inputs()
    upcoming = matches.copy()
    mask = upcoming["match_id"] == LATER
    upcoming.loc[mask, ["home_goals", "away_goals"]] = np.nan
    upcoming.loc[mask, "status"] = "scheduled"
    played = _wide(matches, inputs).loc[LATER]
    before = _wide(upcoming, inputs).loc[LATER]
    pd.testing.assert_frame_equal(played, before)


def test_build_features_carries_the_groups() -> None:
    from backend.models.features import FEATURE_GROUPS, build_features
    from tests.test_ml import two_leagues

    matches = two_leagues(2)
    feats = build_features(matches, extra_inputs={"player_seasons": pd.DataFrame(
        columns=["player", "team_id", "league", "tier", "season", "minutes", "rating", "goals", "assists"])})
    for group in PREKICKOFF_GROUPS:
        assert set(FEATURE_GROUPS[group]) <= set(feats.columns)
