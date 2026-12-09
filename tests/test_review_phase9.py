"""Phase 9 of the reviews (docs/review-phases.md): the model review's findings that Part A fixed, checked against the
model review's own wording, and the tests it asked for (ML 11).

ML 11: the point-in-time test used one match a day, so same-day leakage (ML 10) couldn't show, and no test compared a
match's inputs while upcoming with its inputs once played (ML 1). Both are here, on the whole input build. ML 8: a
group whose data stops arriving makes the app retrain at once. ML 15: the odds checks cover fitting code outside
backend/models (tests/test_odds_firewall.py).
"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from backend.core.settings import cfg
from backend.models.features import FEATURE_COLUMNS, FEATURE_GROUPS, build_features

MATCHES_A_DAY = 5


def _rounds(teams: int = 10) -> list[list[tuple[int, int]]]:
    """A double round robin by the circle method: every team plays once per matchday."""
    order, rounds = list(range(teams)), []
    for r in range(teams - 1):
        pairs = [(order[k], order[teams - 1 - k]) for k in range(teams // 2)]
        rounds.append([(a, b) if r % 2 else (b, a) for a, b in pairs])
        order = [order[0], order[-1], *order[1:-1]]
    return rounds + [[(b, a) for a, b in rnd] for rnd in rounds]


def busy_league(code: str, offset: int, seasons: int = 2, seed: int = 1) -> pd.DataFrame:
    """10 teams with known strengths; each matchday is one Saturday on which all five matches are played."""
    rng = np.random.default_rng(seed)
    attack, defence = np.linspace(0.5, -0.5, 10), np.linspace(0.4, -0.4, 10)
    rows, match_id, day = [], offset + 1, pd.Timestamp("2020-08-01")
    for season in range(seasons):
        for rnd in _rounds():
            for h, a in rnd:
                rows.append({"match_id": match_id, "date": day, "league": code, "country": "Testland", "tier": 1,
                             "season": 2020 + season, "home_id": offset + h, "away_id": offset + a,
                             "status": "finished",
                             "home_goals": int(rng.poisson(np.exp(0.4 + attack[h] - defence[a]))),
                             "away_goals": int(rng.poisson(np.exp(0.15 + attack[a] - defence[h])))})
                match_id += 1
            day += pd.Timedelta(days=7)
    frame = pd.DataFrame(rows)
    for column in ("home_shots", "away_shots", "home_corners", "away_corners", "home_red", "away_red"):
        frame[column] = None
    frame["home_shots_target"] = frame["home_goals"] * 3 + 2
    frame["away_shots_target"] = frame["away_goals"] * 3 + 2
    return frame


def busy_leagues() -> pd.DataFrame:
    """Two leagues playing on the same Saturdays."""
    both = pd.concat([busy_league("ENG1", 0, seed=1), busy_league("ESP1", 100_000, seed=2)], ignore_index=True)
    return both.sort_values(["date", "match_id"]).reset_index(drop=True)


@pytest.mark.parametrize("position", ["first", "last"])
def test_no_input_sees_a_result_from_the_same_day(position: str) -> None:
    """ML 10/11: changing one result changes no input of any match that day, in the same league or another, whether
    the changed match has the day's lowest or highest id."""
    matches = busy_leagues()
    day = matches["date"].iloc[len(matches) // 2]
    league = matches[(matches["date"] == day) & (matches["league"] == "ENG1")]
    assert len(league) == MATCHES_A_DAY  # the test needs a busy day
    target = int(league["match_id"].min() if position == "first" else league["match_id"].max())
    base = build_features(matches).set_index("match_id")
    changed = matches.copy()
    changed.loc[changed["match_id"] == target, ["home_goals", "away_goals"]] = [7, 0]
    after = build_features(changed).set_index("match_id")
    upto = matches[matches["date"] <= day]["match_id"]
    cols = list(FEATURE_COLUMNS)
    pd.testing.assert_frame_equal(base.loc[upto, cols], after.loc[upto, cols])
    later = matches[(matches["date"] > day) & (matches["league"] == "ENG1")]["match_id"]
    assert not base.loc[later, cols].equals(after.loc[later, cols])  # the next days do see it


def test_a_match_has_the_same_inputs_upcoming_and_played() -> None:
    """ML 1/11: every input of a match is built the same way while it is still to come and once it is played.
    The last busy day of each league is turned back into 'scheduled' (no score) and compared with the played run."""
    matches = busy_leagues()
    last_day = matches.groupby("league")["date"].transform("max")
    ahead = matches.copy()
    to_come = ahead["date"] == last_day
    ahead.loc[to_come, ["status", "home_goals", "away_goals"]] = ["scheduled", None, None]
    played = build_features(matches).set_index("match_id")
    upcoming = build_features(ahead).set_index("match_id")
    ids = matches.loc[to_come, "match_id"]
    assert len(ids) == 2 * MATCHES_A_DAY
    cols = list(FEATURE_COLUMNS)
    pd.testing.assert_frame_equal(played.loc[ids, cols], upcoming.loc[ids, cols])


def test_a_match_has_the_same_player_inputs_upcoming_and_played() -> None:
    """ML 1/11 for the lineup inputs through the whole build: only the report-only real-XI group may differ."""
    from tests.test_players import league_with_a_star

    matches, lineups, goals = league_with_a_star()
    matches = matches.assign(league="ENG1", country="England", tier=1,
                             season=matches["date"].dt.year)
    for column in ("home_shots", "away_shots", "home_shots_target", "away_shots_target",
                   "home_corners", "away_corners", "home_red", "away_red"):
        matches[column] = None
    last = int(matches["match_id"].max())
    ahead = matches.copy()
    ahead.loc[ahead["match_id"] == last, ["status", "home_goals", "away_goals"]] = ["scheduled", None, None]
    played = build_features(matches, lineups, goals).set_index("match_id")
    upcoming = build_features(ahead, lineups[lineups["match_id"] != last],
                              goals[goals["match_id"] != last]).set_index("match_id")
    real_xi = set(FEATURE_GROUPS["players_lineup"])
    cols = [c for c in FEATURE_COLUMNS if c not in real_xi]
    assert set(FEATURE_GROUPS["players"]) <= set(cols)
    assert played.loc[last, list(FEATURE_GROUPS["players"])].notna().any()  # the check isn't comparing blanks
    pd.testing.assert_series_equal(played.loc[last, cols], upcoming.loc[last, cols], check_names=False)
    assert cfg("training.feature_groups.players_lineup.report_only")


# ----------------------------------------------------------------------------- ML 8: retrain when data stops

def _results(group: str, coverage: float = 0.99, kept: bool = True) -> dict:
    return {"feature_selection": {"groups": {group: {"kept": kept, "coverage": coverage}}}}


def _upcoming(group: str, filled: int, total: int) -> pd.DataFrame:
    columns = list(FEATURE_GROUPS[group])
    frame = pd.DataFrame(np.nan, index=range(total), columns=columns)
    frame.iloc[:filled, 0] = 1.0
    return frame


def test_a_kept_group_that_stops_arriving_is_found() -> None:
    from backend.training import stopped_groups

    total = cfg("training.retrain_on_stop_min_upcoming") * 2
    ratio = cfg("training.auto_select_min_live_ratio")
    below = int(total * 0.99 * ratio) - 1
    assert stopped_groups(_results("af_stats"), _upcoming("af_stats", below, total)) == ["af_stats"]
    assert stopped_groups(_results("af_stats"), _upcoming("af_stats", total, total)) == []
    # A group the live models don't use, too few upcoming matches, or no saved inputs say nothing.
    assert stopped_groups(_results("af_stats", kept=False), _upcoming("af_stats", 0, total)) == []
    few = cfg("training.retrain_on_stop_min_upcoming") - 1
    assert stopped_groups(_results("af_stats"), _upcoming("af_stats", 0, few)) == []
    assert stopped_groups(_results("af_stats"), None) == []


async def test_the_loop_retrains_when_a_group_stops(monkeypatch) -> None:
    from datetime import UTC, datetime

    from backend import automation, training

    last = SimpleNamespace(id=11, status="finished", finished_at=datetime.now(UTC), created_at=datetime.now(UTC),
                           results=_results("coach"))
    started = []

    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def execute(self, *args, **kwargs):
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [last]))

    async def nothing(*args, **kwargs):
        return 0

    async def no_backfill(since):
        return None

    monkeypatch.setattr(automation, "AsyncSessionFactory", lambda: _Session())
    monkeypatch.setattr(automation, "fail_dead_training_runs", nothing)
    monkeypatch.setattr(automation, "finished_since", nothing)
    monkeypatch.setattr(automation, "backfill_finished_since", no_backfill)
    monkeypatch.setattr(automation, "retry_wait", lambda runs, days: None)
    monkeypatch.setattr(training, "create_run", lambda models: 12)
    monkeypatch.setattr(training, "launch", lambda run_id: started.append(run_id))
    monkeypatch.setattr("backend.api.routes_analysis.live_features",
                        lambda: _upcoming("coach", 0, cfg("training.retrain_on_stop_min_upcoming") * 2))
    report = await automation.retrain_cycle()
    assert started == [12]
    assert "coach stopped arriving" in report["retrain"]

    monkeypatch.setattr("backend.api.routes_analysis.live_features",
                        lambda: _upcoming("coach", 40, 40))
    started.clear()
    report = await automation.retrain_cycle()
    assert started == [] and report["retrain"].startswith("next after")
