"""Real orders whose fate isn't known yet, and order status changes that can't overwrite each other.

Code review 2026-12-06, R1: a bet can go through on Stake while its answer never reaches the app (a throttled
background tab, an API restart, an extension reload, a slow Cloudflare answer). Calling such an order "failed" voided
its slip, and a compounding chain then funded a second real slip from the same win. Now:

- An order sent with no answer becomes `unknown`, never `failed`. Its slip stays open (it is not settled, voided or
  rolled on) and its stake counts as money in play.
- A late answer from the helper is still accepted, and a repeated one changes nothing (the helper retries until the
  app has its answer).
- Unknown orders are matched against the owner's own Stake bet lists (same outcomes, same amount, placed just after
  the order was sent): a match makes the order `placed` with Stake's bet id. Only when the bet lists were read well
  after the order and still hold no such bet, for stake.unknown_give_up_hours, is it `failed`.

R6: every status change is conditional on the status it starts from (`UPDATE … WHERE status IN …`), so an expiry, a
cancel and the helper taking the order can't silently overwrite each other.

R7: a strategy switched off or archived has its queued real orders cancelled, and every order is checked against its
strategy and the approval threshold again right before it is sent.

R3: right before it is sent, an order's total price on Stake is compared with its price when it was made; a price
more than strategies.real.max_price_drop worse stops it, and a strategy's slip must still pass its value rule and
the "only very sure" rule at the new price. Stake's own price for the placed bet is kept (`placed_price`).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.settings import cfg
from backend.database.models import AppSetting, StakeBet, StakeOrder, Strategy, StrategyBet
from backend.execution.guardrails import Limits, needs_approval

log = logging.getLogger("sportsanalyzer.stake")

QUEUED = ("pending_approval", "approved")
IN_FLIGHT = ("sent", "unknown")  # Stake may have taken the money: never voided, never rolled on
AUTO_APPROVED = "Auto mode: approved by strategy"  # status_detail of an order no person approved
APPROVED_BY_HAND = "Approved by you"
HELD_PREFIX = "Waiting (approved by you; it goes out once this clears, until kick-off): "


async def set_status_if(session: AsyncSession, order: StakeOrder, allowed: tuple[str, ...], status: str,
                        **values: Any) -> bool:
    """Move `order` to `status` only if it is still in one of `allowed` in the database (R6). Returns whether it
    moved; the object is refreshed either way, so the caller sees the real status."""
    result = await session.execute(
        update(StakeOrder).where(StakeOrder.id == order.id, StakeOrder.status.in_(allowed))
        .values(status=status, **values).execution_options(synchronize_session=False))
    await session.refresh(order)
    return result.rowcount == 1


# ----------------------------------------------------------------------------- the helper's answer

def placed_multiplier(response: dict[str, Any] | None) -> float | None:
    """The total price Stake placed a bet at, from its answer: `potentialMultiplier`, else the product of its legs'
    odds (code review R3)."""
    data = (response or {}).get("data") if isinstance(response, dict) else None
    for value in data.values() if isinstance(data, dict) else []:
        if not isinstance(value, dict) or not value.get("id"):
            continue
        multiplier = value.get("potentialMultiplier")
        if isinstance(multiplier, int | float) and not isinstance(multiplier, bool) and multiplier > 0:
            return round(float(multiplier), 4)
        odds = [leg.get("odds") for leg in value.get("outcomes") or [] if isinstance(leg, dict)]
        if odds and all(isinstance(o, int | float) and not isinstance(o, bool) and o > 0 for o in odds):
            total = 1.0
            for o in odds:
                total *= o
            return round(total, 4)
    return None


def classify_answer(response: dict[str, Any] | None, error: str | None) -> tuple[str, str | None, str]:
    """(placed | failed | unknown, Stake bet id, message) for the helper's answer to a bet order.

    Only a clear answer from Stake decides: a bet id means placed, Stake's own error list means it refused. No answer
    (the request threw or timed out), a page that wasn't Stake's JSON, or JSON without a bet id: unknown, because Stake
    may still have taken the bet."""
    if not isinstance(response, dict) or not response:
        return "unknown", None, f"No answer from Stake ({error or 'the request did not finish'})"
    errors = response.get("errors")
    if errors:
        messages = [str(e.get("message")) for e in errors if isinstance(e, dict)]
        text = "; ".join(messages) or "Stake returned an error"
        if all(m.startswith("Stake returned HTTP") for m in messages):  # Cloudflare or a server error page
            return "unknown", None, text
        return "failed", None, text
    data = response.get("data") or {}
    for value in data.values() if isinstance(data, dict) else []:
        if isinstance(value, dict) and value.get("id"):
            return "placed", str(value["id"]), "Placed"
    return "unknown", None, "Stake's answer had no bet id"


async def reopen_voided_slip(session: AsyncSession, order: StakeOrder) -> int:
    """A bet that turned out to be placed after its order was given up: its slip is open again (it is real money)."""
    bets = (await session.execute(select(StrategyBet).where(
        StrategyBet.stake_order_id == order.id, StrategyBet.status == "void"))).scalars().all()
    for bet in bets:
        bet.status, bet.profit, bet.settled_at = "open", None, None
        log.warning("Stake order #%s was placed after all: slip #%s is open again", order.id, bet.id,
                    extra={"context": {"order_id": order.id, "strategy_bet_id": bet.id}})
    return len(bets)


# ----------------------------------------------------------------------------- unanswered orders

async def sweep_unanswered(session: AsyncSession) -> int:
    """Orders sent more than stake.sent_timeout_minutes ago with no answer. A bet becomes `unknown` (it may have gone
    through; it is never re-sent); a cash-out `failed` (nothing to double: the bet list shows if it happened)."""
    now = datetime.now(UTC)
    minutes = cfg("stake.sent_timeout_minutes")
    before = now - timedelta(minutes=minutes)
    stale = StakeOrder.status == "sent", StakeOrder.sent_at < before
    bets = await session.execute(update(StakeOrder).where(*stale, StakeOrder.kind != "cashout").values(
        status="unknown", status_detail=(f"No answer from the helper within {minutes} minutes: matching it against "
                                         "your Stake bets (it is never sent again)")))
    cashouts = await session.execute(update(StakeOrder).where(*stale, StakeOrder.kind == "cashout").values(
        status="failed", finished_at=now,
        status_detail=f"No answer from the helper within {minutes} minutes. Check My Bets on Stake."))
    return bets.rowcount + cashouts.rowcount


def _outcomes(order: StakeOrder) -> set[str]:
    return set(order.outcome_ids or [order.outcome_id])


def _bet_legs(bet: StakeBet) -> list[set[str]]:
    """Each leg of a Stake bet as the ids it can be known by (the leg's own id and its outcome's id)."""
    legs = []
    for leg in (bet.raw or {}).get("outcomes") or []:
        if isinstance(leg, dict):
            outcome = leg.get("outcome") if isinstance(leg.get("outcome"), dict) else {}
            legs.append({str(k) for k in (leg.get("id"), outcome.get("id")) if k})
    return legs


def matches(order: StakeOrder, bet: StakeBet) -> bool:
    """The Stake bet this order became: same outcomes, same amount and currency, placed from just before the order
    was sent (clocks differ a little) to stake.unknown_match_minutes after."""
    if bet.amount is None or abs(bet.amount - order.amount) > cfg("stake.amount_tolerance"):
        return False
    if (bet.currency or "").lower() != order.currency.lower() or bet.placed_at is None or order.sent_at is None:
        return False
    sent = order.sent_at
    if not (sent - timedelta(minutes=cfg("stake.clock_skew_minutes")) <= bet.placed_at
            <= sent + timedelta(minutes=cfg("stake.unknown_match_minutes"))):
        return False
    legs, wanted = _bet_legs(bet), _outcomes(order)
    return len(legs) == len(wanted) and all(leg & wanted for leg in legs) and wanted <= set().union(*legs)


async def _list_read_at(session: AsyncSession) -> datetime | None:
    row = await session.get(AppSetting, "stake_active_list_at")
    return datetime.fromisoformat(row.value) if row is not None and isinstance(row.value, str) else None


async def resolve_unknown(session: AsyncSession) -> dict[str, int]:
    """Match `unknown` orders to the owner's Stake bets; give up on those the bet lists show never happened."""
    counts = {"placed": 0, "failed": 0}
    unknown = (await session.execute(select(StakeOrder).where(StakeOrder.status == "unknown")
                                     .order_by(StakeOrder.sent_at))).scalars().all()
    if not unknown:
        return counts
    earliest = min(o.sent_at for o in unknown if o.sent_at) if any(o.sent_at for o in unknown) else None
    linked = set((await session.execute(select(StakeOrder.stake_bet_id).where(
        StakeOrder.stake_bet_id.is_not(None)))).scalars())
    candidates = [] if earliest is None else (await session.execute(select(StakeBet).where(
        StakeBet.placed_at >= earliest - timedelta(minutes=cfg("stake.clock_skew_minutes"))))).scalars().all()
    list_read = await _list_read_at(session)
    now = datetime.now(UTC)
    for order in unknown:
        bet = next((b for b in candidates if b.id not in linked and matches(order, b)), None)
        if bet is not None:
            if await set_status_if(session, order, ("unknown",), "placed", stake_bet_id=bet.id, finished_at=now,
                                   status_detail="Placed: found in your Stake bets after the helper's answer was lost"):
                linked.add(bet.id)
                await record_placed_price(session, order, bet.potential_multiplier)
                counts["placed"] += 1
                log.info("Stake order #%s had no answer but was placed (Stake bet %s)", order.id, bet.id,
                         extra={"context": {"order_id": order.id, "stake_bet_id": bet.id}})
            continue
        give_up = order.sent_at is not None and now - order.sent_at >= timedelta(hours=cfg("stake.unknown_give_up_hours"))
        listed_after = (list_read is not None and order.sent_at is not None
                        and list_read >= order.sent_at + timedelta(minutes=cfg("stake.unknown_list_grace_minutes")))
        if give_up and listed_after:
            if await set_status_if(session, order, ("unknown",), "failed", finished_at=now,
                                   status_detail="Not placed: no answer, and your Stake bets never showed it"):
                counts["failed"] += 1
                log.warning("Stake order #%s given up: no answer and not in your Stake bets", order.id,
                            extra={"context": {"order_id": order.id}})
    return counts


# ----------------------------------------------------------------------------- strategies and approval (R7)

async def cancel_queued_orders(session: AsyncSession, strategy_id: int, reason: str) -> int:
    """Queued (not yet sent) real orders of a strategy are cancelled; their slips are voided at the next settle."""
    order_ids = select(StrategyBet.stake_order_id).where(StrategyBet.strategy_id == strategy_id,
                                                         StrategyBet.stake_order_id.is_not(None))
    result = await session.execute(update(StakeOrder).where(StakeOrder.id.in_(order_ids), StakeOrder.status.in_(QUEUED))
                                   .values(status="rejected", finished_at=datetime.now(UTC), status_detail=reason)
                                   .execution_options(synchronize_session=False))
    return result.rowcount


def price_floor(price_at_creation: float | None) -> float | None:
    """The lowest total price an order may go out at (stored as the order's min_price when it is made)."""
    if not price_at_creation:
        return None
    return round(price_at_creation * (1 - cfg("strategies.real.max_price_drop")), 4)


async def price_problem(session: AsyncSession, order: StakeOrder, price_now: float | None) -> str | None:
    """Why an order must not go out at Stake's price now (R3), or None. The price may rise freely; it may fall by
    strategies.real.max_price_drop at most, and a strategy's slip must still pass its value rule and, when it
    applies, the "only very sure" rule at the new price."""
    if price_now is None:
        return None  # a leg without a price is already a leg problem (market closed)
    floor = order.min_price or price_floor(order.price_at_creation)
    if floor is not None and price_now < floor:
        drop = cfg("strategies.real.max_price_drop")
        return (f"Stake's price fell from {order.price_at_creation:.2f} to {price_now:.2f} "
                f"(more than {drop:.0%} worse than when the slip was made)")
    bet = (await session.execute(select(StrategyBet).where(StrategyBet.stake_order_id == order.id)
                                 .limit(1))).scalars().first()
    if bet is None:
        return None  # a manual test order: only the price itself is checked
    strategy = await session.get(Strategy, bet.strategy_id)
    edge = bet.p_model * price_now - 1
    if strategy is not None and strategy.pick_by != "chance" and edge < strategy.min_edge:
        return (f"no longer value at Stake's price {price_now:.2f}: {edge:.0%} "
                f"(this strategy needs {strategy.min_edge:.0%})")
    from backend.strategies.engine import sure_rule

    sure = await sure_rule(session)
    if sure is not None:
        if sure["blocked"]:
            return sure["blocked"]
        if bet.p_model < sure["min_chance"] or edge < sure["min_edge"]:
            return (f"not sure enough at Stake's price {price_now:.2f} for only-very-sure mode: "
                    f"{bet.p_model:.0%} chance, {edge:.0%} value (needs {sure['min_chance']:.0%} and "
                    f"{sure['min_edge']:.0%})")
    return None


async def record_placed_price(session: AsyncSession, order: StakeOrder, price: float | None) -> None:
    """Keep the price Stake placed the bet at, on the order and on its strategy slip (its result and value then use
    the real price, not the one seen when the slip was made)."""
    if price is None:
        return
    order.placed_price = price
    for bet in (await session.execute(select(StrategyBet).where(StrategyBet.stake_order_id == order.id))).scalars():
        bet.price, bet.edge = price, round(bet.p_model * price - 1, 4)


async def dispatch_problem(session: AsyncSession, order: StakeOrder, limits: Limits) -> tuple[str, str] | None:
    """(new status, reason) when an approved order must not go out now, after everything that may have changed
    since it was queued: its strategy switched off, archived or put in Paper mode (-> rejected), or the approval
    threshold lowered below an order no person approved (-> back to waiting for approval)."""
    strategy = (await session.execute(select(Strategy).join(StrategyBet, StrategyBet.strategy_id == Strategy.id)
                                      .where(StrategyBet.stake_order_id == order.id).limit(1))).scalars().first()
    if strategy is not None and (strategy.archived or not strategy.enabled):
        return "rejected", f"Cancelled: strategy {strategy.name} was switched off before the bet went out"
    if strategy is not None and strategy.mode == "paper":
        return "rejected", f"Cancelled: strategy {strategy.name} was put in Paper mode before the bet went out"
    if order.status_detail == AUTO_APPROVED and needs_approval(order.amount, limits):
        return "pending_approval", (f"Above ₹{limits.approval_above:g} (lowered since it was queued): waiting for "
                                    "your approval even in Auto mode.")
    return None
