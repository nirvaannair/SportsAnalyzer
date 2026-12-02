"""Player impact ratings and lineup features, point-in-time. Football data only, never odds.

Impact ("with / without") for a player = the team's goal difference per 90 minutes while he
is on the pitch minus while he is off it (in the team's matches he was part of), each side
shrunk towards 0 until there are enough minutes, with older matches fading (half-life 1 year).

Lineup features for a match (from ratings *before* that match):
  xi_impact            sum of the starters' impact ratings
  xi_minutes           average recent minutes of the starters (experience / continuity)
  regulars_out         how many of the team's 11 most-used players (last 6 matches) don't start
  regulars_out_impact  sum of the impact of those missing regulars
For matches whose lineup isn't known yet (upcoming), the expected XI is the regulars, minus the
players the news reports out (replaced by the next most-used players), so an upcoming match looks
like a played one: in played matches the injured simply aren't in the lineup.
Matches without lineup data get NaN features (the models handle missing values).

News availability features (from players named in the news, backend/scraping/news_players.py),
using only reports published in the news.availability.days before the match day:
  news_out_n       players of the team reported out (doubtful ones count news.availability.doubt_weight)
  news_out_impact  the impact the team loses: the same players weighted by their impact rating at that
                   time, counting only positive ratings (losing a player rated below zero is no loss)
A later "back" report cancels an earlier "out". NaN before news collection started.
"""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from backend.core.settings import cfg

PLAYER_FEATURES: tuple[str, ...] = ("xi_impact", "xi_minutes", "regulars_out", "regulars_out_impact")
NEWS_PLAYER_FEATURES: tuple[str, ...] = ("news_out_n", "news_out_impact")


@dataclass
class _PlayerState:
    on_gd: float = 0.0
    on_90s: float = 0.0
    off_gd: float = 0.0
    off_90s: float = 0.0
    minutes: float = 0.0  # decayed minutes played
    last: pd.Timestamp | None = None

    def decay(self, day: pd.Timestamp) -> None:
        if self.last is not None:
            factor = 0.5 ** (max(0, (day - self.last).days) / cfg("players.half_life_days"))
            self.on_gd *= factor
            self.on_90s *= factor
            self.off_gd *= factor
            self.off_90s *= factor
            self.minutes *= factor
        self.last = day

    @property
    def impact(self) -> float:
        shrink = cfg("players.shrink_90s")
        on = self.on_gd / (self.on_90s + shrink)
        off = self.off_gd / (self.off_90s + shrink)
        return on - off


@dataclass
class PlayerRatings:
    """Final state after processing all matches (for player pages)."""

    players: dict[int, _PlayerState] = field(default_factory=dict)
    team_of: dict[int, int] = field(default_factory=dict)
    apps: dict[int, int] = field(default_factory=lambda: defaultdict(int))
    starts: dict[int, int] = field(default_factory=lambda: defaultdict(int))
    total_minutes: dict[int, float] = field(default_factory=lambda: defaultdict(float))
    last_played: dict[int, pd.Timestamp] = field(default_factory=dict)


def _assign_goals(matches: pd.DataFrame, goals: pd.DataFrame) -> dict[int, list[tuple[int, float]]]:
    """match_id -> [(team that scored, minute)], own goals credited to the team the score says is short."""
    score = matches.set_index("match_id")[["home_id", "away_id", "home_goals", "away_goals"]]
    out: dict[int, list[tuple[int, float]]] = defaultdict(list)
    for match_id, events in goals.groupby("match_id"):
        if match_id not in score.index:
            continue
        s = score.loc[match_id]
        need = {int(s.home_id): s.home_goals, int(s.away_id): s.away_goals}
        normal = events[events["kind"] != "own_goal"] if "kind" in events else events
        own = events[events["kind"] == "own_goal"] if "kind" in events else events.iloc[0:0]
        counts: dict[int, int] = defaultdict(int)
        for e in normal.itertuples(index=False):
            out[match_id].append((int(e.team_id), float(e.minute if pd.notna(e.minute) else 45)))
            counts[int(e.team_id)] += 1
        for e in own.itertuples(index=False):
            short = [t for t, n in need.items() if pd.notna(n) and counts[t] < n]
            team = short[0] if short else int(e.team_id)
            out[match_id].append((team, float(e.minute if pd.notna(e.minute) else 45)))
            counts[team] += 1
    return out


class _NewsReports:
    """Latest availability status per player from news published in [day - days, day)."""

    def __init__(self, reports: pd.DataFrame | None, since: pd.Timestamp | None) -> None:
        self.since = None if since is None or pd.isna(since) else pd.Timestamp(since)
        if reports is None or reports.empty:
            self.times = np.array([], dtype="datetime64[ns]")
            self.players: list[int] = []
            self.statuses: list[str] = []
        else:
            ordered = reports.sort_values("published_at")
            self.times = ordered["published_at"].to_numpy(dtype="datetime64[ns]")
            self.players = [int(x) for x in ordered["player_id"]]
            self.statuses = list(ordered["status"])
        self.days = np.timedelta64(int(cfg("news.availability.days")), "D")
        self._day: pd.Timestamp | None = None
        self._latest: dict[int, str] = {}

    def active(self, day: pd.Timestamp) -> bool:
        """Was news being collected before this match day?"""
        return self.since is not None and self.since < day

    def latest(self, day: pd.Timestamp) -> dict[int, str]:
        if self._day != day:
            when = np.datetime64(day, "ns")
            lo, hi = np.searchsorted(self.times, when - self.days), np.searchsorted(self.times, when)
            self._latest = {}
            for i in range(lo, hi):  # in time order: the latest report wins
                self._latest[self.players[i]] = self.statuses[i]
            self._day = day
        return self._latest


def player_features(matches: pd.DataFrame, lineups: pd.DataFrame, goals: pd.DataFrame,
                    ratings_out: PlayerRatings | None = None, news_players: pd.DataFrame | None = None,
                    news_since: pd.Timestamp | None = None) -> pd.DataFrame:
    """match_id + home_/away_ PLAYER_FEATURES and NEWS_PLAYER_FEATURES, in date order from earlier data only."""
    columns = ["match_id", *(f"{side}_{f}" for side in ("home", "away")
                             for f in (*PLAYER_FEATURES, *NEWS_PLAYER_FEATURES))]
    if lineups.empty:
        return pd.DataFrame(columns=columns)
    goal_list = _assign_goals(matches, goals)
    by_match = {mid: grp for mid, grp in lineups.groupby("match_id")}
    state: dict[int, _PlayerState] = {}
    window = cfg("players.regular_window_matches")
    recent: dict[int, deque] = defaultdict(lambda: deque(maxlen=window))  # team -> [(player, minutes)]
    ratings = ratings_out or PlayerRatings()
    reports = _NewsReports(news_players, news_since)
    doubt_weight = cfg("news.availability.doubt_weight")
    rows = []

    def ranked(team: int) -> list[int]:
        """The team's players by minutes over its last regular_window_matches matches."""
        total: dict[int, float] = defaultdict(float)
        for appearance in recent[team]:
            for player, minutes in appearance:
                total[player] += minutes
        return [p for p, _ in sorted(total.items(), key=lambda kv: -kv[1])]

    def regulars(team: int) -> list[int]:
        return ranked(team)[:11]

    def impact(player: int) -> float:
        return state[player].impact if player in state else 0.0

    ordered = matches.sort_values(["date", "match_id"])
    for m in ordered.itertuples(index=False):
        lineup = by_match.get(m.match_id)
        known = lineup is not None and len(lineup) > 0
        feats: dict[str, float] = {"match_id": m.match_id}
        day = pd.Timestamp(m.date)
        news_on = reports.active(day)
        reported = reports.latest(day) if news_on else {}
        for side, team in (("home", m.home_id), ("away", m.away_id)):
            if news_on:  # players of this team (their latest club so far) the news reports out / doubtful
                weights = {p: 1.0 if st == "out" else doubt_weight if st == "doubt" else 0.0
                           for p, st in reported.items() if ratings.team_of.get(p) == team}
                feats[f"{side}_news_out_n"] = float(sum(weights.values()))
                # only what the team loses: a player rated below zero is not a loss
                feats[f"{side}_news_out_impact"] = float(sum(w * max(impact(p), 0.0) for p, w in weights.items()))
            if not recent[team] and not known:
                continue  # no player history for this team yet
            regs = regulars(team)
            if known:
                starters = lineup[(lineup["team_id"] == team) & lineup["started"]]["player_id"].tolist()
                if not starters:
                    continue
            elif m.status == "scheduled":
                # Expected XI: the most-used players the news doesn't report out.
                starters = [p for p in ranked(team) if reported.get(p) != "out"][:11]
            else:
                continue  # finished match with no lineup data
            missing = [p for p in regs if p not in set(starters)] if regs else []
            feats[f"{side}_xi_impact"] = float(sum(impact(p) for p in starters))
            feats[f"{side}_xi_minutes"] = float(np.mean([state[p].minutes if p in state else 0.0 for p in starters]))
            feats[f"{side}_regulars_out"] = float(len(missing)) if regs else np.nan
            feats[f"{side}_regulars_out_impact"] = float(sum(impact(p) for p in missing)) if regs else np.nan
        rows.append(feats)

        if not known or m.status != "finished":
            continue
        # Update ratings with this match (after its features were recorded).
        scored = goal_list.get(m.match_id, [])
        for team, opponent in ((m.home_id, m.away_id), (m.away_id, m.home_id)):
            players = lineup[lineup["team_id"] == team]
            match_gd = sum(1 for t, _ in scored if t == team) - sum(1 for t, _ in scored if t == opponent)
            appearance = []
            for p in players.itertuples(index=False):
                on = 0.0 if p.started else (float(p.minute_on) if pd.notna(p.minute_on) else None)
                if on is None:
                    continue  # unused substitute
                off = float(p.minute_off) if pd.notna(p.minute_off) else 90.0
                minutes = max(0.0, off - on)
                on_gd = sum(1 for t, mi in scored if t == team and on <= mi < off) - \
                    sum(1 for t, mi in scored if t == opponent and on <= mi < off)
                s = state.setdefault(int(p.player_id), _PlayerState())
                s.decay(day)
                s.on_gd += on_gd
                s.on_90s += minutes / 90
                s.off_gd += match_gd - on_gd
                s.off_90s += (90 - minutes) / 90
                s.minutes += minutes
                appearance.append((int(p.player_id), minutes))
                ratings.team_of[int(p.player_id)] = int(team)
                ratings.apps[int(p.player_id)] += 1
                ratings.starts[int(p.player_id)] += int(bool(p.started))
                ratings.total_minutes[int(p.player_id)] += minutes
                ratings.last_played[int(p.player_id)] = day
            recent[team].append(appearance)
    ratings.players = state
    return pd.DataFrame(rows).reindex(columns=columns)
