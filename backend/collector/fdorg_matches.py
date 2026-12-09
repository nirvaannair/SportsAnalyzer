"""Match lists from football-data.org (collected by the API collector, `matches` / `current_matches` tasks).

Two uses:
  * **Final scores** for our league matches (backend/results.py): football-data.org updates scores
    within minutes of the final whistle, so bets, mock bets and the models' self-correction settle
    sooner. Like every results source it only fills a missing score; a disagreement is counted, never
    overwritten.
  * **European matches** (Champions League, from `extra_competitions` in settings) for the `europe`
    feature group (backend/models/features.py): midweek fixture congestion and how a club does
    against clubs from other leagues. Our own match table only holds league matches, so without this
    a club's rest days ignore its Tuesday Champions League game.

Clubs are matched once, inside each league competition, where only that league's clubs are candidates
(squads.match_club); a European match then uses the same football-data.org club id. Clubs from leagues
we don't track (Benfica, PSV...) stay unmatched and are only used as opponents.

The raw responses stay untouched in raw_provider_observations; only the newest one per competition
and season is read. Payloads carry an `odds` entry (a sign-up message): it is never read.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pandas as pd
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.collector.squads import PROVIDER, match_club
from backend.core.settings import cfg
from backend.database.models import Competition, Match, RawProviderObservation, Season

EUROPE_COLUMNS: tuple[str, ...] = ("team_id", "date", "competition", "status", "gf", "ga")


def _league_codes() -> dict[str, str]:
    """football-data.org competition code -> our league code."""
    return {lg["football_data_org"]: lg["code"] for lg in cfg("leagues") if lg.get("football_data_org")}


def _extra_codes() -> dict[str, str]:
    return dict(cfg("collector.providers.football_data_org").get("extra_competitions") or {})


def parse_matches(payload: Any) -> list[dict[str, Any]]:
    """The fields we use from one /competitions/{code}/matches answer (no odds, no referees)."""
    out = []
    matches = payload.get("matches") if isinstance(payload, dict) else None
    for m in matches or []:
        home, away = m.get("homeTeam") or {}, m.get("awayTeam") or {}
        score = m.get("score") or {}
        # After extra time fullTime holds the 120-minute score; regularTime is the 90-minute one, which every market
        # here is settled on (code review L11). None when a longer match has no regularTime.
        regular = score.get("duration") in (None, *cfg("results.fdorg_regular_durations"))
        full = (score.get("fullTime") if regular else score.get("regularTime")) or {}
        try:
            when = datetime.fromisoformat(str(m.get("utcDate")).replace("Z", "+00:00"))
        except ValueError:
            continue
        out.append({
            "id": m.get("id"), "when": when, "status": m.get("status"), "stage": m.get("stage"),
            "duration": (m.get("score") or {}).get("duration"),
            "home": {"id": home.get("id"), "names": [home.get("name") or "", home.get("shortName") or ""]},
            "away": {"id": away.get("id"), "names": [away.get("name") or "", away.get("shortName") or ""]},
            "home_goals": full.get("home"), "away_goals": full.get("away"),
        })
    return out


async def newest_payloads(session: AsyncSession) -> dict[tuple[str, int], Any]:
    """(competition code, season) -> the newest stored match list. Postgres picks the newest copy of each request
    (DISTINCT ON), instead of every stored copy being loaded and all but one thrown away (code review D8)."""
    rows = (await session.execute(
        select(RawProviderObservation.endpoint, RawProviderObservation.request_parameters,
               RawProviderObservation.payload)
        .where(RawProviderObservation.provider_name == PROVIDER,
               RawProviderObservation.endpoint.like("%/matches"),
               RawProviderObservation.status.in_(("stored", "success")))
        .distinct(RawProviderObservation.endpoint, RawProviderObservation.request_parameters)
        .order_by(RawProviderObservation.endpoint, RawProviderObservation.request_parameters,
                  RawProviderObservation.received_at.desc()))).all()
    newest: dict[tuple[str, int], Any] = {}
    for endpoint, params, payload in rows:
        code = endpoint.rstrip("/").split("/")[-2]
        season = (params or {}).get("season")
        if season is not None and (code, int(season)) not in newest:
            newest[(code, int(season))] = payload
    return newest


async def _league_season_teams(session: AsyncSession) -> dict[tuple[str, int], set[int]]:
    """(our league code, season start year) -> the clubs that played in it."""
    rows = (await session.execute(
        select(Competition.code, Season.start_year, Match.home_team_id, Match.away_team_id)
        .join(Competition, Competition.id == Match.competition_id)
        .join(Season, Season.id == Match.season_id))).all()
    out: dict[tuple[str, int], set[int]] = {}
    for league, season, home, away in rows:
        out.setdefault((league, int(season)), set()).update((home, away))
    return out


async def club_map(session: AsyncSession, payloads: dict[tuple[str, int], Any]) -> dict[int, int]:
    """football-data.org club id -> our team id, matched inside each league competition and season
    (only clubs that played in that league that season are candidates)."""
    from backend.scraping.news_loader import team_aliases

    codes = _league_codes()
    aliases = await team_aliases(session)
    teams = await _league_season_teams(session)
    found: dict[int, int] = {}
    for (code, season), payload in sorted(payloads.items(), key=lambda kv: -kv[0][1]):  # newest season first
        league = codes.get(code)
        if league is None:
            continue
        candidates = teams.get((league, season)) or {t for (lg, _s), ts in teams.items() if lg == league for t in ts}
        for m in parse_matches(payload):
            for side in (m["home"], m["away"]):
                if side["id"] is None or side["id"] in found:
                    continue
                team = match_club(side["names"], aliases, candidates)
                if team is not None:
                    found[side["id"]] = team
    return found


# ---------------------------------------------------------------------------
# Final scores
# ---------------------------------------------------------------------------

async def apply_results(session: AsyncSession, today: date | None = None) -> dict[str, int]:
    """Finished league matches of the last `results.days_back` days -> scores on our matches."""
    from backend.results import apply_result

    today = today or date.today()
    since = datetime.combine(today - timedelta(days=cfg("results.days_back")), datetime.min.time(), tzinfo=UTC)
    payloads = await newest_payloads(session)
    codes = _league_codes()
    league_payloads = {k: v for k, v in payloads.items() if k[0] in codes}
    if not league_payloads:
        return {}
    clubs = await club_map(session, league_payloads)
    finals = set(cfg("results.fdorg_final_statuses"))
    tolerance = timedelta(days=cfg("results.fdorg_date_tolerance_days"))
    counts: dict[str, int] = {}

    def tally(outcome: str) -> None:
        counts[outcome] = counts.get(outcome, 0) + 1

    from backend.settlement import apply_status, source_state

    for _key, payload in league_payloads.items():
        for m in parse_matches(payload):
            if m["when"] < since:
                continue
            state = source_state("football_data_org", m["status"])  # cancelled / postponed (code review L3)
            if m["status"] not in finals and state is None:
                continue
            if state is None and (m["home_goals"] is None or m["away_goals"] is None):
                tally("no_score")
                continue
            home, away = clubs.get(m["home"]["id"]), clubs.get(m["away"]["id"])
            if home is None or away is None:
                tally("unmatched_team")
                continue
            day = m["when"].date()
            match_id = (await session.execute(
                select(Match.id).where(Match.home_team_id == home, Match.away_team_id == away,
                                       Match.match_date.between(day - tolerance, day + tolerance))
                .limit(1))).scalar_one_or_none()
            if match_id is None:
                tally("no_match")
                continue
            if state is not None:
                tally(await apply_status(session, match_id, "football_data_org", m["status"]))
                continue
            tally(await apply_result(session, match_id, int(m["home_goals"]), int(m["away_goals"]),
                                     "football-data.org"))
    await session.flush()
    return counts


# ---------------------------------------------------------------------------
# European matches (model inputs)
# ---------------------------------------------------------------------------

async def load_europe(session: AsyncSession) -> pd.DataFrame:
    """One row per (our club, European match): date, competition, status and the score from the club's side.

    Scheduled matches are included (their date is known weeks ahead), so features can see an upcoming
    midweek game; goals are only filled for finished ones. Never odds."""
    payloads = await newest_payloads(session)
    extra = _extra_codes()
    if not any(code in extra for code, _ in payloads):
        return pd.DataFrame(columns=list(EUROPE_COLUMNS))
    clubs = await club_map(session, {k: v for k, v in payloads.items() if k[0] in _league_codes()})
    records = []
    seen: set[Any] = set()
    for (code, _season), payload in payloads.items():
        if code not in extra:
            continue
        for m in parse_matches(payload):
            if m["id"] in seen:
                continue
            seen.add(m["id"])
            finished = m["status"] in cfg("results.fdorg_final_statuses") and m["home_goals"] is not None
            for me, gf, ga in ((m["home"], m["home_goals"], m["away_goals"]),
                               (m["away"], m["away_goals"], m["home_goals"])):
                team = clubs.get(me["id"])
                if team is None:
                    continue
                records.append({"team_id": team, "date": pd.Timestamp(m["when"].date()), "competition": code,
                                "status": "finished" if finished else "scheduled",
                                "gf": float(gf) if finished else None, "ga": float(ga) if finished else None})
    return pd.DataFrame.from_records(records, columns=list(EUROPE_COLUMNS))
