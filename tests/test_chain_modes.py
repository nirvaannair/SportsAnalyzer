"""A compounding chain keeps the mode its slips were made in: a real (Stake) slip's winnings roll on with real
money and a paper slip's with pretend money. Except: in Paper mode a real slip's winnings wait, because Paper stops
real money as switching off does (owner's call 2026-12-11); they roll on, still real, once the strategy is put back
in Approve or Auto."""

from datetime import UTC, datetime, timedelta

from backend.database.models import Competition, Match, Season, Strategy, StrategyBet, Team
from backend.flows import _queues
from backend.slips import _what_happens
from backend.strategies.engine import chain_awaiting_stake, chain_waiting, slip_mode


async def _setup(session, mode: str) -> dict:
    comp = Competition(code="CHM1", name="Chain Mode League", country="Testland", tier=1)
    session.add(comp)
    await session.flush()
    season = Season(competition_id=comp.id, start_year=2026, label="2026/27")
    teams = [Team(name=n, country="Testland") for n in ("Osasuna", "Elche")]
    session.add_all([season, *teams])
    await session.flush()
    kickoff = datetime.now(UTC) - timedelta(hours=4)
    match = Match(competition_id=comp.id, season_id=season.id, match_date=kickoff.date(), kickoff_at=kickoff,
                  home_team_id=teams[0].id, away_team_id=teams[1].id, status="finished", home_goals=1, away_goals=1)
    later = Match(competition_id=comp.id, season_id=season.id, match_date=kickoff.date() + timedelta(days=3),
                  home_team_id=teams[1].id, away_team_id=teams[0].id, status="scheduled")
    strategy = Strategy(name=f"Chain test {mode}", kind="chain", bet_style="multi", pick_by="chance", mode=mode,
                        bankroll_start=100.0, model="blend", reinvest_pct=100.0)
    session.add_all([match, later, strategy])
    await session.flush()
    return {"match": match, "later": later, "strategy": strategy}


def _slip(s: dict, mode: str, status: str, match: str = "match", **extra) -> StrategyBet:
    return StrategyBet(strategy_id=s["strategy"].id, match_id=s[match].id, market="multi", selection="4 legs",
                       mode=mode, p_model=0.1, price=10.06, price_source="stake", edge=0.0, stake=1.0, status=status,
                       settled_at=datetime.now(UTC) if status != "open" else None, **extra)


async def test_a_real_win_waits_while_the_strategy_is_in_paper(db_session) -> None:
    s = await _setup(db_session, "paper")  # the owner switched the strategy to paper after the slip was placed
    slip = _slip(s, "auto", "won", profit=9.06, stake_result="won", stake_payout=10.06)
    db_session.add(slip)
    await db_session.flush()
    assert await chain_waiting(db_session, s["strategy"]) is None  # nothing real is made in Paper
    assert await chain_awaiting_stake(db_session, s["strategy"]) is None
    assert slip_mode(s["strategy"], None) == "paper"  # new chains are pretend
    s["strategy"].mode = "auto"  # back to real money: the waiting win rolls on, real
    funded = await chain_waiting(db_session, s["strategy"])
    assert funded.id == slip.id and slip_mode(s["strategy"], funded) == "auto"


async def test_a_real_win_rolls_on_once_stake_reports_it(db_session) -> None:
    s = await _setup(db_session, "approve")  # the owner switched Auto to Approve after the slip was placed
    slip = _slip(s, "auto", "won", profit=9.06)  # won by the final scores; Stake hasn't reported yet
    db_session.add(slip)
    await db_session.flush()
    # Not ready until Stake reports what it paid: the next stake is the real payout.
    assert await chain_waiting(db_session, s["strategy"]) is None
    assert (await chain_awaiting_stake(db_session, s["strategy"])).id == slip.id
    slip.stake_result, slip.stake_payout = "won", 10.06
    await db_session.flush()
    funded = await chain_waiting(db_session, s["strategy"])
    assert funded.id == slip.id and await chain_awaiting_stake(db_session, s["strategy"]) is None
    assert slip_mode(s["strategy"], funded) == "auto"  # real money, as the chain started
    # Once the next slip of the chain exists, the win has rolled on: a new chain starts in the strategy's mode.
    db_session.add(_slip(s, "auto", "open", "later", chain_from=slip.id))
    await db_session.flush()
    assert await chain_waiting(db_session, s["strategy"]) is None
    assert slip_mode(s["strategy"], None) == "approve"


async def test_paper_win_stays_paper_after_the_strategy_went_real(db_session) -> None:
    s = await _setup(db_session, "auto")
    slip = _slip(s, "paper", "won", profit=9.06)
    db_session.add(slip)
    await db_session.flush()
    funded = await chain_waiting(db_session, s["strategy"])  # paper needs no Stake result
    assert funded.id == slip.id and slip_mode(s["strategy"], funded) == "paper"


async def test_a_paper_win_never_holds_up_real_wins(db_session) -> None:
    s = await _setup(db_session, "auto")
    paper = _slip(s, "paper", "won", profit=9.06)  # older than the real win, so it used to go first
    db_session.add(paper)
    await db_session.flush()
    other = Match(competition_id=s["later"].competition_id, season_id=s["later"].season_id,
                  match_date=s["later"].match_date + timedelta(days=1), home_team_id=s["later"].home_team_id,
                  away_team_id=s["later"].away_team_id, status="scheduled")
    real = _slip(s, "auto", "won", "later", profit=9.06, stake_result="won", stake_payout=10.06)
    db_session.add_all([other, real])
    await db_session.flush()
    assert paper.settled_at <= real.settled_at
    assert (await chain_waiting(db_session, s["strategy"])).id == real.id
    assert [w["id"] for w in (await _queues(db_session, [s["strategy"]]))[s["strategy"].id]] == [real.id, paper.id]
    s["other"] = other
    db_session.add(_slip(s, "auto", "open", "other", chain_from=real.id))  # the real win has rolled on
    await db_session.flush()
    assert (await chain_waiting(db_session, s["strategy"])).id == paper.id  # the paper chain still follows through


async def test_a_voided_next_slip_leaves_the_win_waiting(db_session) -> None:
    s = await _setup(db_session, "auto")
    slip = _slip(s, "approve", "won", profit=9.06, stake_result="won")
    db_session.add(slip)
    await db_session.flush()
    db_session.add(_slip(s, "approve", "void", "later", chain_from=slip.id, profit=0.0))  # never placed on Stake
    await db_session.flush()
    funded = await chain_waiting(db_session, s["strategy"])
    assert funded.id == slip.id and slip_mode(s["strategy"], funded) == "approve"


def test_bet_slips_page_says_the_slip_keeps_its_own_mode() -> None:
    s = Strategy(name="x", mode="approve", enabled=True, archived=False)
    text = _what_happens(s, True, "auto", 23)
    assert text.startswith("rolls on the winnings of slip #23") and "auto: real money" in text
    assert _what_happens(s, True, "paper", 7).startswith("rolls on the winnings of slip #7")
    s.mode = "paper"
    assert _what_happens(s, True).startswith("paper")
