"""Final scores from fast sources, so bets, mock bets and the models' self-correction settle
within hours of the final whistle instead of waiting days for football-data.co.uk.

Sources, first one to report wins; later ones are only compared (disagreements are counted
and shown on the dashboard, never silently overwritten):
  * ESPN: the Scrapy crawl of recent results (backend/scraping) already holds the final score
    of every completed fixture; matches are linked through the ESPN match mapping.
  * football-data.org: the API collector re-fetches the current season's match lists every few
    hours (`refresh_days.current_matches`); backend/collector/fdorg_matches.py reads the scores.
  * API-Football: the collector re-fetches the current season's fixture lists about every hour
    (`refresh_days.current_fixtures`, Pro plan); backend/collector/af_details.py reads the scores.
  * Stake: the helper re-sends Stake's own fixture-page request (learned in Learn mode) from
    the owner's logged-in tab for linked fixtures that kicked off a while ago, and posts the
    answer back. Read-only; it never bets.
  * football-data.co.uk: the current season's results file is re-imported automatically
    every `results.fdcuk_every_hours`. It overwrites the row with the full record (shots,
    corners, closing odds), so it stays the reference source for model training.

Results are facts about the match, not odds: nothing here reads or stores prices.
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import and_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.settings import cfg
from backend.database.models import (
    AppSetting,
    Match,
    ProviderEntityMapping,
    ScrapedItem,
    StakeFixture,
    StakeOperation,
)
from backend.identity.mappings import MappingStatus

log = logging.getLogger("sportsanalyzer.results")
STATE_KEY = "results"


async def _state(session: AsyncSession) -> dict[str, Any]:
    row = await session.get(AppSetting, STATE_KEY)
    return dict(row.value) if row and isinstance(row.value, dict) else {}


async def _save_state(session: AsyncSession, patch: dict[str, Any]) -> None:
    """Write only these top-level keys, merged into what is stored (jsonb ||): the results step and the Stake
    helper's answers both write this setting, and a whole-value write lost the other's update (code review L11)."""
    statement = insert(AppSetting).values(key=STATE_KEY, value=patch)
    await session.execute(statement.on_conflict_do_update(
        index_elements=["key"], set_={"value": AppSetting.value.op("||")(statement.excluded.value)}))


async def apply_result(session: AsyncSession, match_id: int, home_goals: int, away_goals: int,
                       source: str, now: datetime | None = None) -> str:
    """Write a final score onto a scheduled match. Returns set | same | conflict | skipped."""
    now = now or datetime.now(UTC)
    match = await session.get(Match, match_id)
    if match is None:
        return "skipped"
    kickoff = match.kickoff_at or datetime.combine(match.match_date, datetime.min.time(), tzinfo=UTC)
    if kickoff > now:  # never "finish" a match that hasn't started (bad link or bad data)
        return "skipped"
    if match.status == "finished" and match.home_goals is not None and match.away_goals is not None:
        if (match.home_goals, match.away_goals) == (home_goals, away_goals):
            return "same"
        log.warning("result conflict on match %s: have %s-%s, %s says %s-%s", match_id,
                    match.home_goals, match.away_goals, source, home_goals, away_goals)
        return "conflict"
    match.home_goals, match.away_goals, match.status = home_goals, away_goals, "finished"
    match.stats = {**(match.stats or {}), "result_source": source}
    return "set"


def _tally(counts: dict[str, int], outcome: str) -> None:
    counts[outcome] = counts.get(outcome, 0) + 1


async def apply_espn_results(session: AsyncSession, today: date | None = None) -> dict[str, int]:
    """Completed ESPN fixtures from the last `results.days_back` days -> linked matches; cancelled and postponed
    ones -> their match's status (backend/settlement.py, code review L3)."""
    from backend.settlement import apply_status

    today = today or date.today()
    cutoff = (today - timedelta(days=cfg("results.days_back"))).isoformat()
    finals = set(cfg("results.espn_final_statuses"))
    states = [*cfg("results.void_statuses").get("espn", []), *cfg("results.postponed_statuses").get("espn", [])]
    rows = (await session.execute(
        select(ScrapedItem.data, ProviderEntityMapping.canonical_id)
        .join(ProviderEntityMapping, and_(
            ProviderEntityMapping.provider_name == "espn",
            ProviderEntityMapping.entity_type == "match",
            ProviderEntityMapping.status == MappingStatus.ACTIVE.value,
            ProviderEntityMapping.provider_entity_id == ScrapedItem.data["event_id"].astext))
        .where(ScrapedItem.spider == "espn_matches", ScrapedItem.item_type == "fixture",
               (ScrapedItem.data["completed"].astext == "true") | ScrapedItem.data["status"].astext.in_(states),
               ScrapedItem.data["date"].astext >= cutoff)
    )).all()
    counts: dict[str, int] = {}
    for data, match_id in rows:
        home, away = data.get("home") or {}, data.get("away") or {}
        if data.get("status") in states and match_id is not None:
            _tally(counts, await apply_status(session, match_id, "espn", data.get("status")))
            continue
        if data.get("status") not in finals or match_id is None:
            _tally(counts, "not_final")
            continue
        try:
            hg, ag = int(home["score"]), int(away["score"])
        except (KeyError, TypeError, ValueError):
            _tally(counts, "no_score")
            continue
        _tally(counts, await apply_result(session, match_id, hg, ag, "espn"))
    await session.flush()
    return counts


# ---------------------------------------------------------------------------
# Stake
# ---------------------------------------------------------------------------

async def stake_result_requests(session: AsyncSession, now: datetime | None = None) -> list[dict[str, Any]] | None:
    """Stake's fixture-page request for linked fixtures that should be over but have no result,
    at most `results.stake_batch` per `results.stake_every_minutes`."""
    now = now or datetime.now(UTC)
    state = await _state(session)
    last = state.get("stake_requested_at")
    if last and now - datetime.fromisoformat(last) < timedelta(minutes=cfg("results.stake_every_minutes")):
        return None
    op = (await session.execute(select(StakeOperation).where(
        StakeOperation.operation_name == cfg("results.stake_operation")))).scalar_one_or_none()
    if op is None:
        return None
    rows = (await session.execute(
        select(StakeFixture.id, StakeFixture.slug)
        .join(Match, Match.id == StakeFixture.match_id)
        .where(Match.status == "scheduled", StakeFixture.slug.is_not(None),
               StakeFixture.start_time <= now - timedelta(minutes=cfg("results.stake_after_minutes")),
               StakeFixture.start_time >= now - timedelta(days=cfg("results.days_back")))
        .order_by(StakeFixture.start_time.desc())
        .limit(cfg("results.stake_batch"))
    )).all()
    await _save_state(session, {"stake_requested_at": now.isoformat()})
    if not rows:
        return None
    return [{"fixture_id": fixture_id, "request": {
        "operationName": op.operation_name, "query": op.query,
        "variables": {**(op.sample_variables or {}), "fixture": slug}}} for fixture_id, slug in rows]


def _find_fixture(node: Any) -> dict[str, Any] | None:
    """The first object in a Stake answer that has an eventStatus (the fixture itself)."""
    if isinstance(node, dict):
        if isinstance(node.get("eventStatus"), dict):
            return node
        for value in node.values():
            found = _find_fixture(value)
            if found:
                return found
    elif isinstance(node, list):
        for value in node:
            found = _find_fixture(value)
            if found:
                return found
    return None


def parse_stake_result(data: Any) -> dict[str, Any] | None:
    """{fixture_id, match_status, fixture_status, home, away, final} from a fixture-page answer."""
    fixture = _find_fixture(data)
    if fixture is None:
        return None
    event = fixture["eventStatus"]
    match_status, fixture_status = event.get("matchStatus"), fixture.get("status")
    try:
        home, away = int(event["homeScore"]), int(event["awayScore"])
    except (KeyError, TypeError, ValueError):
        home = away = None
    def among(word: Any, key: str) -> bool:  # Stake's words in any case (code review L11)
        return str(word or "").strip().lower() in {w.lower() for w in cfg(key)}

    final = (among(match_status, "results.stake_final_match_statuses")
             or among(fixture_status, "results.stake_final_fixture_statuses"))
    # After extra time or penalties Stake's score is not the 90-minute score every market here is settled on
    # (code review L11); the other sources give that one.
    extra_time = among(match_status, "results.stake_extra_time_statuses")
    return {"fixture_id": fixture.get("id"), "match_status": match_status, "fixture_status": fixture_status,
            "home": home, "away": away, "extra_time": extra_time,
            "final": bool(final and not extra_time and home is not None and away is not None)}


async def apply_stake_answer(session: AsyncSession, fixture_id: str, data: Any) -> dict[str, Any]:
    parsed = parse_stake_result(data)
    state = await _state(session)
    seen = state.setdefault("stake_statuses_seen", {})  # which status words Stake uses (for settings)
    outcome = "unreadable"
    if parsed:
        key = f"{parsed['match_status']}/{parsed['fixture_status']}"
        seen[key] = seen.get(key, 0) + 1
        outcome = "extra_time" if parsed["extra_time"] else "not_final"
        if parsed["final"]:
            fixture = await session.get(StakeFixture, fixture_id)  # the fixture we asked about (ids in the answer can differ)
            outcome = "unlinked" if fixture is None or fixture.match_id is None else await apply_result(
                session, fixture.match_id, parsed["home"], parsed["away"], "stake")
    counts = state.setdefault("stake_counts", {})
    counts[outcome] = counts.get(outcome, 0) + 1
    last = {"at": datetime.now(UTC).isoformat(), "fixture_id": fixture_id, "outcome": outcome,
            **({k: parsed[k] for k in ("match_status", "fixture_status", "home", "away")} if parsed else {})}
    await _save_state(session, {"stake_statuses_seen": seen, "stake_counts": counts, "stake_last": last})
    await session.flush()
    return {"outcome": outcome, **(parsed or {})}


# ---------------------------------------------------------------------------
# One automation step
# ---------------------------------------------------------------------------

async def _espn(session: AsyncSession) -> dict[str, Any]:
    return await apply_espn_results(session)


async def _fdorg(session: AsyncSession) -> dict[str, Any]:
    from backend.collector.fdorg_matches import apply_results as apply_fdorg_results

    return await apply_fdorg_results(session)


async def _api_football(session: AsyncSession) -> dict[str, Any]:
    from backend.collector.af_details import apply_kickoffs, apply_statuses
    from backend.collector.af_details import apply_results as apply_af_results

    af = await apply_af_results(session)
    statuses = await apply_statuses(session)
    kickoffs = await apply_kickoffs(session)
    return {**af, **({"statuses": statuses} if statuses else {}),
            **({"kickoffs_moved": kickoffs.get("moved", 0), "merged": kickoffs.get("merged", 0),
                "kickoffs_from_espn": kickoffs.get("moved_by_espn", 0)} if kickoffs else {})}


SOURCES = (("espn", _espn), ("fdorg", _fdorg), ("af", _api_football))  # (state key prefix, step)


async def cycle(session_factory) -> dict[str, Any]:
    """ESPN, football-data.org and API-Football results every cycle; football-data.co.uk's current season when due.

    Each source runs in its own session and its own try (code review L7): one that raises is rolled back and
    recorded ({prefix}_error, and the log), and the sources after it still run."""
    report: dict[str, Any] = {}
    names = {"espn": "espn", "fdorg": "football_data_org", "af": "api_football"}
    for prefix, run in SOURCES:
        try:
            async with session_factory() as session:
                result = await run(session)
                await _save_state(session, {f"{prefix}_last": {"at": datetime.now(UTC).isoformat(), **result},
                                            f"{prefix}_error": None})
                await session.commit()
            report[names[prefix]] = result
        except Exception as exc:
            log.exception("results from %s failed: %s: %s", names[prefix], type(exc).__name__, exc)
            report[names[prefix]] = {"error": f"{type(exc).__name__}: {exc}"}
            async with session_factory() as session:
                await _save_state(session, {f"{prefix}_error": {"at": datetime.now(UTC).isoformat(),
                                                                "error": f"{type(exc).__name__}: {exc}"[:500]}})
                await session.commit()

    async with session_factory() as session:
        state = await _state(session)
    last = state.get("fdcuk_at")
    due = not last or datetime.now(UTC) - datetime.fromisoformat(last) >= timedelta(hours=cfg("results.fdcuk_every_hours"))
    if due:
        from backend.core.matchtime import earliest_league_today
        from backend.ingestion.fdcuk import import_all, season_start_for

        try:
            results = await import_all(session_factory, seasons=[season_start_for(earliest_league_today())])
            summary = {r.league: r.status for r in results}
            # A league added to settings gets its history by itself: past seasons with no matches yet.
            async with session_factory() as session:
                gaps = await fdcuk_history_gaps(session, season_start_for(earliest_league_today()))
            for league, years in gaps.items():
                older = await import_all(session_factory, leagues=[league], seasons=years)
                summary[f"{league.code} history"] = {
                    status: sum(r.status == status for r in older) for status in sorted({r.status for r in older})}
            async with session_factory() as session:
                await _save_state(session, {"fdcuk_at": datetime.now(UTC).isoformat(), "fdcuk_last": summary,
                                            "fdcuk_error": None})
                await session.commit()
            report["fdcuk"] = summary
        except Exception as exc:
            log.exception("football-data.co.uk results import failed: %s: %s", type(exc).__name__, exc)
            report["fdcuk"] = {"error": f"{type(exc).__name__}: {exc}"}
            async with session_factory() as session:
                await _save_state(session, {"fdcuk_error": {"at": datetime.now(UTC).isoformat(),
                                                            "error": f"{type(exc).__name__}: {exc}"[:500]}})
                await session.commit()
    return report


async def fdcuk_history_gaps(session: AsyncSession, current: int) -> dict[Any, list[int]]:
    """League -> past seasons (results.fdcuk_first_season up to the one before `current`) with no match stored yet:
    what a newly added league still needs from football-data.co.uk. A season the site never published comes back
    "missing" and is asked for again next time (one small request every results.fdcuk_every_hours)."""
    from backend.core.leagues import LEAGUES
    from backend.database.models import Competition, Season

    have = set((await session.execute(
        select(Competition.code, Season.start_year).join(Season, Season.competition_id == Competition.id)
        .join(Match, Match.season_id == Season.id).distinct())).all())
    wanted = range(int(cfg("results.fdcuk_first_season")), current)
    gaps = {league: [y for y in wanted if (league.code, y) not in have] for league in LEAGUES}
    return {league: years for league, years in gaps.items() if years}


async def status(session: AsyncSession) -> dict[str, Any]:
    """For the dashboard: where results come from and how fresh they are."""
    state = await _state(session)
    rows = (await session.execute(
        select(Match.stats["result_source"].astext)
        .where(Match.status == "finished", Match.match_date >= date.today() - timedelta(days=cfg("results.days_back")))
    )).scalars().all()
    by_source: dict[str, int] = {}
    for source in rows:
        by_source[source or "football-data.co.uk"] = by_source.get(source or "football-data.co.uk", 0) + 1
    now = datetime.now(UTC)
    waiting = (await session.execute(  # after no_result_void_hours a match is void (settlement.void_reason), not waiting
        select(Match.id).where(Match.status == "scheduled",
                               Match.kickoff_at <= now - timedelta(minutes=cfg("results.stake_after_minutes")),
                               Match.kickoff_at > now - timedelta(hours=cfg("results.no_result_void_hours")),
                               Match.match_date >= date.today() - timedelta(days=cfg("results.days_back")))
    )).scalars().all()
    return {"recent_by_source": by_source, "waiting_for_result": len(waiting), **state}
