"""What's at stake (backend/models/stakes.py): each side's league table before the match and whether it still has
anything to play for. Point in time: a match never sees its own day's results, and its inputs are the same while it
is upcoming and after it is played."""

import numpy as np
import pandas as pd

from backend.core.settings import cfg
from backend.models.features import FEATURE_COLUMNS, FEATURE_GROUPS, assert_features_odds_free
from backend.models.stakes import STAKES_COLUMNS, stakes_features, table_lines

# A four-team double round robin: team 1 wins every game, the others draw with each other. ENG1's lines on four teams
# leave only the title line (between places 1 and 2).
ROUNDS = (((1, 2), (3, 4)), ((1, 3), (2, 4)), ((1, 4), (2, 3)), ((2, 1), (4, 3)), ((3, 1), (4, 2)), ((4, 1), (3, 2)))


def _league(league: str = "ENG1", last_round_played: bool = True, last_round_score: tuple[int, int] = (0, 0)
            ) -> pd.DataFrame:
    rows, mid = [], 1
    for r, games in enumerate(ROUNDS):
        day = pd.Timestamp("2021-03-01") + pd.Timedelta(days=7 * r)
        last = r == len(ROUNDS) - 1
        for home, away in games:
            if last:
                hg, ag = last_round_score
            else:
                hg, ag = (1, 0) if home == 1 else (0, 1) if away == 1 else (1, 1)
            played = last_round_played or not last
            rows.append({"match_id": mid, "date": day, "league": league, "season": 2020, "home_id": home,
                         "away_id": away, "status": "finished" if played else "scheduled",
                         "home_goals": hg if played else np.nan, "away_goals": ag if played else np.nan})
            mid += 1
    return pd.DataFrame(rows)


def test_lines_count_from_the_bottom_and_stay_inside_the_table() -> None:
    assert table_lines([1, 4, 6, -3], 20) == [1, 4, 6, 17]
    assert table_lines([1, 4, 6, -3, -2], 18) == [1, 4, 6, 15, 16]
    assert table_lines([1, 4, 6, -3], 4) == [1]  # 4 and 6 are outside a four-team table, -3 is place 1


def test_everyone_plays_for_something_on_the_first_day() -> None:
    first = stakes_features(_league()).iloc[:2]
    assert (first[["home_stk_left", "away_stk_left"]] == 1.0).all().all()
    assert (first[["home_stk_open", "away_stk_open"]] == 1.0).all().all()
    assert (first["stk_motivation"] == 0).all() and (first["stk_both_dead"] == 0).all()


def test_a_decided_title_race_is_a_dead_rubber() -> None:
    feats = stakes_features(_league()).set_index("match_id")
    last = feats.loc[[11, 12]]  # round 6: team 1 has 15 points, nobody else more than 4, one game left each
    assert np.allclose(last[["home_stk_left", "away_stk_left"]], 1 / 6)
    assert (last[["home_stk_open", "away_stk_open"]] == 0).all().all()
    assert (last["stk_both_dead"] == 1).all() and (last["stk_motivation"] == 0).all()
    cap = cfg("features.stakes.cap")
    leader = feats.loc[11]  # team 4 (second, 4 points) hosts team 1: 11 points behind with 3 to play for
    assert leader["away_stk_up"] == cap and leader["away_stk_down"] == cap
    assert leader["home_stk_up"] == cap


def test_shares_of_the_points_still_to_play() -> None:
    feats = stakes_features(_league()).set_index("match_id")
    # Round 2 (after round 1: team 1 3 points, teams 3 and 4 one each, team 2 none). Team 2 is fourth, 3 points
    # behind the leader with 5 games (15 points) left.
    r2 = feats.loc[4]  # team 2 hosts team 4
    assert np.isclose(r2["home_stk_up"], 3 / 15) and r2["home_stk_open"] == 1
    assert np.isclose(r2["home_stk_left"], 5 / 6)


def test_point_in_time_and_the_same_upcoming_or_played() -> None:
    played = stakes_features(_league(last_round_score=(5, 0))).set_index("match_id")
    other = stakes_features(_league(last_round_score=(0, 5))).set_index("match_id")
    upcoming = stakes_features(_league(last_round_played=False)).set_index("match_id")
    pd.testing.assert_frame_equal(played, other)  # the match's own result never reaches its inputs
    pd.testing.assert_frame_equal(played, upcoming)


def test_a_league_without_lines_is_blank() -> None:
    assert stakes_features(_league("XYZ1"))[list(STAKES_COLUMNS)].isna().all().all()


def test_a_switchable_odds_free_input_group() -> None:
    assert set(FEATURE_GROUPS["stakes"]) == set(STAKES_COLUMNS)
    assert set(STAKES_COLUMNS) <= set(FEATURE_COLUMNS)
    assert_features_odds_free(STAKES_COLUMNS)
    group = cfg("training.feature_groups.stakes")
    assert group["default"] is False and group["label"]
    assert set(cfg("features.stakes.lines")) == {lg["code"] for lg in cfg("leagues")}


def test_the_pattern_finder_can_cut_on_it() -> None:
    columns = {f["column"] for f in cfg("patterns.facets")}
    assert {"stk_motivation", "stk_both_dead"} <= columns


def test_live_analysis_names_the_inputs() -> None:
    from backend.api.routes_live import describe

    for column in STAKES_COLUMNS:
        assert describe(column)["kind"] == "What's at stake"
    assert describe("away_stk_open")["side"] == "away"
