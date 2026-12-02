"""Teams: the scope filter (which divisions a page shows) and the player-to-club map.

  GET /api/teams/scopes          the scopes from settings and the default
  GET /api/teams?scope=top       clubs in the scope with their current division and mapped players
  GET /api/teams/{id}/players    the club's players from player_teams (current club, latest season there)
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from fastapi import APIRouter, HTTPException
from sqlalchemy import select

from backend.database.engine import AsyncSessionFactory
from backend.database.models import Player, PlayerTeam, Team
from backend.team_scope import in_scope, scopes_view, team_divisions

router = APIRouter(prefix="/api/teams")


@router.get("/scopes")
async def scopes() -> dict[str, Any]:
    return scopes_view()


@router.get("")
async def teams(scope: str | None = None, league: str | None = None) -> dict[str, Any]:
    async with AsyncSessionFactory() as session:
        known = await team_divisions(session)
        names = dict((await session.execute(select(Team.id, Team.name))).all())
        mapped = Counter(team for (team,) in (await session.execute(
            select(PlayerTeam.team_id).where(PlayerTeam.current))).all())
    rows = []
    for team_id, division in known.items():
        if not in_scope(division, scope) or (league and division.league != league.upper()):
            continue
        rows.append({"team_id": team_id, "team": names.get(team_id), "league": division.league,
                     "tier": division.tier, "season_start": division.season_start, "current": division.current,
                     "players": mapped.get(team_id, 0)})
    rows.sort(key=lambda r: (r["tier"], r["league"], r["team"] or ""))
    return {"scope": scope or scopes_view()["default"], "total": len(rows), "teams": rows}


@router.get("/{team_id}/players")
async def team_players(team_id: int, current: bool = True) -> dict[str, Any]:
    async with AsyncSessionFactory() as session:
        team = await session.get(Team, team_id)
        if team is None:
            raise HTTPException(404, "Team not found")
        query = (select(PlayerTeam, Player.name).join(Player, Player.id == PlayerTeam.player_id)
                 .where(PlayerTeam.team_id == team_id).order_by(PlayerTeam.minutes.desc()))
        if current:
            query = query.where(PlayerTeam.current)
        rows = (await session.execute(query)).all()
    return {"team_id": team_id, "team": team.name, "players": [
        {"player_id": m.player_id, "name": name, "current": m.current, "source": m.source, "season": m.season,
         "apps": m.apps, "minutes": m.minutes, "last_played": m.last_played, "league": m.league}
        for m, name in rows]}
