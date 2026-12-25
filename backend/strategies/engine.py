"""Strategy engine: turn predictions + prices into bets, settle them, and enforce stops.

One cycle (`run_cycle`):
  1. settle open bets whose match has finished (and void real bets that never went through), then refit the
     pick correction if something it rests on changed, such as a new training run (fresh_correction);
  2. pause strategies whose pot fell past their drawdown stop;
  3. for each enabled strategy, pick the best-edge bets on upcoming matches and record them:
       paper   -> simulated only
       approve -> also a Stake order waiting for your click on the Approvals page
       auto    -> also a Stake order approved immediately (still sent only while Execution
                  is ON, and only within the .env caps)

Probabilities come from the odds-free models, through the selected-pick correction learned from
settled picks (backend/evaluation/picks.py; only the model's chance goes in, never a price).
Prices are used only as the payout: Stake's own price when the match is linked, else (paper
only) the market-average price. Every leg of every bet gets its own result row
(backend/bet_results.py), checked against Stake's own result for real bets.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import math
from collections import Counter
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import false, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from backend.core.settings import cfg
from backend.database.models import (
    Competition,
    Match,
    ModelRun,
    OddsQuote,
    Prediction,
    StakeOrder,
    StakeOutcome,
    Strategy,
    StrategyBet,
)
from backend.execution.guardrails import GuardrailError, Limits, day_start
from backend.execution.orders import create_stake_order
from backend.strategies.core import (
    Candidate,
    bankroll,
    best_chance_multi,
    best_per_market,
    build_multi,
    build_target_multi,
    chain_next_stake,
    ineligible_reasons,
    ladder_position,
    likeliest_multi,
    round_down,
    settle_profit,
    stake_size,
    very_sure,
)

log = logging.getLogger("sportsanalyzer.strategies")

REAL_MODES = ("approve", "auto")
# One strategy cycle at a time: the 15-minute loop and the dashboard's "Run cycle now" button
# share this lock, so the same bet can never be created twice.
CYCLE_LOCK = asyncio.Lock()
CYCLE_LOCK_NAME = "sportsanalyzer.strategy_cycle"  # the Postgres advisory lock's name (hashed to its key)


@asynccontextmanager
async def cycle_lock(session: AsyncSession):
    """One strategy cycle at a time, in this process (CYCLE_LOCK) and across processes: a Postgres advisory lock held
    until the session's transaction ends, so the caller must commit before leaving (code review R13)."""
    async with CYCLE_LOCK:
        await session.execute(select(func.pg_advisory_xact_lock(func.hashtext(CYCLE_LOCK_NAME))))
        yield


# ----------------------------------------------------------------------------- inputs

async def upcoming_predictions(session: AsyncSession, model: str) -> list[dict[str, Any]]:
    """upcoming_predictions for one database session (one request or one cycle): every strategy and every model check
    in it shares one load per model (code review P1/P2: each strategy loaded and corrected them again). Each caller
    gets its own copy, so changing one changes nothing for the others."""
    cache = session.info.setdefault("upcoming_predictions", {})
    if model not in cache:
        cache[model] = await _load_upcoming_predictions(session, model)
    return copy.deepcopy(cache[model])


async def _load_upcoming_predictions(session: AsyncSession, model: str) -> list[dict[str, Any]]:
    """The model's live chances for matches still to come. "Still to come" is decided by kick-off time, else by the
    match date in its league's zone (code review L5: the laptop's India date dropped evening matches early).

    p_untempered: the model's own chances, before the pattern corrector (model review ML 12) and the forward-test
    temperature (code review L9): what the pick correction is fitted on and applied to, so the layers never stack."""
    from backend.core.matchtime import earliest_league_today, league_today
    from backend.forward import run_temperature, untemper_1x2, untemper_goals

    now = datetime.now(UTC)
    first_day = earliest_league_today(now)
    rows = (await session.execute(
        select(Prediction, Match, Competition.code, ModelRun.params)
        .join(ModelRun, ModelRun.id == Prediction.run_id)
        .join(Match, Match.id == Prediction.match_id)
        .join(Competition, Competition.id == Match.competition_id)
        .where(ModelRun.model == model, ModelRun.kind == "live", Match.status == "scheduled",
               Match.match_date.between(first_day, first_day + timedelta(days=cfg("strategies.lookahead_days"))),
               # Only leagues in settings: one taken out is never bet, whatever is still stored for it.
               Competition.code.in_([lg["code"] for lg in cfg("leagues")]))
    )).all()
    before_patterns = await _before_patterns(session, model)
    out = []
    for p, m, league, params in rows:
        if m.kickoff_at and m.kickoff_at < now + timedelta(minutes=cfg("strategies.min_minutes_before_kickoff")):
            continue
        if m.kickoff_at is None and m.match_date < league_today(league, now):
            continue  # a time-less match from a day that is over where it is played
        chances = {
            ("1x2", "home"): p.p_home, ("1x2", "draw"): p.p_draw, ("1x2", "away"): p.p_away,
            ("ou25", "over"): p.p_over25, ("ou25", "under"): None if p.p_over25 is None else 1 - p.p_over25,
            ("btts", "yes"): p.p_btts, ("btts", "no"): None if p.p_btts is None else 1 - p.p_btts,
        }
        home, draw, away = untemper_1x2(p.p_home, p.p_draw, p.p_away, run_temperature(params))
        goals = untemper_goals(p, params)  # each goal market's own temperature undone too (model review ML 5)
        over, both = goals["p_over25"], goals["p_btts"]
        own = {**chances, ("1x2", "home"): home, ("1x2", "draw"): draw, ("1x2", "away"): away,
               ("ou25", "over"): over, ("ou25", "under"): None if over is None else 1 - over,
               ("btts", "yes"): both, ("btts", "no"): None if both is None else 1 - both,
               **before_patterns.get(m.id, {})}
        out.append({"match_id": m.id, "league": league, "p": chances, "p_untempered": own})
    return out


async def _before_patterns(session: AsyncSession, model: str) -> dict[int, dict[tuple[str, str], float]]:
    """The model's chances before the pattern corrector, for the markets it changed (its live record)."""
    from backend.patterns import live_record

    record = await live_record(session)
    adopted = set(record.get("adopted") or [])
    if record.get("model") != model or not adopted:
        return {}
    out: dict[int, dict[tuple[str, str], float]] = {}
    for match_id, row in (record.get("matches") or {}).items():
        raw = row.get("raw") or {}
        own: dict[tuple[str, str], float] = {}
        if "1x2" in adopted:
            own.update({("1x2", s): raw[f"p_{s}"] for s in ("home", "draw", "away") if raw.get(f"p_{s}") is not None})
        for market, column, yes, no in (("ou25", "p_over25", "over", "under"), ("btts", "p_btts", "yes", "no")):
            if market in adopted and raw.get(column) is not None:
                own.update({(market, yes): raw[column], (market, no): 1 - raw[column]})
        out[int(match_id)] = own
    return out


async def stake_prices(session: AsyncSession, match_ids: list[int], real: bool = False,
                       rejected: Counter | None = None) -> dict[tuple, tuple[float, str]]:
    """(match, market, selection) -> (price, stake outcome id), only from Stake outcomes that pass every
    bettable check (backend/execution/bettable.py: open market, fresh price, not kicked off, same fixture,
    teams we analyse). real=True uses the stricter freshness for real money; `rejected` counts why the
    others were skipped."""
    from backend.execution.bettable import bettable_legs

    if not match_ids:
        return {}
    out: dict[tuple, tuple[float, str]] = {}
    for leg in await bettable_legs(session, match_ids, real, rejected):
        code, specifiers = leg.market_code, leg.specifiers
        market = {"1": "1x2", "29": "btts"}.get(code) or ("ou25" if code == "18" and specifiers == "total=2.5" else None)
        if market and leg.price:
            out[(leg.match_id, market, leg.selection)] = (float(leg.price), leg.outcome_id)
    return out


async def market_prices(session: AsyncSession, match_ids: list[int]) -> dict[tuple, float]:
    """Market-average pre-match prices, for paper trading only (real money always needs a Stake price):
    The Odds API's (all three markets, refreshed towards kickoff) while fresh enough
    (strategies.reference_price_max_age_hours), else football-data.co.uk's fixtures file (1X2, Over/Under)."""
    if not match_ids:
        return {}
    preferred = list(cfg("strategies.paper_price_sources"))
    rows = (await session.execute(
        select(OddsQuote.match_id, OddsQuote.market, OddsQuote.selection, OddsQuote.price, OddsQuote.source,
               OddsQuote.captured_at)
        .where(OddsQuote.match_id.in_(match_ids), OddsQuote.bookmaker == "avg", OddsQuote.is_closing.is_(False),
               OddsQuote.source.in_(preferred))
    )).all()
    cutoff = datetime.now(UTC) - timedelta(hours=cfg("strategies.reference_price_max_age_hours"))
    out: dict[tuple, float] = {}
    for m, market, sel, price, source, at in sorted(rows, key=lambda r: preferred.index(r[4]), reverse=True):
        if source == "odds_api" and (at is None or at < cutoff):
            continue
        out[(m, market, sel)] = float(price)  # the most preferred source is written last and wins
    return out


# ----------------------------------------------------------------------------- settlement

async def settle(session: AsyncSession) -> int:
    from backend.execution.reconcile import (
        IN_FLIGHT,
        resolve_unknown,
        set_status_if,
        sweep_unanswered,
    )

    # Real orders first: unanswered ones become "unknown", and unknown ones are matched to your Stake bets (R1). The
    # sweep also runs here, not only when the helper asks for work, so a helper that never comes back can't leave an
    # order "sent" for ever.
    await sweep_unanswered(session)
    await resolve_unknown(session)
    from backend.core.matchtime import kicked_off
    from backend.settlement import leg_result, void_reason

    open_bets = (await session.execute(
        select(StrategyBet, Match, Competition.code).join(Match, Match.id == StrategyBet.match_id)
        .join(Competition, Competition.id == Match.competition_id).where(StrategyBet.status == "open")
    )).all()
    settled = 0
    now = datetime.now(UTC)
    for bet, match, code in open_bets:
        order = await session.get(StakeOrder, bet.stake_order_id) if bet.stake_order_id else None
        if order is not None and order.status in ("failed", "blocked", "rejected"):
            bet.status, bet.profit, bet.settled_at = "void", 0.0, now  # the real bet never happened
            settled += 1
            continue
        if order is not None and order.status in IN_FLIGHT:
            continue  # Stake may have taken it: never settled, voided or rolled on until that is known (R1)
        # Kick-off from its time, else the match date in its league's zone (code review L5: the laptop's India date
        # expired evening orders about 1.5 h early). A cancelled match ends a queued order too (code review L3).
        void_now = void_reason(match, code, now, real=True)
        if order is not None and order.status in ("pending_approval", "approved") and (
                void_now or kicked_off(match.kickoff_at, match.match_date, code, now)):
            # Only if it is still queued: the helper may have taken it a moment ago (R6).
            detail = (f"Void: {void_now}" if void_now else "Expired: the match started before the bet was placed")
            if await set_status_if(session, order, ("pending_approval", "approved"), "rejected", finished_at=now,
                                   status_detail=detail):
                bet.status, bet.profit, bet.settled_at = "void", 0.0, now
                settled += 1
            continue
        real = order is not None  # placed on Stake: only a void status voids it here; Stake decides the rest
        if bet.market == "multi":
            outcome = await _multi_outcome(session, bet, now, real)
            if outcome is None:
                continue
            status, price = outcome
        else:
            status, price = leg_result(bet.market, bet.selection, match, code, now, real=real), bet.price
            if status is None:
                continue
        bet.status = status
        bet.profit = 0.0 if status == "void" else settle_profit(bet.stake, price, status == "won")
        bet.settled_at = now
        settled += 1
    await session.flush()
    return settled


async def _multi_outcome(session: AsyncSession, bet: StrategyBet, now: datetime | None = None,
                         real: bool = False) -> tuple[str, float] | None:
    """(status, price) of a multi: a void leg counts at price 1.0, as Stake settles it (code review L3)."""
    from backend.settlement import leg_result, multi_settlement

    results, prices = [], []
    for leg in bet.legs or []:
        row = (await session.execute(select(Match, Competition.code).join(
            Competition, Competition.id == Match.competition_id).where(Match.id == leg["match_id"]))).first()
        match, code = (row[0], row[1]) if row else (None, None)
        results.append(leg_result(leg["market"], leg["selection"], match, code, now, real=real))
        prices.append(leg.get("price"))
    if not results:
        return None
    return multi_settlement(results, prices)


async def strategy_bankroll(session: AsyncSession, strategy: Strategy, real: bool | None = None):
    """The strategy's pot for real money or for paper (code review R11): each starts at its starting bankroll and
    counts only its own slips, so paper results never size real stakes and real losses never hide in paper wins.
    real=None: the pot of the strategy's current mode. The peak counts from the last Resume (peak_reset_at)."""
    real = strategy.mode in REAL_MODES if real is None else real
    in_pot = StrategyBet.mode.in_(REAL_MODES) if real else StrategyBet.mode.not_in(REAL_MODES)
    rows = (await session.execute(
        select(StrategyBet.status, StrategyBet.profit, StrategyBet.stake, StrategyBet.settled_at)
        .where(StrategyBet.strategy_id == strategy.id, in_pot)
        .order_by(StrategyBet.settled_at.nulls_last(), StrategyBet.id)
    )).all()
    settled = [(p, at) for status, p, _, at in rows if status in ("won", "lost") and p is not None]
    open_stakes = [s for status, _, s, _ in rows if status == "open"]
    reset = strategy.peak_reset_at
    peak_from = 0 if reset is None else sum(1 for _, at in settled if at is not None and at <= reset)
    return bankroll(strategy.bankroll_start, strategy.reinvest_pct, [p for p, _ in settled], open_stakes,
                    peak_from=peak_from)


async def open_real_stakes(session: AsyncSession, currency: str) -> float:
    """Real money in bets that haven't settled: Stake has taken it out of the available balance, but it is still
    the owner's. The helper's list of open Stake bets, plus orders Stake may already have taken that the list
    can't show yet: sent with no answer (or no answer for good, "unknown"), or placed since the list was last read."""
    from backend.database.models import StakeBet

    in_list = (await session.execute(select(func.coalesce(func.sum(StakeBet.amount), 0.0)).where(
        StakeBet.active.is_(True), func.lower(StakeBet.currency) == currency))).scalar_one()
    list_read = (await session.execute(select(func.max(StakeBet.updated_at)))).scalar_one()
    newer = StakeOrder.status == "placed"
    if list_read is not None:
        newer &= func.coalesce(StakeOrder.finished_at, StakeOrder.created_at) > list_read
    in_flight = (await session.execute(select(func.coalesce(func.sum(StakeOrder.amount), 0.0)).where(
        StakeOrder.kind.in_(["bet", "multi"]), func.lower(StakeOrder.currency) == currency,
        StakeOrder.status.in_(["sent", "unknown"]) | newer))).scalar_one()
    return float(in_list) + float(in_flight)


async def wallet_reading(session: AsyncSession) -> dict[str, Any]:
    """The helper's last good Stake wallet reading, in the betting currency (code review R2).

    available: what Stake shows as available (None = never read); at: when it was read; fresh: younger than
    strategies.sure_mode.max_wallet_age_minutes; in_play: stakes of real bets not settled yet; total: available
    + in_play, the money the owner really has on Stake (what the "only very sure" threshold is compared with, so
    money in flight never switches that rule off)."""
    from backend.database.models import AppSetting

    row = await session.get(AppSetting, "stake_helper")
    helper = row.value if row and isinstance(row.value, dict) else {}
    currency = Limits.from_env().currency
    value = (((helper.get("balances") or {}).get("available")) or {}).get(currency)
    available = float(value) if value is not None else None
    # Readings saved before balances_at existed: the heartbeat that brought them is the best time there is.
    when = helper.get("balances_at") or (helper.get("last_seen") if available is not None else None)
    at = datetime.fromisoformat(when) if when else None
    max_age = timedelta(minutes=cfg("strategies.sure_mode.max_wallet_age_minutes"))
    fresh = available is not None and at is not None and datetime.now(UTC) - at <= max_age
    in_play = await open_real_stakes(session, currency) if available is not None else 0.0
    return {"available": available, "at": at, "fresh": fresh, "in_play": in_play,
            "total": None if available is None else available + in_play}


def wallet_problem(reading: dict[str, Any]) -> str:
    """Why real slips wait: without a recent wallet reading neither the wallet cap nor the "only very sure" rule
    can be checked, so real money waits rather than going out unchecked (fail closed)."""
    if reading["available"] is None or reading["at"] is None:
        return "no real bets: the Stake helper hasn't read the wallet yet (open Stake in Chrome)"
    age = (datetime.now(UTC) - reading["at"]).total_seconds() / 60
    return (f"no real bets: the last Stake wallet reading is {age:,.0f} minutes old "
            f"(more than {cfg('strategies.sure_mode.max_wallet_age_minutes')}); waiting for the helper")


async def stake_wallet(session: AsyncSession) -> float | None:
    """Money available in the owner's Stake wallet (the helper's last good reading), in the betting currency."""
    return (await wallet_reading(session))["available"]


async def sure_rule(session: AsyncSession, reading: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """The "only very sure" rule when it applies (money on Stake above strategies.sure_mode.above), else None.

    The money on Stake is the last good wallet reading plus the stakes of real bets still open, so a heartbeat
    without a balance, or a big slip in play, never switches the rule off (code review R2). With no reading at all
    there is nothing to compare; real slips then wait anyway (`wallet_problem`).

    'blocked' is set when the rule applies but nothing may be bet at all (the selected-pick correction
    isn't trusted yet), so the strategy waits rather than betting on the models' raw, over-confident chances.
    """
    settings = cfg("strategies.sure_mode")
    if not settings["enabled"]:
        return None
    reading = reading if reading is not None else await wallet_reading(session)
    wallet = reading["total"]
    if wallet is None or wallet <= settings["above"]:
        return None
    rule = {"wallet": wallet, "available": reading["available"], "in_play": reading["in_play"],
            "above": settings["above"], "min_chance": settings["min_chance"],
            "min_edge": settings["min_edge"], "blocked": None}
    if settings["require_correction"] and cfg("picks.apply_to_strategies"):
        from backend.evaluation.picks import load_state

        if not (await load_state(session)).get("active"):
            rule["blocked"] = "only-very-sure mode: waiting until the selected-pick correction is active"
    elif settings["require_correction"]:
        rule["blocked"] = "only-very-sure mode: the selected-pick correction is switched off (picks.apply_to_strategies)"
    return rule


def sure_note(rule: dict[str, Any]) -> str:
    held = f", ₹{rule['in_play']:,.0f} of it in open bets" if rule.get("in_play") else ""
    return (f"only-very-sure mode (₹{rule['wallet']:,.0f} on Stake{held} is above ₹{rule['above']:,.0f}): "
            f"bets need a {rule['min_chance']:.0%}+ chance and {rule['min_edge']:.0%}+ value")


def apply_simple_setup(strategy: Strategy) -> bool:
    """Every strategy uses the simple setup (owner, 2026-12-04): you set the number of matches and the total odds at
    most, the stake per slip, slips per flow and flows per day; everything else is set here from [strategies.simple].
    Mode, on/off and those fields are never changed. Returns whether anything changed (only the first time per
    strategy)."""
    if strategy.pick_by == "chance" and strategy.kind == "chain" and strategy.bet_style == "multi":
        return False
    simple = cfg("strategies.simple")
    strategy.pick_by, strategy.kind, strategy.bet_style = "chance", "chain", "multi"
    strategy.model = cfg("strategies.default_model")
    strategy.markets = ["1x2", "ou25", "btts"]
    strategy.min_price, strategy.max_price = simple["default_min_price"], simple["default_max_price"]
    strategy.min_prob, strategy.max_prob = 0.0, 1.0
    strategy.reinvest_pct = simple["default_reinvest_pct"]
    strategy.drawdown_stop_pct = simple["drawdown_stop_pct"]
    strategy.starting_bet = strategy.starting_bet or cfg("strategies.min_stake")
    strategy.max_stake = max(strategy.max_stake, strategy.bankroll_start)  # a rolled-on win may stake more
    if not strategy.target_odds and not strategy.multi_legs:
        strategy.target_odds = simple["default_target_odds"]
    return True


async def ensure_simple_setup(session: AsyncSession) -> int:
    strategies = (await session.execute(select(Strategy).where(Strategy.archived.is_(False)))).scalars().all()
    changed = sum(apply_simple_setup(s) for s in strategies)
    if changed:
        await session.flush()
    return changed


def _unrolled_wins(strategy: Strategy):
    """Won bets of this strategy whose return hasn't been put on a next slip yet (a next slip that was voided,
    i.e. never placed, doesn't count). A slip the owner cashed out on Stake ends its chain: the money came off the
    table by their choice, so it is never staked again (code review R9). A win on the last slip of its flow
    (max_slips_per_flow) ends the flow too: its winnings are banked, never staked again (owner, 2026-12-11)."""
    child = aliased(StrategyBet)
    return select(StrategyBet).where(
        StrategyBet.strategy_id == strategy.id, StrategyBet.status == "won",
        StrategyBet.stake_result.is_distinct_from("cashout"),
        StrategyBet.flow_step < strategy.max_slips_per_flow,
        ~select(child.id).where(child.chain_from == StrategyBet.id, child.status != "void").exists())


def _stake_result_overdue():
    """A real slip won by the final scores whose Stake result hasn't appeared within
    strategies.real.stake_result_fallback_days (Stake's settled list shows only its newest bets): it rolls on with
    our own result rather than leaving its chain waiting for ever (code review R13). 0 = always wait for Stake."""
    days = cfg("strategies.real.stake_result_fallback_days")
    if not days:
        return false()
    return StrategyBet.settled_at < datetime.now(UTC) - timedelta(days=days)


def roll_order(strategy: Strategy) -> tuple:
    """The order won slips roll on in: oldest result first. With the strategy on real money its real wins go before
    paper ones: a paper win first in the queue held up every real win behind it, and would have taken the matches
    they need (2026-12-24: paper slip #186 before six real wins)."""
    oldest = (StrategyBet.settled_at, StrategyBet.id)
    return (StrategyBet.mode.in_(REAL_MODES).desc(), *oldest) if strategy.mode in REAL_MODES else oldest


async def chain_waiting(session: AsyncSession, strategy: Strategy) -> StrategyBet | None:
    """The won bet of this strategy whose return rolls on next (roll_order), of those that are ready. A real (Stake) slip is ready only
    once Stake's own result is in, so the next slip stakes what Stake actually paid (bet_results.sync puts
    Stake's payout into its profit), or once that result is overdue (_stake_result_overdue).

    In Paper mode a real slip's winnings never roll on: Paper stops real money, as switching off does. They wait,
    and roll on with real money if the strategy is put back in Approve or Auto (owner's call, 2026-12-11)."""
    ready = (StrategyBet.mode.not_in(REAL_MODES) | StrategyBet.stake_result.is_not(None)
             | _stake_result_overdue())
    if strategy.mode not in REAL_MODES:
        ready = StrategyBet.mode.not_in(REAL_MODES)
    return (await session.execute(_unrolled_wins(strategy).where(ready)
                                  .order_by(*roll_order(strategy)).limit(1))).scalars().first()


async def chain_awaiting_stake(session: AsyncSession, strategy: Strategy) -> StrategyBet | None:
    """A real slip that won by the final scores but whose payout Stake hasn't reported yet (none in Paper mode:
    its winnings don't roll on there, see chain_waiting)."""
    if strategy.mode not in REAL_MODES:
        return None
    return (await session.execute(_unrolled_wins(strategy).where(
        StrategyBet.mode.in_(REAL_MODES), StrategyBet.stake_result.is_(None), ~_stake_result_overdue())
        .order_by(StrategyBet.settled_at, StrategyBet.id).limit(1))).scalars().first()


def slip_mode(strategy: Strategy, funded: StrategyBet | None) -> str:
    """The mode a strategy's next slip is made in. A chain keeps the mode its slips were made in: winnings of a
    real slip roll on with real money and a paper slip's with pretend money; the strategy's own mode applies to new
    chains. In Paper mode chain_waiting never offers a real slip, so nothing real is made then."""
    return funded.mode if funded is not None else strategy.mode


async def ladder_next(session: AsyncSession, strategy: Strategy) -> tuple[float, int]:
    """The compounding ladder's next stake and which step of its flow it is, from this strategy's settled bets
    (a flow is banked after max_slips_per_flow wins in a row)."""
    rows = (await session.execute(
        select(StrategyBet.status, StrategyBet.stake, StrategyBet.profit)
        .where(StrategyBet.strategy_id == strategy.id, StrategyBet.status.in_(["won", "lost", "void"]))
        .order_by(StrategyBet.settled_at, StrategyBet.id))).all()
    return ladder_position(strategy.starting_bet or cfg("strategies.min_stake"), strategy.reinvest_pct,
                           [(st, stake, profit or 0.0) for st, stake, profit in rows], strategy.max_slips_per_flow)


async def ladder_stake(session: AsyncSession, strategy: Strategy) -> float:
    """The compounding ladder's next stake."""
    return (await ladder_next(session, strategy))[0]


async def flows_started_today(session: AsyncSession, strategy: Strategy) -> int:
    """New flows this strategy started today: slips that are the first of their flow. A voided one (never placed)
    doesn't use up a flow (R13), and a win rolling on is never a new flow."""
    return (await session.execute(select(func.count()).select_from(StrategyBet).where(
        StrategyBet.strategy_id == strategy.id, StrategyBet.created_at >= day_start(),
        StrategyBet.status != "void", StrategyBet.flow_step == 1))).scalar_one()


def flows_note(strategy: Strategy, started: int) -> str:
    return (f"{started} of {strategy.max_flows_per_day} flow{'s' if strategy.max_flows_per_day != 1 else ''} "
            f"started today: a new flow starts tomorrow (running flows still roll on their wins)")


# ----------------------------------------------------------------------------- generation

async def gather_candidates(session: AsyncSession, strategy: Strategy, real: bool,
                            trace: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Every priced selection on every upcoming match the strategy may bet on, with the model's chance.

    Matches (and, for singles, markets) the strategy already has a bet on are left out, so it never
    doubles up. Legs of open multis count as used too.

    `trace` (Bet slips page): when given, one row per selection the model has a chance for, saying what
    became of it: already bet, no usable price, or priced with the rules it failed (none = a candidate).
    """
    preds = await upcoming_predictions(session, strategy.model)
    if strategy.leagues:
        preds = [p for p in preds if p["league"] in strategy.leagues]
    used = set((await session.execute(select(StrategyBet.match_id, StrategyBet.market).where(
        StrategyBet.strategy_id == strategy.id))).all())
    open_legs = (await session.execute(select(StrategyBet.legs).where(
        StrategyBet.strategy_id == strategy.id, StrategyBet.status == "open", StrategyBet.market == "multi"))).scalars()
    in_multis = {leg["match_id"] for legs in open_legs for leg in (legs or [])}
    taken = await real_outcomes_elsewhere(session, strategy) if real else {}
    ids = [p["match_id"] for p in preds]
    from backend.evaluation.picks import corrector

    fix = await corrector(session)  # what settled picks taught us about trusting the model's chance
    # Simple setup: every pick is checked by the other models too (each with its own pick correction).
    checks: dict[str, dict[int, dict[tuple[str, str], float | None]]] = {}
    if strategy.pick_by == "chance":
        for name in cfg("strategies.simple.check_models"):
            if name != strategy.model:
                checks[name] = {row["match_id"]: {k: (v, (row.get("p_untempered") or row["p"]).get(k))
                                                  for k, v in row["p"].items() if v is not None}
                                for row in await upcoming_predictions(session, name)}
    rejected: Counter = Counter()
    stake_px = await stake_prices(session, ids, real=real, rejected=rejected)
    market_px = {} if real else await market_prices(session, ids)

    multi = strategy.bet_style == "multi"
    leg_edge, own_floor = leg_value_floor(strategy), own_value_floor(strategy)
    candidates, own_value, priced = [], [], set()

    def note(pred: dict[str, Any], market: str, selection: str, p: float, stage: str, **extra: Any) -> None:
        if trace is not None:
            trace.append({"match_id": pred["match_id"], "league": pred["league"], "market": market,
                          "selection": selection, "p_raw": float(p), "stage": stage, **extra})

    # New leagues stay paper only until the model has shown results there (strategies/new_leagues.py).
    if real:
        from backend.strategies.new_leagues import held_back

        paper_only = await held_back(session, strategy.model)
    else:
        paper_only = {}

    for pred in preds:
        if pred["league"] in paper_only:
            for (market, selection), p in pred["p"].items():
                if p is not None:
                    note(pred, market, selection, p, "paper_league", why=paper_only[pred["league"]])
            continue
        if multi and (pred["match_id"] in in_multis or any(m == pred["match_id"] for m, _ in used)):
            for (market, selection), p in pred["p"].items():
                if p is not None:
                    note(pred, market, selection, p, "used")
            continue
        for (market, selection), p in pred["p"].items():
            if p is None:
                continue
            if (pred["match_id"], market) in used:
                note(pred, market, selection, p, "used")
                continue
            key = (pred["match_id"], market, selection)
            if key in stake_px:
                price, outcome_id, source = *stake_px[key], "stake"
            elif key in market_px:
                price, outcome_id, source = market_px[key], None, "market_avg"
            else:
                note(pred, market, selection, p, "unpriced")
                continue
            if outcome_id is not None and outcome_id in taken:
                note(pred, market, selection, p, "taken", by=taken[outcome_id])
                continue
            priced.add(pred["match_id"])
            p_fit = (pred.get("p_untempered") or pred["p"]).get((market, selection))
            chance = fix(strategy.model, market, pred["league"], float(p), p_fit, selection)
            views = [chance]
            for name, by_match in checks.items():
                other = (by_match.get(pred["match_id"]) or {}).get((market, selection))
                if other is not None:
                    views.append(fix(name, market, pred["league"], *other, selection))
            c = Candidate(pred["match_id"], market, selection, chance, price, source, outcome_id, p_raw=float(p),
                          p_untempered=None if p_fit is None else float(p_fit),
                          models_low=min(views) if checks else None, models_high=max(views) if checks else None,
                          models_n=len(views) if checks else 0)
            # Multis judge value on the whole slip; each leg only has to be fair value or better.
            failed = ineligible_reasons(c, min_edge=leg_edge, min_price=strategy.min_price,
                                        max_price=leg_max_price(strategy, real), markets=strategy.markets,
                                        real_money=real,
                                        min_prob=strategy.min_prob, max_prob=strategy.max_prob)
            if checks and not models_agree(c, real):
                failed.append("agree")
            if not failed:
                candidates.append(c)
            elif own_floor is not None and failed == ["edge"] and c.own_edge >= own_floor:
                own_value.append(c)  # for the last step only (own_value_slip)
            note(pred, market, selection, p, "priced", candidate=c, failed=failed)
    return {"candidates": candidates, "own_value": own_value, "analysed": len(preds), "priced": len(priced),
            "rejected": rejected, "match_ids": ids, "leg_edge": leg_edge}


async def real_outcomes_elsewhere(session: AsyncSession, strategy: Strategy) -> dict[str, list[str]]:
    """Stake outcomes other strategies already have real money on in open slips, when that is
    strategies.real.max_strategies_per_outcome strategies or more: outcome id -> their names. A real slip never
    adds to them, so two strategies can't double the stake on the same outcomes (code review R10)."""
    rows = (await session.execute(select(Strategy.name, StrategyBet.legs).join(
        Strategy, Strategy.id == StrategyBet.strategy_id).where(
        StrategyBet.strategy_id != strategy.id, StrategyBet.status == "open",
        StrategyBet.mode.in_(REAL_MODES)))).all()
    by_outcome: dict[str, set[str]] = {}
    for name, legs in rows:
        for leg in legs or []:
            if leg.get("outcome_id"):
                by_outcome.setdefault(leg["outcome_id"], set()).add(name)
    limit = cfg("strategies.real.max_strategies_per_outcome")
    return {o: sorted(names) for o, names in by_outcome.items() if len(names) >= limit}


SETUP_FIELDS = ("kind", "bet_style", "pick_by", "model", "markets", "leagues", "target_odds", "multi_legs",
                "min_price", "max_price", "min_prob", "max_prob", "min_edge", "leg_min_edge")


def same_setups(strategies: list[Strategy]) -> dict[int, list[str]]:
    """Switched-on strategies whose setup (what they pick, not how much they stake) is identical: strategy id ->
    the names of the others. They would build the same slips (code review R10)."""
    groups: dict[tuple, list[Strategy]] = {}
    for s in strategies:
        if s.enabled and not s.archived:
            key = tuple(tuple(v) if isinstance(v := getattr(s, f), list) else v for f in SETUP_FIELDS)
            groups.setdefault(key, []).append(s)
    return {s.id: [o.name for o in group if o.id != s.id] for group in groups.values() if len(group) > 1
            for s in group}


def leg_value_floor(strategy: Strategy) -> float:
    """The least value (corrected chance x price - 1) each leg or single must have.

    Simple setup: strategies.simple.min_leg_value (owner, 2026-12-19: every leg must be value by the corrected chance;
    among those legs the best chance still decides, choose_multi). -1 = no value rule (2026-12-04 to 2026-12-19: the
    likeliest legs were expected to lose 11-19% each by the app's own corrected chances). Value strategies: each leg
    its own leg value if set, else the global minimum; a single its strategy's minimum."""
    if strategy.pick_by == "chance":
        return float(cfg("strategies.simple.min_leg_value"))
    if strategy.bet_style == "multi":
        return strategy.leg_min_edge if strategy.leg_min_edge is not None else cfg("strategies.multi.min_leg_edge")
    return strategy.min_edge


def leg_max_price(strategy: Strategy, real: bool) -> float:
    """Highest odds per match. Paper slips in the simple setup may go up to strategies.simple.paper_max_price (owner,
    2026-12-19: today's only value legs were draws at 3.3-5.2, above the 3.0 limit); real slips keep the strategy's
    own limit."""
    if real or strategy.pick_by != "chance":
        return strategy.max_price
    return max(strategy.max_price, cfg("strategies.simple.paper_max_price"))


def has_value_rule(strategy: Strategy) -> bool:
    """False only for a simple setup with the value rule switched off (min_leg_value -1: chance x price - 1 is never
    below -1, so every pick passes)."""
    return strategy.pick_by != "chance" or leg_value_floor(strategy) > -1


def own_value_floor(strategy: Strategy) -> float | None:
    """The least value by the model's OWN chance (before the pick correction) each pick needs in the last step of the
    simple setup, when no slip fits with value after the correction (own_value_slip); None = no such step
    (strategies.simple.own_value_step off, no value rule at all, or a value strategy)."""
    simple = cfg("strategies.simple")
    if strategy.pick_by != "chance" or not has_value_rule(strategy) or not simple["own_value_step"]:
        return None
    return float(simple["min_leg_own_value"])


def fewest_legs(strategy: Strategy) -> int:
    """The fewest matches a slip of the simple setup may have: strategies.simple.min_legs, or exactly the strategy's
    number of matches with strategies.simple.fewer_matches off."""
    simple = cfg("strategies.simple")
    most = strategy.multi_legs or simple["max_legs"]
    return min(simple["min_legs"], most) if simple["fewer_matches"] or not strategy.multi_legs else most


def max_disagreement(real: bool) -> float:
    """How far below the strategy's model another model's chance may be: strategies.simple.real_max_disagreement for
    real slips, paper_max_disagreement for paper ones (1 = never a reason to drop a pick)."""
    return float(cfg("strategies.simple.real_max_disagreement" if real else "strategies.simple.paper_max_disagreement"))


def models_agree(c: Candidate, real: bool = True) -> bool:
    """Simple setup: enough check models have this pick and none is further below the strategy's model than allowed."""
    return (c.models_n >= cfg("strategies.simple.min_models") and c.models_low is not None
            and c.p - c.models_low <= max_disagreement(real))


def target_window(strategy: Strategy) -> list[float] | None:
    """The total odds a multi with a target may land on: ±tolerance, or (simple setup) anything up to the target."""
    if strategy.bet_style != "multi" or not strategy.target_odds:
        return None
    if strategy.pick_by == "chance":
        return [1.0, round(strategy.target_odds, 2)]
    tol = cfg("strategies.multi.target_tolerance")
    return [round(strategy.target_odds * (1 - tol), 2), round(strategy.target_odds * (1 + tol), 2)]


def choose_multi(strategy: Strategy, candidates: list[Candidate]):
    """The slip this strategy would bet: near the target odds if one is set, else a fixed leg count.
    Simple setup (pick_by "chance"): the owner sets a number of matches AND total odds at most (2026-12-09): the
    likeliest slip of that many matches at or under the odds, or of as many as fit down to fewest_legs (2026-12-25:
    three matches with value rarely fit together, two do twice as often). No odds set: the N likeliest picks."""
    if strategy.pick_by == "chance":
        if strategy.target_odds:
            return best_chance_multi(candidates, strategy.target_odds, min_legs=fewest_legs(strategy),
                                     max_legs=strategy.multi_legs or cfg("strategies.simple.max_legs"),
                                     price_step=cfg("strategies.multi.price_step"),
                                     prefer_more=bool(strategy.multi_legs))
        return likeliest_multi(candidates, strategy.multi_legs, fewest_legs(strategy))
    if strategy.target_odds:
        return build_target_multi(
            candidates, strategy.target_odds, tolerance=cfg("strategies.multi.target_tolerance"),
            min_legs=cfg("strategies.multi.min_legs"), max_legs=cfg("strategies.multi.max_legs"),
            price_step=cfg("strategies.multi.price_step"), min_edge=strategy.min_edge)
    return build_multi(best_per_market(candidates), strategy.multi_legs, min_edge=strategy.min_edge)


def own_value_slip(strategy: Strategy, candidates: list[Candidate]):
    """The simple setup's last step, when no slip fits with value after the pick correction (owner, 2026-12-25: the
    strategies must bet again): the likeliest slip of the FEWEST matches, each with value by the model's own chance.
    The correction is fitted on picks with exactly that value, so the chance shown for them is an honest one. On past
    seasons a third match only made these slips lose more (README, "Bets on most match days again")."""
    legs = fewest_legs(strategy)
    if strategy.target_odds:
        return best_chance_multi(candidates, strategy.target_odds, min_legs=legs, max_legs=legs,
                                 price_step=cfg("strategies.multi.price_step"))
    return likeliest_multi(candidates, legs)


def _value_text(strategy: Strategy, own: bool) -> str:
    """The value rule in the words of a no-bet reason; `own`: the last step was tried too."""
    if not has_value_rule(strategy):
        return ""
    if own:
        return f" with {own_value_floor(strategy):.0%}+ value by the model's own chance"
    return f" with {leg_value_floor(strategy):.0%}+ value on every leg"


def _short_of_a_slip(strategy: Strategy, candidates: list[Candidate], value: str) -> str | None:
    """The simple setup's real reason there is no slip, from the picks that passed every rule: too few matches, or
    odds too long together (owner's question, 2026-12-24: every strategy ended at 0 and the note didn't say why)."""
    lowest: dict[int, float] = {}  # one pick per match: each match's shortest passing odds
    for c in candidates:
        lowest[c.match_id] = min(c.price, lowest.get(c.match_id, c.price))
    need, have = fewest_legs(strategy), len(lowest)
    needs = f"{need}" if need == strategy.multi_legs else f"at least {need}"
    if not have:
        return f"no match has a pick that passes every rule{value}; a slip needs {needs}"
    if have < need:
        matches = "match has" if have == 1 else "matches have"
        return f"only {have} {matches} a pick that passes every rule{value}; a slip needs {needs}"
    total = math.prod(sorted(lowest.values())[:need])
    if strategy.target_odds and total > strategy.target_odds:
        return (f"{have} matches have a pick that passes every rule{value}, but the shortest {need} together are "
                f"{total:.1f} total odds and this strategy allows at most {strategy.target_odds:g}")
    return None


def _no_multi_note(strategy: Strategy, candidates: list[Candidate] | None = None, own: bool = False) -> str:
    if strategy.pick_by == "chance":
        value, need = _value_text(strategy, own), fewest_legs(strategy)
        if candidates is not None and (why := _short_of_a_slip(strategy, candidates, value)):
            return why
        if strategy.target_odds:
            matches = f"{need} matches" if need == strategy.multi_legs else f"{need} or more matches"
            return (f"no slip of {matches}{value} stays at or under {strategy.target_odds:g} total odds "
                    f"from the matches left to bet")
        return f"fewer than {need} matches{value} left to bet"
    if strategy.target_odds:
        tol = cfg("strategies.multi.target_tolerance")
        return (f"no slip between {strategy.target_odds * (1 - tol):.2f} and {strategy.target_odds * (1 + tol):.2f} "
                f"odds with {strategy.min_edge:.0%}+ value yet")
    legs = f" (each leg {strategy.leg_min_edge:.0%}+ value)" if strategy.leg_min_edge else ""
    return f"no {strategy.multi_legs}-leg combination with {strategy.min_edge:.0%} value{legs}"


async def _waiting_note(session: AsyncSession, strategy: Strategy) -> str:
    """Why a ladder isn't betting: which bet it waits for and when that bet's last match kicks off."""
    bet = (await session.execute(select(StrategyBet).where(
        StrategyBet.strategy_id == strategy.id, StrategyBet.status == "open").order_by(StrategyBet.id))).scalars().first()
    if bet is None:
        return "waiting for the last bet's result (the ladder bets one step at a time)"
    ids = [leg["match_id"] for leg in bet.legs or []] or [bet.match_id]
    matches = (await session.execute(select(Match).where(Match.id.in_(ids)))).scalars().all()
    times = [m.kickoff_at or datetime.combine(m.match_date, datetime.min.time(), tzinfo=UTC) for m in matches]
    when = f", last match {max(times):%a %d %b}" if times else ""
    return f"waiting for bet #{bet.id} to finish{when} (the ladder bets one step at a time)"


async def plan(session: AsyncSession, strategy: Strategy,
               trace: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """What the strategy would bet right now (nothing is saved): singles or one multi slip, with stakes
    sized from the current pot, so compounding applies to multis exactly as to singles.

    With `trace` (Bet slips page) every selection's fate is recorded (gather_candidates), and the result
    also carries `gathered`, the `pool` the bets were chosen from and the picks the very-sure rule removed.

    `own_floor`: set when no slip fitted with value after the pick correction, so picks with at least this value by
    the model's own chance counted too (own_value_slip)."""
    # A won slip waiting to roll on funds the next slip (in that slip's own mode), else a new chain starts.
    funded = await chain_waiting(session, strategy) if strategy.kind == "chain" else None
    mode = slip_mode(strategy, funded)
    real = mode in REAL_MODES
    limits = Limits.from_env()
    bank = await strategy_bankroll(session, strategy, real=real)  # the slip's own pot: real or paper (R11)
    flows_today = await flows_started_today(session, strategy)
    gathered = (await gather_candidates(session, strategy, real) if trace is None
                else await gather_candidates(session, strategy, real, trace=trace))
    candidates = gathered["candidates"]
    cap = (min(strategy.max_stake, limits.max_bet) if real and limits.max_bet is not None  # no .env limit: none
           else strategy.max_stake)
    out: dict[str, Any] = {"real": real, "mode": mode, "available": bank.available, "analysed": gathered["analysed"],
                           "priced": gathered["priced"], "candidates": len(candidates), "bets": [], "notes": [],
                           "skipped": None, "why": None, "own_floor": None}

    def no_bet(why: str) -> dict[str, Any]:
        """Nothing is bet, and `why` is the reason; `notes` also carries side remarks (a win rolling on in its own
        mode, a payout still to come), which must never be shown as the reason."""
        out["why"] = why
        out["notes"].append(why)
        return out

    from backend.execution.bettable import describe

    # Side information, not the reason for (not) betting: shown after the reason.
    out["skipped"] = describe(gathered["rejected"]) if real else None
    reading = await wallet_reading(session)
    if trace is not None:
        out["gathered"] = gathered
    if real:  # never more than is actually in the Stake wallet, and never without knowing what that is
        if not reading["fresh"]:
            return no_bet(wallet_problem(reading))
        cap = min(cap, reading["available"])
        out["wallet"] = reading["available"]
    sure = await sure_rule(session, reading)  # big wallet: only selections the models are very sure of
    if sure is not None:
        out["sure_mode"] = sure
        if sure["blocked"]:
            return no_bet(sure["blocked"])
        before = candidates
        candidates = very_sure(candidates, sure["min_chance"], sure["min_edge"])
        out["candidates"] = len(candidates)
        if trace is not None:
            out["not_sure"] = [c for c in before if c not in candidates]
    if trace is not None:
        out["pool"] = candidates
    out["flow_step"] = 1  # which slip of its flow the next one is
    if funded is not None:
        out["chain_from"] = funded.id
        out["flow_step"] = funded.flow_step + 1
        out["chain_stake"] = chain_next_stake(funded.stake, funded.profit or 0.0, strategy.reinvest_pct)
        out["roll"] = {"from": funded.id, "returned": round(funded.stake + (funded.profit or 0.0), 2),
                       "reinvest_pct": strategy.reinvest_pct, "due": out["chain_stake"]}
        if funded.mode in REAL_MODES and funded.stake_result is None:
            out["notes"].append(f"slip #{funded.id} rolls on by our own result: Stake never reported its payout "
                                f"within {cfg('strategies.real.stake_result_fallback_days')} days")
        if mode != strategy.mode:
            out["notes"].append(f"rolls on slip #{funded.id}'s winnings in that slip's own mode ({mode}: "
                                f"{'real money on Stake' if real else 'pretend money'}), not the strategy's "
                                f"current {strategy.mode} mode")
    elif strategy.kind == "chain":
        awaiting = await chain_awaiting_stake(session, strategy)
        if awaiting is not None:
            out["notes"].append(f"real slip #{awaiting.id} won: its winnings roll on once Stake reports the payout")
    ladder = strategy.kind == "compound"
    if ladder:
        if bank.open_stakes > 0:
            return no_bet(await _waiting_note(session, strategy))
        wanted, out["flow_step"] = await ladder_next(session, strategy)
        out["ladder_stake"] = wanted

    def size(p: float, price: float, available: float) -> float:
        if strategy.kind in ("fixed", "chain"):  # the same stake every time, or a won slip's return rolling on
            wanted_fixed = out.get("chain_stake") or strategy.starting_bet or cfg("strategies.min_stake")
            stake = round_down(min(wanted_fixed, cap, available), cfg("strategies.stake_increment"))
            if stake < wanted_fixed:
                out["notes"].append(f"stake ₹{wanted_fixed:g} trimmed to ₹{stake:g} "
                                    f"({'the Stake wallet, max stake or a per-bet limit in .env' if real else 'max stake or pot'})")
            return stake if stake >= cfg("strategies.min_stake") else 0.0
        if not ladder:
            return stake_size(strategy.kind, available, p, price, stake_pct=strategy.stake_pct,
                              kelly_fraction=strategy.kelly_fraction, max_stake=cap)
        stake = round_down(min(wanted, cap, available), cfg("strategies.stake_increment"))
        if stake < wanted:
            out["notes"].append(f"ladder stake ₹{wanted:g} trimmed to ₹{stake:g} "
                                f"({'the Stake wallet, max stake or a per-bet limit in .env' if real else 'max stake or pot'})")
        return stake if stake >= cfg("strategies.min_stake") else 0.0
    new_flow = out["flow_step"] == 1
    if strategy.bet_style == "multi":
        if new_flow and flows_today >= strategy.max_flows_per_day:
            return no_bet(flows_note(strategy, flows_today))
        multi = await asyncio.to_thread(choose_multi, strategy, candidates)
        # The last step; never in only-very-sure mode, which asks for value after the correction.
        if multi is None and sure is None and (own_floor := own_value_floor(strategy)) is not None:
            candidates = [*candidates, *gathered.get("own_value", [])]
            out["own_floor"], out["candidates"] = own_floor, len(candidates)
            if trace is not None:
                out["pool"] = candidates
            multi = await asyncio.to_thread(own_value_slip, strategy, candidates)
            if multi is not None:
                out["notes"].append("no slip had value after the pick correction, so this one has value by the "
                                    "model's own chance")
        if multi is None:
            return no_bet(_no_multi_note(strategy, candidates, own=out["own_floor"] is not None))
        if sure is not None and not very_sure([multi], sure["min_chance"], sure["min_edge"]):
            return no_bet(f"best slip has a {multi.p:.0%} chance and {multi.edge:.0%} value: "
                          f"not sure enough for only-very-sure mode")
        stake = size(multi.p, multi.price, bank.available)
        if stake <= 0:
            return no_bet("stake below the minimum")
        out["bets"].append({"multi": multi, "stake": stake})
        return out
    available = bank.available
    singles = best_per_market(candidates)
    if strategy.pick_by == "chance":  # simple setup: the likeliest picks first
        singles = sorted(singles, key=lambda c: c.p, reverse=True)
    for c in singles:
        # Every single is a new flow of its own, except the one bet that rolls on a waiting win or ladder step.
        if new_flow and flows_today + len(out["bets"]) >= strategy.max_flows_per_day:
            used_up = flows_note(strategy, flows_today + len(out["bets"]))
            if not out["bets"]:
                return no_bet(used_up)
            out["notes"].append(used_up)
            break
        stake = size(c.p, c.price, available)
        if stake <= 0:
            continue
        out["bets"].append({"single": c, "stake": stake})
        available -= stake
        if ladder or not new_flow:  # a ladder bets one step at a time; a flow rolls one win onto one slip
            break
    return out


def _leg_json(c: Candidate) -> dict[str, Any]:
    """models_low: the least sure check model's chance, so the Performance report can tell whether picks a model
    disputed do worse than the ones they all agreed on (strategies.simple.max_disagreement)."""
    return {"match_id": c.match_id, "market": c.market, "selection": c.selection, "p": round(c.p, 4),
            "p_raw": round(c.p if c.p_raw is None else c.p_raw, 4),
            "p_untempered": None if c.p_untempered is None else round(c.p_untempered, 4),
            "models_low": None if c.models_low is None else round(c.models_low, 4),
            "price": c.price, "outcome_id": c.outcome_id, "price_source": c.price_source}


async def generate(session: AsyncSession, strategy: Strategy) -> dict[str, Any]:
    if strategy.archived or not strategy.enabled or strategy.paused_reason:
        return {"created": 0, "skipped": "disabled" if not strategy.enabled or strategy.archived else "paused"}
    planned = await plan(session, strategy)
    real, notes, created, why = planned["real"], list(planned["notes"]), 0, planned["why"]
    mode = planned["mode"]  # a chain keeps its own mode (slip_mode)
    if not planned["bets"] and not notes and not planned["candidates"]:
        why = "no selection passed its filters (value, price and chance limits)"
        notes.append(why)
    sure = planned.get("sure_mode")
    if sure and not sure["blocked"]:
        notes.insert(0, sure_note(sure))
    decisions: list[dict[str, Any]] = []  # what it chose and what became of it (Autopilot page)
    for item in planned["bets"]:
        stake = item["stake"]
        if "multi" in item:
            multi = item["multi"]
            legs = [_leg_json(c) for c in multi.legs]
            bet = StrategyBet(strategy_id=strategy.id, match_id=multi.legs[0].match_id, market="multi",
                              selection=f"{len(legs)} legs", mode=mode, p_model=multi.p, price=multi.price,
                              price_source="stake" if all(c.price_source == "stake" for c in multi.legs) else "mixed",
                              edge=round(multi.edge, 4), stake=stake, legs=legs, chain_from=planned.get("chain_from"),
                              flow_step=planned["flow_step"], roll=planned.get("roll"))
            outcome_ids, first = [c.outcome_id for c in multi.legs], multi.legs[0].match_id
        else:
            c = item["single"]
            bet = StrategyBet(strategy_id=strategy.id, match_id=c.match_id, market=c.market, selection=c.selection,
                              mode=mode, p_model=c.p, price=c.price, price_source=c.price_source,
                              edge=round(c.edge, 4), stake=stake, legs=[_leg_json(c)],
                              chain_from=planned.get("chain_from"), roll=planned.get("roll"),
                              flow_step=planned["flow_step"])  # one bet only when it rolls on a win
            outcome_ids, first = [c.outcome_id], c.match_id
        chosen = item["multi"] if "multi" in item else item["single"]
        decision = {"type": "multi" if "multi" in item else "single",
                    "legs": [_leg_json(c) for c in (chosen.legs if "multi" in item else [chosen])],
                    "price": round(chosen.price, 3), "p": round(chosen.p, 4), "edge": round(chosen.edge, 4),
                    "stake": stake, "mode": mode, "chain_from": planned.get("chain_from"),
                    "flow_step": planned["flow_step"], "order_id": None,
                    "result": "paper bet recorded"}
        decisions.append(decision)
        if real:
            outcomes = [(await session.execute(select(StakeOutcome).where(
                StakeOutcome.outcome_id == o))).scalar_one() for o in outcome_ids]
            try:
                order = await create_stake_order(session, outcomes if len(outcomes) > 1 else outcomes[0], stake,
                                                 source=f"strategy:{strategy.name}",
                                                 auto_approve=mode == "auto", match_id=first)
            except GuardrailError as exc:
                why = str(exc)
                notes.append(why)
                decision["result"] = f"blocked: {exc}"
                continue
            bet.stake_order_id = order.id
            decision["order_id"] = order.id
            # the order decides, not the mode: a bet above the approval limit waits for a click in Auto mode too
            decision["result"] = ("waiting for your approval on the Approvals page"
                                  if order.status == "pending_approval" else "sent to the Stake helper queue")
        session.add(bet)
        created += 1
    await session.flush()
    return {"created": created, "candidates": planned["candidates"], "analysed": planned["analysed"],
            "priced": planned["priced"], "notes": notes, "why": None if created else why,
            "skipped_prices": planned["skipped"], "decisions": decisions, "sure_mode": bool(sure)}


async def apply_drawdown_stop(session: AsyncSession, strategy: Strategy) -> bool:
    """Pause the strategy when the pot of its current mode (real or paper, R11) fell drawdown_stop_pct from its
    peak since the last Resume."""
    bank = await strategy_bankroll(session, strategy)
    if not strategy.paused_reason and bank.drawdown_pct >= strategy.drawdown_stop_pct:
        pot = "real-money pot" if strategy.mode in REAL_MODES else "paper pot"
        strategy.paused_reason = (f"Paused automatically: {pot} fell {bank.drawdown_pct:.0f}% from its peak "
                                  f"(stop at {strategy.drawdown_stop_pct:.0f}%)")
        return True
    return False


async def fresh_correction(session: AsyncSession) -> tuple[dict[str, Any], str | None]:
    """Refit the pick correction before any strategy bets, if something it rests on changed (picks.refresh). A training run
    replaces the model's chances and its back-test; the forward step, which also refits, comes after the strategies, so
    the first cycle after a training run used to bet on the new chances with the old correction (seen 2026-12-19).
    Returns what it did, and why no strategy may bet now: only when that refit failed."""
    from backend.evaluation import picks

    try:
        async with session.begin_nested():  # a failure here never undoes the bets just settled
            return await picks.refresh(session), None
    except Exception as exc:
        problem = f"{type(exc).__name__}: {exc}"
        log.exception("refitting the pick correction failed: %s", problem, extra={"component": "strategies"})
        hold = ("the pick correction still belongs to the previous training run and refitting it failed "
                f"({problem}); the next cycle tries again") if await picks.outdated(session) else None
        return {"picks": "failed", "error": problem}, hold


async def run_cycle(session: AsyncSession, trigger: str = "automation") -> dict[str, Any]:
    """One cycle, committed before the lock is released: the next cycle or "Run cycle now" always sees this one's
    bets, never the state from before them (code review R13)."""
    async with cycle_lock(session):
        report = await _run_cycle(session)
        from backend.autopilot import record

        await record(session, report, trigger)
        await session.commit()
        return report


async def _run_cycle(session: AsyncSession) -> dict[str, Any]:
    from backend.bet_results import sync

    await ensure_simple_setup(session)
    settled = await settle(session)
    legs = await sync(session)  # every leg's result, and Stake's own result for real slips
    correction, hold = await fresh_correction(session)
    strategies = (await session.execute(
        select(Strategy).where(Strategy.archived.is_(False)).order_by(Strategy.id))).scalars().all()
    report: dict[str, Any] = {"settled": settled, "legs": legs, "correction": correction, "strategies": {}}
    twins = same_setups(list(strategies))
    for strategy in strategies:
        # Each strategy in its own savepoint: one that raises (a model that fails to predict, a bad setting) is
        # rolled back and recorded on its own, and every other strategy still runs (code review L1).
        name, info = strategy.name, dict(id=strategy.id, mode=strategy.mode, enabled=strategy.enabled,
                                         bet_style=strategy.bet_style, model=strategy.model)
        try:
            async with session.begin_nested():
                paused_now = await apply_drawdown_stop(session, strategy)
                held = hold and strategy.enabled and not strategy.paused_reason
                result = ({"created": 0, "notes": [hold], "why": hold} if held
                          else await generate(session, strategy))
        except Exception as exc:
            log.exception("strategy %s failed: %s: %s", name, type(exc).__name__, exc,
                          extra={"component": "strategies", "context": {"strategy_id": info["id"]}})
            report["strategies"][name] = {**info, "created": 0, "error": f"{type(exc).__name__}: {exc}"}
            continue
        result.update(info)
        if strategy.id in twins:
            result.setdefault("notes", []).append(
                f"same setup as {', '.join(twins[strategy.id])}: they build the same slips (real money never goes on "
                "the same outcome twice, but paper results will repeat)")
        if paused_now:
            result["paused"] = strategy.paused_reason
        report["strategies"][name] = result
    await sync(session)  # rows for the bets just made
    await session.flush()
    return report



