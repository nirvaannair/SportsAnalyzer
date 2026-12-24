"""Approvals page: the real-money bets waiting for the owner's click, with everything needed to decide.

A bet waits here when its strategy is in Approve mode, or when its stake is above the approval limit
(STAKE_APPROVAL_ABOVE in .env), even in Auto mode. Nothing is sent to Stake until it is approved, and one that is never
answered expires: a bet can't go out in the last strategies.min_minutes_before_kickoff minutes before its first match.

Each waiting bet is shown at Stake's price now, with the same checks the helper's queue makes right before sending
(bettable.order_problems, reconcile.price_problem), so what the page says is what an approval would really do. Read-only:
the approve and reject clicks go to POST /api/stake/orders/{id}/approve and /reject.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.autopilot import _describe_leg, _match_names
from backend.core.notify import switched_off
from backend.core.settings import cfg
from backend.database.models import AppSetting, StakeOrder, Strategy, StrategyBet
from backend.execution.bettable import leg_rows, order_problems
from backend.execution.guardrails import Limits, needs_approval
from backend.execution.reconcile import price_problem

WAITING = "pending_approval"
ON_THE_WAY = ("approved", "sent", "unknown")


async def _flow_start(session: AsyncSession, bet: StrategyBet) -> int:
    """The number of the flow a slip belongs to (its first slip), as the Flows page names it."""
    root, seen = bet, {bet.id}
    while root.chain_from is not None and root.chain_from not in seen:
        parent = await session.get(StrategyBet, root.chain_from)
        if parent is None:
            break
        seen.add(parent.id)
        root = parent
    return root.id


async def _item(session: AsyncSession, order: StakeOrder, bet: StrategyBet | None, strategy: Strategy | None,
                limits: Limits) -> dict[str, Any]:
    outcome_ids = list(order.outcome_ids or []) if order.kind == "multi" else [order.outcome_id]
    rows = {r.outcome_id: r for r in await leg_rows(session, outcome_ids=outcome_ids)}
    legs: list[dict[str, Any]] = []
    if bet is not None:
        raw = bet.legs or [{"match_id": bet.match_id, "market": bet.market, "selection": bet.selection,
                            "price": bet.price, "p": bet.p_model, "outcome_id": order.outcome_id}]
        names = await _match_names(session, {leg["match_id"] for leg in raw})
        legs = [_describe_leg(leg, names) for leg in raw]
    else:  # a test bet made by hand on the Stake page
        legs = [{"match": r.fixture_name, "pick": order.description, "price": r.price, "p": None,
                 "outcome_id": r.outcome_id, "kickoff_at": r.fixture_start} for r in rows.values()]
    starts = []
    for leg in legs:
        row = rows.get(leg.get("outcome_id"))
        leg["price_now"] = row.price if row is not None and row.active else None  # None: closed on Stake
        leg["seen_at"] = row.seen_at if row is not None else None
        if row is not None and row.fixture_start is not None:
            leg["kickoff_at"] = row.fixture_start  # Stake's own kick-off: the one a bet is checked against
        if leg.get("kickoff_at") is not None:
            starts.append(leg["kickoff_at"])
    out: dict[str, Any] = {
        "id": order.id, "created_at": order.created_at, "status": order.status, "status_detail": order.status_detail,
        "kind": order.kind, "amount": order.amount, "description": order.description,
        "strategy": strategy.name if strategy else None, "strategy_mode": strategy.mode if strategy else None,
        "flow": await _flow_start(session, bet) if bet is not None else None,
        "flow_step": bet.flow_step if bet is not None else None,
        "max_slips": strategy.max_slips_per_flow if strategy else None,
        "price": order.price_at_creation, "legs": legs, "chance": bet.p_model if bet is not None else None,
        "above_limit": needs_approval(order.amount, limits),
        "decide_by": min(starts) - timedelta(minutes=cfg("strategies.min_minutes_before_kickoff")) if starts else None}
    if order.status != WAITING:
        return out
    check = await order_problems(session, outcome_ids)
    price = None if check.problems else await price_problem(session, order, check.price)
    now = check.price if all(leg["price_now"] for leg in legs) else None  # a closed market pays nothing for now
    out.update(price_now=now, pays=None if now is None else round(order.amount * now, 2),
               value=None if now is None or bet is None else round(bet.p_model * now - 1, 4),
               problems=check.problems + ([price] if price else []),
               # as the helper's queue treats a bet you approved: it waits through these, or it is cancelled for good
               can_go_later=bool(price) or check.can_clear)
    return out


async def view(session: AsyncSession) -> dict[str, Any]:
    """GET /api/approvals: bets waiting for a click (the one to decide first on top) and those on their way."""
    from backend.strategies.engine import wallet_reading

    limits = Limits.from_env()
    rows = (await session.execute(
        select(StakeOrder, StrategyBet, Strategy)
        .join(StrategyBet, StrategyBet.stake_order_id == StakeOrder.id, isouter=True)
        .join(Strategy, Strategy.id == StrategyBet.strategy_id, isouter=True)
        .where(StakeOrder.status.in_((WAITING, *ON_THE_WAY)), StakeOrder.kind != "cashout")
        .order_by(StakeOrder.id))).all()
    items = [await _item(session, order, bet, strategy, limits) for order, bet, strategy in rows]
    last = datetime.max.replace(tzinfo=UTC)
    waiting = sorted((i for i in items if i["status"] == WAITING), key=lambda i: i["decide_by"] or last)
    wallet = await wallet_reading(session)
    execution = await session.get(AppSetting, "stake_execution_enabled")
    asking = (await session.execute(select(Strategy.name).where(
        Strategy.mode == "approve", Strategy.enabled.is_(True), Strategy.archived.is_(False))
        .order_by(Strategy.name))).scalars().all()
    return {"generated_at": datetime.now(UTC), "waiting": waiting,
            "on_the_way": [i for i in items if i["status"] != WAITING],
            "notify": bool(cfg("approvals.notify")), "windows_off": switched_off(),
            "approval_above": limits.approval_above, "approve_mode_strategies": list(asking),
            "execution_enabled": bool(execution.value) if execution else False,
            "wallet": {"available": wallet["available"], "fresh": wallet["fresh"]},
            "minutes_before_kickoff": cfg("strategies.min_minutes_before_kickoff")}
