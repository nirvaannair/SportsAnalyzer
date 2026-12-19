"""What's at stake: each side's league table position before the match, and whether it still has anything to play for.

Why (model check, 2026-12-19): in the walk-forward back-test (2018/19 to now, 28k matches) every model falls behind
the closing prices about twice as far in a season's last three rounds (log loss gap 0.030 against 0.013 elsewhere,
intervals apart). The prices know which games are dead rubbers; the models did not. Late in the season, when only the
away side still had something to play for, the away side won 44% of the time against the model's 32%; when neither
side had, 60% of matches went over 2.5 goals against the model's 52%. Two inputs built from this table, tested
season by season on top of the neural net, XGBoost and Dixon-Coles alike, lowered 1X2 log loss by 0.0007 overall
[0.00025, 0.0012] and by 0.006 in the late-season matches.

Built only from our own results (never odds): for every league season, the table from matches finished on EARLIER
days (a match never sees its own day's results), ranked by points, goal difference, goals scored. The places that
matter (title, Champions League, Europe, promotion, play-offs, relegation) come from settings (features.stakes.lines).

Per side (stakes group):
    stk_left   share of the side's league games still to play (this one included)
    stk_up     points needed to reach the nearest line above it, as a share of the points it can still win
               (capped at features.stakes.cap; at the cap when no line is above)
    stk_down   its cushion over the first side below the nearest line under it, as a share of the points still to
               play (capped; at the cap when no line is below)
    stk_open   1 when a line above is within reach or the one below can still be crossed (share <= features.stakes.
               reach), else 0: nothing left to play for
Per match:
    stk_motivation  home stk_open - away stk_open: +1 only the home side still plays for something, -1 only the away
    stk_both_dead   1 when neither side has anything to play for
A league without lines in settings gets blanks.
"""

from __future__ import annotations

import pandas as pd

from backend.core.settings import cfg

STAKES_SIDE_FEATURES: tuple[str, ...] = ("stk_left", "stk_up", "stk_down", "stk_open")
STAKES_MATCH_FEATURES: tuple[str, ...] = ("stk_motivation", "stk_both_dead")
STAKES_COLUMNS: tuple[str, ...] = (
    *(f"{side}_{f}" for side in ("home", "away") for f in STAKES_SIDE_FEATURES), *STAKES_MATCH_FEATURES)


def _points(scored: int, conceded: int) -> int:
    """League points for one match: 3 for a win, 1 for a draw (the rules of the game, not tunables)."""
    return 3 if scored > conceded else 1 if scored == conceded else 0


def table_lines(lines: list[int], teams: int) -> list[int]:
    """Settings lines as places (a line k sits between place k and k + 1); negative ones count from the bottom."""
    places = {k if k > 0 else teams + k for k in lines}
    return sorted(k for k in places if 0 < k < teams)


def _side(place: int, points: int, games_left: int, total_games: int, ranked_points: list[int],
          lines: list[int], cap: float, reach: float) -> tuple[float, float, float, float]:
    """(left, up, down, open) for one side. ranked_points[i] = points of the side in place i + 1."""
    available = _points(1, 0) * games_left  # the most it can still win
    above = [k for k in lines if k < place]
    below = [k for k in lines if k >= place]
    if not available:
        up = down = cap
    else:
        up = min(max(ranked_points[above[-1] - 1] - points, 0) / available, cap) if above else cap
        down = min(max(points - ranked_points[below[0]], 0) / available, cap) if below else cap
    is_open = float(min(up, down) <= reach)
    return games_left / total_games, float(up), float(down), is_open


def stakes_features(matches: pd.DataFrame) -> pd.DataFrame:
    """match_id + STAKES_COLUMNS for every match (blank in leagues without lines). Point-in-time: built from
    matches finished on earlier days of the same league season."""
    settings = cfg("features.stakes")
    all_lines: dict[str, list[int]] = {str(k): list(v) for k, v in settings["lines"].items()}
    cap, reach = float(settings["cap"]), float(settings["reach"])
    rows: dict[int, tuple[float, ...]] = {}
    frame = matches[["match_id", "date", "league", "season", "home_id", "away_id", "status", "home_goals",
                     "away_goals"]]
    for (league, _season), season_matches in frame.groupby(["league", "season"], sort=False):
        if str(league) not in all_lines:
            continue
        g = season_matches.sort_values(["date", "match_id"], kind="mergesort")
        teams = pd.unique(pd.concat([g["home_id"], g["away_id"]])).tolist()
        n = len(teams)
        if n < 2:
            continue
        lines = table_lines(all_lines[str(league)], n)
        total = 2 * (n - 1)  # a double round robin
        points = dict.fromkeys(teams, 0)
        diff = dict.fromkeys(teams, 0)
        scored = dict.fromkeys(teams, 0)
        played = dict.fromkeys(teams, 0)
        ids, homes, aways = g["match_id"].to_numpy(), g["home_id"].to_numpy(), g["away_id"].to_numpy()
        done = ((g["status"] == "finished") & g["home_goals"].notna() & g["away_goals"].notna()).to_numpy()
        hg = g["home_goals"].fillna(0).to_numpy(dtype=int)
        ag = g["away_goals"].fillna(0).to_numpy(dtype=int)
        dates = g["date"].to_numpy()
        start = 0
        while start < len(g):
            end = start
            while end < len(g) and dates[end] == dates[start]:
                end += 1
            order = sorted(teams, key=lambda t: (-points[t], -diff[t], -scored[t], t))  # last: a fixed tie order
            ranked = [points[t] for t in order]
            before = {t: _side(place, points[t], max(total - played[t], 0), total, ranked, lines, cap, reach)
                      for place, t in enumerate(order, start=1)}
            for i in range(start, end):
                home, away = before[homes[i]], before[aways[i]]
                rows[int(ids[i])] = (*home, *away, home[3] - away[3], float(home[3] == 0 and away[3] == 0))
            for i in range(start, end):  # the day's results count from the next day on
                if not done[i]:
                    continue
                for team, f, a in ((homes[i], hg[i], ag[i]), (aways[i], ag[i], hg[i])):
                    played[team] += 1
                    scored[team] += f
                    diff[team] += f - a
                    points[team] += _points(f, a)
            start = end
    out = pd.DataFrame.from_dict(rows, orient="index", columns=list(STAKES_COLUMNS)).rename_axis("match_id")
    return matches[["match_id"]].merge(out.reset_index(), on="match_id", how="left")
