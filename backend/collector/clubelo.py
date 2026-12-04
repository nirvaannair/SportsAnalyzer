"""ClubElo (api.clubelo.com): free club Elo ratings for every European club, back to the 1940s.

Collected by the API collector (provider "clubelo", CSV answers kept as text in the raw store):
  * `snapshot`: today's ratings of every club (endpoint = the date), one request a day;
  * `club_history`: the full rating history of each club in our countries and divisions (endpoint = the
    club's name without spaces), queued after a snapshot is stored and fetched again weekly.
Clubs are matched to ours by name (squads.match_club), only among clubs that played in a league of that
country, with settings aliases for names the matcher can't place.

The ratings feed the "clubelo" feature group (backend/models/extra_inputs.py) only once settings say
ClubElo's method was checked to be free of bookmaker odds (verified_odds_free): until then nothing
from it reaches a model.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pandas as pd
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.settings import cfg
from backend.database.models import CollectorTask, Competition, Match, RawProviderObservation

PROVIDER = "clubelo"
RATING_COLUMNS: tuple[str, ...] = ("team_id", "from", "to", "elo")


def _settings() -> dict[str, Any]:
    return cfg(f"collector.providers.{PROVIDER}")


def _csv(payload: Any) -> pd.DataFrame:
    from backend.models.extra_inputs import clubelo_csv

    text = payload.get("csv") if isinstance(payload, dict) else None
    try:
        return clubelo_csv(text or "")
    except (ValueError, pd.errors.ParserError):
        return clubelo_csv("")


def wanted_clubs(snapshot: pd.DataFrame) -> list[str]:
    """Clubs in our countries and divisions from a snapshot answer."""
    settings = _settings()
    countries = set(settings["countries"].values())
    if snapshot.empty or not {"Club", "Country", "Level"} <= set(snapshot.columns):
        return []
    rows = snapshot[snapshot["Country"].isin(countries) & (snapshot["Level"] <= settings["max_level"])]
    return sorted({str(c) for c in rows["Club"].dropna()})


def history_endpoint(club: str) -> str:
    return club.replace(" ", "")


async def queue_histories(session: AsyncSession, payload: Any) -> int:
    """After a snapshot: one club_history request per club we care about (existing ones are kept)."""
    settings = _settings()
    history = settings["history"]
    rows = [{"provider": PROVIDER, "kind": history["kind"], "endpoint": history_endpoint(club), "params": {},
             "label": f"{history['label']}: {club}", "priority": history["priority"], "status": "pending"}
            for club in wanted_clubs(_csv(payload))]
    if not rows:
        return 0
    statement = insert(CollectorTask).values(rows).on_conflict_do_nothing(
        constraint="uq_collector_tasks_request").returning(CollectorTask.id)
    return len((await session.execute(statement)).all())


async def _country_teams(session: AsyncSession) -> dict[str, set[int]]:
    """ClubElo country code -> our clubs that played in a league of that country."""
    countries = _settings()["countries"]
    league_country = {lg["code"]: countries.get(lg["country"]) for lg in cfg("leagues")}
    rows = (await session.execute(select(Competition.code, Match.home_team_id, Match.away_team_id)
                                  .join(Competition, Competition.id == Match.competition_id)
                                  .distinct())).all()
    out: dict[str, set[int]] = {}
    for code, home, away in rows:
        country = league_country.get(code)
        if country:
            out.setdefault(country, set()).update((home, away))
    return out


async def load_ratings(session: AsyncSession) -> pd.DataFrame:
    """Rating history rows (team_id, from, to, elo) of every club matched to ours (newest answer per club)."""
    from backend.collector.squads import match_club
    from backend.scraping.news_loader import team_aliases

    kind = _settings()["history"]["kind"]
    rows = (await session.execute(select(RawProviderObservation.endpoint, RawProviderObservation.payload)
                                  .where(RawProviderObservation.provider_name == PROVIDER,
                                         RawProviderObservation.entity_type == kind,
                                         RawProviderObservation.status.in_(("stored", "success")))
                                  .order_by(RawProviderObservation.received_at.desc()))).all()
    if not rows:
        return pd.DataFrame(columns=list(RATING_COLUMNS))
    aliases = await team_aliases(session)
    teams = await _country_teams(session)
    extra = _settings().get("aliases") or {}
    parts, seen, taken = [], set(), set()
    for endpoint, payload in rows:
        if endpoint in seen:
            continue
        seen.add(endpoint)
        history = _csv(payload)
        if history.empty or not {"Club", "Country", "Elo", "From", "To"} <= set(history.columns):
            continue
        club, country = str(history["Club"].iloc[-1]), str(history["Country"].iloc[-1])
        team = match_club([extra.get(club, club), club], aliases, teams.get(country, set()))
        if team is None or team in taken:
            continue
        taken.add(team)
        parts.append(pd.DataFrame({"team_id": team, "from": pd.to_datetime(history["From"], errors="coerce"),
                                   "to": pd.to_datetime(history["To"], errors="coerce"),
                                   "elo": pd.to_numeric(history["Elo"], errors="coerce")}))
    if not parts:
        return pd.DataFrame(columns=list(RATING_COLUMNS))
    return pd.concat(parts, ignore_index=True).dropna()


async def unmatched_clubs(session: AsyncSession) -> list[str]:
    """Clubs with a stored history that no club of ours matched (add them to settings aliases)."""
    from backend.collector.squads import match_club
    from backend.scraping.news_loader import team_aliases

    aliases, teams = await team_aliases(session), await _country_teams(session)
    extra = _settings().get("aliases") or {}
    missed = []
    for (payload,) in (await session.execute(select(RawProviderObservation.payload).where(
            RawProviderObservation.provider_name == PROVIDER,
            RawProviderObservation.entity_type == _settings()["history"]["kind"]))).all():
        history = _csv(payload)
        if history.empty or "Club" not in history:
            continue
        club, country = str(history["Club"].iloc[-1]), str(history["Country"].iloc[-1])
        if match_club([extra.get(club, club), club], aliases, teams.get(country, set())) is None:
            missed.append(club)
    return sorted(set(missed))


def snapshot_task_date() -> str:
    return datetime.now(UTC).date().isoformat()
