"""Is a Stake price safe to bet? One check, used when a strategy builds a slip and again just before the
helper sends a real bet (an order approved earlier may have gone stale).

A leg is bettable only if all of these hold:
  * it is a real match: never Stake's simulated / virtual football (SRL leagues, stake.simulated_markers);
  * the outcome is open on Stake (active) at its last refresh, and, if strategies.real.price_max_age_minutes is
    set (0 = no limit, the default), its price was refreshed that recently;
  * Stake's fixture hasn't kicked off (strategies.min_minutes_before_kickoff) and starts when our match does
    (strategies.real.kickoff_tolerance_minutes; same day when we don't know our kick-off time);
  * it is the same fixture: same league, and Stake's home and away teams are ours, home to home and away to
    away: each name fits one of the names we know for that club (stake.min_team_similarity) and no other club
    of the league as well, so a swapped or wrong link can't place a bet on the wrong side or the wrong game;
  * our match is still upcoming, and both teams play in a division we analyse this season
    (strategies.real.team_scope, backend/team_scope.py) in the league of this match.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from backend.core.settings import cfg
from backend.database.models import Competition, Match, StakeFixture, StakeOutcome, Team
from backend.execution.stake_parse import is_simulated
from backend.identity.team_resolver import club_names, is_club
from backend.team_scope import Division, in_scope, league_clubs, team_divisions

SIMULATED = "simulated (SRL / virtual) fixture, not a real match"
SUSPENDED = "market closed or suspended on Stake"
STALE = "Stake price not refreshed recently"
# Problems that can clear up by themselves before kick-off (Stake reopens a market, the next price refresh): an order
# the owner approved by hand waits through them instead of being blocked for good (code review R13).
CAN_CLEAR = (SUSPENDED, STALE)


@dataclass(frozen=True)
class LegRow:
    outcome_id: str
    market_code: str | None
    specifiers: str | None
    selection: str | None
    price: float | None
    active: bool | None
    seen_at: datetime
    fixture_name: str
    fixture_start: datetime | None
    fixture_league: str | None
    stake_home: str | None
    stake_away: str | None
    match_id: int
    match_status: str
    match_date: date
    match_kickoff: datetime | None
    match_league: str
    home_id: int
    away_id: int
    home: str
    away: str
    fixture_tournament: str | None = None
    fixture_country: str | None = None


def leg_problem(row: LegRow, now: datetime, max_age: timedelta | None, divisions: dict[int, Division],
                names: dict[int, frozenset[str]] | None = None) -> str | None:
    """Why this Stake price must not be bet, or None if it is fine. names: every name we know for each club
    (club_names); without it, our own names of the two teams."""
    if is_simulated(row.fixture_name, row.fixture_tournament, row.fixture_country, row.stake_home, row.stake_away):
        return SIMULATED
    if not row.active or not row.price:
        return SUSPENDED
    if max_age is not None and row.seen_at < now - max_age:
        return STALE
    if row.fixture_start is None:
        return "Stake kick-off unknown"
    if row.fixture_start <= now + timedelta(minutes=cfg("strategies.min_minutes_before_kickoff")):
        return "kicked off (or about to) on Stake"
    if row.match_status != "scheduled":
        return "our match is no longer upcoming"
    if row.match_kickoff is not None:
        if abs(row.fixture_start - row.match_kickoff) > timedelta(minutes=cfg("strategies.real.kickoff_tolerance_minutes")):
            return "Stake's kick-off time differs from ours"
    elif abs((row.fixture_start.date() - row.match_date).days) > 1:
        return "Stake's date differs from ours"
    if row.fixture_league != row.match_league:
        return "Stake lists it in another league"
    clubs = league_clubs(divisions, names or {}, row.match_league)
    clubs[row.home_id] = clubs.get(row.home_id, frozenset()) | {row.home}
    clubs[row.away_id] = clubs.get(row.away_id, frozenset()) | {row.away}
    minimum = cfg("stake.min_team_similarity")
    if not (is_club(row.stake_home, row.home_id, clubs, minimum) and is_club(row.stake_away, row.away_id, clubs, minimum)):
        return "Stake's home/away teams don't match ours"
    scope = cfg("strategies.real.team_scope")
    for team in (row.home_id, row.away_id):
        division = divisions.get(team)
        if not in_scope(division, scope) or division.league != row.match_league:
            return "a team outside the leagues we analyse"
    return None


async def leg_rows(session: AsyncSession, *, match_ids: list[int] | None = None,
                   outcome_ids: list[str] | None = None) -> list[LegRow]:
    """Stake outcomes on fixtures linked to our matches, with everything leg_problem needs."""
    home, away = aliased(Team), aliased(Team)
    query = (select(StakeOutcome, StakeFixture, Match, Competition.code, home.name, away.name)
             .join(StakeFixture, StakeFixture.id == StakeOutcome.stake_fixture_id)
             .join(Match, Match.id == StakeFixture.match_id)
             .join(Competition, Competition.id == Match.competition_id)
             .join(home, home.id == Match.home_team_id).join(away, away.id == Match.away_team_id)
             .where(StakeOutcome.selection.is_not(None)))
    if match_ids is not None:
        query = query.where(StakeFixture.match_id.in_(match_ids or [-1]))
    if outcome_ids is not None:
        query = query.where(StakeOutcome.outcome_id.in_(outcome_ids or ["-"]))
    rows = (await session.execute(query)).all()
    return [LegRow(outcome_id=o.outcome_id, market_code=o.market_code, specifiers=o.specifiers, selection=o.selection,
                   price=o.price, active=o.active, seen_at=o.seen_at, fixture_name=f.name, fixture_start=f.start_time,
                   fixture_league=f.league_code, stake_home=f.home_name, stake_away=f.away_name, match_id=m.id,
                   match_status=m.status, match_date=m.match_date, match_kickoff=m.kickoff_at, match_league=code,
                   home_id=m.home_team_id, away_id=m.away_team_id, home=h, away=a,
                   fixture_tournament=f.tournament, fixture_country=f.country)
            for o, f, m, code, h, a in rows]


def max_age(real: bool) -> timedelta | None:
    """How old a Stake price may be; None = no limit (real money with price_max_age_minutes = 0)."""
    if real:
        minutes = cfg("strategies.real.price_max_age_minutes")
        return timedelta(minutes=minutes) if minutes else None
    return timedelta(hours=cfg("strategies.stake_price_max_age_hours"))


async def bettable_legs(session: AsyncSession, match_ids: list[int], real: bool,
                        rejected: Counter | None = None) -> list[LegRow]:
    """The Stake outcomes on these matches that pass every check (`rejected` counts why the others didn't)."""
    rows = await leg_rows(session, match_ids=match_ids)
    if not rows:
        return []
    divisions, names = await team_divisions(session), await club_names(session)
    now, age = datetime.now(rows[0].seen_at.tzinfo), max_age(real)
    ok = []
    for row in rows:
        problem = leg_problem(row, now, age, divisions, names)
        if problem is None:
            ok.append(row)
        elif rejected is not None:
            rejected[problem] += 1
    return ok


@dataclass
class LegCheck:
    """Just before a real bet is sent: what is wrong with its legs (empty = send it), whether every problem can
    clear up by itself before kick-off, and the slip's total price on Stake now (None if a leg has no price)."""
    problems: list[str]
    can_clear: bool
    price: float | None


async def order_problems(session: AsyncSession, outcome_ids: list[str]) -> LegCheck:
    rows = {r.outcome_id: r for r in await leg_rows(session, outcome_ids=outcome_ids)}
    divisions, names = await team_divisions(session), await club_names(session)
    problems, can_clear, price = [], True, 1.0
    for outcome_id in outcome_ids:
        row = rows.get(outcome_id)
        if row is None:
            problems.append("a leg's Stake fixture is no longer linked to one of our matches")
            can_clear, price = False, None
            continue
        price = price * row.price if price is not None and row.price else None
        problem = leg_problem(row, datetime.now(row.seen_at.tzinfo), max_age(True), divisions, names)
        if problem:
            problems.append(f"{row.fixture_name}: {problem}")
            can_clear = can_clear and problem in CAN_CLEAR
    return LegCheck(problems, can_clear and bool(problems), price)


def describe(rejected: Counter) -> str | None:
    if not rejected:
        return None
    parts = ", ".join(f"{reason} ({n})" for reason, n in rejected.most_common())
    return f"{sum(rejected.values())} Stake prices skipped: {parts}"

