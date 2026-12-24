"""Point-in-time match features for the trained ML models. Football data only, never odds.

Every feature for a match is computed from matches played strictly *before* it
(per-team histories are shifted by one match), so a model trained on them could have
been run on the morning of the match. tests/test_ml.py checks this.

The input is the frame from backend.models.data.load_matches (already odds-free); the
output columns are listed in FEATURE_COLUMNS and checked again by assert_features_odds_free.
"""

from __future__ import annotations

import logging
import math
import re
from collections import defaultdict
from typing import Any

import numpy as np
import pandas as pd

from backend.core.settings import cfg
from backend.models.chances import add_created
from backend.models.data import CREATED_COLUMNS, OddsLeakError, assert_odds_free
from backend.models.elo import pre_match_ratings
from backend.models.extra_inputs import (
    EXTRA_GROUPS,
    EXTRA_MATCH_FEATURES,
    EXTRA_SIDE_FEATURES,
    extra_features,
    injury_covered,
)
from backend.models.players import (
    LINEUP_PLAYER_FEATURES,
    NEWS_PLAYER_FEATURES,
    PLAYER_FEATURES,
    player_features,
)
from backend.models.stakes import STAKES_MATCH_FEATURES, STAKES_SIDE_FEATURES, stakes_features

log = logging.getLogger(__name__)

# Per-team stats tracked over recent matches (for = scored by the team, against = conceded).
_TEAM_STATS = ("gf", "ga", "sf", "sa", "stf", "sta", "cf", "ca", "pts")
# European matches (football-data.org: Champions League): fixture congestion and cross-league form
EUROPE_FEATURES: tuple[str, ...] = ("eu_days_since", "eu_days_until", "eu_n_recent", "eu_pts_recent", "eu_gd_recent")
# Season context (candidate inputs proposed by the pattern finder, backend/models/patterns.py): whether the
# team came up or went down at the end of last season. Known before the season starts.
CONTEXT_SIDE_FEATURES: tuple[str, ...] = ("promoted", "relegated")
SIDE_FEATURES: tuple[str, ...] = (
    *(f"{stat}_l{w}" for w in cfg("features.form_windows") for stat in _TEAM_STATS),
    *(f"{stat}_ewm" for stat in ("gf", "ga", "stf", "sta", "pts")),
    "venue_gf_l5", "venue_ga_l5", "venue_pts_l5",  # home form for the home team, away form for the away team
    "rest_days", "played_season", "played_total", "elo",
    # opponent-adjusted ratings (see _strength_ratings) and finishing
    "att", "def", "sot_att", "sot_def", "finishing_l10",
    # the same ratings on chances created (backend/models/chances.py), at several speeds
    *(f"{name}_{part}" for name in cfg("features.created_ratings") for part in ("att", "def")),
    # from lineups (backend/models/players.py); NaN where no lineup data yet. The expected XI (known before
    # kickoff), and the real XI in the report-only group players_lineup (code review M2)
    *PLAYER_FEATURES,
    *LINEUP_PLAYER_FEATURES,
    # from news articles in the 7 days before kickoff; NaN where no news collected yet
    "news_n7", "news_sentiment7", "news_injury7",
    # players the news reports out / doubtful before the match, and their impact (players.py)
    *NEWS_PLAYER_FEATURES,
    # recent team match stats (possession, passing, xG...), names from settings
    *(f"ts_{name}_{side}" for name in cfg("features.team_stats") for side in ("for", "against")),
    # players ruled out / doubtful for this match (API-Football injury lists)
    *(f"injured_{kind}" for kind in cfg("features.injury_types")),
    # European matches (football-data.org: Champions League): fixture congestion and cross-league form
    *EUROPE_FEATURES,
    # API-Football player ratings, coach tenure, ClubElo (backend/models/extra_inputs.py)
    *EXTRA_SIDE_FEATURES,
    # season context: promoted / relegated last summer
    *CONTEXT_SIDE_FEATURES,
    # what's at stake: league table position and whether anything is left to play for (backend/models/stakes.py)
    *STAKES_SIDE_FEATURES,
)
NEWS_FEATURES: tuple[str, ...] = ("news_n7", "news_sentiment7", "news_injury7")
NEWS_GROUP_FEATURES: tuple[str, ...] = (*NEWS_FEATURES, *NEWS_PLAYER_FEATURES)
# Team match stats: recent average for the team and conceded to opponents (names from settings).
TEAM_STAT_FEATURES: tuple[str, ...] = tuple(
    f"ts_{name}_{side}" for name in cfg("features.team_stats") for side in ("for", "against"))
# Groups the Training page can switch on/off per run (switched off = blanked, as if never seen).
FEATURE_GROUPS: dict[str, tuple[str, ...]] = {
    "players": tuple(f"{side}_{f}" for side in ("home", "away") for f in PLAYER_FEATURES),
    "players_lineup": tuple(f"{side}_{f}" for side in ("home", "away") for f in LINEUP_PLAYER_FEATURES),
    "news": tuple(f"{side}_{f}" for side in ("home", "away") for f in NEWS_GROUP_FEATURES),
    "team_stats": tuple(f"{side}_{f}" for side in ("home", "away") for f in TEAM_STAT_FEATURES),
    "injuries": tuple(f"{side}_injured_{kind}" for side in ("home", "away") for kind in cfg("features.injury_types")),
    "europe": tuple(f"{side}_{f}" for side in ("home", "away") for f in EUROPE_FEATURES),
    **EXTRA_GROUPS,
    "context": (*(f"{side}_{f}" for side in ("home", "away") for f in CONTEXT_SIDE_FEATURES), "league_goals_season"),
    "stakes": (*(f"{side}_{f}" for side in ("home", "away") for f in STAKES_SIDE_FEATURES), *STAKES_MATCH_FEATURES),
}


def apply_feature_groups(feats: pd.DataFrame, enabled: dict[str, bool]) -> pd.DataFrame:
    """Blank out the feature groups that are switched off."""
    feats = feats.copy()
    for group, columns in FEATURE_GROUPS.items():
        if not enabled.get(group, False):
            feats[list(columns)] = np.nan
    return feats


def _team_stat_features(matches: pd.DataFrame, team_stats: pd.DataFrame) -> pd.DataFrame:
    """Average of each stat over the team's previous N matches with stats (for = the team's own value,
    against = what its opponents recorded against it). Strictly earlier matches only."""
    columns = ["match_id", *(f"{side}_{f}" for side in ("home", "away") for f in TEAM_STAT_FEATURES)]
    names = list(cfg("features.team_stats"))
    if team_stats is None or team_stats.empty:
        return pd.DataFrame(columns=columns)
    window = cfg("features.team_stats_window")
    sides = pd.concat([
        matches[["match_id", "date", "home_id", "away_id"]].rename(columns={"home_id": "team", "away_id": "opp"}),
        matches[["match_id", "date", "away_id", "home_id"]].rename(columns={"away_id": "team", "home_id": "opp"}),
    ], ignore_index=True)
    own = team_stats.rename(columns={"team_id": "team"})
    opp = team_stats.rename(columns={"team_id": "opp", **{n: f"{n}__opp" for n in names}})
    long = sides.merge(own, on=["match_id", "team"], how="left").merge(opp, on=["match_id", "opp"], how="left")
    long = long.sort_values(["team", "date", "match_id"], kind="mergesort")
    grouped = long.groupby("team", sort=False)
    feats = long[["match_id", "team"]].copy()
    for name in names:
        for col, side in ((name, "for"), (f"{name}__opp", "against")):
            feats[f"ts_{name}_{side}"] = grouped[col].transform(lambda s: s.shift(1).rolling(window, min_periods=1).mean())
    out = matches[["match_id", "home_id", "away_id"]]
    for side in ("home", "away"):
        part = feats.rename(columns={"team": f"{side}_id", **{f: f"{side}_{f}" for f in TEAM_STAT_FEATURES}})
        out = out.merge(part, on=["match_id", f"{side}_id"], how="left")
    return out.drop(columns=["home_id", "away_id"]).reindex(columns=columns)


def _europe_features(matches: pd.DataFrame, europe: pd.DataFrame) -> pd.DataFrame:
    """Per side: days since the club's last European match and until its next one (both capped), European
    matches in the recent window, and points / goal difference per European match recently.

    Only dates inside the period the European data covers get values (elsewhere NaN: unknown, not zero).
    "Since", "recent" and form use strictly earlier dates. "Until" looks at the next scheduled European
    match: fixture dates are published weeks ahead, and the cap keeps it to the coming days, which are
    known on match day.
    """
    columns = ["match_id", *(f"{side}_{f}" for side in ("home", "away") for f in EUROPE_FEATURES)]
    if europe is None or europe.empty:
        return pd.DataFrame(columns=columns)
    settings = cfg("features.europe")
    cap, window, last = settings["days_cap"], settings["recent_days"], settings["form_matches"]
    europe = europe.sort_values("date")
    lo, hi = europe["date"].min(), europe["date"].max()
    by_team: dict[int, tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = {}
    for team, g in europe.groupby("team_id"):
        done = g[g["status"] == "finished"]
        pts = np.where(done["gf"] > done["ga"], 3.0, np.where(done["gf"] == done["ga"], 1.0, 0.0))
        by_team[int(team)] = (g["date"].to_numpy(dtype="datetime64[D]"), done["date"].to_numpy(dtype="datetime64[D]"),
                              pts, (done["gf"] - done["ga"]).to_numpy(dtype=float))
    day = matches["date"].to_numpy(dtype="datetime64[D]")
    covered = (matches["date"] >= lo) & (matches["date"] <= hi)
    out: dict[str, np.ndarray] = {"match_id": matches["match_id"].to_numpy()}
    for side in ("home", "away"):
        cols = {f: np.full(len(matches), np.nan) for f in EUROPE_FEATURES}
        for i, team in enumerate(matches[f"{side}_id"].to_numpy()):
            if not covered.iloc[i]:
                continue
            dates, done_dates, pts, gd = by_team.get(int(team), (np.array([], dtype="datetime64[D]"),) * 2
                                                     + (np.array([]),) * 2)
            before = np.searchsorted(dates, day[i])  # matches strictly before match day
            after = np.searchsorted(dates, day[i], side="right")  # first one strictly after
            cols["eu_days_since"][i] = min(float((day[i] - dates[before - 1]).astype(int)), cap) if before else cap
            cols["eu_days_until"][i] = min(float((dates[after] - day[i]).astype(int)), cap) if after < len(dates) else cap
            cols["eu_n_recent"][i] = float(before - np.searchsorted(dates, day[i] - np.timedelta64(window, "D")))
            k = np.searchsorted(done_dates, day[i])
            if k:
                cols["eu_pts_recent"][i] = float(pts[max(0, k - last):k].mean())
                cols["eu_gd_recent"][i] = float(gd[max(0, k - last):k].mean())
        for f, values in cols.items():
            out[f"{side}_{f}"] = values
    return pd.DataFrame(out).reindex(columns=columns)


def _season_context(matches: pd.DataFrame) -> pd.DataFrame:
    """Per side: promoted / relegated at the end of last season (1/0), and the league's goals per game so
    far this season (matches on earlier days only; NaN until features.league_goals_min_matches are in).

    A team's division in a season is the tier it played most matches in. A team without a previous season
    in our data (but not in our first season) came up from a division we don't track: promoted.
    """
    teams = pd.concat([matches[["season", "tier", "home_id"]].rename(columns={"home_id": "team"}),
                       matches[["season", "tier", "away_id"]].rename(columns={"away_id": "team"})])
    tier = teams.groupby(["team", "season"])["tier"].agg(lambda t: t.mode().iloc[0]).astype(float)
    first = matches["season"].min()
    out = matches[["match_id"]].copy()
    for side in ("home", "away"):
        key = pd.MultiIndex.from_arrays([matches[f"{side}_id"], matches["season"]])
        prev = pd.MultiIndex.from_arrays([matches[f"{side}_id"], matches["season"] - 1])
        now, before = tier.reindex(key).to_numpy(), tier.reindex(prev).to_numpy()
        known = (matches["season"] > first).to_numpy()
        out[f"{side}_promoted"] = np.where(known, np.where(np.isnan(before), 1.0, (before > now).astype(float)), np.nan)
        out[f"{side}_relegated"] = np.where(known, np.where(np.isnan(before), 0.0, (before < now).astype(float)), np.nan)
    # League scoring level this season, from matches played on earlier days only.
    done = matches[(matches["status"] == "finished") & matches["home_goals"].notna() & matches["away_goals"].notna()]
    daily = (done.assign(goals=done["home_goals"].astype(float) + done["away_goals"].astype(float))
             .groupby(["league", "season", "date"])["goals"].agg(["sum", "count"]).reset_index()
             .sort_values(["league", "season", "date"]))
    grouped = daily.groupby(["league", "season"])
    daily["goals"], daily["n"] = grouped["sum"].cumsum(), grouped["count"].cumsum()  # up to and including that day
    lookup = matches[["match_id", "league", "season", "date"]].sort_values("date")
    merged = pd.merge_asof(lookup, daily[["league", "season", "date", "goals", "n"]].sort_values("date"),
                           on="date", by=["league", "season"], allow_exact_matches=False)  # strictly earlier days
    rate = (merged["goals"] / merged["n"]).where(merged["n"] >= cfg("features.league_goals_min_matches"))
    return out.merge(pd.DataFrame({"match_id": merged["match_id"].to_numpy(), "league_goals_season": rate.to_numpy()}),
                     on="match_id", how="left")


def _news_features(matches: pd.DataFrame, news: pd.DataFrame, days: int | None = None) -> pd.DataFrame:
    """Per team, news published in the `days` before the match day (strictly before it): volume, mood and
    injury stories. The mood is balanced across sources (backend/scraping/news_mood.py), the same way the
    Team news page and the match analysis compute it."""
    from backend.scraping.news_mood import balanced_mood

    columns = ["match_id", *(f"{side}_{f}" for side in ("home", "away") for f in NEWS_FEATURES)]
    if news is None or news.empty:
        return pd.DataFrame(columns=columns)
    days = days or cfg("news.feature_days")
    out = {"match_id": matches["match_id"].to_numpy()}
    news = news.sort_values("published_at")
    sources = news["source"] if "source" in news else pd.Series("unknown", index=news.index)
    by_team = {}
    for team, g in news.assign(_source=sources).groupby("team_id"):
        by_team[int(team)] = (g["published_at"].to_numpy(dtype="datetime64[ns]"),
                              list(zip(g["_source"], g["weight"].astype(float), g["sentiment"].astype(float),
                                       g["injury"].astype(float), strict=True)))
    day = matches["date"].to_numpy(dtype="datetime64[ns]")
    start = day - np.timedelta64(days, "D")
    for side in ("home", "away"):
        n_col, s_col, i_col = (np.full(len(matches), np.nan) for _ in range(3))
        for i, team in enumerate(matches[f"{side}_id"].to_numpy()):
            data = by_team.get(int(team))
            if data is None:
                continue
            t, rows = data
            lo, hi = np.searchsorted(t, start[i]), np.searchsorted(t, day[i])  # [day-7, day)
            mood = balanced_mood(rows[lo:hi])
            n_col[i] = mood["volume"]
            s_col[i] = np.nan if mood["sentiment"] is None else mood["sentiment"]
            i_col[i] = mood["injury"]
        out[f"{side}_news_n7"], out[f"{side}_news_sentiment7"], out[f"{side}_news_injury7"] = n_col, s_col, i_col
    return pd.DataFrame(out)


MATCH_FEATURES: tuple[str, ...] = (
    "elo_diff", "tier", "season_progress", "month", "league_code",
    "rating_xg_home", "rating_xg_away", "rating_sot_home", "rating_sot_away",
    *(f"rating_{name}_{part}" for name in cfg("features.created_ratings") for part in ("home", "away", "gap")),
    "h2h_n", "h2h_gd", "h2h_goals",
    *EXTRA_MATCH_FEATURES,
    "league_goals_season",  # season context group: the league's goals per game so far this season
    *STAKES_MATCH_FEATURES,  # stakes group: who still has something to play for
)
FEATURE_COLUMNS: tuple[str, ...] = (
    *(f"home_{f}" for f in SIDE_FEATURES),
    *(f"away_{f}" for f in SIDE_FEATURES),
    *MATCH_FEATURES,
)
# What a model may learn to predict: results, goals and chances created. Never inputs of the same match.
TARGET_COLUMNS: tuple[str, ...] = ("y_1x2", "y_over25", "y_btts", "home_goals", "away_goals", *CREATED_COLUMNS)
# What build_features returns besides the inputs and targets: which match it is (code review M11: nothing else).
ID_COLUMNS: tuple[str, ...] = ("match_id", "date", "season", "league", "status")
LEAGUE_CODES = tuple(lg["code"] for lg in cfg("leagues"))

_ODDS_PATTERN = re.compile(r"odd|price|implied|market|bookmaker|b365|pinnacle|closing|margin", re.I)


def assert_features_odds_free(columns) -> None:
    for column in columns:
        if _ODDS_PATTERN.search(str(column)):
            raise OddsLeakError(f"Feature {column!r} looks odds-derived; models must not use odds.")


def _team_long(matches: pd.DataFrame) -> pd.DataFrame:
    """One row per (match, team): what the team did in that match."""
    def side(is_home: bool) -> pd.DataFrame:
        me, op = ("home", "away") if is_home else ("away", "home")
        goals_for, goals_against = matches[f"{me}_goals"], matches[f"{op}_goals"]
        points = np.where(goals_for > goals_against, 3.0, np.where(goals_for == goals_against, 1.0, 0.0))
        points = np.where(goals_for.isna() | goals_against.isna(), np.nan, points)
        return pd.DataFrame({
            "match_id": matches["match_id"], "date": matches["date"], "season": matches["season"],
            "team": matches[f"{me}_id"], "is_home": is_home,
            "gf": goals_for, "ga": goals_against,
            "sf": matches[f"{me}_shots"], "sa": matches[f"{op}_shots"],
            "stf": matches[f"{me}_shots_target"], "sta": matches[f"{op}_shots_target"],
            "cf": matches[f"{me}_corners"], "ca": matches[f"{op}_corners"],
            "pts": points,
        })

    long = pd.concat([side(True), side(False)], ignore_index=True)
    for column in _TEAM_STATS:
        long[column] = pd.to_numeric(long[column], errors="coerce").astype(float)
    return long.sort_values(["team", "date", "match_id"], kind="mergesort").reset_index(drop=True)


def _rolling_prior(grouped, column: str, window: int) -> pd.Series:
    """Mean over the team's previous `window` matches (the current match excluded)."""
    return grouped[column].transform(lambda s: s.shift(1).rolling(window, min_periods=1).mean())


def _strength_ratings(matches: pd.DataFrame, home_col: str, away_col: str, prefix: str, *, label: str | None = None,
                      start_level: float | None = None, k: float | None = None,
                      summer_pull: float = 0.0) -> pd.DataFrame:
    """Online attack/defence ratings on a count (goals, shots on target or chances created), opponent-adjusted.

    log E[home count] = mu[league] + home_adv[league] + att[home] - def[away]
    log E[away count] = mu[league] + att[away] - def[home]
    Updated after each match in date order, so the values recorded for a match only reflect
    earlier matches. Teams carry their ratings across divisions (promotion/relegation), which
    keeps one strength scale across leagues.

    `k`: how fast a rating follows results (default features.rating_k). `summer_pull`: at a team's first match of a new
    season its ratings move this share of the way back to its division's starting level, since squads change.
    """
    k, k_mu = cfg("features.rating_k") if k is None else k, cfg("features.rating_k_mu")
    tier_start = {int(t): float(v) for t, v in cfg("features.rating_tier_start").items()}
    lowest = min(tier_start.values())
    if start_level is None:
        start_level = cfg("features.rating_start_goals") if prefix == "" else cfg("features.rating_start_shots_on_target")
    home_start = cfg("features.rating_home_advantage_start")
    # Error relative to expectation, scaled so big counts (shots) and small (goals) move alike.
    floor = cfg("features.rating_min_expected")
    ordered = matches.sort_values(["date", "match_id"])
    n = len(ordered)
    out = {f"home_{prefix}att": np.empty(n), f"home_{prefix}def": np.empty(n),
           f"away_{prefix}att": np.empty(n), f"away_{prefix}def": np.empty(n),
           "exp_home": np.empty(n), "exp_away": np.empty(n)}
    columns = [out[c] for c in out]
    hv, av = ordered[home_col].to_numpy(dtype=float), ordered[away_col].to_numpy(dtype=float)
    counted = ((ordered["status"] == "finished").to_numpy() & np.isfinite(hv) & np.isfinite(av)).tolist()
    dates = ordered["date"].to_numpy()
    new_day = [False, *(dates[1:] != dates[:-1]).tolist()]
    ratings: dict[str, dict[Any, float]] = {"att": {}, "def": {}, "mu": {}, "home": {}}
    att, dfn, mu, home_adv = ratings.values()
    last_season: dict[int, int] = {}
    # One day's results change the ratings only after every match of that day is recorded, so a 12:30 match never
    # sees a 17:30 result through the league average or home advantage (code review M8).
    pending: dict[tuple[str, object], float] = defaultdict(float)
    seasons = ordered["season"].tolist() if summer_pull else [None] * n
    rows = zip(ordered["league"].tolist(), ordered["tier"].tolist(), seasons, ordered["home_id"].tolist(),
               ordered["away_id"].tolist(), hv.tolist(), av.tolist(), strict=True)
    for i, (league, tier, season, home, away, home_count, away_count) in enumerate(rows):
        if new_day[i]:
            for (kind, key), step in pending.items():
                ratings[kind][key] += step
            pending.clear()
        start = tier_start.get(tier, lowest)
        for team in (home, away):
            if team not in att:
                att[team] = dfn[team] = start
            elif summer_pull and last_season[team] != season:
                att[team] += summer_pull * (start - att[team])
                dfn[team] += summer_pull * (start - dfn[team])
            last_season[team] = season
        m = mu.setdefault(league, float(np.log(start_level)))
        h = home_adv.setdefault(league, home_start)
        a_h, d_h, a_a, d_a = att[home], dfn[home], att[away], dfn[away]
        exp_h, exp_a = math.exp(m + h + a_h - d_a), math.exp(m + a_a - d_h)
        for column, value in zip(columns, (a_h, d_h, a_a, d_a, exp_h, exp_a), strict=True):
            column[i] = value
        if counted[i]:
            err_h, err_a = (home_count - exp_h) / max(exp_h, floor), (away_count - exp_a) / max(exp_a, floor)
            pending["att", home] += k * err_h
            pending["def", away] -= k * err_h
            pending["att", away] += k * err_a
            pending["def", home] -= k * err_a
            pending["mu", league] += k_mu * (err_h + err_a) / 2
            pending["home", league] += k_mu * (err_h - err_a) / 2
    frame = pd.DataFrame({"match_id": ordered["match_id"].to_numpy(), **out})
    label = label or ("xg" if prefix == "" else "sot")
    return frame.rename(columns={"exp_home": f"rating_{label}_home", "exp_away": f"rating_{label}_away"})


def _created_ratings(matches: pd.DataFrame) -> pd.DataFrame:
    """The ratings on chances created (features.created_ratings: one set per speed), and for each how far apart the two
    sides' expected chances are (log scale, home - away)."""
    out = matches[["match_id"]]
    for name, settings in cfg("features.created_ratings").items():
        part = _strength_ratings(matches, *CREATED_COLUMNS, prefix=f"{name}_", label=name,
                                 start_level=cfg("features.rating_start_goals"), k=settings["k"],
                                 summer_pull=settings["summer_pull"])
        part[f"rating_{name}_gap"] = np.log(part[f"rating_{name}_home"]) - np.log(part[f"rating_{name}_away"])
        out = out.merge(part, on="match_id")
    return out


def _head_to_head(matches: pd.DataFrame) -> pd.DataFrame:
    """Previous meetings of the same two teams (either venue), from the home side's view."""
    last = cfg("features.head_to_head_meetings")
    history: dict[tuple[int, int], list[tuple[float, float]]] = {}
    rows = []
    for m in matches.sort_values(["date", "match_id"]).itertuples(index=False):
        key = (min(m.home_id, m.away_id), max(m.home_id, m.away_id))
        past = history.get(key, [])[-last:]
        sign = 1 if m.home_id == key[0] else -1
        if past:
            gds = [sign * (a - b) for a, b in past]  # stored as (key[0] goals, key[1] goals)
            rows.append((m.match_id, len(past), float(np.mean(gds)), float(np.mean([a + b for a, b in past]))))
        else:
            rows.append((m.match_id, 0, np.nan, np.nan))
        if m.status == "finished" and pd.notna(m.home_goals) and pd.notna(m.away_goals):
            hg, ag = float(m.home_goals), float(m.away_goals)
            history.setdefault(key, []).append((hg, ag) if sign == 1 else (ag, hg))
    return pd.DataFrame(rows, columns=["match_id", "h2h_n", "h2h_gd", "h2h_goals"]).astype({"h2h_n": float})


def build_features(matches: pd.DataFrame, lineups: pd.DataFrame | None = None,
                   goal_events: pd.DataFrame | None = None, news: pd.DataFrame | None = None,
                   team_stats: pd.DataFrame | None = None, injuries: pd.DataFrame | None = None,
                   news_players: pd.DataFrame | None = None, europe: pd.DataFrame | None = None,
                   extra_inputs: dict[str, pd.DataFrame] | None = None) -> pd.DataFrame:
    """match_id + FEATURE_COLUMNS + targets (targets NaN for unplayed matches).

    `lineups`/`goal_events` come from backend.models.data.load_lineups; without them the player
    features are all missing. `news_players` (load_news_players) are the players the news reports
    out / doubtful / back: they feed news_out_n / news_out_impact and take reported-out players out of
    the expected XI of upcoming matches. `matches` normally comes from backend.models.chances.load_rated_matches; the
    chances created are worked out from its own shots on target and goals when they aren't there.
    """
    assert_odds_free(matches.columns)
    if not set(CREATED_COLUMNS) <= set(matches.columns):
        matches = add_created(matches)
    long = _team_long(matches)
    by_team = long.groupby("team", sort=False)

    feats = long[["match_id", "team", "is_home"]].copy()
    for w in cfg("features.form_windows"):
        for stat in _TEAM_STATS:
            feats[f"{stat}_l{w}"] = _rolling_prior(by_team, stat, w)
    for stat in ("gf", "ga", "stf", "sta", "pts"):
        feats[f"{stat}_ewm"] = by_team[stat].transform(
            lambda s: s.shift(1).ewm(halflife=cfg("features.ewm_halflife_matches"), ignore_na=True).mean())

    by_venue = long.groupby(["team", "is_home"], sort=False)
    for stat in ("gf", "ga", "pts"):
        feats[f"venue_{stat}_l5"] = _rolling_prior(by_venue, stat, cfg("features.venue_window"))

    feats["rest_days"] = by_team["date"].diff().dt.days.clip(upper=cfg("features.rest_days_cap")).astype(float)
    played = long["gf"].notna().astype(float)
    feats["played_total"] = played.groupby(long["team"]).transform(lambda s: s.shift(1).cumsum()).fillna(0)
    feats["played_season"] = played.groupby([long["team"], long["season"]]).transform(
        lambda s: s.shift(1).cumsum()).fillna(0)

    home = feats[feats["is_home"]].drop(columns=["team", "is_home"])
    away = feats[~feats["is_home"]].drop(columns=["team", "is_home"])
    home = home.rename(columns={c: f"home_{c}" for c in home.columns if c != "match_id"})
    away = away.rename(columns={c: f"away_{c}" for c in away.columns if c != "match_id"})

    elo = pre_match_ratings(matches).rename(columns={"elo_home": "home_elo", "elo_away": "away_elo"})
    out = matches[["match_id", "date", "season", "league", "tier", "status", "home_goals", "away_goals", *CREATED_COLUMNS]] \
        .merge(home, on="match_id").merge(away, on="match_id").merge(elo, on="match_id")
    goals = _strength_ratings(matches, "home_goals", "away_goals", prefix="")
    sot = _strength_ratings(matches, "home_shots_target", "away_shots_target", prefix="sot_")
    out = out.merge(goals, on="match_id").merge(sot, on="match_id").merge(_created_ratings(matches), on="match_id") \
        .merge(_head_to_head(matches), on="match_id")
    if lineups is not None and not lineups.empty:
        news_since = news["published_at"].min() if news is not None and not news.empty else None
        players = player_features(matches, lineups, goal_events if goal_events is not None else pd.DataFrame(
            columns=["match_id", "team_id", "minute", "kind"]), news_players=news_players, news_since=news_since)
        out = out.merge(players, on="match_id", how="left")
    if news is not None and not news.empty:
        out = out.merge(_news_features(matches, news), on="match_id", how="left")
    if team_stats is not None and not team_stats.empty:
        out = out.merge(_team_stat_features(matches, team_stats), on="match_id", how="left")
    if injuries is not None and not injuries.empty:
        for side in ("home", "away"):
            part = injuries.rename(columns={"team_id": f"{side}_id",
                                            **{k: f"{side}_injured_{k}" for k in cfg("features.injury_types")}})
            out = out.merge(matches[["match_id", f"{side}_id"]].merge(part, on=["match_id", f"{side}_id"]).drop(
                columns=[f"{side}_id"]), on="match_id", how="left")
        # Where the league's lists are running, a team nobody is listed for has nobody out: 0, not unknown
        # (code review M12: the group couldn't tell "no injuries" from "no data").
        covered = out["match_id"].isin(injury_covered(matches, injuries))
        for column in (f"{side}_injured_{k}" for side in ("home", "away") for k in cfg("features.injury_types")):
            out.loc[covered & out[column].isna(), column] = 0.0
    if europe is not None and not europe.empty:
        out = out.merge(_europe_features(matches, europe), on="match_id", how="left")
    if extra_inputs:  # backend/models/extra_inputs.load_extra_inputs
        out = out.merge(extra_features(matches, extra_inputs), on="match_id", how="left")
    out = out.merge(_season_context(matches), on="match_id", how="left")
    out = out.merge(stakes_features(matches), on="match_id", how="left")
    optional = [c for group in FEATURE_GROUPS.values() for c in group]
    missing = [c for c in optional if c not in out]
    if missing:  # add all absent groups at once (one concat, not many inserts)
        out = pd.concat([out, pd.DataFrame(np.nan, index=out.index, columns=missing)], axis=1)
    out[optional] = out[optional].astype(float)
    out = out.copy()
    for side in ("home", "away"):
        out[f"{side}_finishing_l10"] = out[f"{side}_gf_l10"] / out[f"{side}_stf_l10"].where(out[f"{side}_stf_l10"] > 0)
    out["elo_diff"] = out["home_elo"] - out["away_elo"]
    out["tier"] = out["tier"].astype(float)
    out["month"] = out["date"].dt.month.astype(float)
    # Share of a typical season played so far.
    out["season_progress"] = ((out["home_played_season"] + out["away_played_season"]) / 2
                              / cfg("features.season_length_matches"))
    out["league_code"] = out["league"].map({c: i for i, c in enumerate(LEAGUE_CODES)}).fillna(-1).astype(float)

    hg, ag = out["home_goals"].astype(float), out["away_goals"].astype(float)
    done = hg.notna() & ag.notna()
    out["y_1x2"] = np.where(done, np.where(hg > ag, 0, np.where(hg == ag, 1, 2)), np.nan)
    out["y_over25"] = np.where(done, (hg + ag > 2.5).astype(float), np.nan)
    out["y_btts"] = np.where(done, ((hg > 0) & (ag > 0)).astype(float), np.nan)
    out["home_goals"], out["away_goals"] = hg, ag

    assert_features_odds_free(out.columns)
    declared = {*FEATURE_COLUMNS, *TARGET_COLUMNS, *ID_COLUMNS}
    stray = [c for c in out.columns if c not in declared]
    if stray:  # an input that isn't declared never reaches a model (code review M11)
        log.warning("build_features dropped undeclared columns: %s", ", ".join(map(str, stray)))
        out = out.drop(columns=stray)
    return out.sort_values(["date", "match_id"]).reset_index(drop=True)
