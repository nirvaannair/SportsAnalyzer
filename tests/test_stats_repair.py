"""Team stats from several providers share one row per club per match: no writer may erase another's (2026-12-10).

The ESPN scraper used to replace the whole row, which wiped API-Football's af_ (and Bzzoiro's bz_) stats whenever a
match was scraped again; 97 matches of 2026/27 lost theirs. It now merges, and restore_wiped_stats rebuilds lost stats
from the stored answers.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import uuid4

from sqlalchemy import select, update

AF_FIXTURE, AF_HOME, AF_AWAY = 9001, 501, 502
ESPN_EVENT, ESPN_HOME, ESPN_AWAY = "ev-9001", "espn-h", "espn-a"


def _raw(provider: str, endpoint: str, params: dict, payload: dict):
    from backend.database.models import RawProviderObservation

    now = datetime.now(UTC)
    return RawProviderObservation(
        provider_name=provider, endpoint=endpoint, request_id=str(uuid4()), entity_type="x", requested_at=now,
        received_at=now, request_parameters=params, response_headers={}, payload_format="json",
        payload_hash=str(uuid4()), payload=payload, status="stored", http_status=200)


def _details() -> dict:
    """A fixtures?ids= answer with both clubs' stats."""
    return {"parameters": {"ids": str(AF_FIXTURE)}, "response": [{
        "fixture": {"id": AF_FIXTURE, "date": "2026-12-05T15:00:00+00:00", "status": {"short": "FT"}},
        "statistics": [
            {"team": {"id": AF_HOME}, "statistics": [{"type": "Ball Possession", "value": "58%"},
                                                     {"type": "Shots insidebox", "value": 9}]},
            {"team": {"id": AF_AWAY}, "statistics": [{"type": "Ball Possession", "value": "42%"},
                                                     {"type": "Shots insidebox", "value": 4}]}],
        "players": [], "lineups": []}]}


async def _world(session) -> dict:
    from backend.database.models import Competition, Match, ProviderEntityMapping, Season, Team

    comp = Competition(code="SRP1", name="Stats Repair League", country="Testland", tier=1)
    session.add(comp)
    await session.flush()
    season = Season(competition_id=comp.id, start_year=2026, label="2026/27")
    home, away = Team(name="Repair Home", country="Testland"), Team(name="Repair Away", country="Testland")
    session.add_all([season, home, away])
    await session.flush()
    match = Match(competition_id=comp.id, season_id=season.id, match_date=date(2026, 12, 5), home_team_id=home.id,
                  away_team_id=away.id, status="finished", home_goals=1, away_goals=0)
    session.add(match)
    await session.flush()
    links = [("api_football", "match", str(AF_FIXTURE), match.id), ("api_football", "team", str(AF_HOME), home.id),
             ("api_football", "team", str(AF_AWAY), away.id), ("espn", "match", ESPN_EVENT, match.id),
             ("espn", "team", ESPN_HOME, home.id), ("espn", "team", ESPN_AWAY, away.id)]
    session.add_all([ProviderEntityMapping(provider_name=p, entity_type=e, provider_entity_id=i, provider_label=i,
                                           canonical_id=c, status="active") for p, e, i, c in links])
    await session.flush()
    return {"match": match.id, "home": home.id, "away": away.id}


async def _stats(session, match_id: int, team_id: int) -> dict:
    from backend.database.models import TeamMatchStats

    return (await session.execute(select(TeamMatchStats.stats).where(
        TeamMatchStats.match_id == match_id, TeamMatchStats.team_id == team_id))).scalar_one()


async def _scrape_espn(session, possession: float) -> None:
    from backend.database.models import ScrapedItem
    from backend.scraping.loaders import SPIDER, load_match_details

    session.add(ScrapedItem(spider=SPIDER, item_type="match_detail", key=f"{ESPN_EVENT}-{uuid4()}", source_url="test",
                            data={"event_id": ESPN_EVENT, "events": [],
                                  "teams": [{"id": ESPN_HOME, "players": []}, {"id": ESPN_AWAY, "players": []}],
                                  "team_stats": [{"team_id": ESPN_HOME, "stats": {"possessionPct": possession}},
                                                 {"team_id": ESPN_AWAY, "stats": {"possessionPct": 100 - possession}}]}))
    await session.flush()
    assert (await load_match_details(session))["loaded"] == 1


async def test_scraping_a_match_again_keeps_the_other_providers_stats(db_session) -> None:
    from backend.collector.af_details import store_details

    w = await _world(db_session)
    await _scrape_espn(db_session, 57.0)
    await store_details(db_session, _details())
    await _scrape_espn(db_session, 58.5)  # ESPN reads the match again after API-Football stored its stats
    stats = await _stats(db_session, w["match"], w["home"])
    assert stats["af_ball_possession"] == 58.0 and stats["af_shots_insidebox"] == 9.0  # kept
    assert stats["possessionPct"] == 58.5  # ESPN's own figure updated


async def test_wiped_api_football_stats_are_rebuilt_from_the_stored_answer(db_session) -> None:
    from backend.collector.af_details import store_details
    from backend.collector.stats_repair import restore_wiped_stats
    from backend.database.models import TeamMatchStats

    w = await _world(db_session)
    payload = _details()
    db_session.add(_raw("api_football", "fixtures", {"ids": str(AF_FIXTURE)}, payload))
    await store_details(db_session, payload)
    # what the old scraper did: the row replaced by ESPN's stats alone
    await db_session.execute(update(TeamMatchStats).where(TeamMatchStats.match_id == w["match"])
                             .values(stats={"possessionPct": 50.0}))
    report = await restore_wiped_stats(db_session)
    assert report["af_answers"] == 1 and report["af_team_rows"] == 2
    for team, possession in ((w["home"], 58.0), (w["away"], 42.0)):
        stats = await _stats(db_session, w["match"], team)
        assert stats["af_ball_possession"] == possession and stats["possessionPct"] == 50.0
    assert (await restore_wiped_stats(db_session))["af_answers"] == 0  # nothing left to repair


async def test_wiped_bzzoiro_stats_are_rebuilt(db_session, monkeypatch) -> None:
    from backend.collector import bzzoiro
    from backend.collector.stats_repair import restore_wiped_stats
    from backend.database.models import ProviderEntityMapping, TeamMatchStats

    w = await _world(db_session)
    db_session.add(ProviderEntityMapping(provider_name=bzzoiro.PROVIDER, entity_type="match", provider_entity_id="77",
                                         provider_label="77", canonical_id=w["match"], status="active"))
    db_session.add(_raw(bzzoiro.PROVIDER, bzzoiro.stats_endpoint(77), {}, {"stats": "kept as sent"}))
    db_session.add(TeamMatchStats(match_id=w["match"], team_id=w["home"], stats={"possessionPct": 50.0}))
    await db_session.flush()
    monkeypatch.setattr(bzzoiro, "parse_stats", lambda payload: {"home": {"bz_possession": 61.0},
                                                                 "away": {"bz_possession": 39.0}})
    report = await restore_wiped_stats(db_session)
    assert report["bz_answers"] == 1 and report["bz_team_rows"] == 2
    stats = await _stats(db_session, w["match"], w["home"])
    assert stats["bz_possession"] == 61.0 and stats["possessionPct"] == 50.0
    assert (await restore_wiped_stats(db_session))["bz_answers"] == 0
