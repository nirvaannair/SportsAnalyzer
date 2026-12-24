"""Approvals page (owner, 2026-12-24): real bets waiting for a click have their own tab, with a count in the sidebar."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from backend import approvals
from backend.core.settings import cfg
from backend.database.models import StakeFixture, StakeOrder, StakeOutcome, StrategyBet
from backend.execution.bettable import LegCheck
from backend.execution.guardrails import Limits
from backend.execution.reconcile import AUTO_APPROVED
from tests.test_chain_modes import _setup

KICKOFF = datetime.now(UTC).replace(microsecond=0) + timedelta(days=2)


async def _waiting(session, mode: str = "auto", amount: float = 3500.0, **order_extra) -> tuple[dict, StakeOrder, StrategyBet]:
    """A strategy's slip on the "later" match, its order waiting, and that match's outcome on Stake at 2.10."""
    s = await _setup(session, mode)
    s["later"].kickoff_at = KICKOFF
    session.add(StakeFixture(id=f"fx-{mode}", name="Elche - Osasuna", start_time=KICKOFF, home_name="Elche",
                             away_name="Osasuna", league_code="CHM1", match_id=s["later"].id))
    session.add(StakeOutcome(outcome_id=f"out-{mode}", stake_fixture_id=f"fx-{mode}", market_code="29", selection="yes",
                             fixture_name="Elche - Osasuna", market_name="Both Teams to Score", name="Yes", price=2.10,
                             active=True, seen_at=datetime.now(UTC)))
    order = StakeOrder(**{**dict(source="strategy:x", kind="bet", outcome_id=f"out-{mode}", description="test",
                                 amount=amount, currency=Limits.from_env().currency, status="pending_approval",
                                 price_at_creation=2.0, min_price=1.9), **order_extra})
    session.add(order)
    await session.flush()
    bet = StrategyBet(strategy_id=s["strategy"].id, match_id=s["later"].id, market="btts", selection="yes", mode=mode,
                      p_model=0.55, price=2.0, price_source="stake", edge=0.1, stake=amount, status="open",
                      stake_order_id=order.id,
                      legs=[{"match_id": s["later"].id, "market": "btts", "selection": "yes", "price": 2.0, "p": 0.55,
                             "outcome_id": f"out-{mode}"}])
    session.add(bet)
    await session.flush()
    return s, order, bet


@pytest.fixture
def fine(monkeypatch):
    """Stake would take every leg at 2.10 (the leg checks have their own tests)."""
    async def ok(session, outcome_ids):
        return LegCheck([], False, 2.10)

    monkeypatch.setattr(approvals, "order_problems", ok)
    monkeypatch.setenv("STAKE_APPROVAL_ABOVE", "3000")


async def test_a_waiting_bet_shows_what_it_pays_now_and_when_to_decide(db_session, fine) -> None:
    s, order, bet = await _waiting(db_session)
    view = await approvals.view(db_session)
    [item] = [i for i in view["waiting"] if i["id"] == order.id]
    assert item["amount"] == 3500.0 and item["price_now"] == 2.10 and item["pays"] == 7350.0
    assert item["chance"] == 0.55 and item["value"] == round(0.55 * 2.10 - 1, 4) and item["problems"] == []
    assert item["above_limit"] and view["approval_above"] == 3000.0  # Auto mode, but above the limit
    assert item["strategy"] == s["strategy"].name and item["flow"] == bet.id and item["flow_step"] == 1
    # it can't go out in the last minutes before kick-off, so that is when the decision ends
    assert item["decide_by"] == KICKOFF - timedelta(minutes=cfg("strategies.min_minutes_before_kickoff"))
    [leg] = item["legs"]
    assert leg["match"] == "Elche v Osasuna" and leg["price"] == 2.0 and leg["price_now"] == 2.10


async def test_a_bet_that_cannot_go_out_says_why(db_session, fine, monkeypatch) -> None:
    _, order, _ = await _waiting(db_session)

    async def suspended(session, outcome_ids):
        return LegCheck(["Elche - Osasuna: market suspended or closed"], True, None)

    async def gone(session, outcome_ids):
        return LegCheck(["Elche - Osasuna: kicked off (or about to) on Stake"], False, None)

    monkeypatch.setattr(approvals, "order_problems", suspended)
    item = next(i for i in (await approvals.view(db_session))["waiting"] if i["id"] == order.id)
    assert item["problems"] and item["can_go_later"] and item["pays"] is None  # approve it and it waits for Stake
    monkeypatch.setattr(approvals, "order_problems", gone)
    item = next(i for i in (await approvals.view(db_session))["waiting"] if i["id"] == order.id)
    assert item["problems"] and not item["can_go_later"]


async def test_a_price_that_fell_too_far_is_named(db_session, fine, monkeypatch) -> None:
    _, order, _ = await _waiting(db_session)

    async def fell(session, outcome_ids):
        return LegCheck([], False, 1.5)

    monkeypatch.setattr(approvals, "order_problems", fell)
    item = next(i for i in (await approvals.view(db_session))["waiting"] if i["id"] == order.id)
    assert "fell from 2.00 to 1.50" in item["problems"][0] and item["can_go_later"]


async def test_approved_bets_are_on_their_way_and_finished_ones_are_gone(db_session, fine) -> None:
    _, order, _ = await _waiting(db_session, status="approved", status_detail=AUTO_APPROVED)
    view = await approvals.view(db_session)
    assert order.id in {i["id"] for i in view["on_the_way"]} and order.id not in {i["id"] for i in view["waiting"]}
    order.status = "placed"
    await db_session.flush()
    view = await approvals.view(db_session)
    assert order.id not in {i["id"] for i in view["on_the_way"] + view["waiting"]}


async def test_strategies_that_ask_first_are_named(db_session, fine) -> None:
    s = await _setup(db_session, "approve")
    s["strategy"].enabled = True
    await db_session.flush()
    assert s["strategy"].name in (await approvals.view(db_session))["approve_mode_strategies"]


def test_the_route_is_served() -> None:
    from backend.api.main import app

    assert "/api/approvals" in app.openapi()["paths"]
