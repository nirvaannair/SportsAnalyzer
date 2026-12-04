"""A Stake price is only bet when the market is open, the price fresh, and it is the very match we analysed."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

from backend.execution.bettable import LegRow, describe, leg_problem, max_age
from backend.team_scope import Division

NOW = datetime(2026, 12, 2, 17, tzinfo=UTC)
KICKOFF = datetime(2026, 12, 4, 17, 30, tzinfo=UTC)
GOOD = LegRow(outcome_id="o1", market_code="1", specifiers=None, selection="home", price=2.46, active=True,
              seen_at=NOW - timedelta(minutes=10), fixture_name="Energie Cottbus - VfL 1899 Osnabruck",
              fixture_start=KICKOFF, fixture_league="GER2", stake_home="Energie Cottbus", stake_away="VfL 1899 Osnabruck",
              match_id=1, match_status="scheduled", match_date=date(2026, 12, 4), match_kickoff=KICKOFF,
              match_league="GER2", home_id=10, away_id=20, home="Cottbus", away="Osnabruck")
DIVISIONS = {10: Division("GER2", 2, 2026, True), 20: Division("GER2", 2, 2026, True)}


def problem(**changes) -> str | None:
    return leg_problem(replace(GOOD, **changes), NOW, max_age(True), DIVISIONS)


def test_a_good_leg_passes() -> None:
    assert problem() is None


def test_closed_stale_or_started_markets_are_refused() -> None:
    assert "closed" in problem(active=False)
    assert "closed" in problem(price=None)
    # Real money has no price-age limit by default (price_max_age_minutes = 0): Stake bets at its own price.
    assert max_age(True) is None and problem(seen_at=NOW - timedelta(days=3)) is None
    # With a limit set, an old price is refused.
    stale = leg_problem(replace(GOOD, seen_at=NOW - timedelta(hours=2)), NOW, timedelta(minutes=45), DIVISIONS)
    assert stale is not None and "refreshed" in stale
    assert "kicked off" in problem(fixture_start=NOW + timedelta(minutes=2), match_kickoff=NOW + timedelta(minutes=2))
    assert "no longer upcoming" in problem(match_status="finished")


def test_it_must_be_the_same_fixture() -> None:
    assert "kick-off" in problem(fixture_start=KICKOFF + timedelta(hours=20))  # Montpellier v Nantes, 2026-12-02
    assert "another league" in problem(fixture_league="GER1")
    assert "home/away" in problem(stake_home="VfL 1899 Osnabruck", stake_away="Energie Cottbus")  # swapped sides
    assert "home/away" in problem(stake_home="Hansa Rostock")  # linked to the wrong game
    assert "date" in problem(match_kickoff=None, match_date=date(2026, 12, 7))
    assert problem(match_kickoff=None) is None  # our kick-off time unknown: same day is enough


def test_both_teams_must_be_in_leagues_we_analyse() -> None:
    gone = {10: Division("ESP2", 2, 2018, False), 20: DIVISIONS[20]}  # a club that dropped out (e.g. Reus)
    assert "outside" in leg_problem(GOOD, NOW, max_age(True), gone)
    moved = {10: Division("GER1", 1, 2026, True), 20: DIVISIONS[20]}
    assert "outside" in leg_problem(GOOD, NOW, max_age(True), moved)  # not this match's league


def test_skipped_prices_are_explained() -> None:
    from collections import Counter

    text = describe(Counter({"market closed or suspended on Stake": 2, "Stake price not refreshed recently": 1}))
    assert text.startswith("3 Stake prices skipped") and "closed" in text
    assert describe(Counter()) is None
