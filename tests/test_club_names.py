"""A club is recognised by every name a provider uses for it, and only when no other club of its league fits as well.

Until 2026-12-24 Stake's "Queens Park Rangers", "Olympique Lyonnais" and "Real Sociedad San Sebastian" were compared with
our short names only (QPR, Lyon, Sociedad), so those clubs' matches were never linked and could never be bet. The check
before a real bet also accepted a similar neighbour, or the two sides swapped."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select

from backend.core.leagues import LEAGUES
from backend.core.settings import cfg
from backend.database.models import Match, ProviderEntityMapping, StakeFixture, StakeOutcome, Team
from backend.execution.bettable import leg_problem, max_age
from backend.execution.stake_link import link_stake_fixtures, store_parsed
from backend.identity.team_resolver import club_names, is_club
from backend.ingestion.catalog import TeamDirectory, ensure_competitions, ensure_season
from backend.ingestion.fdcuk import ParsedMatch, only_this_league, team_provider_id
from backend.results import status
from backend.team_scope import Division, team_divisions
from tests.test_bettable import GOOD, NOW

CHAMPIONSHIP = next(lg for lg in LEAGUES if lg.code == "ENG2")
CLUBS = {1: {"QPR", "Queens Park Rangers"}, 2: {"Bristol City"}, 3: {"Swansea", "Swansea City"}, 4: {"Cardiff", "Cardiff City"},
         5: {"Man City", "Manchester City"}, 6: {"Man United", "Manchester United"}}


@pytest.mark.parametrize(("name", "club"), [("Queens Park Rangers", 1), ("Bristol City", 2), ("Swansea City", 3),
                                            ("Manchester City", 5), ("Manchester United", 6)])
def test_a_name_means_exactly_one_club(name: str, club: int) -> None:
    assert [team for team in CLUBS if is_club(name, team, CLUBS, cfg("stake.min_team_similarity"))] == [club]


def test_an_unknown_or_missing_name_means_no_club() -> None:
    for name in ("Hansa Rostock", "", None):
        assert not any(is_club(name, team, CLUBS, cfg("stake.min_team_similarity")) for team in CLUBS)


def test_the_check_before_a_real_bet() -> None:
    names = {team: frozenset(known) for team, known in CLUBS.items()}
    divisions = {team: Division("ENG2", 2, 2026, True) for team in CLUBS}

    def problem(stake_home: str, stake_away: str, home: int, away: int) -> str | None:
        row = replace(GOOD, stake_home=stake_home, stake_away=stake_away, home_id=home, away_id=away, fixture_league="ENG2",
                      match_league="ENG2", home=min(CLUBS[home], key=len), away=min(CLUBS[away], key=len))
        return leg_problem(row, NOW, max_age(True), divisions, names)

    assert problem("Queens Park Rangers", "Bristol City", 1, 2) is None
    assert problem("Manchester City", "Manchester United", 5, 6) is None
    assert "home/away" in problem("Manchester United", "Manchester City", 5, 6)  # the sides swapped
    assert "home/away" in problem("Bristol City", "Swansea City", 4, 3)  # Cardiff v Swansea is another game


async def _league(session, clubs: list[str]) -> tuple[int, int, TeamDirectory, dict[str, int]]:
    competition_id = (await ensure_competitions(session))["ENG2"]
    season_id = await ensure_season(session, competition_id, 2026)
    teams = TeamDirectory("football_data_co_uk")
    await teams.load(session)
    ids = {name: await teams.seed_team(session, team_provider_id(CHAMPIONSHIP, name), name, CHAMPIONSHIP) for name in clubs}
    return competition_id, season_id, teams, ids


async def test_stake_matches_link_by_the_names_other_providers_use(db_session) -> None:
    competition_id, season_id, _, ids = await _league(db_session, ["QPR", "Bristol City", "Cardiff", "Swansea"])
    db_session.add(ProviderEntityMapping(provider_name="espn", entity_type="team", provider_entity_id="x1", status="active",
                                         provider_label="Queens Park Rangers", canonical_id=ids["QPR"], context={}))
    db_session.add(ProviderEntityMapping(provider_name="espn", entity_type="team", provider_entity_id="x2", status="rejected",
                                         provider_label="Rangers", canonical_id=ids["QPR"], context={}))
    day = datetime.now(UTC) + timedelta(days=2)
    ours = [Match(competition_id=competition_id, season_id=season_id, match_date=day.date(), kickoff_at=day, status="scheduled",
                  home_team_id=ids[h], away_team_id=ids[a]) for h, a in (("QPR", "Bristol City"), ("Cardiff", "Swansea"))]
    db_session.add_all(ours)
    fixtures = [StakeFixture(id=f"f{i}", name=f"{h} - {a}", home_name=h, away_name=a, league_code="ENG2", start_time=day)
                for i, (h, a) in enumerate((("Queens Park Rangers", "Bristol City"), ("Bristol City", "Queens Park Rangers"),
                                            ("Cardiff City", "Swansea City")))]
    db_session.add_all(fixtures)
    await db_session.flush()
    assert (await club_names(db_session))[ids["QPR"]] == {"QPR", "Queens Park Rangers"}  # a rejected link isn't a name
    assert await link_stake_fixtures(db_session) == {"linked": 2, "unlinked": 1}
    assert [f.match_id for f in fixtures] == [ours[0].id, None, ours[1].id]
    assert fixtures[1].link_detail.startswith("Unsure")


async def test_an_answer_without_a_detail_never_wipes_a_known_one(db_session) -> None:
    fixture = {"id": "f9", "name": "QPR - Cardiff", "league_code": "ENG2", "tournament": "Championship", "home_name": "QPR"}
    price = {"outcome_id": "o9", "stake_fixture_id": "f9", "selection": "home", "name": "QPR", "price": 2.0, "active": True}
    await store_parsed(db_session, [fixture], [price])
    await store_parsed(db_session, [{**fixture, "league_code": None, "tournament": None, "home_name": None}],
                       [{**price, "selection": None, "price": 2.2, "active": False}])
    kept = await db_session.get(StakeFixture, "f9", populate_existing=True)
    assert (kept.league_code, kept.tournament, kept.home_name) == ("ENG2", "Championship", "QPR")
    await store_parsed(db_session, [{**fixture, "league_code": None, "tournament": "Championship SRL"}], [])
    await db_session.refresh(kept)
    assert (kept.league_code, kept.tournament) == (None, "Championship SRL")  # a named tournament decides the league
    outcome = (await db_session.execute(select(StakeOutcome).where(StakeOutcome.outcome_id == "o9").execution_options(
        populate_existing=True))).scalar_one()
    assert (outcome.selection, outcome.price, outcome.active) == ("home", 2.2, False)  # new values still win


async def test_a_fixture_filed_under_the_wrong_league_is_left_out(db_session, caplog) -> None:
    """15 December 2026: three lower-league games were listed under the Championship and waited for a result for ever."""
    members = ["QPR", "Bristol City", "Cardiff", "Swansea"]
    competition_id, season_id, teams, ids = await _league(db_session, [*members, "Barnsley"])

    def listed(home: str, away: str) -> ParsedMatch:
        return ParsedMatch(date.today() + timedelta(days=2), None, home, away, None, None, None, None, {})

    fixtures = [listed("QPR", "Cardiff"), listed("Barnsley", "Never Heard Of"), listed("Swansea", "Barnsley")]

    async def kept() -> list[str]:
        rows = await only_this_league(db_session, competition_id, season_id, CHAMPIONSHIP, fixtures, teams)
        return [f"{m.home_team} v {m.away_team}" for m in rows]

    assert len(await kept()) == 3  # nothing played yet: too early in the season to tell
    pairs = [(h, a) for h in members for a in members if h != a]  # six matches each
    db_session.add_all(Match(competition_id=competition_id, season_id=season_id, match_date=date.today() - timedelta(days=9 + i),
                             status="finished", home_goals=1, away_goals=0, home_team_id=ids[h], away_team_id=ids[a])
                       for i, (h, a) in enumerate(pairs))
    await db_session.flush()
    assert await kept() == ["QPR v Cardiff"]
    assert "Barnsley and Never Heard Of has no match there" in caplog.text


async def test_a_match_that_never_got_a_result_is_neither_waiting_nor_proof_of_a_league(db_session) -> None:
    competition_id, season_id, _, ids = await _league(db_session, ["QPR", "Cardiff", "Barnsley", "Oxford"])
    limit = timedelta(hours=cfg("results.no_result_void_hours"))
    for home, away, ago in (("QPR", "Cardiff", timedelta(days=1)), ("Barnsley", "Oxford", limit + timedelta(days=2))):
        kickoff = datetime.now(UTC) - ago
        db_session.add(Match(competition_id=competition_id, season_id=season_id, match_date=kickoff.date(), kickoff_at=kickoff,
                             status="scheduled", home_team_id=ids[home], away_team_id=ids[away]))
    await db_session.flush()
    assert (await status(db_session))["waiting_for_result"] == 1
    assert set(await team_divisions(db_session)) == {ids["QPR"], ids["Cardiff"]}
    assert (await db_session.get(Team, ids["Oxford"])).name == "Oxford"  # nothing is deleted
