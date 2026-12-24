"""Players page: player stats per club and season, ratings (with/without impact), team squads and best XI."""

from __future__ import annotations

import asyncio
import logging
from collections import Counter, defaultdict
from typing import Any

import pandas as pd
from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import delete, func, insert, select, union_all

from backend.api import params
from backend.core.settings import cfg, data_file
from backend.database.engine import AsyncSessionFactory
from backend.database.models import (
    Competition,
    Match,
    MatchPlayer,
    Player,
    PlayerTeam,
    Season,
    Team,
)
from backend.models.data import load_lineups, load_matches
from backend.models.player_stats import APPEARANCE_COLUMNS, STAT_COLUMNS, current_clubs, stints
from backend.models.players import PlayerRatings, player_features
from backend.team_scope import Division, league_in_scope, scope_tiers, team_divisions

router = APIRouter(prefix="/api/players")
log = logging.getLogger("players")
_cache: dict[str, Any] = {"saved_at": None, "table": None, "task": None, "divisions": None}
ALL_SEASONS = "all"
# One row per (player, club, season). Player-level columns (rating, current club) repeat on each row.
TABLE_COLUMNS: tuple[str, ...] = (
    "id", "name", "position", "team_id", "team", "league", "season_start", "season", *STAT_COLUMNS,
    "last_played", "impact", "on_gd90", "off_gd90", "career_minutes", "current_team_id", "current_team",
    "current_league", "current", "club_source",
)


def position_group(code: str | None) -> str | None:
    if not code or code == "SUB":
        return None
    code = code.upper()
    if code.startswith("G"):
        return "GK"
    if code.startswith(("CD", "LB", "RB", "CB", "D", "LWB", "RWB", "SW")):
        return "DEF"
    if code.startswith(("F", "CF", "ST", "S", "LW", "RW")) or code in ("LF", "RF"):
        return "FWD"
    return "MID"


async def _table() -> pd.DataFrame:
    """The player table (see TABLE_COLUMNS), read again whenever a newer one was saved (players.table_file).

    Building it replays every lineup, minutes of processor time, so that happens with every prediction refresh, in that
    refresh's own process (backend/refresh.py). Until 2026-12-24 any page that needed a table older than ten minutes
    started a rebuild inside the API, which made all pages slow. Only the very first table ever is built here."""
    stamp = await asyncio.to_thread(_saved_at)
    if stamp is not None and stamp != _cache["saved_at"]:
        saved = await asyncio.to_thread(_load_saved)
        if saved is not None:
            _cache.update(saved_at=stamp, table=saved, divisions=None)
    return _cache["table"] if _cache["table"] is not None else await build_table()


def _table_path():

    return data_file("players.table_file")


def _saved_at() -> float | None:
    path = _table_path()
    return path.stat().st_mtime if path.exists() else None


def _load_saved() -> pd.DataFrame | None:
    path = _table_path()
    try:
        table = pd.read_pickle(path) if path.exists() else None
    except (OSError, ValueError, EOFError):
        return None
    # A table saved by an older version (other columns) is rebuilt instead of served.
    return table if table is not None and list(table.columns) == list(TABLE_COLUMNS) else None


def _save(table: pd.DataFrame) -> None:
    path = _table_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    table.to_pickle(tmp)
    tmp.replace(path)


def _start_rebuild() -> asyncio.Task:
    """One rebuild at a time: everyone who needs a fresh table waits on the same one."""
    task = _cache["task"]
    if task is None or task.done():
        task = _cache["task"] = asyncio.create_task(_rebuild())
    return task


async def build_table() -> pd.DataFrame:
    """Build and save the player table now (shares a build that is already running)."""
    return await asyncio.shield(_start_rebuild())


async def _rebuild() -> pd.DataFrame:
    """Database reads here, the heavy maths in a worker thread."""
    from backend.collector.squads import load_squad_lists

    async with AsyncSessionFactory() as session:
        matches = await load_matches(session)
        lineups, goals = await load_lineups(session)
        names = dict((await session.execute(select(Player.id, Player.name))).all())
        teams = dict((await session.execute(select(Team.id, Team.name))).all())
        positions = (await session.execute(
            select(MatchPlayer.player_id, MatchPlayer.position, func.count())
            .where(MatchPlayer.position.is_not(None)).group_by(MatchPlayer.player_id, MatchPlayer.position))).all()
        appearances = pd.DataFrame((await session.execute(
            select(MatchPlayer.player_id, MatchPlayer.team_id, Match.match_date, Season.start_year, Season.label,
                   Competition.code, MatchPlayer.started, MatchPlayer.minute_on, MatchPlayer.minute_off,
                   MatchPlayer.stats["totalGoals"].as_float(), MatchPlayer.stats["goalAssists"].as_float())
            .join(Match, Match.id == MatchPlayer.match_id).join(Season, Season.id == Match.season_id)
            .join(Competition, Competition.id == Match.competition_id)
            .where(Match.status == "finished"))).all(), columns=list(APPEARANCE_COLUMNS))
        sides = union_all(select(Match.home_team_id.label("team"), Match.season_id.label("season_id")),
                          select(Match.away_team_id.label("team"), Match.season_id.label("season_id"))).subquery()
        club_season = {int(t): int(y) for t, y in (await session.execute(
            select(sides.c.team, func.max(Season.start_year)).join(Season, Season.id == sides.c.season_id)
            .group_by(sides.c.team))).all()}
        divisions = await team_divisions(session)
        league_of_team = {team: d.league for team, d in divisions.items()}
        squads, unmatched = await load_squad_lists(session, league_of_team)
    if unmatched:
        log.info("Squad lists: clubs not matched to ours: %s", ", ".join(sorted(unmatched)))
    table = await asyncio.to_thread(_build_table, matches, lineups, goals, names, teams, positions, appearances,
                                    club_season, squads, league_of_team)
    await asyncio.to_thread(_save, table)
    _cache.update(saved_at=_saved_at(), table=table, divisions=divisions)
    await _store_player_teams(table, divisions)
    return table


def player_team_rows(table: pd.DataFrame, divisions: dict[int, Division]) -> list[dict[str, Any]]:
    """One row per player for player_teams: his current club, the club's current division, and his latest
    season there (apps, minutes, last match)."""
    from datetime import date

    if table.empty:
        return []
    rows = []
    for player_id, group in table.groupby("id", sort=False):
        first = group.iloc[0]
        if pd.isna(first["current_team_id"]):
            continue
        team = int(first["current_team_id"])
        at_club = group[group["team_id"] == team].sort_values("season_start")
        last = at_club.iloc[-1] if not at_club.empty else None
        division = divisions.get(team)
        live = division is not None and division.current
        rows.append({
            "player_id": int(player_id), "team_id": team,
            "league": division.league if live else None, "tier": division.tier if live else None,
            "current": bool(group["current"].fillna(False).astype(bool).any()), "source": first["club_source"],
            "season": None if last is None else last["season"],
            "apps": 0 if last is None else int(last["apps"]), "minutes": 0 if last is None else int(last["minutes"]),
            "last_played": None if last is None or not last["last_played"] else date.fromisoformat(str(last["last_played"])),
        })
    return rows


async def _store_player_teams(table: pd.DataFrame, divisions: dict[int, Division]) -> None:
    """Replace player_teams with the clubs in this table (one transaction, so readers never see it half-empty)."""
    rows = await asyncio.to_thread(player_team_rows, table, divisions)
    if not rows:
        return
    async with AsyncSessionFactory() as session:
        await session.execute(delete(PlayerTeam))
        for start in range(0, len(rows), cfg("players.store_batch")):
            await session.execute(insert(PlayerTeam), rows[start:start + cfg("players.store_batch")])
        await session.commit()


def _build_table(matches, lineups, goals, names, teams, positions, appearances, club_season, squads,
                 league_of_team) -> pd.DataFrame:
    """One row per (player, club, season) with that stint's stats, plus the player's rating and current club."""
    ratings = PlayerRatings()
    player_features(matches, lineups, goals, ratings)
    usual: dict[int, Counter] = defaultdict(Counter)
    for player_id, position, n in positions:
        group = position_group(position)
        if group:
            usual[player_id][group] += n
    if appearances.empty:
        return pd.DataFrame(columns=list(TABLE_COLUMNS))
    appearances = appearances.assign(date=pd.to_datetime(appearances["date"]))
    rows = stints(appearances)
    clubs = current_clubs(appearances, names, club_season, squads).set_index("player_id")
    career = rows.groupby("player_id")["minutes"].sum()
    info = []
    for player_id in rows["player_id"].unique():
        s = ratings.players.get(player_id)
        club = clubs.loc[player_id] if player_id in clubs.index else None
        team = int(club["current_team_id"]) if club is not None else None
        info.append({
            "id": player_id, "name": names.get(player_id, f"#{player_id}"),
            "position": usual[player_id].most_common(1)[0][0] if usual[player_id] else None,
            "impact": round(s.impact, 3) if s else 0.0,
            "on_gd90": round(s.on_gd / s.on_90s, 2) if s and s.on_90s > 0.5 else None,
            "off_gd90": round(s.off_gd / s.off_90s, 2) if s and s.off_90s > 0.5 else None,
            "career_minutes": int(career.get(player_id, 0)),
            "current_team_id": team, "current_team": teams.get(team), "current_league": league_of_team.get(team),
            "current": bool(club["current"]) if club is not None else False,
            "club_source": club["club_source"] if club is not None else None,
        })
    table = rows.rename(columns={"player_id": "id"}).merge(pd.DataFrame(info), on="id", how="left")
    table["team"] = table["team_id"].map(teams)
    # "current" on a row = this row is the player's current club and he is a current player there.
    table["current"] = table["current"].astype(bool) & (table["team_id"] == table["current_team_id"])
    table["last_played"] = pd.to_datetime(table["last_played"]).dt.date.astype(str)
    return table.reindex(columns=list(TABLE_COLUMNS))


def _records(frame: pd.DataFrame) -> list[dict[str, Any]]:
    return frame.astype(object).where(frame.notna(), None).to_dict("records")


def seasons_in(table: pd.DataFrame) -> list[str]:
    """Season labels, newest first."""
    pairs = set(zip(table["season_start"], table["season"], strict=True))
    return [label for _, label in sorted(pairs, reverse=True)]


def season_view(table: pd.DataFrame, season: str) -> pd.DataFrame:
    """The rows of one season, or with ALL_SEASONS each player's seasons at a club added up (one row per club)."""
    if season != ALL_SEASONS:
        return table[table["season"] == season]
    keys = ["id", "team_id"]
    ordered = table.sort_values("season_start")
    totals = ordered.groupby(keys, as_index=False)[list(STAT_COLUMNS)].sum()
    span = ordered.groupby(keys, as_index=False).agg(first=("season", "first"), last=("season", "last"),
                                                     last_played=("last_played", "max"), league=("league", "last"))
    rest = ordered.groupby(keys, as_index=False).last().drop(columns=[*STAT_COLUMNS, "last_played", "league", "season"])
    out = rest.merge(totals, on=keys).merge(span, on=keys)
    out["season"] = out["first"].where(out["first"] == out["last"], out["first"] + " to " + out["last"])
    return out.reindex(columns=list(TABLE_COLUMNS))


@router.get("")
async def players(league: str | None = None, team_id: int | None = None, q: str | None = None,
                  season: str | None = None, min_minutes: int | None = None, current: bool = True,
                  scope: str | None = None, limit: int = Query(100, ge=1)) -> dict[str, Any]:
    """Players with their stats for one season (default: the latest) at each club they played for.
    current=True keeps only each player's current club, and only players still there.
    scope = which divisions to show ([teams.scopes]; default teams.default_scope): a row counts in the
    division its club played in that season."""
    params.rows(limit)
    table = await _table()
    if table.empty:
        return {"total": 0, "players": [], "rated_players": 0, "seasons": [], "season": None, "min_minutes": 0}
    seasons = seasons_in(table)
    chosen = season if season in (*seasons, ALL_SEASONS) else seasons[0]
    view = season_view(table, chosen)
    if current:
        view = view[view["current"].fillna(False).astype(bool)]
    if scope_tiers(scope) is not None:
        view = view[view["league"].map(lambda lg: league_in_scope(lg, scope))]
    if league:
        view = view[view["league"] == league.upper()]
    if team_id:
        view = view[view["team_id"] == team_id]
    if min_minutes is None:
        # A share of the most minutes anyone has here (capped), so the start of a season isn't empty.
        top = float(view["minutes"].max()) if not view.empty else 0.0
        min_minutes = int(round(min(cfg("players.list_min_minutes"), cfg("players.list_min_share") * top)))
    view = view[view["minutes"] >= min_minutes]
    if q:
        view = view[view["name"].str.contains(q, case=False, na=False, regex=False)]  # a name, not a pattern (S7)
    view = view.sort_values("impact", ascending=False)
    return {"total": int(len(view)), "players": _records(view.head(limit)),
            "rated_players": int(table["id"].nunique()), "seasons": seasons, "season": chosen,
            "min_minutes": min_minutes, "scope": scope or cfg("teams.default_scope")}


async def divisions() -> dict[int, Division]:
    """Each club's current division (cached with the player table)."""
    if _cache["divisions"] is None:
        async with AsyncSessionFactory() as session:
            _cache["divisions"] = await team_divisions(session)
    return _cache["divisions"]


@router.get("/teams")
async def teams(league: str | None = None, scope: str | None = None) -> list[dict[str, Any]]:
    """Clubs with current players in the chosen scope, under the division each plays in now."""
    from backend.team_scope import in_scope

    table = await _table()
    if table.empty:
        return []
    known = await divisions()
    view = table[table["current"].fillna(False).astype(bool)].drop_duplicates("id")
    counts = view.groupby(["current_team_id", "current_team"]).agg(players=("id", "count")).reset_index()
    out = []
    for r in counts.itertuples(index=False):
        division = known.get(int(r.current_team_id))
        if not in_scope(division, scope) or (league and (division is None or division.league != league.upper())):
            continue
        out.append({"team_id": int(r.current_team_id), "team": r.current_team, "players": int(r.players),
                    "league": division.league if division else None, "tier": division.tier if division else None})
    return sorted(out, key=lambda t: (t["league"] or "", t["team"] or ""))


@router.get("/teams/{team_id}")
async def squad(team_id: int, season: str | None = None) -> dict[str, Any]:
    """The club's current players with their stats for it this season (or `season`), and a best XI."""
    table = await _table()
    if table.empty or team_id not in set(table["team_id"].dropna()):
        raise HTTPException(404, "No player data for this team yet")
    members = table[table["current"].fillna(False).astype(bool) & (table["current_team_id"] == team_id)]
    if members.empty:
        raise HTTPException(404, "No current players for this team")
    club_rows = table[table["team_id"] == team_id]
    label = season if season in set(club_rows["season"]) else \
        club_rows.sort_values("season_start")["season"].iloc[-1]
    this_season = club_rows[club_rows["season"] == label].set_index("id")
    people = members.sort_values("season_start").drop_duplicates("id", keep="last").set_index("id")
    rows = []
    for player_id, p in people.iterrows():
        stats = this_season.loc[player_id] if player_id in this_season.index else None
        rows.append({**p.to_dict(), "id": player_id, "team_id": team_id, "team": p["current_team"], "season": label,
                     **{c: int(stats[c]) if stats is not None else 0 for c in STAT_COLUMNS},
                     "last_played": stats["last_played"] if stats is not None else p["last_played"]})
    squad_frame = pd.DataFrame(rows).sort_values(["minutes", "career_minutes"], ascending=False)
    eligible = squad_frame[squad_frame["career_minutes"] >= cfg("players.min_minutes_for_xi")]
    xi, used = [], set()
    for group, count in cfg("players.formation").items():
        pick = eligible[(eligible["position"] == group) & ~eligible["id"].isin(used)].nlargest(count, "impact")
        xi += [{**r, "slot": group} for r in _records(pick)]
        used |= set(pick["id"])
    outfield = "-".join(str(n) for g, n in cfg("players.formation").items() if g != "GK")
    return {
        "team_id": team_id, "team": squad_frame["team"].iloc[0], "league": people["current_league"].iloc[0],
        "season": label, "squad": _records(squad_frame), "best_xi": xi,
        "best_xi_impact": round(sum(p["impact"] for p in xi), 3),
        "note": f"Best XI = the highest with/without impact per position ({outfield}) among current players "
                f"with {cfg('players.min_minutes_for_xi')}+ minutes in our data.",
    }
