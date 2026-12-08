"""Every leg of every bet, with its own result (table bet_legs): paper and real, singles and multis.

`sync(session)` runs in every strategy cycle, right after the engine settles bets:
1. Rows: every strategy bet gets one row per selection (a single is one leg), and so does every
   real Stake order the helper placed without a strategy (manual test bets). Older bets are
   backfilled the first time.
2. Each leg is decided from our final score (backend/results.py: ESPN, Stake, football-data.co.uk)
   -> our_result, and from Stake's own leg status in your bet lists (read by the helper) ->
   stake_result. The leg's status is Stake's result when Stake has one (it is what pays), else
   ours. When both exist and differ, the leg is flagged (`mismatch`) and counted, never hidden.
3. Real slips: Stake's result and real payout are stored on the strategy bet. Once Stake has
   settled a slip, its result decides the bet (profit = payout - stake), also before our own
   scores arrive; a slip we had settled differently is corrected and flagged.
Read-only towards Stake: it only reads the bet lists the helper already fetches.
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import exists, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from backend.core.settings import cfg
from backend.database.models import (
    BetLeg,
    Competition,
    Match,
    StakeBet,
    StakeFixture,
    StakeOrder,
    StakeOutcome,
    Strategy,
    StrategyBet,
    Team,
)
from backend.database.sql import any_of
from backend.settlement import leg_result

SELECTION_LABEL = {("1x2", "home"): "{home} to win", ("1x2", "draw"): "Draw", ("1x2", "away"): "{away} to win",
                   ("ou25", "over"): "Over 2.5 goals", ("ou25", "under"): "Under 2.5 goals",
                   ("btts", "yes"): "Both teams score", ("btts", "no"): "Not both teams score"}
DECIDED = ("won", "lost", "void")


def stake_market(code: str | None, specifiers: str | None) -> str | None:
    """Our market name for a Stake (Betradar) market code, or None for markets we don't model."""
    return {"1": "1x2", "29": "btts"}.get(code or "") or ("ou25" if code == "18" and specifiers == "total=2.5" else None)


def stake_leg_result(word: str | None) -> str | None:
    """won / lost / void from Stake's word for one leg; None while it is still pending."""
    lowered = (word or "").strip().lower()
    for result in DECIDED:
        if lowered in {w.lower() for w in cfg(f"bets.stake_leg_{result}")}:
            return result
    return None


def stake_slip_result(status: str | None, amount: float | None, payout: float | None) -> str | None:
    """won / lost / void / cashout for a whole Stake bet; None while it is still open."""
    lowered = (status or "").strip().lower()
    if lowered in {w.lower() for w in cfg("bets.stake_bet_cashout")}:
        return "cashout"
    if lowered in {w.lower() for w in cfg("bets.stake_bet_void")}:
        return "void"
    if lowered not in {w.lower() for w in cfg("bets.stake_bet_settled")}:
        return None
    paid, staked = payout or 0.0, amount or 0.0
    if paid <= 0:
        return "lost"
    return "won" if paid > staked else "void"  # all legs void: the stake comes back


def stake_legs(raw: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Stake outcome id -> {status word, result, odds at bet, fixture, selection} for one own bet."""
    out: dict[str, dict[str, Any]] = {}
    for leg in raw.get("outcomes") or []:
        if not isinstance(leg, dict):
            continue
        outcome = leg.get("outcome") if isinstance(leg.get("outcome"), dict) else {}
        fixture = leg.get("fixture") if isinstance(leg.get("fixture"), dict) else {}
        info = {"status": leg.get("status"), "result": stake_leg_result(leg.get("status")),
                "odds": leg.get("odds") if isinstance(leg.get("odds"), int | float) else None,
                "fixture": fixture.get("name"), "selection": outcome.get("name")}
        for key in (leg.get("id"), outcome.get("id")):
            if key:
                out[str(key)] = info
    return out


def decide(our: str | None, stake: str | None) -> tuple[str, bool]:
    """(status, mismatch): Stake's result wins when it has one; a won/lost disagreement is flagged."""
    mismatch = our in ("won", "lost") and stake in ("won", "lost") and our != stake
    return (stake or our or "open"), bool(mismatch)


def slip_money(result: str, stake: float, payout: float | None) -> tuple[str, float]:
    """(ledger status, profit) for a slip Stake has finished. A cash-out counts as won or lost by its sign."""
    if result == "void":
        return "void", 0.0
    profit = round((payout or 0.0) - stake, 2)
    if result == "cashout":
        return ("won" if profit > 0 else "lost"), profit
    return result, profit


# ----------------------------------------------------------------------------- rows

async def _match_info(session: AsyncSession, ids: set[int]) -> dict[int, dict[str, Any]]:
    if not ids:
        return {}
    home, away = aliased(Team), aliased(Team)
    rows = (await session.execute(
        select(Match, Competition.code, home.name, away.name)
        .join(Competition, Competition.id == Match.competition_id)
        .join(home, home.id == Match.home_team_id).join(away, away.id == Match.away_team_id)
        .where(Match.id.in_(ids)))).all()
    return {m.id: {"match": m, "league": code, "home": h, "away": a} for m, code, h, a in rows}


def _label(info: dict[str, Any] | None, market: str | None, selection: str | None, fallback: str) -> str:
    if not info or (market, selection) not in SELECTION_LABEL:
        return fallback[:300]
    pick = SELECTION_LABEL[(market, selection)].format(home=info["home"], away=info["away"])
    return f"{info['home']} v {info['away']} · {pick}"[:300]


def _kickoff(match: Match | None) -> datetime | None:
    if match is None:
        return None
    if match.kickoff_at:
        return match.kickoff_at
    return datetime.combine(match.match_date, datetime.min.time(), tzinfo=UTC)


def bet_selections(bet: StrategyBet, order: StakeOrder | None) -> list[dict[str, Any]]:
    """The selections of one strategy bet as stored at bet time (old singles have no legs list)."""
    if bet.legs:
        return [dict(leg) for leg in bet.legs]
    return [{"match_id": bet.match_id, "market": bet.market, "selection": bet.selection, "p": bet.p_model,
             "price": bet.price, "price_source": bet.price_source,
             "outcome_id": order.outcome_id if order is not None else None}]


async def _ensure_rows(session: AsyncSession) -> int:
    # Only bets and orders without leg rows are loaded (code review L11: both whole id lists were read every cycle).
    bets = (await session.execute(
        select(StrategyBet, Strategy.model).join(Strategy, Strategy.id == StrategyBet.strategy_id)
        .where(~exists().where(BetLeg.strategy_bet_id == StrategyBet.id)))).all()
    orders = {o.id: o for o in (await session.execute(select(StakeOrder).where(
        any_of(StakeOrder.id, {b.stake_order_id for b, _ in bets if b.stake_order_id})))).scalars()}
    selections = {b.id: bet_selections(b, orders.get(b.stake_order_id)) for b, _ in bets}
    info = await _match_info(session, {s["match_id"] for legs in selections.values() for s in legs})
    created = 0
    for bet, model in bets:
        order = orders.get(bet.stake_order_id)
        legs = selections[bet.id]
        for index, leg in enumerate(legs):
            match_info = info.get(leg["match_id"])
            session.add(BetLeg(
                strategy_bet_id=bet.id, stake_order_id=bet.stake_order_id if order is not None else None,
                stake_bet_id=order.stake_bet_id if order is not None else None,
                leg_index=index, legs_total=len(legs), mode=bet.mode, strategy_id=bet.strategy_id, model=model,
                match_id=leg["match_id"], league=match_info["league"] if match_info else None,
                market=leg["market"], selection=leg["selection"], outcome_id=leg.get("outcome_id"),
                label=_label(match_info, leg["market"], leg["selection"], f"match #{leg['match_id']}"),
                p_model=leg.get("p_raw", leg.get("p")), p_used=leg.get("p"), p_untempered=leg.get("p_untempered"),
                price=leg.get("price"),
                price_source=leg.get("price_source"), slip_status=bet.status,
                kickoff_at=_kickoff(match_info["match"]) if match_info else None))
            created += 1
    # Real orders the helper placed without a strategy bet (manual ₹1 test bets): legs from Stake's outcomes.
    loose = (await session.execute(select(StakeOrder).where(
        StakeOrder.kind.in_(["bet", "multi"]), StakeOrder.status == "placed",
        ~exists().where(BetLeg.stake_order_id == StakeOrder.id),
        ~exists().where(StrategyBet.stake_order_id == StakeOrder.id)))).scalars().all()
    for order in loose:
        ids = list(order.outcome_ids or [order.outcome_id])
        outcomes = {o.outcome_id: o for o in (await session.execute(
            select(StakeOutcome).where(StakeOutcome.outcome_id.in_(ids)))).scalars()}
        fixtures = {f.id: f for f in (await session.execute(select(StakeFixture).where(
            StakeFixture.id.in_({o.stake_fixture_id for o in outcomes.values() if o.stake_fixture_id} or {""}))
        )).scalars()}
        match_ids = {f.match_id for f in fixtures.values() if f.match_id}
        info = await _match_info(session, match_ids)
        for index, outcome_id in enumerate(ids):
            o = outcomes.get(outcome_id)
            fixture = fixtures.get(o.stake_fixture_id) if o and o.stake_fixture_id else None
            match_info = info.get(fixture.match_id) if fixture and fixture.match_id else None
            market = stake_market(o.market_code, o.specifiers) if o else None
            selection = o.selection if o and market else None
            fallback = f"{o.fixture_name or '?'} · {o.name}" if o else order.description
            session.add(BetLeg(
                stake_order_id=order.id, stake_bet_id=order.stake_bet_id, leg_index=index, legs_total=len(ids),
                mode="manual", match_id=match_info["match"].id if match_info else None,
                league=match_info["league"] if match_info else (fixture.league_code if fixture else None),
                market=market, selection=selection, outcome_id=outcome_id,
                label=_label(match_info, market, selection, fallback),
                price=(order.price_at_creation if len(ids) == 1 else (o.price if o else None)),
                price_source="stake", kickoff_at=_kickoff(match_info["match"]) if match_info
                else (fixture.start_time if fixture else None)))
            created += 1
    await session.flush()
    return created


# ----------------------------------------------------------------------------- results

async def _stake_bets(session: AsyncSession, ids: set[str]) -> dict[str, StakeBet]:
    if not ids:
        return {}
    return {b.id: b for b in (await session.execute(select(StakeBet).where(StakeBet.id.in_(ids)))).scalars()}


async def _decide_legs(session: AsyncSession, now: datetime) -> Counter:
    counts: Counter = Counter()
    # Legs still open, and real legs without Stake's word yet (Stake may settle after our score).
    legs = (await session.execute(select(BetLeg).where(
        (BetLeg.status == "open") | (BetLeg.stake_result.is_(None) & (
            BetLeg.stake_bet_id.is_not(None) | BetLeg.stake_order_id.is_not(None)))))).scalars().all()
    if not legs:
        return counts
    # Real orders placed since the row was made: pick up Stake's bet id.
    order_ids = {leg.stake_order_id for leg in legs if leg.stake_order_id and not leg.stake_bet_id}
    if order_ids:
        placed = dict((await session.execute(select(StakeOrder.id, StakeOrder.stake_bet_id).where(
            StakeOrder.id.in_(order_ids)))).all())
        for leg in legs:
            if leg.stake_order_id in placed and placed[leg.stake_order_id]:
                leg.stake_bet_id = placed[leg.stake_order_id]
    matches = {m.id: (m, code) for m, code in (await session.execute(
        select(Match, Competition.code).join(Competition, Competition.id == Match.competition_id).where(
            any_of(Match.id, {leg.match_id for leg in legs if leg.match_id})))).all()}
    stake = await _stake_bets(session, {leg.stake_bet_id for leg in legs if leg.stake_bet_id})
    stake_by_bet = {bet_id: stake_legs(b.raw or {}) for bet_id, b in stake.items()}
    for leg in legs:
        match, code = matches.get(leg.match_id, (None, None)) if leg.match_id else (None, None)
        our = None
        if match is not None and leg.market and leg.selection:
            # won / lost from the score; void for a cancelled match, or one with no result long after kick-off
            # (code review L3). A real leg is voided only by a void status: Stake decides the rest.
            real = leg.stake_bet_id is not None or leg.stake_order_id is not None
            our = leg_result(leg.market, leg.selection, match, code, now, real=real)
            if match.status == "finished":
                leg.home_goals, leg.away_goals = match.home_goals, match.away_goals
        from_stake = stake_by_bet.get(leg.stake_bet_id or "", {}).get(leg.outcome_id or "")
        if from_stake:
            leg.stake_status = (from_stake["status"] or "")[:32] or None
            leg.stake_result = from_stake["result"]
            if leg.price is None and from_stake["odds"]:
                leg.price = float(from_stake["odds"])
            if leg.match_id is None and from_stake["fixture"]:  # a match we don't track: Stake's own names
                leg.label = f"{from_stake['fixture']} · {from_stake['selection'] or '?'}"[:300]
        leg.our_result = our
        status, mismatch = decide(our, leg.stake_result)
        if mismatch and not leg.mismatch:
            counts["mismatch"] += 1
        leg.mismatch = mismatch
        if status != "open" and leg.status == "open":
            leg.decided_at = now
            counts[status] += 1
        leg.status = status
    return counts


async def _reconcile_slips(session: AsyncSession, now: datetime) -> Counter:
    """Stake's own slip result (and real payout) onto strategy bets placed on Stake."""
    counts: Counter = Counter()
    recent = now - timedelta(days=cfg("bets.reconcile_days"))
    rows = (await session.execute(
        select(StrategyBet, StakeOrder).join(StakeOrder, StakeOrder.id == StrategyBet.stake_order_id)
        .where(StakeOrder.stake_bet_id.is_not(None),
               StrategyBet.stake_result.is_(None) | (StrategyBet.status == "open")
               | (StrategyBet.settled_at >= recent)))).all()
    stake = await _stake_bets(session, {o.stake_bet_id for _, o in rows})
    for bet, order in rows:
        sb = stake.get(order.stake_bet_id)
        if sb is None:
            continue
        result = stake_slip_result(sb.status, sb.amount, sb.payout)
        if result is None:
            continue
        status, profit = slip_money(result, bet.stake, sb.payout)
        bet.stake_result, bet.stake_payout = result, sb.payout
        if bet.status == "open":
            bet.status, bet.profit, bet.settled_at = status, profit, now
            counts["settled_by_stake"] += 1
        elif bet.status != status or bet.profit is None or abs(bet.profit - profit) >= cfg("bets.profit_tolerance"):
            if bet.status != status and bet.status in ("won", "lost") and status in ("won", "lost"):
                bet.mismatch = True
                counts["mismatch"] += 1
            bet.status, bet.profit = status, profit
            counts["corrected"] += 1
    # The slip's status on every leg row whose slip changed (and Stake's slip result for loose real orders), in one
    # statement (code review L11: both tables used to be loaded whole every cycle).
    await session.flush()
    await session.execute(text("""
        UPDATE bet_legs l SET slip_status = b.status FROM strategy_bets b
        WHERE l.strategy_bet_id = b.id AND l.slip_status IS DISTINCT FROM b.status"""))
    loose = (await session.execute(select(BetLeg).where(
        BetLeg.strategy_bet_id.is_(None), BetLeg.stake_bet_id.is_not(None),
        BetLeg.slip_status.is_(None) | (BetLeg.slip_status == "open")))).scalars().all()
    loose_bets = await _stake_bets(session, {leg.stake_bet_id for leg in loose})
    for leg in loose:
        sb = loose_bets.get(leg.stake_bet_id)
        result = stake_slip_result(sb.status, sb.amount, sb.payout) if sb else None
        leg.slip_status = slip_money(result, sb.amount or 0.0, sb.payout)[0] if result else "open"
    return counts


async def sync(session: AsyncSession) -> dict[str, Any]:
    """Create missing leg rows, decide legs from scores and Stake, reconcile real slips with Stake."""
    now = datetime.now(UTC)
    created = await _ensure_rows(session)
    decided = await _decide_legs(session, now)
    reconciled = await _reconcile_slips(session, now)
    await session.flush()
    report = {"legs_created": created, **{f"legs_{k}": v for k, v in decided.items()},
              **{f"slips_{k}": v for k, v in reconciled.items()}}
    return {k: v for k, v in report.items() if v}
