"""Squad lists from football-data.org (collected by the API collector, `teams` tasks) -> our clubs.

football-data.org's /competitions/{code}/teams lists every club in a league with its current squad.
The Players page uses them to confirm or correct each player's current club
(backend/models/player_stats.py). The raw responses stay untouched in raw_provider_observations;
this module only reads the newest one per competition and season.

Clubs are matched to ours by name (football-data.org's full and short name against every name we
know for a club: ours and other providers'), only among clubs that play in that league.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.settings import cfg
from backend.database.models import RawProviderObservation
from backend.models.player_stats import SquadList

PROVIDER = "football_data_org"


def _tokens(alias: str) -> set[str]:
    return set(alias.split())


def match_club(names: list[str], aliases: dict[str, int], league_teams: set[int]) -> int | None:
    """Our team id for a club known under `names`, or None if no single club in the league fits."""
    from backend.scraping.news_loader import _alias

    wanted = [a for a in (_alias(n) for n in names if n) if a]
    for alias in wanted:  # an exact known name
        team = aliases.get(alias)
        if team is not None and (not league_teams or team in league_teams):
            return team
    # Otherwise the club in this league whose names share the most words (e.g. "Real Sociedad de Futbol").
    best: dict[int, float] = {}
    for alias, team in aliases.items():
        if league_teams and team not in league_teams:
            continue
        for w in wanted:
            a, b = _tokens(alias), _tokens(w)
            score = len(a & b) / len(a | b) if a | b else 0.0
            best[team] = max(best.get(team, 0.0), score)
    if not best:
        return None
    ranked = sorted(best.items(), key=lambda kv: -kv[1])
    top_team, top = ranked[0]
    runner_up = ranked[1][1] if len(ranked) > 1 else 0.0
    if top >= cfg("players.squad_lists.min_name_overlap") and top > runner_up:
        return top_team
    return None


def squads_from_payload(payload: dict[str, Any], season_start: int, received_at, aliases: dict[str, int],
                        league_teams: set[int]) -> tuple[list[SquadList], list[str]]:
    """(squad lists matched to our clubs, names of clubs we couldn't match)."""
    found, unmatched = [], []
    for club in payload.get("teams") or []:
        names = [club.get("name") or "", club.get("shortName") or ""]
        team = match_club(names, aliases, league_teams)
        if team is None:
            unmatched.append(names[0] or names[1])
            continue
        players = [p.get("name") for p in club.get("squad") or [] if p.get("name")]
        if players:
            found.append(SquadList(team_id=team, season_start=season_start, received_at=received_at, names=players))
    return found, unmatched


async def load_squad_lists(session: AsyncSession, team_league: dict[int, str]) -> tuple[list[SquadList], list[str]]:
    """The newest squad list per club for the current season of each tracked league."""
    from backend.scraping.news_loader import team_aliases

    codes = {lg["football_data_org"]: lg["code"] for lg in cfg("leagues") if lg.get("football_data_org")}
    rows = (await session.execute(
        select(RawProviderObservation.endpoint, RawProviderObservation.request_parameters,
               RawProviderObservation.received_at, RawProviderObservation.payload)
        .where(RawProviderObservation.provider_name == PROVIDER,
               RawProviderObservation.endpoint.like("%/teams"),
               RawProviderObservation.status.in_(("stored", "success")))
        .order_by(RawProviderObservation.received_at.desc()))).all()
    newest: dict[tuple[str, int], tuple] = {}
    for endpoint, params, received_at, payload in rows:
        code = endpoint.rstrip("/").split("/")[-2]
        season = (params or {}).get("season")
        if code in codes and season is not None and (code, int(season)) not in newest:
            newest[(code, int(season))] = (received_at, payload)
    if not newest:
        return [], []
    latest_season = {}
    for code, season in newest:
        latest_season[code] = max(season, latest_season.get(code, season))
    aliases = await team_aliases(session)
    squads: list[SquadList] = []
    unmatched: list[str] = []
    for (code, season), (received_at, payload) in newest.items():
        if season != latest_season[code] or not isinstance(payload, dict):
            continue
        league_teams = {t for t, lg in team_league.items() if lg == codes[code]}
        got, missed = squads_from_payload(payload, season, received_at, aliases, league_teams)
        squads += got
        unmatched += missed
    return squads, unmatched
