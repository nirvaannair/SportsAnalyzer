"""Bet slips page (GET /api/slips, backend/slips.py): the funnel from the Stake fixtures the helper captured
down to the legs adds up, and a simulated (SRL) or unlinked Stake fixture never becomes a leg."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from backend.database.models import (
    Competition,
    Match,
    ModelRun,
    Prediction,
    Season,
    StakeFixture,
    StakeOutcome,
    Strategy,
    StrategyBet,
    Team,
)
from backend.execution.bettable import SIMULATED, leg_problem, max_age
from backend.execution.stake_parse import is_simulated, league_code
from backend.slips import classify, first_rule, view
from backend.strategies.core import Candidate

# --------------------------------------------------------------------------- pure checks


def _fixture(**extra) -> StakeFixture:
    base = {"id": "f", "name": "Hull - Leeds", "sport": "soccer", "country": "England", "tournament": "Championship",
            "league_code": "ENG2", "match_id": 1, "home_name": "Hull", "away_name": "Leeds"}
    return StakeFixture(**{**base, **extra})


def test_stake_fixtures_are_sorted_into_the_right_group() -> None:
    assert classify(_fixture()) == "linked"
    assert classify(_fixture(match_id=None)) == "unlinked"
    assert classify(_fixture(league_code=None, country="Israel", tournament="Liga Alef")) == "untracked"
    assert classify(_fixture(sport="basketball", league_code=None)) == "other_sport"
    srl = {"name": "FC Toulouse SRL - Paris Saint-Germain SRL", "country": "Simulated Reality League",
           "tournament": "Ligue 1 SRL", "home_name": "FC Toulouse SRL", "away_name": "Paris Saint-Germain SRL"}
    assert classify(_fixture(**srl)) == "simulated"
    # Even if a simulated game were ever given a league and a link, it stays simulated.
    assert classify(_fixture(**srl, league_code="FRA1", match_id=7)) == "simulated"


def test_simulated_games_never_get_one_of_our_leagues() -> None:
    assert is_simulated("Ligue 1 SRL") and is_simulated("Simulated Reality League") and is_simulated("FC Toulouse SRL")
    assert not is_simulated("Sorrento", "Serie A", "Real Sociedad", "Bundesliga")  # whole words only
    assert league_code("Simulated Reality League", "Ligue 1 SRL") is None
    assert league_code("Germany", "Bundesliga SRL") is None
    assert league_code("France", "Ligue 1") == "FRA1"
    assert league_code("Spain", "La Liga 2") == "ESP2"  # Stake's name for Segunda División (was unmatched)


def test_a_simulated_price_is_never_bettable() -> None:
    from tests.test_bettable import DIVISIONS, GOOD, NOW

    assert leg_problem(GOOD, NOW, max_age(True), DIVISIONS) is None
    srl = replace(GOOD, fixture_name="Energie Cottbus SRL - VfL 1899 Osnabruck SRL", stake_home="Energie Cottbus SRL",
                  fixture_tournament="2. Bundesliga SRL", fixture_country="Simulated Reality League")
    assert leg_problem(srl, NOW, max_age(True), DIVISIONS) == SIMULATED


def test_the_correction_is_told_apart_from_no_value() -> None:
    c = Candidate(1, "1x2", "home", p=0.40, price=2.5, price_source="stake", outcome_id="o", p_raw=0.50)
    assert first_rule({"candidate": c, "failed": ["edge"]}, 0.05) == "correction"  # +25% raw, 0% corrected
    poor = replace(c, p_raw=0.41)
    assert first_rule({"candidate": poor, "failed": ["edge"]}, 0.05) == "no_value"
    assert first_rule({"candidate": c, "failed": ["band", "edge", "market"]}, 0.05) == "market"
    assert first_rule({"candidate": c, "failed": []}, 0.05) is None


# --------------------------------------------------------------------------- the whole page on a test database


async def _world(session) -> dict:
    """ENG1 with three upcoming matches. Stake shows: two real fixtures linked to m1 and m2, a simulated
    (SRL) copy of m3 that was (wrongly) linked to it with a generous price, an unlinked ENG1 fixture, a
    league we don't model and a basketball game."""
    comp = Competition(code="ENG1", name="Premier League", country="England", tier=1)
    session.add(comp)
    await session.flush()
    season = Season(competition_id=comp.id, start_year=2026, label="2026/27")
    names = ("Hull", "Leeds", "Stoke", "Derby", "Wigan", "Bolton")
    teams = [Team(name=n, country="England") for n in names]
    session.add_all([season, *teams])
    await session.flush()
    now = datetime.now(UTC)
    kickoff = (now + timedelta(days=1)).replace(microsecond=0)
    matches = [Match(competition_id=comp.id, season_id=season.id, match_date=kickoff.date(), kickoff_at=kickoff,
                     home_team_id=teams[2 * i].id, away_team_id=teams[2 * i + 1].id, status="scheduled")
               for i in range(3)]
    run = ModelRun(model="slips_test", kind="live")
    strategy = Strategy(name="Slips test", kind="flat", mode="paper", enabled=True, bankroll_start=500.0,
                        model="slips_test", stake_pct=2, max_stake=10, min_edge=0.05, min_price=1.3, max_price=6,
                        markets=["1x2", "ou25", "btts"], leagues=[], max_flows_per_day=5)  # singles: a flow each
    session.add_all([*matches, run, strategy])
    await session.flush()
    for m in matches:
        session.add(Prediction(run_id=run.id, match_id=m.id, p_home=0.6, p_draw=0.25, p_away=0.15))

    def fixture(fid, home, away, match=None, league="ENG1", **extra):
        return StakeFixture(id=fid, name=f"{home} - {away}", start_time=kickoff, home_name=home, away_name=away,
                            sport=extra.pop("sport", "soccer"), country=extra.pop("country", "England"),
                            tournament=extra.pop("tournament", "Premier League"), league_code=league,
                            match_id=match.id if match else None, seen_at=now, **extra)

    session.add_all([
        fixture("real1", "Hull", "Leeds", matches[0]),
        fixture("real2", "Stoke", "Derby", matches[1]),
        fixture("srl3", "Wigan SRL", "Bolton SRL", matches[2], country="Simulated Reality League",
                tournament="Premier League SRL"),
        fixture("unlinked", "Burnley", "Luton"),
        fixture("other", "Maccabi Ironi Ashdod FC", "FC Tzeirey Tira", league=None, country="Israel",
                tournament="Liga Alef"),
        fixture("hoops", "Atlanta Hawks", "Philadelphia 76ers", league=None, sport="basketball", country="USA",
                tournament="NBA"),
    ])
    await session.flush()
    prices = {"real1": (2.0, 3.0, 5.0),   # home: 0.6 x 2.0 - 1 = +20% value
              "real2": (1.5, 4.4, 8.0),   # draw +10%; away +20% but above the 6.0 odds limit
              "srl3": (3.0, 4.0, 9.0)}    # home +80%: the best "value" of all, and must never be picked
    for fid, trio in prices.items():
        for selection, price in zip(("home", "draw", "away"), trio, strict=True):
            session.add(StakeOutcome(outcome_id=f"{fid}-{selection}", stake_fixture_id=fid, market_code="1",
                                     selection=selection, name=selection, price=price, active=True, seen_at=now))
    session.add(StrategyBet(strategy_id=strategy.id, match_id=matches[0].id, market="btts", selection="yes",
                            mode="paper", p_model=0.5, price=3.0, price_source="stake", edge=-0.25, stake=1.0,
                            status="lost", profit=-1.0, legs=[{"match_id": matches[0].id, "market": "btts",
                                                               "selection": "yes", "p": 0.5, "price": 3.0}]))
    await session.flush()
    await session.refresh(strategy)
    return {"matches": matches, "strategy": strategy}


async def test_the_funnel_adds_up_and_srl_or_unlinked_never_become_legs(db_session, settings_override) -> None:
    settings_override({"picks": {"apply_to_strategies": False}})  # the models' own chances, for exact numbers
    world = await _world(db_session)
    m1, m2, m3 = (m.id for m in world["matches"])
    result = await view(db_session)

    stake = result["stake"]
    groups = {g["key"]: g["count"] for g in stake["groups"]}
    assert stake["captured"] == 6
    assert groups == {"simulated": 1, "other_sport": 1, "untracked": 1, "unlinked": 1}
    assert stake["captured"] - sum(groups.values()) == stake["linked"] == 2
    assert stake["real_in_our_leagues"] == stake["linked"] + groups["unlinked"]
    assert set(stake["linked_match_ids"]) == {m1, m2}  # the SRL "link" to m3 is not counted as linked
    assert stake["untracked_tournaments"][0]["tournament"] == "Liga Alef"

    (strategy,) = result["strategies"]
    steps = strategy["selections"]
    assert steps[0]["key"] == "total" and steps[-1]["key"] == "chosen"
    assert sum(s["count"] for s in steps[1:-1] if s["count"] < 0) + steps[0]["count"] == steps[-1]["count"]
    by_key = {s["key"]: s["count"] for s in steps}
    assert by_key["candidates"] == strategy["candidates"]
    counts = [stake["captured"], stake["real_in_our_leagues"], stake["linked"], *(f["count"] for f in strategy["funnel"])]
    assert counts == sorted(counts, reverse=True), counts  # every stage is a subset of the one before

    legs = [leg for bet in strategy["bets"] for leg in bet["legs"]]
    assert {(leg["match_id"], leg["selection"]) for leg in legs} == {(m1, "home"), (m2, "draw")}
    assert m3 not in {leg["match_id"] for leg in legs}
    assert m3 not in {n["match_id"] for n in strategy["near_misses"]}  # its price never even reached the rules
    assert strategy["rejected_prices"].get(SIMULATED) == 3
    for leg in legs:
        assert leg["price_source"] == "stake" and leg["price_age_minutes"] is not None
        assert any("linked to Stake" in c for c in leg["checks"])
        assert leg["edge"] >= 0.05
    near = {(n["match_id"], n["selection"]): n["reason"] for n in strategy["near_misses"]}
    assert "no value" in near[(m2, "home")]  # 0.6 x 1.5 - 1 = -10%, needs 5%
    assert "odds range" in near[(m2, "away")]  # +20% value, but 8.0 is above the strategy's 6.0 limit
    assert strategy["what_happens"].startswith("paper")

    (made,) = result["history"]
    assert made["strategy"] == "Slips test" and made["legs"][0]["pick"] == "Both teams score"


def test_the_page_is_served() -> None:
    from backend.api.main import app

    assert "/api/slips" in app.openapi()["paths"]
