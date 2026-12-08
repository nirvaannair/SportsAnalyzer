"""Match times and "today", in the time zone the match dates are written in (code review L5).

Match dates come from football-data.co.uk, whose dates and times are given in each league's `timezone` setting
(UK time for every league today). The laptop runs on India time, so `date.today()` turned to tomorrow at 18:30 UTC:
matches dated "today" in Europe then counted as started, their pending orders expired about 1.5 h before kick-off,
and they dropped out of the candidates. Everything here uses the kick-off time when we have it, else the match
date in its league's zone.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

from backend.core.settings import cfg


def league_zone(code: str | None) -> ZoneInfo:
    """The zone a league's match dates are written in (UTC for a league we don't know)."""
    for league in cfg("leagues"):
        if league["code"] == code and league.get("timezone"):
            return ZoneInfo(league["timezone"])
    return ZoneInfo("UTC")


def league_today(code: str | None, now: datetime | None = None) -> date:
    """Today's date where the league's match dates are written."""
    return (now or datetime.now(UTC)).astimezone(league_zone(code)).date()


def earliest_league_today(now: datetime | None = None) -> date:
    """The earliest "today" over all leagues: a match dated this day or later may still be to come somewhere."""
    now = now or datetime.now(UTC)
    return min([league_today(lg["code"], now) for lg in cfg("leagues")] or [now.date()])


def kickoff_time(kickoff_at: datetime | None, match_date: date, code: str | None) -> datetime:
    """The kick-off time, else the start of the match day in its league's zone."""
    if kickoff_at is not None:
        return kickoff_at if kickoff_at.tzinfo else kickoff_at.replace(tzinfo=UTC)
    return datetime.combine(match_date, time.min, tzinfo=league_zone(code)).astimezone(UTC)


def kicked_off(kickoff_at: datetime | None, match_date: date, code: str | None, now: datetime | None = None) -> bool:
    """Has the match started? From the kick-off time when we have it; else only once its whole day is over in its
    league's zone (a time-less match may be an evening one)."""
    now = now or datetime.now(UTC)
    if kickoff_at is not None:
        return kickoff_time(kickoff_at, match_date, code) <= now
    return match_date < league_today(code, now)
