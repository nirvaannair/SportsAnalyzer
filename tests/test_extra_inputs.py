"""API-Football Pro inputs (player ratings, coach) and ClubElo: point in time, switchable, never odds."""

import numpy as np
import pandas as pd

from backend.collector.clubelo import history_endpoint, wanted_clubs
from backend.core.settings import cfg
from backend.models.extra_inputs import (
    EXTRA_COLUMNS,
    EXTRA_GROUPS,
    clubelo_csv,
    extra_features,
)
from backend.models.features import (
    FEATURE_COLUMNS,
    FEATURE_GROUPS,
    assert_features_odds_free,
    build_features,
)
from tests.test_models import synthetic_league


def _matches():
    return pd.DataFrame({
        "match_id": [1, 2, 3],
        "date": pd.to_datetime(["2025-01-10", "2025-01-20", "2025-01-30"]),
        "home_id": [10, 10, 10], "away_id": [20, 30, 20],
    })


def _players(rows):
    return pd.DataFrame(rows, columns=["date", "fixture", "player", "minutes", "rating", "team_id"]).assign(
        date=lambda f: pd.to_datetime(f["date"]))


def test_extra_groups_are_model_inputs_and_odds_free() -> None:
    assert set(EXTRA_COLUMNS) <= set(FEATURE_COLUMNS)
    for group in EXTRA_GROUPS:
        assert FEATURE_GROUPS[group] == EXTRA_GROUPS[group]
        assert group in cfg("training.feature_groups")
    assert_features_odds_free(EXTRA_COLUMNS)


def test_player_ratings_only_use_earlier_matches_and_missing_players() -> None:
    players = _players([
        # team 10's match on 01-10 (our match 1) and an earlier one
        ("2025-01-05", 900, 1, 90, 8.0, 10), ("2025-01-05", 900, 2, 90, 6.0, 10),
        ("2025-01-10", 901, 1, 90, 9.0, 10), ("2025-01-10", 901, 2, 45, 7.0, 10),
    ])
    missing = pd.DataFrame({"match_id": [2], "team_id": [10], "player": [1]})
    out = extra_features(_matches(), {"af_players": players, "af_missing": missing}).set_index("match_id")
    # Match 1 (01-10) only sees the 01-05 game: team rating (8*90 + 6*90) / 180 = 7.
    assert out.loc[1, "home_afp_rating_l5"] == 7.0
    # Match 2 (01-20) sees both games; its own data (none) can't leak.
    assert out.loc[2, "home_afp_rating_l5"] == np.mean([7.0, (9 * 90 + 7 * 45) / 135])
    # Player 1 is listed missing for match 2: his share of the regulars' minutes, and a lower available rating.
    assert out.loc[2, "home_afp_missing_share"] == 180 / (180 + 135)
    assert out.loc[2, "home_afp_avail_rating"] < out.loc[2, "home_afp_squad_rating"]
    assert out.loc[1, "home_afp_missing_share"] == 0
    # Team 20 has no player data: unknown, not zero.
    assert np.isnan(out.loc[1, "away_afp_squad_rating"])


def test_player_ratings_are_shrunk_toward_the_average() -> None:
    weight = cfg("features.af_players.prior_weight")
    players = _players([("2025-01-01", 1, 1, 90, 9.0, 10), ("2025-01-01", 2, 2, 90, 5.0, 20)])
    out = extra_features(_matches(), {"af_players": players}).set_index("match_id")
    prior = 7.0  # the average of all ratings
    expected = (9.0 + prior * weight) / (1 + weight)
    assert np.isclose(out.loc[1, "home_afp_squad_rating"], expected)


def test_coach_days_and_changes() -> None:
    coaches = pd.DataFrame({"team_id": [10, 10, 20], "coach": [1, 2, 3],
                            "start": pd.to_datetime(["2023-07-01", "2025-01-15", "2025-02-01"])})
    out = extra_features(_matches(), {"coaches": coaches}).set_index("match_id")
    assert out.loc[1, "home_coach_days"] == min((pd.Timestamp("2025-01-10") - pd.Timestamp("2023-07-01")).days,
                                                cfg("features.coach.days_cap"))
    assert out.loc[2, "home_coach_days"] == 5 and out.loc[2, "home_coach_changes_year"] == 1
    assert np.isnan(out.loc[1, "away_coach_days"])  # team 20's first known coach starts later
    assert np.isnan(out.loc[2, "away_coach_days"])  # team 30: no coach data


def test_clubelo_uses_the_rating_before_the_match() -> None:
    ratings = pd.DataFrame({"team_id": [10, 10, 20], "from": pd.to_datetime(["2025-01-01", "2025-01-20", "2024-12-01"]),
                            "to": pd.to_datetime(["2025-01-19", "2025-02-28", "2025-01-05"]),
                            "elo": [1800.0, 1850.0, 1700.0]})
    out = extra_features(_matches(), {"clubelo": ratings}).set_index("match_id")
    assert out.loc[1, "home_ce_elo"] == 1800  # match day 01-10, rating as of 01-09
    assert out.loc[2, "home_ce_elo"] == 1800  # 01-20 match uses 01-19, not the value from the match day
    assert np.isnan(out.loc[1, "away_ce_elo"])  # team 20's history stops on 01-05: unknown on 01-09
    assert np.isnan(out.loc[1, "ce_elo_diff"])


def test_build_features_takes_extra_inputs() -> None:
    matches = synthetic_league(1)
    team = int(matches["home_id"].iloc[0])
    coaches = pd.DataFrame({"team_id": [team], "coach": [1], "start": [matches["date"].min() - pd.Timedelta(days=30)]})
    with_extra = build_features(matches, extra_inputs={"coaches": coaches})
    without = build_features(matches)
    assert with_extra[list(FEATURE_GROUPS["coach"])].notna().any().any()
    assert without[list(EXTRA_COLUMNS)].isna().all().all()


def test_clubelo_is_off_until_its_method_is_checked() -> None:
    assert cfg("collector.providers.clubelo.verified_odds_free") is False
    assert cfg("training.feature_groups.clubelo.default") is False


def test_clubelo_csv_and_wanted_clubs() -> None:
    text = ("Rank,Club,Country,Level,Elo,From,To\n1,Man City,ENG,1,2050.5,2026-12-01,2026-12-04\n"
            "2,Real Madrid,ESP,1,2000,2026-12-01,2026-12-04\n3,Salzburg,AUT,1,1850,2026-12-01,2026-12-04\n"
            "4,Exeter,ENG,3,1300,2026-12-01,2026-12-04\n")
    snapshot = clubelo_csv(text)
    assert wanted_clubs(snapshot) == ["Man City", "Real Madrid"]  # our countries, top two divisions only
    assert history_endpoint("Man City") == "ManCity"
    assert clubelo_csv("").empty and wanted_clubs(clubelo_csv("")) == []
