"""Phase 2a of the 2026-12-06 code review (docs/review-phases.md): real money can't be lost or doubled.

R1: an order with no answer is "unknown", never voided or rolled on; late and repeated answers are taken; unknown
orders are matched to the owner's Stake bets; the same order always carries the same one-time key.
R6: status changes are conditional on the status they start from.
R7: switching a strategy off cancels its queued orders; every order is checked again right before it goes out.
R8: the helper really calls its self-update.
"""

from __future__ import annotations

import dataclasses
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import update

from backend.core.settings import cfg
from backend.database.models import AppSetting, StakeBet, StakeOrder, StrategyBet
from backend.execution import reconcile
from backend.execution.guardrails import Limits
from backend.execution.reconcile import AUTO_APPROVED, classify_answer
from backend.execution.stake_requests import build_bet_variables, order_seed
from backend.strategies import engine
from tests.test_bet_results import _setup

ROOT = Path(__file__).resolve().parents[1]
CURRENCY = Limits.from_env().currency


# ----------------------------------------------------------------------------- R1: what an answer means

def test_only_a_clear_answer_from_stake_decides() -> None:
    assert classify_answer({"data": {"placeBet": {"id": "b1"}}}, None) == ("placed", "b1", "Placed")
    assert classify_answer({"errors": [{"message": "Insufficient balance"}]}, None)[0] == "failed"
    # No answer, a timeout, an error page that wasn't Stake's JSON, or JSON without a bet id: Stake may have taken it.
    assert classify_answer(None, "TimeoutError: signal timed out")[0] == "unknown"
    assert classify_answer({}, "Failed to fetch")[0] == "unknown"
    assert classify_answer({"errors": [{"message": "Stake returned HTTP 502 (not JSON)"}]}, None)[0] == "unknown"
    assert classify_answer({"data": {"placeBet": None}}, None)[0] == "unknown"


def test_the_same_order_always_sends_the_same_one_time_key() -> None:
    sample = {"amount": 1, "currency": "inr", "outcomeIds": ["x"], "identifier": "0f8fad5b-d9cb-469f-a165-70867728950e"}

    class Order:
        def __init__(self, id_: int) -> None:
            self.id, self.created_at = id_, datetime(2026, 12, 8, tzinfo=UTC)

    first = build_bet_variables(sample, ["a"], 2.0, "inr", order_seed(Order(7)))["identifier"]
    again = build_bet_variables(sample, ["a"], 2.0, "inr", order_seed(Order(7)))["identifier"]
    other = build_bet_variables(sample, ["a"], 2.0, "inr", order_seed(Order(8)))["identifier"]
    assert first == again != other
    assert re.fullmatch(r"[0-9a-f-]{36}", first)  # still a UUID, as Stake sent it
    previews = {build_bet_variables(sample, ["a"], 2.0, "inr")["identifier"] for _ in range(3)}
    assert len(previews) == 3  # without an order: random
    short = build_bet_variables({**sample, "identifier": "abc123"}, ["a"], 2.0, "inr", order_seed(Order(7)))
    assert len(short["identifier"]) == 8 and short["identifier"] != "abc123"
    empty = build_bet_variables({**sample, "identifier": ""}, ["a", "b"], 2.0, "inr", order_seed(Order(7)))
    assert empty["identifier"] == ""  # Stake's multi request sends it empty: kept empty


# ----------------------------------------------------------------------------- helpers

def _order(status: str, amount: float = 2.0, outcomes: list[str] | None = None, sent_minutes_ago: float = 0,
           **extra) -> StakeOrder:
    outcomes = outcomes or ["out-a"]
    sent = datetime.now(UTC) - timedelta(minutes=sent_minutes_ago)
    extra.setdefault("kind", "multi" if len(outcomes) > 1 else "bet")
    return StakeOrder(source=extra.pop("source", "strategy:Results test"),
                      outcome_id=outcomes[0], outcome_ids=outcomes if len(outcomes) > 1 else None,
                      description="test", amount=amount, currency=CURRENCY, status=status,
                      sent_at=sent if status in ("sent", "unknown", "failed", "placed") else None, **extra)


def _slip(s: dict, order: StakeOrder | None, match_key: str = "m1", **extra) -> StrategyBet:
    values = dict(strategy_id=s["strategy"].id, match_id=s[match_key].id, market="1x2", selection="home",
                  mode="auto", p_model=0.5, price=2.0, price_source="stake", edge=0.0, stake=2.0, status="open",
                  stake_order_id=order.id if order is not None else None)
    values.update(extra)
    return StrategyBet(**values)


def _stake_bet(id_: str, outcomes: list[str], amount: float = 2.0, placed_minutes_ago: float = 0) -> StakeBet:
    return StakeBet(id=id_, status="confirmed", active=True, amount=amount, currency=CURRENCY,
                    placed_at=datetime.now(UTC) - timedelta(minutes=placed_minutes_ago),
                    raw={"outcomes": [{"id": o, "status": "pending"} for o in outcomes]})


class _Factory:
    """Route handlers open their own session; in tests they share the test's (rolled back at the end)."""

    def __init__(self, session) -> None:
        self.session = session

    def __call__(self):
        return self

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *exc):
        return False


# ----------------------------------------------------------------------------- R1: unanswered orders

async def test_an_unanswered_order_becomes_unknown_and_its_slip_stays_open(db_session) -> None:
    s = await _setup(db_session)
    late = cfg("stake.sent_timeout_minutes") + 1
    order = _order("sent", sent_minutes_ago=late)
    cashout = _order("sent", sent_minutes_ago=late, kind="cashout", source="cashout")
    db_session.add_all([order, cashout])
    await db_session.flush()
    slip = _slip(s, order)  # m1 is finished: without the fix it would be voided or settled
    db_session.add(slip)
    await db_session.flush()

    await engine.settle(db_session)
    await db_session.refresh(order)
    await db_session.refresh(cashout)
    assert order.status == "unknown" and "never sent again" in order.status_detail
    assert cashout.status == "failed"  # a cash-out has nothing to double
    assert slip.status == "open" and slip.profit is None  # not voided, not settled, its stake still counts


async def test_a_won_slip_is_not_funded_twice_while_its_next_slip_is_unknown(db_session) -> None:
    s = await _setup(db_session)
    parent = _slip(s, None, status="won", profit=2.0, stake_result="won", settled_at=datetime.now(UTC))
    db_session.add(parent)
    await db_session.flush()
    order = _order("unknown", sent_minutes_ago=10)
    db_session.add(order)
    await db_session.flush()
    db_session.add(_slip(s, order, match_key="m2", chain_from=parent.id))
    await db_session.flush()

    await engine.settle(db_session)
    assert await engine.chain_waiting(db_session, s["strategy"]) is None  # the win is still riding on the unknown slip


async def test_unknown_orders_are_matched_to_the_owners_stake_bets(db_session) -> None:
    single = _order("unknown", outcomes=["out-a"], sent_minutes_ago=10)
    multi = _order("unknown", amount=3.0, outcomes=["out-b", "out-c"], sent_minutes_ago=10)
    lonely = _order("unknown", outcomes=["out-d"], sent_minutes_ago=10)
    db_session.add_all([single, multi, lonely])
    db_session.add_all([
        _stake_bet("stake-1", ["out-a"], placed_minutes_ago=9),
        _stake_bet("stake-2", ["out-b", "out-c"], amount=3.0, placed_minutes_ago=9),
        _stake_bet("other-amount", ["out-d"], amount=5.0, placed_minutes_ago=9),     # not the same bet
        _stake_bet("too-early", ["out-d"], placed_minutes_ago=10 + cfg("stake.clock_skew_minutes") + 5),
    ])
    await db_session.flush()

    counts = await reconcile.resolve_unknown(db_session)
    assert counts == {"placed": 2, "failed": 0}
    assert (single.status, single.stake_bet_id) == ("placed", "stake-1")
    assert (multi.status, multi.stake_bet_id) == ("placed", "stake-2")
    assert lonely.status == "unknown"  # no matching bet, but not old enough to give up on


async def test_given_up_only_after_the_bet_list_was_read_well_after_it(db_session) -> None:
    hours = cfg("stake.unknown_give_up_hours")
    order = _order("unknown", sent_minutes_ago=hours * 60 + 5)
    db_session.add(order)
    await db_session.flush()
    assert (await reconcile.resolve_unknown(db_session))["failed"] == 0  # the list was never read: no evidence
    db_session.add(AppSetting(key="stake_active_list_at", value=datetime.now(UTC).isoformat()))
    await db_session.flush()
    assert (await reconcile.resolve_unknown(db_session))["failed"] == 1
    assert order.status == "failed" and "never showed it" in order.status_detail


# ----------------------------------------------------------------------------- R1: the helper's answers

async def test_late_and_repeated_answers_are_taken(db_session, monkeypatch) -> None:
    from backend.api import routes_stake
    from backend.api.routes_stake import OrderResult, order_result

    monkeypatch.setattr(routes_stake, "AsyncSessionFactory", _Factory(db_session))
    s = await _setup(db_session)
    order = _order("sent")
    db_session.add(order)
    await db_session.flush()
    slip = _slip(s, order, match_key="m2")
    db_session.add(slip)
    await db_session.flush()

    answer = await order_result(order.id, OrderResult(error="TypeError: Failed to fetch"))
    assert answer["status"] == "unknown"  # the request broke: Stake may have taken it
    placed = OrderResult(response={"data": {"placeBet": {"id": "stake-9"}}})
    answer = await order_result(order.id, placed)  # the helper's retry, late
    assert answer["status"] == "placed" and "late" in answer["status_detail"]
    again = await order_result(order.id, placed)  # and once more: nothing changes, no 409, so the helper stops
    assert again["status"] == "placed"
    assert order.stake_bet_id == "stake-9"

    # Given up on (no answer for a day), then Stake's answer arrives after all: the slip is real money again.
    gone = _order("failed", status_detail="Not placed: no answer, and your Stake bets never showed it")
    db_session.add(gone)
    await db_session.flush()
    voided = _slip(s, gone, match_key="m2", market="ou25", selection="over", status="void", profit=0.0,
                   settled_at=datetime.now(UTC))
    db_session.add(voided)
    await db_session.flush()
    await order_result(gone.id, OrderResult(response={"data": {"placeBet": {"id": "stake-10"}}}))
    await db_session.refresh(voided)
    assert gone.status == "placed" and voided.status == "open" and voided.profit is None


async def test_an_answer_for_an_order_never_sent_is_refused(db_session, monkeypatch) -> None:
    from fastapi import HTTPException

    from backend.api import routes_stake
    from backend.api.routes_stake import OrderResult, order_result

    monkeypatch.setattr(routes_stake, "AsyncSessionFactory", _Factory(db_session))
    order = _order("approved")
    db_session.add(order)
    await db_session.flush()
    with pytest.raises(HTTPException) as caught:
        await order_result(order.id, OrderResult(response={"data": {"placeBet": {"id": "x"}}}))
    assert caught.value.status_code == 409


# ----------------------------------------------------------------------------- R6: no overwriting

async def test_an_expiry_never_overwrites_an_order_the_helper_just_took(db_session) -> None:
    s = await _setup(db_session)  # m1 kicked off 4 hours ago
    order = _order("approved", approved_at=datetime.now(UTC))
    db_session.add(order)
    await db_session.flush()
    slip = _slip(s, order)
    db_session.add(slip)
    await db_session.flush()
    # The helper takes it in another transaction; this session still holds the old "approved" copy.
    await db_session.execute(update(StakeOrder).where(StakeOrder.id == order.id).values(
        status="sent", sent_at=datetime.now(UTC)).execution_options(synchronize_session=False))
    assert order.status == "approved"

    await engine.settle(db_session)
    assert order.status == "sent" and slip.status == "open"  # not rejected, not voided


async def test_approve_and_reject_only_from_the_right_status(db_session, monkeypatch) -> None:
    from fastapi import HTTPException

    from backend.api import routes_stake

    monkeypatch.setattr(routes_stake, "AsyncSessionFactory", _Factory(db_session))
    order = _order("sent")
    db_session.add(order)
    await db_session.flush()
    for action in (routes_stake.approve, routes_stake.reject):
        with pytest.raises(HTTPException) as caught:
            await action(order.id)
        assert caught.value.status_code == 409
    assert order.status == "sent"


# ----------------------------------------------------------------------------- R7: queued orders

async def test_switching_a_strategy_off_cancels_its_queued_orders(db_session, monkeypatch) -> None:
    from backend.api import routes_strategies
    from backend.api.routes_strategies import StrategyFields, update_strategy

    monkeypatch.setattr(routes_strategies, "AsyncSessionFactory", _Factory(db_session))
    s = await _setup(db_session)
    s["strategy"].enabled, s["strategy"].mode = True, "auto"
    queued, waiting, gone = _order("approved", approved_at=datetime.now(UTC)), _order("pending_approval"), _order("sent")
    db_session.add_all([queued, waiting, gone])
    await db_session.flush()
    db_session.add_all([_slip(s, o, match_key="m2", market=m) for o, m in zip((queued, waiting, gone),
                                                                               ("1x2", "ou25", "btts"), strict=True)])
    await db_session.flush()

    await update_strategy(s["strategy"].id, StrategyFields(enabled=False))
    for o in (queued, waiting, gone):
        await db_session.refresh(o)
    assert queued.status == waiting.status == "rejected" and "switched off" in queued.status_detail
    assert gone.status == "sent"  # already with the helper: its fate is decided by Stake's answer


async def test_putting_a_strategy_in_paper_cancels_its_queued_real_orders(db_session, monkeypatch) -> None:
    # Owner's call 2026-12-11: Paper stops real money as switching off does.
    from backend.api import routes_strategies
    from backend.api.routes_strategies import StrategyFields, update_strategy

    monkeypatch.setattr(routes_strategies, "AsyncSessionFactory", _Factory(db_session))
    s = await _setup(db_session)
    s["strategy"].enabled, s["strategy"].mode = True, "auto"
    queued, gone = _order("approved", approved_at=datetime.now(UTC)), _order("sent")
    db_session.add_all([queued, gone])
    await db_session.flush()
    db_session.add_all([_slip(s, o, match_key="m2", market=m) for o, m in zip((queued, gone), ("1x2", "ou25"),
                                                                               strict=True)])
    await db_session.flush()

    await update_strategy(s["strategy"].id, StrategyFields(mode="paper"))
    for o in (queued, gone):
        await db_session.refresh(o)
    assert queued.status == "rejected" and "Paper mode" in queued.status_detail
    assert gone.status == "sent"


async def test_every_order_is_checked_again_right_before_it_goes_out(db_session) -> None:
    s = await _setup(db_session)
    s["strategy"].enabled, s["strategy"].mode = True, "auto"
    order = _order("approved", amount=50.0, approved_at=datetime.now(UTC), status_detail=AUTO_APPROVED)
    db_session.add(order)
    await db_session.flush()
    db_session.add(_slip(s, order, match_key="m2"))
    await db_session.flush()
    limits = dataclasses.replace(Limits.from_env(), approval_above=100.0)

    assert await reconcile.dispatch_problem(db_session, order, limits) is None
    lowered = dataclasses.replace(limits, approval_above=10.0)  # the owner lowered STAKE_APPROVAL_ABOVE meanwhile
    assert (await reconcile.dispatch_problem(db_session, order, lowered))[0] == "pending_approval"
    order.status_detail = "Approved by you"  # a person approved it: the threshold doesn't apply again
    assert await reconcile.dispatch_problem(db_session, order, lowered) is None
    s["strategy"].mode = "paper"  # put in Paper meanwhile: nothing real goes out
    assert "Paper mode" in (await reconcile.dispatch_problem(db_session, order, limits))[1]
    s["strategy"].mode, s["strategy"].enabled = "auto", False
    assert (await reconcile.dispatch_problem(db_session, order, limits))[0] == "rejected"


# ----------------------------------------------------------------------------- R8 and the helper's own code

def test_the_helper_updates_itself_and_keeps_its_answers() -> None:
    content = (ROOT / "extension" / "content.js").read_text(encoding="utf-8")
    manifest = json.loads((ROOT / "extension" / "manifest.json").read_text(encoding="utf-8"))
    assert re.search(r"const VERSION = '([\d.]+)'", content).group(1) == manifest["version"]
    tick = content[content.index("async function tick()"):]
    heartbeat, update_call, place = (tick.index("type: 'heartbeat'"), tick.index("await selfUpdate(beat.flags)"),
                                     tick.index("await placeNext()"))
    assert heartbeat < update_call < place  # after a good heartbeat, before any bet starts
    place_next = content[content.index("async function placeNext()"):content.index("async function tick()")]
    assert place_next.index("keepResult(") < place_next.index("deliverResults(")  # stored before it is sent
    assert "if (await deliverResults()) return;" in tick  # undelivered answers go first, no new order meanwhile
