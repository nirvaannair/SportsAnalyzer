"""Autopilot log: what every strategy cycle analysed, picked and did, for the Autopilot page.

Each cycle (`backend.strategies.engine.run_cycle`, from the 15-minute loop or the dashboard's
"Run cycle now" button) is appended to app setting `autopilot_log`, newest first, keeping the
last `autopilot.history_cycles`. The page adds team names, current order status and results.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from backend.core.settings import cfg
from backend.database.models import AppSetting, Match, StakeOrder, Strategy, StrategyBet, Team

LOG_KEY = "autopilot_log"
SELECTION_LABEL = {("1x2", "home"): "{home} to win", ("1x2", "draw"): "Draw", ("1x2", "away"): "{away} to win",
                   ("ou25", "over"): "Over 2.5 goals", ("ou25", "under"): "Under 2.5 goals",
                   ("btts", "yes"): "Both teams score", ("btts", "no"): "Not both teams score"}


def _reason(result: dict[str, Any]) -> str:
    """One plain sentence: why this strategy did or didn't bet this cycle."""
    if result.get("error"):
        return f"Failed this cycle, the other strategies still ran: {result['error']}"
    if result.get("skipped") == "disabled":
        return "Switched off (its On switch on the Overview page is off)."
    if result.get("skipped") == "paused":
        return result.get("paused") or "Paused by its drawdown stop."
    if result.get("created"):
        return f"Made {result['created']} bet{'s' if result['created'] > 1 else ''}."
    notes, why = result.get("notes") or [], result.get("why")
    if why:
        text = f"No bet: {why}."
    elif notes:
        text = "No bet: " + "; ".join(notes) + "."
    elif not result.get("candidates"):
        text = "No bet: no selection passed its filters (value, price and chance limits)."
    else:
        text = "No bet this cycle."
    # Remarks that aren't the reason, and Stake prices that failed the checks, come after it.
    also = [n for n in notes if why and n != why] + [s for s in [result.get("skipped_prices")] if s]
    return f"{text} (Also: {'; '.join(also)}.)" if also else text


async def record(session: AsyncSession, report: dict[str, Any], trigger: str) -> None:
    strategies = []
    for name, result in (report.get("strategies") or {}).items():
        strategies.append({"id": result.get("id"), "name": name, "mode": result.get("mode"),
                           "enabled": result.get("enabled"), "model": result.get("model"),
                           "analysed": result.get("analysed"), "priced": result.get("priced"),
                           "candidates": result.get("candidates"), "created": result.get("created", 0),
                           "reason": _reason(result), "decisions": result.get("decisions") or []})
    entry = {"at": datetime.now(UTC).isoformat(), "trigger": trigger, "settled": report.get("settled", 0),
             "strategies": strategies}
    row = await session.get(AppSetting, LOG_KEY)
    log = list(row.value) if row and isinstance(row.value, list) else []
    log = [entry, *log][: cfg("autopilot.history_cycles")]
    statement = insert(AppSetting).values(key=LOG_KEY, value=log)
    await session.execute(statement.on_conflict_do_update(index_elements=["key"],
                                                          set_={"value": statement.excluded.value}))


async def latest(session: AsyncSession) -> dict[int, dict[str, Any]]:
    """What the newest cycle did with each strategy (strategy id -> when, the reason, and how many matches and picks
    it saw): the "Checked at" line on the Overview page's cards and the reason on the Flows page."""
    row = await session.get(AppSetting, LOG_KEY)
    log = row.value if row and isinstance(row.value, list) else []
    if not log:
        return {}
    return {int(s["id"]): {"at": log[0]["at"], "reason": s["reason"], "created": s.get("created") or 0,
                           "analysed": s.get("analysed"), "priced": s.get("priced"), "candidates": s.get("candidates")}
            for s in log[0].get("strategies") or [] if s.get("id") is not None and s.get("reason")}


async def _match_names(session: AsyncSession, ids: set[int]) -> dict[int, dict[str, Any]]:
    if not ids:
        return {}
    home, away = aliased(Team), aliased(Team)
    rows = (await session.execute(
        select(Match, home.name, away.name).join(home, home.id == Match.home_team_id)
        .join(away, away.id == Match.away_team_id).where(Match.id.in_(ids)))).all()
    return {m.id: {"home": h, "away": a, "kickoff_at": m.kickoff_at,
                   "score": None if m.home_goals is None else f"{m.home_goals}–{m.away_goals}"} for m, h, a in rows}


def _describe_leg(leg: dict[str, Any], names: dict[int, dict[str, Any]]) -> dict[str, Any]:
    info = names.get(leg["match_id"], {})
    home, away = info.get("home", "?"), info.get("away", "?")
    label = SELECTION_LABEL.get((leg["market"], leg["selection"]), leg["selection"])
    return {**leg, "match": f"{home} v {away}", "pick": label.format(home=home, away=away),
            "kickoff_at": info.get("kickoff_at"), "score": info.get("score")}


async def view(session: AsyncSession) -> dict[str, Any]:
    row = await session.get(AppSetting, LOG_KEY)
    log = list(row.value) if row and isinstance(row.value, list) else []

    # Real orders the strategies made, newest first, with their legs.
    orders = (await session.execute(
        select(StakeOrder, StrategyBet, Strategy.name)
        .join(StrategyBet, StrategyBet.stake_order_id == StakeOrder.id, isouter=True)
        .join(Strategy, Strategy.id == StrategyBet.strategy_id, isouter=True)
        .order_by(StakeOrder.id.desc()).limit(cfg("autopilot.orders_shown")))).all()

    order_ids = {d["order_id"] for e in log for s in e["strategies"] for d in s["decisions"] if d.get("order_id")}
    statuses = dict((await session.execute(
        select(StakeOrder.id, StakeOrder.status).where(StakeOrder.id.in_(order_ids)))).all()) if order_ids else {}

    match_ids = {leg["match_id"] for e in log for s in e["strategies"] for d in s["decisions"] for leg in d["legs"]}
    match_ids |= {leg["match_id"] for _, bet, _ in orders if bet and bet.legs for leg in bet.legs}
    match_ids |= {bet.match_id for _, bet, _ in orders if bet}
    names = await _match_names(session, match_ids)

    for entry in log:
        for strategy in entry["strategies"]:
            for decision in strategy["decisions"]:
                decision["legs"] = [_describe_leg(leg, names) for leg in decision["legs"]]
                if decision.get("order_id"):
                    decision["order_status"] = statuses.get(decision["order_id"])

    from backend.api.routes_bet_results import legs_by_bet, legs_by_order

    results = await legs_by_bet(session, {bet.id for _, bet, _ in orders if bet})
    loose = await legs_by_order(session, {order.id for order, bet, _ in orders if bet is None})
    order_rows = []
    for order, bet, strategy_name in orders:
        legs = None
        if bet is not None:
            raw = bet.legs or [{"match_id": bet.match_id, "market": bet.market, "selection": bet.selection,
                                "price": bet.price, "p": bet.p_model}]
            legs = [_describe_leg(leg, names) for leg in raw]
            for leg, result in zip(legs, results.get(bet.id, []), strict=False):
                leg.update(status=result["status"], our_result=result["our_result"],
                           stake_result=result["stake_result"], mismatch=result["mismatch"])
        elif loose.get(order.id):
            legs = [{"match_id": r["match_id"], "market": r["market"], "selection": r["selection"],
                     "price": r["price"], "p": r["p_model"], "match": r["label"], "pick": r["label"],
                     "kickoff_at": r["kickoff_at"], "score": r["score"], "status": r["status"],
                     "our_result": r["our_result"], "stake_result": r["stake_result"], "mismatch": r["mismatch"]}
                    for r in loose[order.id]]
        order_rows.append({
            "id": order.id, "created_at": order.created_at, "source": order.source, "strategy": strategy_name,
            "kind": order.kind, "description": order.description, "amount": order.amount, "currency": order.currency,
            "status": order.status, "status_detail": order.status_detail, "price": order.price_at_creation,
            "legs": legs, "bet_status": bet.status if bet else (legs[0]["status"] if legs and len(legs) == 1 else None),
            "profit": bet.profit if bet else None, "stake_result": bet.stake_result if bet else None,
            "stake_payout": bet.stake_payout if bet else None, "mismatch": bet.mismatch if bet else False,
        })

    automation = await session.get(AppSetting, "automation")
    return {"log": log, "orders": order_rows,
            "next_cycle_at": (automation.value or {}).get("next_cycle_at") if automation else None}
