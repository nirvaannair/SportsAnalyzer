"""Flows page: every real-money flow on Stake as a chain of its slips, checked link by link against Stake.

A flow starts with one slip at the strategy's stake per slip. Each win rolls the slip's stake plus reinvest_pct of
its profit onto the next slip of the same flow (StrategyBet.chain_from points at the slip it rolled on from); the
rest is kept aside. A loss ends the flow; a win on the flow's last slip (max_slips_per_flow), a cash-out on Stake or
a refund ends it too, with the money kept.

Every figure here is Stake's own where Stake has one: the amount Stake confirmed for the bet, the odds it placed the
bet at and the payout it reported. Each slip and each link between two slips is checked:
- stake: the amount Stake confirmed is the stake we recorded;
- odds: Stake's placed odds are the odds we recorded;
- payout: Stake's payout is the return we recorded (won: stake + profit; lost: nothing);
- result: Stake's result is the result we worked out from the final scores;
- roll: the next slip's stake is this slip's stake plus the strategy's reinvest % of its profit, rounded down to
  Stake's stake increment (less only when a cap trimmed it; never more than the slip returned).

Read-only: nothing here changes a bet. Slips whose order never reached Stake (a failed order, voided at once) are
not part of any flow.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.settings import cfg
from backend.database.models import AppSetting, BetLeg, StakeOrder, Strategy, StrategyBet
from backend.strategies.core import round_down
from backend.strategies.engine import REAL_MODES, _unrolled_wins

ONGOING, LOST, CASHED = "ongoing", "lost", "cashed"


def _close(a: float | None, b: float | None, tolerance: float) -> bool:
    return a is not None and b is not None and abs(float(a) - float(b)) <= tolerance


def _check(name: str, status: str, detail: str) -> dict[str, Any]:
    """status: ok (agrees with Stake), wait (Stake hasn't reported yet), note (differs, but explained and harmless:
    Stake's own figure is the one used), bad (the money doesn't add up)."""
    return {"name": name, "status": status, "detail": detail}


def confirmed(order: dict[str, Any] | None) -> dict[str, Any]:
    """What Stake itself confirmed when it took the bet: amount and odds (from its reply, else the order)."""
    if not order:
        return {"amount": None, "odds": None}
    bet = (((order.get("response") or {}).get("data") or {}).get("sportBet") or {})
    return {"amount": bet.get("amount", order.get("amount")),
            "odds": bet.get("potentialMultiplier") or order.get("placed_price")}


def on_stake(slip: dict[str, Any]) -> bool:
    """The slip really became a bet on Stake (its order was placed and Stake gave it a bet id)."""
    order = slip.get("order")
    return bool(order and order.get("status") == "placed" and order.get("stake_bet_id"))


def slip_return(slip: dict[str, Any]) -> float | None:
    """What the slip gave back, by Stake's payout where Stake reported one (None while open)."""
    status = slip["status"]
    if status == "open":
        return None
    if slip.get("stake_payout") is not None and slip.get("stake_result") is not None:
        return round(float(slip["stake_payout"]), 2)
    if status == "won":
        return round(slip["stake"] + (slip.get("profit") or 0.0), 2)
    if status == "void":
        return round(slip["stake"], 2)
    return 0.0


def expected_roll(stake: float, profit: float, reinvest_pct: float) -> float:
    """The next slip's stake after a win, as the engine computes it (chain_next_stake, then rounded down to Stake's
    stake increment)."""
    share = min(max(reinvest_pct, 0.0), 100.0) / 100.0
    return round_down(round(stake + share * max(profit, 0.0), 2), cfg("strategies.stake_increment"))


def paper_checks(slip: dict[str, Any]) -> list[dict[str, Any]]:
    """A paper slip has no Stake record: its own sums are checked (a win pays stake x odds, a loss loses the stake)."""
    tolerance = float(cfg("flows.money_tolerance"))
    if slip["status"] == "open":
        return []
    recorded = round(slip["stake"] + (slip.get("profit") or 0.0), 2)
    due = {"won": slip["stake"] * slip["price"], "lost": 0.0, "void": slip["stake"]}.get(slip["status"], recorded)
    same = _close(recorded, due, tolerance)
    return [_check("payout", "ok" if same else "bad",
                   f"Pays ₹{recorded:.2f} ({slip['status']}: ₹{slip['stake']:.2f} at {slip['price']:g})" if same else
                   f"Recorded ₹{recorded:.2f}; ₹{due:.2f} was due ({slip['status']} at {slip['price']:g})")]


def slip_checks(slip: dict[str, Any]) -> list[dict[str, Any]]:
    """The checks of one slip against Stake's own record of it."""
    tolerance = float(cfg("flows.money_tolerance"))
    said = confirmed(slip.get("order"))
    if said["amount"] is None:
        out = [_check("stake", "bad", "Stake's confirmation of the amount is missing")]
    else:
        same = _close(said["amount"], slip["stake"], tolerance)
        out = [_check("stake", "ok" if same else "bad",
                      f"Stake took ₹{float(said['amount']):.2f}" + ("" if same else f"; we recorded ₹{slip['stake']:.2f}"))]
    if said["odds"]:
        same = _close(said["odds"], slip["price"], float(cfg("flows.odds_tolerance")))
        out.append(_check("odds", "ok" if same else "note",
                          f"Stake placed it at {float(said['odds']):g}" if same else
                          f"Stake placed it at {float(said['odds']):g}; the slip was made at {slip['price']:g} (the price "
                          f"moved before the bet went in; Stake's odds are the ones that pay)"))
    if slip["status"] == "open":
        return out
    ours = round(slip["stake"] + (slip.get("profit") or 0.0), 2) if slip["status"] == "won" else (
        round(slip["stake"], 2) if slip["status"] == "void" else 0.0)
    if slip.get("stake_result") is None:
        out.append(_check("payout", "wait", f"{slip['status'].capitalize()} by the final scores; Stake hasn't reported "
                                            f"its payout yet"))
        return out
    paid = float(slip.get("stake_payout") or 0.0)
    out.append(_check("payout", "ok" if _close(paid, ours, tolerance) else "bad",
                      f"Stake paid ₹{paid:.2f}" + ("" if _close(paid, ours, tolerance) else f"; we recorded ₹{ours:.2f}")))
    same = (slip["stake_result"] == slip["status"] or slip["stake_result"] == "cashout") and not slip.get("mismatch")
    out.append(_check("result", "ok" if same else "bad",
                      f"Stake: {slip['stake_result']}" + ("" if same else f"; by the final scores: {slip['status']}")))
    return out


def link(won: dict[str, Any], nxt: dict[str, Any], reinvest_pct: float) -> dict[str, Any]:
    """The roll from a won slip to the next slip of its flow, and its check. The next slip's own record of the roll
    (StrategyBet.roll: the reinvest % in force when it was made) wins over today's setting, which may have changed."""
    tolerance = float(cfg("flows.money_tolerance"))
    returned = slip_return(won) or 0.0
    profit = round(returned - won["stake"], 2)
    record = nxt.get("roll") or {}
    pct = float(record["reinvest_pct"]) if record.get("reinvest_pct") is not None else reinvest_pct
    expected = (round_down(float(record["due"]), cfg("strategies.stake_increment")) if record.get("due") is not None
                else expected_roll(won["stake"], profit, pct))
    rolled = round(nxt["stake"], 2)
    implied = round((rolled - won["stake"]) / profit * 100) if profit > 0 else None
    sum_text = f"₹{won['stake']:.2f} stake + {pct:g}% of the ₹{profit:.2f} profit = ₹{expected:.2f}"
    if rolled > returned + tolerance:
        check = _check("roll", "bad", f"₹{rolled:.2f} went on, more than the ₹{returned:.2f} the slip returned")
    elif _close(rolled, expected, tolerance):
        check = _check("roll", "ok", sum_text)
    elif rolled < expected:
        check = _check("roll", "note", f"{sum_text} was due; ₹{rolled:.2f} went on (a cap or the wallet trimmed it)")
    elif record:
        check = _check("roll", "bad", f"{sum_text} was due; ₹{rolled:.2f} went on")
    else:
        check = _check("roll", "note", f"₹{rolled:.2f} went on, about {implied}% of the profit; today's setting is "
                                       f"{reinvest_pct:g}% (the setting in force then wasn't recorded before 22 Dec)")
    return {"returned": returned, "profit": profit, "rolled": rolled, "kept": round(returned - rolled, 2),
            "expected": expected, "reinvest_pct": pct if record or check["status"] == "ok" else implied,
            "recorded": bool(record), "check": check}


def _chains(slips: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Slips grouped into flows, oldest first: from each first slip, follow the slip that rolled on from it."""
    by_id = {s["id"]: s for s in slips}
    children: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for s in slips:
        if s.get("chain_from") in by_id:
            children[s["chain_from"]].append(s)
    out = []
    for s in sorted(slips, key=lambda r: (r["created_at"], r["id"])):
        if s.get("chain_from") in by_id:
            continue
        chain, node = [s], s
        while children.get(node["id"]):
            node = min(children[node["id"]], key=lambda r: r["id"])
            chain.append(node)
        out.append(chain)
    return out


def build(slips: list[dict[str, Any]], strategies: dict[int, dict[str, Any]],
          queue: dict[int, list[dict[str, Any]]] | None = None,
          reasons: dict[int, str] | None = None, money: str = "real") -> list[dict[str, Any]]:
    """Every flow from its slips (each slip: id, strategy_id, chain_from, flow_step, status, stake, price, profit,
    stake_result, stake_payout, mismatch, created_at, settled_at, order, legs). `queue`: per strategy, the won
    slips waiting to roll on, in the order the engine rolls them (paper ones included); `reasons`: per strategy, its
    latest Autopilot sentence."""
    paper = money == "paper"
    placed = slips if paper else [s for s in slips if on_stake(s)]  # paper slips have no Stake order
    flows = []
    for chain in _chains(placed):
        strategy = strategies.get(chain[0]["strategy_id"]) or {}
        reinvest = float(strategy.get("reinvest_pct") or 0.0)
        max_slips = int(strategy.get("max_slips_per_flow") or 0)
        nodes = []
        for i, slip in enumerate(chain):
            node = {**{k: v for k, v in slip.items() if k not in ("order", "chain_from")},
                    "step": i + 1, "returned": slip_return(slip), "stake_odds": confirmed(slip.get("order"))["odds"],
                    "stake_bet_id": (slip.get("order") or {}).get("stake_bet_id"),
                    "checks": paper_checks(slip) if paper else slip_checks(slip),
                    "roll": link(slip, chain[i + 1], reinvest) if i + 1 < len(chain) else None}
            nodes.append(node)
        last = chain[-1]
        start = round(chain[0]["stake"], 2)
        kept = round(sum(n["roll"]["kept"] for n in nodes if n["roll"]), 2)
        staked = sum(s["stake"] for s in chain)
        returned = sum(slip_return(s) or 0.0 for s in chain)
        flow: dict[str, Any] = {
            "id": chain[0]["id"], "strategy": strategy.get("name"), "strategy_id": chain[0]["strategy_id"], "money": money,
            "reinvest_pct": reinvest, "max_slips": max_slips, "slips": nodes, "steps": len(chain),
            "started_at": chain[0]["created_at"], "ended_at": None, "start_stake": start,
            "at_stake": 0.0, "if_wins": None, "if_wins_rolls": None, "if_wins_keeps": None, "final_slip": False,
            "paid": round(returned, 2), "staked": round(staked, 2), "ready": None, "will_roll": None, "will_keep": None, "waiting": None,
            # What the flow has done to the Stake wallet so far: everything Stake paid back minus every stake placed
            # (an open slip's stake is already out of the wallet).
            "wallet_change": round(returned - staked, 2)}
        if last["status"] == "open":
            odds = flow["slips"][-1]["stake_odds"] or last["price"]
            if_wins = round(last["stake"] * float(odds), 2)
            final = bool(max_slips) and len(chain) >= max_slips  # its last slip: a win is cashed in whole
            rolls = None if final else expected_roll(last["stake"], if_wins - last["stake"], reinvest)
            flow.update(state=ONGOING, phase="open", at_stake=round(last["stake"], 2), if_wins=if_wins,
                        if_wins_rolls=rolls, if_wins_keeps=round(if_wins - (rolls or 0.0), 2), final_slip=final)
        elif last["status"] == "lost":
            flow.update(state=LOST, phase="lost", ended_at=last["settled_at"])
        elif last["status"] == "void":
            kept += slip_return(last) or 0.0
            flow.update(state=CASHED, phase="refunded", ended_at=last["settled_at"])
        elif last.get("stake_result") == "cashout":
            kept += slip_return(last) or 0.0
            flow.update(state=CASHED, phase="cashed_out", ended_at=last["settled_at"])
        elif max_slips and len(chain) >= max_slips:
            kept += slip_return(last) or 0.0
            flow.update(state=CASHED, phase="banked", ended_at=last["settled_at"])
        else:  # a win whose return hasn't gone onto its next slip yet
            returned_last = slip_return(last) or 0.0
            roll = expected_roll(last["stake"], returned_last - last["stake"], reinvest)
            waiting_for_stake = last.get("stake_result") is None
            line = queue.get(chain[0]["strategy_id"], []) if queue else []
            ahead = next((i for i, q in enumerate(line) if q["id"] == last["id"]), None)
            flow.update(state=ONGOING, phase="waiting_payout" if waiting_for_stake else "waiting_slip",
                        ready=returned_last, will_roll=roll, will_keep=round(returned_last - roll, 2),
                        waiting={"position": None if ahead is None else ahead + 1,
                                 "ahead": [{"id": q["id"], "real": q["real"]} for q in line[:ahead or 0]],
                                 "reason": (reasons or {}).get(chain[0]["strategy_id"])})
        flow["kept"] = round(kept, 2)
        every = [c for n in nodes for c in n["checks"] + ([n["roll"]["check"]] if n["roll"] else [])]
        flow["checks"] = {status: sum(c["status"] == status for c in every) for status in ("ok", "wait", "note", "bad")}
        flows.append(flow)
    flows.sort(key=lambda f: (f["slips"][-1]["created_at"], f["id"]), reverse=True)
    return flows


def summary(flows: list[dict[str, Any]]) -> dict[str, Any]:
    by_state = {state: [f for f in flows if f["state"] == state] for state in (ONGOING, LOST, CASHED)}
    return {"flows": len(flows), **{state: len(items) for state, items in by_state.items()},
            "wallet_change": round(sum(f["wallet_change"] for f in flows), 2),
            "paid": round(sum(f["paid"] for f in flows), 2), "staked": round(sum(f["staked"] for f in flows), 2),
            "waiting": sum(f["phase"] in ("waiting_slip", "waiting_payout") for f in flows),
            "kept": round(sum(f["kept"] for f in flows), 2),
            "in_play": round(sum(f["at_stake"] for f in flows), 2),
            "if_all_win": round(sum(f["if_wins"] or 0.0 for f in flows), 2),
            "ready": round(sum(f["ready"] or 0.0 for f in flows), 2),
            "longest": max((f["steps"] for f in flows), default=0),
            "checks": {status: sum(f["checks"][status] for f in flows) for status in ("ok", "wait", "note", "bad")}}


# ----------------------------------------------------------------------------- loading

def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


async def _queues(session: AsyncSession, strategies: list[Strategy]) -> dict[int, list[dict[str, Any]]]:
    """Per strategy: its won slips waiting to roll on, in the engine's order (chain_waiting takes the first that is
    ready: oldest result first, paper and real alike)."""
    out = {}
    for strategy in strategies:
        rows = (await session.execute(_unrolled_wins(strategy).order_by(StrategyBet.settled_at, StrategyBet.id))
                ).scalars().all()
        out[strategy.id] = [{"id": r.id, "real": r.mode in REAL_MODES} for r in rows]
    return out


async def _reasons(session: AsyncSession) -> dict[int, str]:
    """Each strategy's sentence from the latest Autopilot cycle (why it did or didn't bet)."""
    from backend.autopilot import LOG_KEY

    row = await session.get(AppSetting, LOG_KEY)
    log = list(row.value) if row and isinstance(row.value, list) else []
    out: dict[int, str] = {}
    for entry in log[:1]:
        for s in entry.get("strategies") or []:
            if s.get("id") is not None and s.get("reason"):
                out[int(s["id"])] = str(s["reason"])
    return out


async def view(session: AsyncSession, money: str = "real") -> dict[str, Any]:
    """GET /api/flows: every real-money flow (money="real") or paper flow (money="paper") with its slips, legs, the
    figures (Stake's own for real money) and the checks."""
    which = StrategyBet.mode.in_(REAL_MODES) if money == "real" else StrategyBet.mode.not_in(REAL_MODES)
    rows = (await session.execute(
        select(StrategyBet, StakeOrder).join(StakeOrder, StakeOrder.id == StrategyBet.stake_order_id, isouter=True)
        .where(which))).all()
    ids = [bet.id for bet, _ in rows]
    legs: dict[int, list[dict[str, Any]]] = defaultdict(list)
    if ids:
        for leg in (await session.execute(select(BetLeg).where(BetLeg.strategy_bet_id.in_(ids))
                                          .order_by(BetLeg.strategy_bet_id, BetLeg.leg_index))).scalars():
            legs[leg.strategy_bet_id].append({
                "label": leg.label, "market": leg.market, "selection": leg.selection, "price": leg.price,
                "status": leg.status, "our_result": leg.our_result, "stake_result": leg.stake_result,
                "mismatch": leg.mismatch, "kickoff_at": _iso(leg.kickoff_at),
                "score": f"{leg.home_goals}–{leg.away_goals}" if leg.home_goals is not None and leg.away_goals is not None else None})
    slips = [{"id": bet.id, "strategy_id": bet.strategy_id, "chain_from": bet.chain_from, "flow_step": bet.flow_step,
              "status": bet.status, "stake": float(bet.stake), "price": float(bet.price), "profit": bet.profit,
              "stake_result": bet.stake_result, "stake_payout": bet.stake_payout, "mismatch": bet.mismatch,
              "created_at": _iso(bet.created_at), "settled_at": _iso(bet.settled_at), "legs": legs.get(bet.id, []),
              "roll": bet.roll,
              "order": None if order is None else {"amount": order.amount, "status": order.status,
                                                   "stake_bet_id": order.stake_bet_id, "placed_price": order.placed_price,
                                                   "response": order.response}}
             for bet, order in rows]
    found = (await session.execute(select(Strategy).where(Strategy.id.in_({s["strategy_id"] for s in slips} or {0})))
             ).scalars().all()
    strategies = {s.id: {"name": s.name, "reinvest_pct": s.reinvest_pct, "max_slips_per_flow": s.max_slips_per_flow,
                         "mode": s.mode, "enabled": s.enabled, "archived": s.archived} for s in found}
    flows = build(slips, strategies, await _queues(session, list(found)), await _reasons(session), money)
    never = 0 if money == "paper" else sum(1 for s in slips if not on_stake(s))
    return {"generated_at": datetime.now(UTC).isoformat(), "money": money, "summary": summary(flows), "flows": flows,
            "not_on_stake": never, "strategies": strategies,
            "payout_fallback_days": cfg("strategies.real.stake_result_fallback_days")}

