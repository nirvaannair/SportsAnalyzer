"""The five leagues added 2026-12-12: in settings with every provider's id, paper only until they show results, and
their history filled in by itself."""

from datetime import UTC, datetime

from backend.core.settings import cfg
from tests.test_bet_results import _async, _fake_predictions, _setup
from tests.test_performance import _world

NEW = {"NED1", "POR1", "BEL1", "SCO1", "TUR1"}


def test_the_five_leagues_are_set_up_and_on_trial() -> None:
    leagues = {lg["code"]: lg for lg in cfg("leagues")}
    assert NEW <= set(leagues)
    from backend.strategies.new_leagues import trial_leagues

    assert set(trial_leagues()) == NEW  # the original ten bet real money as before
    for code in NEW:
        lg = leagues[code]
        for key in ("fdcuk", "api_football", "bzzoiro", "espn", "thesportsdb", "stake_slug", "odds_api", "timezone"):
            assert lg[key], (code, key)
    assert len({lg["api_football"] for lg in leagues.values()}) == len(leagues)


def test_stake_country_names_match_stakes_own() -> None:
    from backend.execution.stake_parse import league_code

    assert league_code("Turkiye", "Super Lig") == "TUR1"  # Stake's spelling, not ours
    assert league_code("Belgium", "First Division A") == "BEL1"
    assert league_code("Netherlands", "Eredivisie") == "NED1"


async def _wrong_model(session) -> None:
    """A model that always gives the actual result only 10%: clearly behind the bookmakers."""
    from sqlalchemy import select

    from backend.database.models import ForwardPrediction

    now = datetime.now(UTC)
    for fp in (await session.execute(select(ForwardPrediction).where(ForwardPrediction.model == "sharp"))).scalars():
        p = [0.45, 0.45, 0.45]
        p[["home", "draw", "away"].index(fp.outcome)] = 0.1
        session.add(ForwardPrediction(match_id=fp.match_id, model="wrong", kickoff_at=fp.kickoff_at, first_seen_at=now,
                                      updated_at=now, locked=True, p_home=p[0], p_draw=p[1], p_away=p[2], p_over25=0.5,
                                      p_btts=0.5, outcome=fp.outcome, settled_at=now))
    await session.flush()


async def test_a_new_league_is_paper_only_until_the_model_shows_results(db_session, settings_override) -> None:
    from backend.strategies.new_leagues import held_back, league_trial

    world = await _world(db_session)  # league PRF1: 80 settled matches with closing prices
    await _wrong_model(db_session)
    settings_override({"leagues": [{"code": "PRF1", "paper_until_proven": True}],
                       "strategies": {"new_leagues": {"min_settled": world["n"] + 1}}})
    trial = await league_trial(db_session, "sharp")
    assert trial["PRF1"]["matches"] == world["n"] and not trial["PRF1"]["real"]
    assert "80 of 81 settled predictions" in (await held_back(db_session, "sharp"))["PRF1"]

    settings_override({"strategies": {"new_leagues": {"min_settled": world["n"]}}})
    assert await held_back(db_session, "sharp") == {}  # enough, and better than the bookmakers: real money
    assert "clearly behind the bookmakers" in (await held_back(db_session, "wrong"))["PRF1"]


async def test_real_slips_leave_a_league_on_trial_out_and_paper_slips_bet_it(db_session, monkeypatch,
                                                                            settings_override) -> None:
    from backend.strategies import engine

    s = await _setup(db_session)
    monkeypatch.setattr(engine, "upcoming_predictions", _fake_predictions(s["m2"].id))  # a match in league BRS1
    monkeypatch.setattr(engine, "stake_prices", _async({(s["m2"].id, "ou25", "over"): (2.0, "outcome-1")}))
    monkeypatch.setattr(engine, "market_prices", _async({(s["m2"].id, "ou25", "over"): 2.0}))
    strategy = s["strategy"]
    strategy.markets, strategy.leagues, strategy.bet_style = ["ou25"], [], "single"
    strategy.min_edge, strategy.min_price, strategy.max_price, strategy.min_prob, strategy.max_prob = 0.05, 1.3, 6, 0, 1
    settings_override({"leagues": [{"code": "BRS1", "paper_until_proven": True}]})

    assert len((await engine.gather_candidates(db_session, strategy, real=False))["candidates"]) == 1
    trace: list = []
    real = await engine.gather_candidates(db_session, strategy, real=True, trace=trace)
    assert real["candidates"] == []
    assert [r["stage"] for r in trace] == ["paper_league"] and "0 of" in trace[0]["why"]


async def test_a_new_league_gets_its_past_seasons_by_itself(db_session, monkeypatch) -> None:
    from backend import results
    from backend.core.leagues import LEAGUES

    current = int(cfg("results.fdcuk_first_season")) + 2
    gaps = await results.fdcuk_history_gaps(db_session, current)
    first = int(cfg("results.fdcuk_first_season"))
    assert {lg.code for lg in gaps} == {lg.code for lg in LEAGUES}  # the test database holds no history
    assert all(years == [first, first + 1] for years in gaps.values())
