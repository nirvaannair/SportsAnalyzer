"""Final scores from ESPN and Stake: parsing, and the guard rails when writing them."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from backend.database.models import (
    Competition,
    Match,
    ProviderEntityMapping,
    ScrapedItem,
    Season,
    Team,
)
from backend.identity.mappings import MappingStatus
from backend.results import apply_espn_results, apply_result, parse_stake_result

STAKE_ANSWER = {"slugFixture": {
    "id": "fx-1", "status": "ended", "name": "Torino - Lazio",
    "eventStatus": {"__typename": "SportFixtureEventStatusData", "matchStatus": "ended",
                    "homeScore": 2, "awayScore": 1, "periodScores": []},
}}


def test_parse_stake_final_score() -> None:
    parsed = parse_stake_result(STAKE_ANSWER)
    assert parsed == {"fixture_id": "fx-1", "match_status": "ended", "fixture_status": "ended",
                      "home": 2, "away": 1, "extra_time": False, "final": True}


def test_parse_stake_live_match_is_not_final() -> None:
    live = {"slugFixture": {"id": "fx-1", "status": "active",
                            "eventStatus": {"matchStatus": "2nd_half", "homeScore": 0, "awayScore": 0}}}
    assert parse_stake_result(live)["final"] is False
    assert parse_stake_result({"slugFixture": None}) is None


async def _match(session, kickoff: datetime) -> Match:
    comp = Competition(code="RST1", name="Results League", country="Testland", tier=1)
    session.add(comp)
    await session.flush()
    season = Season(competition_id=comp.id, start_year=2026, label="2026/27")
    home, away = Team(name="Home FC", country="Testland"), Team(name="Away FC", country="Testland")
    session.add_all([season, home, away])
    await session.flush()
    match = Match(competition_id=comp.id, season_id=season.id, match_date=kickoff.date(), kickoff_at=kickoff,
                  home_team_id=home.id, away_team_id=away.id, status="scheduled")
    session.add(match)
    await session.flush()
    return match


async def test_apply_result_sets_then_compares(db_session) -> None:
    match = await _match(db_session, datetime.now(UTC) - timedelta(hours=3))
    assert await apply_result(db_session, match.id, 2, 1, "espn") == "set"
    assert (match.status, match.home_goals, match.away_goals) == ("finished", 2, 1)
    assert match.stats["result_source"] == "espn"
    assert await apply_result(db_session, match.id, 2, 1, "stake") == "same"
    assert await apply_result(db_session, match.id, 1, 1, "stake") == "conflict"
    assert (match.home_goals, match.away_goals) == (2, 1)  # first source is kept


async def test_future_match_is_never_finished(db_session) -> None:
    match = await _match(db_session, datetime.now(UTC) + timedelta(days=1))
    assert await apply_result(db_session, match.id, 3, 0, "espn") == "skipped"
    assert match.status == "scheduled"


async def test_espn_completed_fixture_settles_linked_match(db_session) -> None:
    match = await _match(db_session, datetime.now(UTC) - timedelta(hours=5))
    db_session.add(ProviderEntityMapping(provider_name="espn", entity_type="match", provider_entity_id="ev-9",
                                         canonical_id=match.id, status=MappingStatus.ACTIVE.value, context={},
                                         provider_label="Home FC v Away FC", method="deterministic_rule"))
    db_session.add(ScrapedItem(spider="espn_matches", item_type="fixture", key="ev-9", source_url="test", data={
        "event_id": "ev-9", "date": date.today().isoformat(), "completed": True, "status": "STATUS_FULL_TIME",
        "home": {"id": "1", "score": 0}, "away": {"id": "2", "score": 2}}))
    await db_session.flush()
    counts = await apply_espn_results(db_session)
    assert counts.get("set") == 1
    assert (match.status, match.home_goals, match.away_goals) == ("finished", 0, 2)


async def test_fixtures_file_never_wipes_a_score(db_session) -> None:
    """The fixtures file lists matches without a score; re-importing it must keep a known result."""
    from backend.core.leagues import LEAGUES
    from backend.ingestion.catalog import TeamDirectory, ensure_competitions, ensure_season
    from backend.ingestion.fdcuk import ParsedMatch, _upsert

    league = LEAGUES[0]
    competition_id = (await ensure_competitions(db_session))[league.code]
    season_id = await ensure_season(db_session, competition_id, 2026)
    teams = TeamDirectory("football_data_co_uk")
    await teams.load(db_session)
    day = date.today() - timedelta(days=1)

    def parsed(hg, ag):
        return ParsedMatch(day, None, "Keep Home", "Keep Away", hg, ag, None, None, {} if hg is None else {"HS": 9})

    await _upsert(db_session, competition_id, season_id, league, [parsed(2, 0)], teams)
    await _upsert(db_session, competition_id, season_id, league, [parsed(None, None)], teams)  # fixtures file
    db_session.expire_all()
    from sqlalchemy import select
    match = (await db_session.execute(select(Match).where(Match.match_date == day))).scalars().one()
    assert (match.status, match.home_goals, match.away_goals, match.stats) == ("finished", 2, 0, {"HS": 9})
