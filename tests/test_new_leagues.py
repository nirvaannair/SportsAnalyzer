"""Adding a league: paper only until it shows results, its history filled in by itself, and a league taken out of
settings is never bet. (Five leagues were added and taken out again on 2026-12-12: none passed the owner's rule of no
news or history of match-fixing or betting manipulation.)"""

from datetime import UTC, datetime, timedelta

from backend.core.settings import cfg
from tests.test_bet_results import _async, _fake_predictions, _setup
from tests.test_performance import _world


def test_no_league_is_on_trial_and_the_owners_ten_are_tracked() -> None:
    from backend.strategies.new_leagues import trial_leagues

    # The five added 2026-12-12 were taken out the same day: each had news or history of match-fixing or
    # betting manipulation, and the owner's rule is that only leagues without any are added.
    assert {lg["code"] for lg in cfg("leagues")} == {"ENG1", "ENG2", "ESP1", "ESP2", "ITA1", "ITA2", "GER1", "GER2",
                                                    "FRA1", "FRA2"}
    assert trial_leagues() == []


def test_stake_country_overrides_ours_for_stake_names(settings_override) -> None:
    from backend.execution.stake_parse import league_code

    settings_override({"leagues": [{"code": "TST1", "country": "Testland", "stake_country": "Testlandia",
                                    "stake_names": ["test league"]}]})
    assert league_code("Testlandia", "Test League") == "TST1"  # Stake's spelling, not ours
    assert league_code("Testland", "Test League") is None


async def test_a_league_taken_out_of_settings_is_never_bet(db_session, monkeypatch, settings_override) -> None:
    """Matches still stored for a league that is no longer in settings get no upcoming predictions."""
    from backend.strategies import engine

    world = await _world(db_session)  # league PRF1, all finished; one scheduled match is added below
    from sqlalchemy import select

    from backend.database.models import Match, ModelRun, Prediction

    match = (await db_session.execute(select(Match).limit(1))).scalar_one()
    when = datetime.now(UTC) + timedelta(days=1)
    upcoming = Match(competition_id=match.competition_id, season_id=match.season_id, match_date=when.date(),
                     kickoff_at=when, home_team_id=match.away_team_id, away_team_id=match.home_team_id,  # the return match
                     status="scheduled")
    run = ModelRun(model="sharp", kind="live", params={})
    db_session.add_all([upcoming, run])
    await db_session.flush()
    db_session.add(Prediction(run_id=run.id, match_id=upcoming.id, p_home=0.5, p_draw=0.3, p_away=0.2))
    await db_session.flush()
    assert world["n"]
    settings_override({"leagues": [{"code": "PRF1", "timezone": "Europe/London"}]})
    assert [p["league"] for p in await engine.upcoming_predictions(db_session, "sharp")] == ["PRF1"]
    settings_override({"leagues": [{"code": "ENG1", "timezone": "Europe/London"}]})
    db_session.info.pop("upcoming_predictions", None)  # a new cycle (the load is shared within one)
    assert await engine.upcoming_predictions(db_session, "sharp") == []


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
