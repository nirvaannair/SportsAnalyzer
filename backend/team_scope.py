"""Which division each club plays in now, and which clubs a page shows (the team scope filter).

A club's division = the tracked league it plays in during its latest season in our data (the
competition with most of its matches that season). It is *current* when that season is the latest one
any tracked league has, so clubs that dropped out of the tracked leagues (relegated to a third tier,
folded) keep their history but have no current division. A listed match that got no result within
results.no_result_void_hours doesn't count: it was filed under the wrong league or never played.

Scopes come from settings ([teams.scopes]): each lists the league tiers it keeps (tier 1 = top
divisions, 2 = second tiers); an empty list keeps every club we hold, current or not. The Players and
Team news pages filter with them (default teams.default_scope).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.settings import cfg


@dataclass(frozen=True)
class Division:
    league: str
    tier: int
    season_start: int
    current: bool


def league_tiers() -> dict[str, int]:
    return {lg["code"]: int(lg["tier"]) for lg in cfg("leagues")}


def scope_tiers(scope: str | None) -> set[int] | None:
    """Tiers a scope keeps; None = no filter (every club, current or not)."""
    scopes = cfg("teams.scopes")
    chosen = scopes.get(scope or cfg("teams.default_scope")) or scopes[cfg("teams.default_scope")]
    tiers = set(chosen.get("tiers") or [])
    return tiers or None


def in_scope(division: Division | None, scope: str | None) -> bool:
    tiers = scope_tiers(scope)
    if tiers is None:
        return True
    return division is not None and division.current and division.tier in tiers


def league_in_scope(league: str | None, scope: str | None) -> bool:
    """For rows that carry their own league (a player's season at a club): is that league's tier kept?"""
    tiers = scope_tiers(scope)
    return tiers is None or (league is not None and league_tiers().get(league) in tiers)


def divisions_from_rows(rows: list[tuple[int, int, str, int]]) -> dict[int, Division]:
    """rows: (team id, season start year, league code, matches). -> team id -> Division."""
    tiers = league_tiers()
    latest_season = max((season for _, season, league, _ in rows if league in tiers), default=None)
    best: dict[int, tuple[int, int, str]] = {}  # team -> (season, matches, league)
    for team, season, league, n in rows:
        if league not in tiers:
            continue
        key = (season, n, league)
        if team not in best or key[:2] > best[team][:2]:
            best[int(team)] = key
    return {team: Division(league=league, tier=tiers[league], season_start=season, current=season == latest_season)
            for team, (season, _, league) in best.items()}


def league_clubs(divisions: dict[int, Division], names: dict[int, frozenset[str]], league: str) -> dict[int, frozenset[str]]:
    """The clubs playing in a league this season, with every name we know for each (identity.team_resolver)."""
    return {team: names[team] for team, d in divisions.items() if d.current and d.league == league and team in names}


async def team_divisions(session: AsyncSession) -> dict[int, Division]:
    since = datetime.now(UTC).date() - timedelta(hours=cfg("results.no_result_void_hours"))
    rows = (await session.execute(text("""
        WITH real AS (SELECT home_team_id, away_team_id, season_id, competition_id FROM matches
                      WHERE status = 'finished' OR match_date >= :since)
        SELECT t.team, s.start_year, c.code, count(*)
        FROM (SELECT home_team_id AS team, season_id, competition_id FROM real
              UNION ALL SELECT away_team_id, season_id, competition_id FROM real) t
        JOIN seasons s ON s.id = t.season_id JOIN competitions c ON c.id = t.competition_id
        GROUP BY 1, 2, 3
    """), {"since": since})).all()
    return divisions_from_rows([(int(a), int(b), str(c), int(d)) for a, b, c, d in rows])
