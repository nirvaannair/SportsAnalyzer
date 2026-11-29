"""Player stats per club and season, and each player's current club. Football data only, never odds.

Appearances come from the lineups the scraper loads (ESPN): one row per player per match,
including unused substitutes (they prove he is in the squad but add no minutes).

* Stats are counted per (player, club, season), so a player who moved shows one line per club
  instead of a lifetime total credited to his latest club.
* Current club = the club of his latest appearance, cross-checked with football-data.org squad
  lists (collected by the API collector) where we have them:
    - listed in a club's squad list that is newer than his latest appearance -> that club
      (a summer signing who hasn't played yet, or a move our lineups haven't caught up with);
    - otherwise the latest appearance wins (it is the newer evidence);
    - "current" also needs the club to be active, and the player to have been named for it in
      the club's current season, be in its squad list, or (where no squad list covers the club)
      have played for it within players.current_days of its latest match.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

import pandas as pd

from backend.core.settings import cfg
from backend.identity.normalization import normalize_for_comparison

APPEARANCE_COLUMNS: tuple[str, ...] = (
    "player_id", "team_id", "date", "season_start", "season", "league", "started", "minute_on", "minute_off",
    "goals", "assists",
)
STAT_COLUMNS: tuple[str, ...] = ("apps", "starts", "minutes", "goals", "assists")


@dataclass
class SquadList:
    """One club's squad as a provider lists it (football-data.org)."""

    team_id: int
    season_start: int
    received_at: datetime
    names: list[str] = field(default_factory=list)
    source: str = "football-data.org"


def appearance_minutes(frame: pd.DataFrame) -> pd.Series:
    """Minutes on the pitch, counted the usual way: a full match is 90 (stoppage time not added).
    Unused substitutes (not started, never came on) get NaN."""
    full = 90.0
    on = frame["minute_on"].astype(float).where(~frame["started"].astype(bool), 0.0)
    off = frame["minute_off"].astype(float).fillna(full)
    minutes = off.clip(upper=full) - on.clip(upper=full)
    return minutes.clip(lower=0.0).where(on.notna())


def stints(appearances: pd.DataFrame) -> pd.DataFrame:
    """One row per (player, club, season): apps, starts, minutes, goals, assists, league, last date."""
    columns = ["player_id", "team_id", "season_start", "season", "league", *STAT_COLUMNS, "last_played"]
    if appearances.empty:
        return pd.DataFrame(columns=columns)
    frame = appearances.copy()
    frame["minutes"] = appearance_minutes(frame)
    frame["played"] = frame["minutes"].notna()
    frame["apps"] = frame["played"].astype(int)
    frame["starts"] = (frame["started"].astype(bool) & frame["played"]).astype(int)
    for column in ("goals", "assists"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce").fillna(0.0)
    frame["minutes"] = frame["minutes"].fillna(0.0)
    keys = ["player_id", "team_id", "season_start", "season"]
    out = frame.groupby(keys, as_index=False).agg(
        apps=("apps", "sum"), starts=("starts", "sum"), minutes=("minutes", "sum"), goals=("goals", "sum"),
        assists=("assists", "sum"), last_played=("date", "max"),
        league=("league", lambda s: s.mode().iloc[0] if not s.mode().empty else None))
    out = out[out["apps"] > 0]  # benched all season, never played: no line
    for column in STAT_COLUMNS:
        out[column] = out[column].round().astype(int)
    return out[columns].reset_index(drop=True)


# --- matching squad-list names to our players -------------------------------------------------

def person_key(name: str) -> tuple[str, ...]:
    """Name tokens without accents, punctuation or case: 'Emiliano Martínez' -> ('emiliano', 'martinez')."""
    if not name or not name.strip():
        return ()
    try:
        return tuple(normalize_for_comparison(name.replace("-", " ")).split())
    except ValueError:
        return ()


def same_person(a: tuple[str, ...], b: tuple[str, ...]) -> bool:
    """Exact token match, or the same surname with compatible first names
    ('Emi Martinez' / 'Emiliano Martinez', 'J. Doe' / 'John Doe')."""
    if not a or not b:
        return False
    if a == b:
        return True
    if len(a) < 2 or len(b) < 2 or a[-1] != b[-1]:
        return False
    x, y = a[0], b[0]
    return x.startswith(y) or y.startswith(x)


def match_squad(players: dict[int, str] | dict[int, tuple[str, ...]], names: list[str]) -> dict[int, str]:
    """player id -> the squad-list name that is him. A name that fits two of our players is skipped.
    players: id -> name (or id -> person_key, precomputed)."""
    keys = {pid: k if isinstance(k, tuple) else person_key(k) for pid, k in players.items()}
    found: dict[int, str] = {}
    for listed in names:
        key = person_key(listed)
        hits = [pid for pid, k in keys.items() if k == key]
        if not hits:
            hits = [pid for pid, k in keys.items() if same_person(k, key)]
        if len(hits) == 1:
            found[hits[0]] = listed
    return found


# --- current club ------------------------------------------------------------------------------

def current_clubs(appearances: pd.DataFrame, names: dict[int, str], club_season: dict[int, int],
                  squads: list[SquadList]) -> pd.DataFrame:
    """Per player: current_team_id, current (bool), club_source ('lineups', 'squad list' or 'lineups + squad list').

    appearances: APPEARANCE_COLUMNS (finished matches, unused substitutes included).
    club_season: team id -> start year of the club's current season (from its fixtures).
    squads: the newest squad list per club."""
    columns = ["player_id", "current_team_id", "current", "club_source"]
    if appearances.empty:
        return pd.DataFrame(columns=columns)
    latest_day = appearances["date"].max()
    club_latest = appearances.groupby("team_id")["date"].max()
    last = appearances.sort_values("date").groupby("player_id").tail(1).set_index("player_id")
    named_this_season = set(
        zip(appearances["player_id"], appearances["team_id"], appearances["season_start"], strict=True))

    # Who each squad list names (only lists for the club's current season count).
    listed_at: dict[int, tuple[int, pd.Timestamp]] = {}
    clubs_with_list: set[int] = set()
    by_team: dict[int, set[int]] = {}
    for p, t in zip(appearances["player_id"], appearances["team_id"], strict=True):
        by_team.setdefault(int(t), set()).add(int(p))
    everyone = {int(p): person_key(names.get(int(p), "")) for p in last.index}
    by_name: dict[tuple[str, ...], list[int]] = {}
    for p, k in everyone.items():
        by_name.setdefault(k, []).append(p)
    for squad in sorted(squads, key=lambda s: s.received_at):
        if club_season.get(squad.team_id, squad.season_start) != squad.season_start:
            continue  # an old season's list says nothing about now
        clubs_with_list.add(squad.team_id)
        seen = pd.Timestamp(squad.received_at)
        seen = seen.tz_convert(None) if seen.tzinfo else seen
        # Players who appeared for this club are matched first; then everyone else by exact full name
        # (new signings who haven't played for the club yet).
        local = match_squad({p: everyone.get(p, ()) for p in by_team.get(squad.team_id, ())}, squad.names)
        rest = [n for n in squad.names if n not in set(local.values())]
        wider = {}
        for listed in rest:
            key = person_key(listed)
            hits = by_name.get(key, []) if len(key) >= 2 else []
            if len(hits) == 1:  # exact full name, and only one player we know has it
                wider[hits[0]] = listed
        for player in {**wider, **local}:
            listed_at[player] = (squad.team_id, seen)

    current_days = pd.Timedelta(days=cfg("players.current_days"))
    active_days = pd.Timedelta(days=cfg("players.active_club_days"))
    rows = []
    for player, row in last.iterrows():
        team, played_on = int(row["team_id"]), row["date"]
        source = "lineups"
        listing = listed_at.get(int(player))
        if listing:
            listed_team, seen = listing
            if listed_team == team:
                source = "lineups + squad list"
            elif seen >= played_on:
                team, source = listed_team, "squad list"
        season = club_season.get(team)
        if source != "lineups":
            current = True
        elif team in clubs_with_list and season is not None:
            # The club's squad list doesn't name him: current only if he was named this season.
            current = (int(player), team, season) in named_this_season
        else:
            current = (season is not None and (int(player), team, season) in named_this_season) or \
                played_on >= club_latest.get(team, played_on) - current_days
        current = bool(current and club_latest.get(team, latest_day) >= latest_day - active_days)
        rows.append({"player_id": int(player), "current_team_id": team, "current": current, "club_source": source})
    return pd.DataFrame(rows, columns=columns)
