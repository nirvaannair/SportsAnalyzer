"""Phase 2b of the 2026-12-06 code review (docs/review-phases.md): the rest of the real-money path.

R3: the price is checked again right before a bet goes out; Stake's own price for the placed bet is kept.
R4/R5: automatic bets use pinned options and only the pinned bet request.
R9: a cash-out ends its chain. R10: real money never goes on one outcome from two strategies.
R11: separate paper and real pots; Resume resets the peak. R13: the smaller money-path items.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import select, text

from backend.core.settings import cfg
from backend.database.models import AppSetting, StakeOperation, Strategy, StrategyBet
from backend.execution import reconcile
from backend.execution.bettable import LegCheck
from backend.execution.guardrails import Limits, day_start
from backend.execution.reconcile import (
    APPROVED_BY_HAND,
    AUTO_APPROVED,
    HELD_PREFIX,
    placed_multiplier,
)
from backend.execution.stake_parse import _selection
from backend.execution.stake_requests import build_bet_variables, is_bet_mutation, parse_sport_bets
from backend.strategies import engine
from backend.strategies.core import bankroll, round_down
from tests.test_bet_results import _setup
from tests.test_review_phase2a import _Factory, _order, _slip

ROOT = Path(__file__).resolve().parents[1]


# ----------------------------------------------------------------------------- R3: price at dispatch

def test_stakes_own_price_is_read_from_its_answer() -> None:
    answer = {"data": {"sportBet": {"id": "b1", "amount": 2, "outcomes": [{"id": "a", "odds": 1.69},
                                                                          {"id": "b", "odds": 1.61}],
                                    "potentialMultiplier": 2.7209}}}
    assert placed_multiplier(answer) == 2.7209
    del answer["data"]["sportBet"]["potentialMultiplier"]
    assert placed_multiplier(answer) == round(1.69 * 1.61, 4)  # no multiplier: the legs' odds multiplied
    assert placed_multiplier({"errors": [{"message": "x"}]}) is None and placed_multiplier(None) is None


async def test_a_price_that_fell_too_far_stops_the_order(db_session) -> None:
    order = _order("approved", price_at_creation=5.0, min_price=reconcile.price_floor(5.0))
    db_session.add(order)
    await db_session.flush()
    drop = cfg("strategies.real.max_price_drop")
    assert order.min_price == round(5.0 * (1 - drop), 4)
    assert "fell from 5.00 to 4.20" in await reconcile.price_problem(db_session, order, 4.2)
    assert await reconcile.price_problem(db_session, order, 5.0 * (1 - drop / 2)) is None  # within the tolerance
    assert await reconcile.price_problem(db_session, order, 6.0) is None  # a better price is always fine
    assert await reconcile.price_problem(db_session, order, None) is None  # no price: a leg problem already


async def _no_sure(session, reading=None):
    return None


async def test_value_and_sure_rules_are_checked_again_at_the_new_price(db_session, monkeypatch) -> None:
    s = await _setup(db_session)
    strategy = s["strategy"]
    strategy.pick_by, strategy.min_edge = "value", 0.05
    order = _order("approved", price_at_creation=5.0)
    db_session.add(order)
    await db_session.flush()
    db_session.add(_slip(s, order, match_key="m2", p_model=0.22, price=5.0))
    await db_session.flush()
    monkeypatch.setattr(engine, "sure_rule", _no_sure)
    assert await reconcile.price_problem(db_session, order, 5.0) is None  # 0.22 x 5.0 - 1 = 10% value
    assert "no longer value" in await reconcile.price_problem(db_session, order, 4.76)  # 4.7%: below 5%

    async def sure(session, reading=None):
        return {"blocked": None, "min_chance": 0.8, "min_edge": 0.0}

    monkeypatch.setattr(engine, "sure_rule", sure)
    assert "only-very-sure" in await reconcile.price_problem(db_session, order, 5.0)  # a 22% chance isn't sure


async def _dispatch_setup(db_session, monkeypatch, check: LegCheck):
    from backend.api import routes_stake
    from backend.execution import bettable

    monkeypatch.setattr(routes_stake, "AsyncSessionFactory", _Factory(db_session))
    op = SimpleNamespace(operation_name=cfg("stake.bet_operation"), query="mutation X { y }",
                         sample_variables={"amount": 1, "currency": "inr", "outcomeIds": ["x"]})

    async def bet_operation(session, multi=False):
        return op

    async def order_problems(session, outcome_ids):
        return check

    monkeypatch.setattr(routes_stake, "bet_operation", bet_operation)
    monkeypatch.setattr(bettable, "order_problems", order_problems)
    db_session.add(AppSetting(key="stake_execution_enabled", value=True))
    await db_session.flush()
    return routes_stake


async def test_an_order_you_approved_waits_through_a_suspended_market(db_session, monkeypatch) -> None:
    routes = await _dispatch_setup(db_session, monkeypatch,
                                   LegCheck(["Hull v Leeds: market closed or suspended on Stake"], True, None))
    mine = _order("approved", approved_at=datetime.now(UTC), status_detail=APPROVED_BY_HAND)
    auto = _order("approved", approved_at=datetime.now(UTC), status_detail=AUTO_APPROVED, outcomes=["out-b"])
    db_session.add_all([mine, auto])
    await db_session.flush()

    answer = await routes.next_order()
    assert answer["order"] is None
    await db_session.refresh(mine)
    await db_session.refresh(auto)
    assert mine.status == "approved" and mine.status_detail.startswith(HELD_PREFIX)  # waits, until kick-off
    assert auto.status == "blocked"  # no person approved it: the strategy plans again


async def test_a_price_drop_blocks_an_auto_order_at_dispatch(db_session, monkeypatch) -> None:
    routes = await _dispatch_setup(db_session, monkeypatch, LegCheck([], False, 4.0))
    order = _order("approved", approved_at=datetime.now(UTC), status_detail=AUTO_APPROVED,
                   price_at_creation=5.0, min_price=reconcile.price_floor(5.0))
    db_session.add(order)
    await db_session.flush()
    await routes.next_order()
    await db_session.refresh(order)
    assert order.status == "blocked" and "fell from 5.00 to 4.00" in order.status_detail


async def test_cashouts_go_before_bets_even_with_execution_off(db_session, monkeypatch) -> None:
    routes = await _dispatch_setup(db_session, monkeypatch, LegCheck([], False, 2.0))
    await db_session.execute(text("UPDATE app_settings SET value = 'false' WHERE key = 'stake_execution_enabled'"))
    bet = _order("approved", approved_at=datetime.now(UTC) - timedelta(minutes=5))
    cashout = _order("approved", approved_at=datetime.now(UTC), kind="cashout", source="cashout",
                     request_preview={"iid": "sport:1", "bet_id": "b1"})
    db_session.add_all([bet, cashout])
    await db_session.flush()
    answer = await routes.next_order()
    assert answer["order"]["id"] == cashout.id and answer["order"]["kind"] == "cashout"
    await db_session.refresh(bet)
    assert bet.status == "approved"  # waits for Execution


async def test_the_placed_price_is_kept_on_the_order_and_its_slip(db_session, monkeypatch) -> None:
    from backend.api import routes_stake
    from backend.api.routes_stake import OrderResult, order_result

    monkeypatch.setattr(routes_stake, "AsyncSessionFactory", _Factory(db_session))
    s = await _setup(db_session)
    order = _order("sent", price_at_creation=2.0)
    db_session.add(order)
    await db_session.flush()
    slip = _slip(s, order, match_key="m2", p_model=0.5, price=2.0)
    db_session.add(slip)
    await db_session.flush()
    await order_result(order.id, OrderResult(response={"data": {"sportBet": {
        "id": "stake-1", "outcomes": [{"id": "out-a", "odds": 2.1}], "potentialMultiplier": 2.1}}}))
    await db_session.refresh(slip)
    assert order.placed_price == 2.1 and slip.price == 2.1 and math.isclose(slip.edge, 0.05)


# ----------------------------------------------------------------------------- R4 / R5: pinned bet request

def test_automatic_bets_use_the_pinned_options() -> None:
    sample = {"amount": 1, "currency": "inr", "outcomeIds": ["x"], "oddsChange": "any", "stakeShieldEnabled": True,
              "betType": "casino", "nested": {"stakeShieldEnabled": True}}
    variables = build_bet_variables(sample, ["a", "b"], 2.0, "inr")
    options = cfg("stake.bet_options")
    assert variables["oddsChange"] == options["oddsChange"] and variables["betType"] == options["betType"]
    assert variables["stakeShieldEnabled"] is options["stakeShieldEnabled"]
    assert variables["nested"]["stakeShieldEnabled"] is options["stakeShieldEnabled"]
    assert variables["amount"] == 2.0  # a switch is never taken for the amount
    assert sample["stakeShieldEnabled"] is True  # the learned template is not changed


async def test_only_the_pinned_mutation_is_the_bet_request(db_session) -> None:
    from backend.execution.orders import bet_operation

    name = cfg("stake.bet_operation")
    now = datetime.now(UTC)
    db_session.add_all([
        StakeOperation(operation_name=name, kind="mutation", query="q", sample_variables={},
                       last_seen_at=now - timedelta(days=1)),
        StakeOperation(operation_name="CasinoPlaceBet", kind="mutation", query="q", sample_variables={},
                       last_seen_at=now),  # newer, and has "bet" in its name: used to win
    ])
    await db_session.flush()
    assert (await bet_operation(db_session)).operation_name == name
    assert not is_bet_mutation("CasinoPlaceBet", "mutation")


# ----------------------------------------------------------------------------- R9 / R13: chains

async def test_a_cashout_ends_its_chain(db_session) -> None:
    s = await _setup(db_session)
    s["strategy"].mode = "auto"  # real slips roll on only while the strategy bets real money
    cashed = _slip(s, None, status="won", profit=20.0, stake_result="cashout", settled_at=datetime.now(UTC))
    db_session.add(cashed)
    await db_session.flush()
    assert await engine.chain_waiting(db_session, s["strategy"]) is None
    cashed.stake_result = "won"
    await db_session.flush()
    assert (await engine.chain_waiting(db_session, s["strategy"])).id == cashed.id


async def test_a_won_slip_rolls_on_by_our_result_when_stakes_never_comes(db_session) -> None:
    s = await _setup(db_session)
    s["strategy"].mode = "auto"  # real slips roll on only while the strategy bets real money
    days = cfg("strategies.real.stake_result_fallback_days")
    slip = _slip(s, None, status="won", profit=2.0, settled_at=datetime.now(UTC) - timedelta(days=days - 1))
    db_session.add(slip)
    await db_session.flush()
    assert await engine.chain_waiting(db_session, s["strategy"]) is None  # still waiting for Stake
    assert (await engine.chain_awaiting_stake(db_session, s["strategy"])).id == slip.id
    slip.settled_at = datetime.now(UTC) - timedelta(days=days + 1)
    await db_session.flush()
    assert (await engine.chain_waiting(db_session, s["strategy"])).id == slip.id
    assert await engine.chain_awaiting_stake(db_session, s["strategy"]) is None


# ----------------------------------------------------------------------------- R10: across strategies

async def test_real_money_never_goes_on_one_outcome_from_two_strategies(db_session) -> None:
    s = await _setup(db_session)
    other = Strategy(name="Other one", kind="chain", bankroll_start=100.0, model="blend")
    db_session.add(other)
    await db_session.flush()
    leg = {"match_id": s["m2"].id, "market": "1x2", "selection": "home", "outcome_id": "out-shared"}
    db_session.add_all([
        StrategyBet(strategy_id=other.id, match_id=s["m2"].id, market="1x2", selection="home", mode="auto",
                    p_model=0.5, price=2.0, price_source="stake", edge=0.0, stake=1.0, legs=[leg]),
        StrategyBet(strategy_id=other.id, match_id=s["m2"].id, market="btts", selection="yes", mode="paper",
                    p_model=0.5, price=2.0, price_source="stake", edge=0.0, stake=1.0,
                    legs=[{**leg, "outcome_id": "out-paper"}]),
    ])
    await db_session.flush()
    taken = await engine.real_outcomes_elsewhere(db_session, s["strategy"])
    assert taken == {"out-shared": ["Other one"]}  # paper slips are no real money
    assert await engine.real_outcomes_elsewhere(db_session, other) == {}  # its own slips don't count


def test_strategies_with_the_same_setup_are_named() -> None:
    def make(id_, name, **extra):
        values = dict(kind="chain", bet_style="multi", pick_by="chance", model="blend", markets=["1x2"], leagues=[],
                      target_odds=10.0, multi_legs=4, min_price=1.2, max_price=3.0, min_prob=0.0, max_prob=1.0,
                      min_edge=0.05, leg_min_edge=None, enabled=True, archived=False)
        values.update(extra)
        return Strategy(id=id_, name=name, **values)

    twins = engine.same_setups([make(1, "A"), make(2, "B", starting_bet=5.0), make(3, "C", target_odds=5.0),
                                make(4, "D", enabled=False)])
    assert twins == {1: ["B"], 2: ["A"]}  # the stake differs, the slips don't; C picks differently, D is off


# ----------------------------------------------------------------------------- R11: pots

def test_resume_resets_the_peak() -> None:
    profits = [50.0, -60.0]
    assert bankroll(100.0, 100.0, profits).drawdown_pct == 40.0  # 150 -> 90
    assert bankroll(100.0, 100.0, profits, peak_from=2).drawdown_pct == 0.0  # resumed at 90
    assert bankroll(100.0, 100.0, [*profits, -9.0], peak_from=2).drawdown_pct == 10.0


async def test_paper_and_real_money_keep_separate_pots(db_session, monkeypatch) -> None:
    from backend.api import routes_strategies
    from backend.api.routes_strategies import StrategyFields, update_strategy

    s = await _setup(db_session)
    strategy = s["strategy"]
    strategy.mode = "auto"
    now = datetime.now(UTC)
    db_session.add_all([
        _slip(s, None, mode="paper", status="lost", profit=-60.0, stake=60.0, settled_at=now),
        _slip(s, None, match_key="m2", mode="auto", status="won", profit=5.0, stake=5.0, settled_at=now),
    ])
    await db_session.flush()
    real = await engine.strategy_bankroll(db_session, strategy)
    paper = await engine.strategy_bankroll(db_session, strategy, real=False)
    assert (real.pot, paper.pot) == (105.0, 40.0)  # the paper loss never shrinks the real pot

    strategy.paused_reason = "Paused automatically"
    monkeypatch.setattr(routes_strategies, "AsyncSessionFactory", _Factory(db_session))
    await update_strategy(strategy.id, StrategyFields(resume=True))
    assert strategy.paused_reason is None and strategy.peak_reset_at is not None
    assert (await engine.strategy_bankroll(db_session, strategy, real=False)).drawdown_pct == 0.0


# ----------------------------------------------------------------------------- R13

def test_limits_that_are_not_finite_block_real_bets(monkeypatch) -> None:
    for raw in ("nan", "inf", "-5", "abc"):
        monkeypatch.setenv("STAKE_APPROVAL_ABOVE", raw)
        assert Limits.from_env().invalid == ("STAKE_APPROVAL_ABOVE",), raw
    monkeypatch.setenv("STAKE_APPROVAL_ABOVE", "3000")
    assert Limits.from_env().invalid == ()


def test_stakes_round_down_to_stakes_increment() -> None:
    step = cfg("strategies.stake_increment")
    assert round_down(1.9, step) == 1.9  # a ₹1 win at 1.9 rolls on as ₹1.90, not ₹1
    assert round_down(1.999, 0.01) == 1.99 and round_down(7.9, 1) == 7.0


def test_the_day_starts_at_the_owners_midnight() -> None:
    from zoneinfo import ZoneInfo

    start = day_start(datetime(2026, 12, 8, 20, 0, tzinfo=UTC))  # 01:30 on the 9th in India
    local = start.astimezone(ZoneInfo(cfg("app.day_timezone")))
    assert (local.hour, local.minute) == (0, 0) and start <= datetime(2026, 12, 8, 20, 0, tzinfo=UTC)


async def test_one_strategy_cycle_at_a_time_across_processes(db_session) -> None:
    async with engine.cycle_lock(db_session):
        held = (await db_session.execute(text(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid()"))).scalar_one()
    assert held >= 1


def test_one_x_two_is_mapped_by_name_only() -> None:
    assert _selection("1", "Venezia", "Venezia FC", "Sassuolo") == "home"
    assert _selection("1", "FC Bayern Munich", "LOSC Lille", "Bayern Munich") == "away"
    assert _selection("1", "Draw", "A", "B") == "draw"
    assert _selection("1", "AL Draih", "Al Hilal", "Diriyah Club") is None  # unsure: no price, never a guess


def test_only_the_owners_bet_lists_count() -> None:
    mine = {"user": {"id": "me", "activeSportBets": [{"__typename": "SportBet", "id": "b1", "amount": 1}]}}
    other = {"user": {"id": "someone", "activeSportBets": [{"__typename": "SportBet", "id": "b2", "amount": 1}]}}
    assert [b["id"] for b in parse_sport_bets(mine, "me")] == ["b1"]
    assert parse_sport_bets(other, "me") == []
    assert [b["id"] for b in parse_sport_bets(other)] == ["b2"]  # the id isn't known yet: as before


async def test_a_renamed_starter_never_comes_back(db_session) -> None:
    from backend.api import routes_strategies

    await routes_strategies._ensure_defaults(db_session)
    names = [d["name"] for d in cfg("strategies.starters")]
    first = (await db_session.execute(select(Strategy).where(Strategy.name == names[0]))).scalar_one()
    first.name = "My renamed starter"
    await db_session.flush()
    await routes_strategies._ensure_defaults(db_session)
    again = (await db_session.execute(select(Strategy).where(Strategy.name == names[0]))).scalars().all()
    assert again == []  # remembered by id: not made a second time
    made = (await db_session.get(AppSetting, routes_strategies.STARTERS_MADE)).value
    assert made[names[0]] == first.id


def test_the_helper_takes_orders_only_when_logged_in_and_frees_only_its_own_tick() -> None:
    script = (ROOT / "extension" / "content.js").read_text(encoding="utf-8")
    assert "if (bal === null) return;" in script.split("async function tick()")[1]
    assert "if (token === tickToken) busy = false;" in script
    manifest = (ROOT / "extension" / "manifest.json").read_text(encoding="utf-8")
    assert "stake.ac" not in manifest and "stake.bet" not in manifest
