"""Strategies: settings (including reinvest % and mode), bankrolls, the bet ledger, automation status."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import aliased

from backend.core.leagues import LEAGUES_BY_CODE
from backend.core.settings import cfg
from backend.database.engine import AsyncSessionFactory
from backend.database.models import (
    AppSetting,
    Match,
    ModelRun,
    StakeOrder,
    Strategy,
    StrategyBet,
    Team,
)
from backend.execution.guardrails import Limits
from backend.strategies.core import MARKETS, chain_next_stake, ladder_simulation, ladder_table
from backend.strategies.engine import (
    ensure_simple_setup,
    ladder_stake,
    plan,
    run_cycle,
    stake_wallet,
    strategy_bankroll,
    sure_note,
    target_window,
)

router = APIRouter(prefix="/api/strategies")


def _json(s: Strategy) -> dict[str, Any]:
    return {c: getattr(s, c) for c in (
        "id", "name", "kind", "mode", "enabled", "paused_reason", "model", "bankroll_start", "reinvest_pct",
        "stake_pct", "kelly_fraction", "max_stake", "min_edge", "min_price", "max_price", "min_prob", "max_prob",
        "bet_style", "multi_legs", "target_odds", "leg_min_edge", "markets", "leagues",
        "max_slips_per_flow", "max_flows_per_day", "drawdown_stop_pct", "starting_bet", "pick_by", "archived", "created_at")}


def _flow_defaults() -> dict[str, int]:
    """Slips per flow and flows per day of a new strategy ([strategies.flows])."""
    flows = cfg("strategies.flows")
    return {"max_slips_per_flow": flows["default_slips_per_flow"], "max_flows_per_day": flows["default_flows_per_day"]}


STARTERS_MADE = "strategy_starters_made"  # app setting: starter name in settings -> the id of the strategy made from it


async def _ensure_defaults(session) -> None:
    """Make each starter strategy in settings once (all off, paper mode), and remember its id: renaming, archiving or
    deleting it never brings it back (code review R13). A starter added to the settings later is made once too."""
    row = await session.get(AppSetting, STARTERS_MADE)
    made: dict[str, int | None] = dict(row.value) if row is not None and isinstance(row.value, dict) else {}
    by_name = {name: id_ for id_, name in (await session.execute(select(Strategy.id, Strategy.name))).all()}
    if row is None and by_name:
        # Before starters were remembered: every starter that exists by name, or ever existed (there are strategies),
        # counts as made.
        made = {d["name"]: by_name.get(d["name"]) for d in cfg("strategies.starters")}
    missing = [dict(d) for d in cfg("strategies.starters") if d["name"] not in made]
    for d in missing:
        d.setdefault("model", cfg("strategies.default_model"))
        if d["name"] in by_name:  # a strategy of that name already exists (made by hand): that is the starter
            made[d["name"]] = by_name[d["name"]]
            continue
        strategy = Strategy(**{"mode": "paper", "enabled": False, "markets": ["1x2", "ou25", "btts"], "leagues": [],
                               **_flow_defaults(), **cfg("strategies.starter_defaults"), **d})
        session.add(strategy)
        await session.flush()
        made[d["name"]] = strategy.id
    changed = row is None or missing
    if row is None:
        session.add(AppSetting(key=STARTERS_MADE, value=made))
    elif missing:
        row.value = made
    if await ensure_simple_setup(session) or changed:
        await session.commit()


async def ensure_starters() -> None:
    """At API start-up: the starter strategies and the simple setup (never on a GET: code review S5)."""
    async with AsyncSessionFactory() as session:
        await _ensure_defaults(session)


@router.get("")
async def list_strategies(include_archived: bool = False) -> list[dict[str, Any]]:
    from backend.autopilot import latest

    async with AsyncSessionFactory() as session:  # read only: starters are made at start-up (ensure_starters, S5)
        checks = await latest(session)
        query = select(Strategy).order_by(Strategy.id)
        if not include_archived:
            query = query.where(Strategy.archived.is_(False))
        strategies = (await session.execute(query)).scalars().all()
        out = []
        for s in strategies:
            bank = await strategy_bankroll(session, s)
            counts = dict((await session.execute(select(StrategyBet.status, func.count()).where(
                StrategyBet.strategy_id == s.id).group_by(StrategyBet.status))).all())
            tracked = await tracker(session, s)
            staked = tracked["staked"]  # of the same money as the pot, so the ROI never mixes real and paper
            ladder = await ladder_stake(session, s) if s.kind == "compound" else None
            out.append({**_json(s), "next_ladder_stake": ladder, "tracker": tracked,
                        "last_check": checks.get(s.id), "bankroll": {
                "pot": bank.pot, "available": bank.available, "banked": bank.banked, "open_stakes": bank.open_stakes,
                "profit": bank.profit, "drawdown_pct": round(bank.drawdown_pct, 1), "peak": bank.peak_pot,
                "pot_mode": tracked["money"],
                "roi": round(bank.profit / staked, 4) if staked else None,
            }, "bets": counts})
        return out


def slip_tally(placed: list[Any], s: Strategy) -> dict[str, Any]:
    """Money in and out, slips by result and flows of one kind of money. A real slip counts what Stake paid (its
    profit is set from Stake's payout, bet_results.sync), so a cash-out or a void leg is in the figures too."""
    settled = [r for r in placed if r.status in ("won", "lost")]
    staked = sum(r.stake for r in settled)
    returned = sum(r.stake + r.profit if r.profit is not None else r.stake * (r.status == "won") for r in settled)
    open_bets = [r for r in placed if r.status == "open"]
    rolled_on = {r.chain_from for r in placed if r.chain_from is not None}
    # A slip you cashed out on Stake ended its flow: it never rolls on (engine._unrolled_wins).
    ends = [r for r in placed if r.status == "won" and r.id not in rolled_on and r.stake_result != "cashout"]
    waiting = [r for r in ends if r.flow_step < s.max_slips_per_flow]
    return {"slips": len(placed), "open": len(open_bets), "won": sum(r.status == "won" for r in placed),
            "lost": sum(r.status == "lost" for r in placed), "staked": round(staked, 2),
            "returned": round(returned, 2), "profit": round(returned - staked, 2),
            "in_play": round(sum(r.stake for r in open_bets), 2),
            "in_play_returns": round(sum(r.stake * r.price for r in open_bets), 2),
            "waiting_to_roll": len(waiting),
            "waiting_amount": round(sum(chain_next_stake(r.stake, r.profit or 0.0, s.reinvest_pct) for r in waiting), 2),
            "flows_banked": len(ends) - len(waiting),
            "longest_chain": max((r.flow_step for r in placed), default=0)}


async def tracker(session, s: Strategy) -> dict[str, Any]:
    """The testing tracker on the strategy card, for the money the strategy uses now (real in Approve or Auto, else
    paper). The slips it made in the other kind of money are counted apart (`other`), never added in: a Compounder
    on Auto showed 69 slips and ₹117 staked when 29 slips and ₹47 were real (2026-12-24)."""
    from backend.strategies.engine import REAL_MODES, flows_started_today

    rows = (await session.execute(select(StrategyBet.id, StrategyBet.status, StrategyBet.stake, StrategyBet.profit,
                                         StrategyBet.chain_from, StrategyBet.price, StrategyBet.created_at,
                                         StrategyBet.flow_step, StrategyBet.mode, StrategyBet.stake_result)
                                  .where(StrategyBet.strategy_id == s.id, StrategyBet.status != "void")
                                  .order_by(StrategyBet.id))).all()
    real = s.mode in REAL_MODES
    mine = [r for r in rows if (r.mode in REAL_MODES) == real]
    rest = [r for r in rows if (r.mode in REAL_MODES) != real]
    return {**slip_tally(mine, s), "money": "real" if real else "paper",
            "other": slip_tally(rest, s) if rest else None,
            "flows_today": await flows_started_today(session, s),
            "last_slip_at": rows[-1].created_at.isoformat() if rows else None,
            "recent": [{"id": r.id, "status": r.status, "stake": r.stake, "price": r.price, "step": r.flow_step,
                        "at": r.created_at.isoformat()} for r in mine[-cfg("strategies.simple.tracker_recent"):]][::-1]}


class StrategyFields(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=80)
    model: str | None = Field(None, min_length=1, max_length=32)  # which model's chances it bets with
    kind: Literal["flat", "kelly", "compound", "fixed", "chain"] | None = None  # how stakes are sized (also for multis)
    starting_bet: float | None = Field(None, ge=1)  # compound ladder: first stake; fixed: every stake
    pick_by: Literal["value", "chance"] | None = None  # chance = the simple setup (best chance for the odds)
    archived: bool | None = None
    bet_style: Literal["singles", "multi"] | None = None
    mode: Literal["paper", "approve", "auto"] | None = None
    enabled: bool | None = None
    bankroll_start: float | None = Field(None, gt=0)
    reinvest_pct: float | None = Field(None, ge=0, le=100)
    stake_pct: float | None = Field(None, gt=0, le=20)
    kelly_fraction: float | None = Field(None, gt=0, le=1)
    max_stake: float | None = Field(None, ge=1)
    min_edge: float | None = Field(None, ge=0, le=1)
    min_price: float | None = Field(None, gt=1)
    max_price: float | None = Field(None, gt=1)
    min_prob: float | None = Field(None, ge=0, le=1)
    max_prob: float | None = Field(None, ge=0, le=1)
    multi_legs: int | None = Field(None, ge=2)  # at most strategies.simple.max_legs (checked below)
    target_odds: float | None = Field(None, ge=0)  # multi: total odds to aim for; 0 = no target (fixed legs)
    leg_min_edge: float | None = Field(None, ge=0, le=1)  # multi: value each leg needs on its own
    markets: list[str] | None = None
    leagues: list[str] | None = None
    max_slips_per_flow: int | None = Field(None, ge=1)  # at most strategies.flows.max_slips_per_flow (checked below)
    max_flows_per_day: int | None = Field(None, ge=1)  # at most strategies.flows.max_flows_per_day
    drawdown_stop_pct: float | None = Field(None, gt=0, le=100)
    resume: bool | None = None  # clear an automatic drawdown pause
    confirm_real_money: bool = False  # required when switching to approve/auto


def _validate(fields: StrategyFields, current_mode: str | None) -> dict[str, Any]:
    values = fields.model_dump(exclude_none=True, exclude={"resume", "confirm_real_money"})
    if fields.markets is not None and (not fields.markets or set(fields.markets) - set(MARKETS)):
        raise HTTPException(400, f"Markets must be among {', '.join(MARKETS)}")
    if fields.target_odds:
        low, high = cfg("strategies.multi.target_odds_min"), cfg("strategies.multi.target_odds_max")
        if not low <= fields.target_odds <= high:
            raise HTTPException(400, f"Target odds must be between {low} and {high}")
    if fields.target_odds == 0:
        values["target_odds"] = None
    if fields.multi_legs and fields.multi_legs > cfg("strategies.simple.max_legs"):
        raise HTTPException(400, f"At most {cfg('strategies.simple.max_legs')} matches per slip")
    flows = cfg("strategies.flows")
    if fields.max_slips_per_flow and fields.max_slips_per_flow > flows["max_slips_per_flow"]:
        raise HTTPException(400, f"At most {flows['max_slips_per_flow']} slips per flow")
    if fields.max_flows_per_day and fields.max_flows_per_day > flows["max_flows_per_day"]:
        raise HTTPException(400, f"At most {flows['max_flows_per_day']} flows per day")
    if fields.leagues is not None and set(fields.leagues) - set(LEAGUES_BY_CODE):
        raise HTTPException(400, "Unknown league code")
    if fields.mode in ("approve", "auto") and fields.mode != current_mode and not fields.confirm_real_money:
        raise HTTPException(400, "Switching to approve or auto mode uses real money: confirm_real_money is required")
    return values


async def _check_model(session, model: str | None) -> None:
    """A strategy can only bet with a model that makes live predictions."""
    if model is None:
        return
    live = set((await session.execute(select(ModelRun.model).where(ModelRun.kind == "live"))).scalars())
    if model not in live:
        raise HTTPException(400, f"Model must be one that predicts upcoming matches: {', '.join(sorted(live))}")


@router.post("")
async def create_strategy(fields: StrategyFields) -> dict[str, Any]:
    values = _validate(fields, None)
    if not values.get("name") or not values.get("kind") or not values.get("bankroll_start"):
        raise HTTPException(400, "name, kind and bankroll_start are required")
    async with AsyncSessionFactory() as session:
        await _check_model(session, fields.model)
        values.setdefault("model", cfg("strategies.default_model"))
        if (await session.execute(select(Strategy.id).where(Strategy.name == values["name"]))).first():
            raise HTTPException(409, "A strategy with that name exists")
        strategy = Strategy(**{"mode": "paper", "enabled": False, **_flow_defaults(), **values})
        session.add(strategy)
        await session.commit()
        return _json(strategy)


@router.patch("/{strategy_id}")
async def update_strategy(strategy_id: int, fields: StrategyFields) -> dict[str, Any]:
    async with AsyncSessionFactory() as session:
        strategy = await session.get(Strategy, strategy_id)
        if strategy is None:
            raise HTTPException(404, "Strategy not found")
        values = _validate(fields, strategy.mode)
        await _check_model(session, fields.model)
        if fields.target_odds == 0:
            strategy.target_odds = None
        was_live = strategy.enabled and not strategy.archived
        was_real = strategy.mode != "paper"
        for key, value in values.items():
            setattr(strategy, key, value)
        if fields.resume:  # the pot's peak starts again from here, or the next cycle pauses it again (R11)
            strategy.paused_reason, strategy.peak_reset_at = None, datetime.now(UTC)
        if was_live and (not strategy.enabled or strategy.archived):
            # Real bets still waiting to go out are cancelled with it; nothing it queued goes out later (R7).
            from backend.execution.reconcile import cancel_queued_orders

            await cancel_queued_orders(session, strategy.id, f"Cancelled: strategy {strategy.name} was "
                                                             f"{'archived' if strategy.archived else 'switched off'}")
        elif was_real and strategy.mode == "paper":
            # Paper stops real money as switching off does: queued real bets are cancelled, and real chains wait
            # (strategies.engine.chain_waiting) until the strategy is put back in Approve or Auto.
            from backend.execution.reconcile import cancel_queued_orders

            await cancel_queued_orders(session, strategy.id, f"Cancelled: strategy {strategy.name} was put in Paper mode")
        await session.commit()
        return _json(strategy)


@router.post("/run")
async def run_now() -> dict[str, Any]:
    async with AsyncSessionFactory() as session:
        await _ensure_defaults(session)
        report = await run_cycle(session, trigger="button")
        await session.commit()
    return report


@router.get("/autopilot")
async def autopilot() -> dict[str, Any]:
    """Every recent cycle: what each strategy analysed, picked and did; and the real orders' journey."""
    from backend.autopilot import view

    async with AsyncSessionFactory() as session:
        return await view(session)


@router.get("/growth")
async def growth(starting_bet: float = 1.0, odds: float = 5.0, reinvest_pct: float = 100.0,
                 chance: float | None = None, wallet: float | None = None,
                 steps: Annotated[int | None, Query(ge=1)] = None) -> dict[str, Any]:
    """Compounding calculator: how money grows step by step at these odds, and many simulated runs.

    chance = the chance each bet wins (default: what the odds pay for, plus the strategies' min value);
    wallet = money to start from (default: the Stake wallet, else the default strategy bankroll);
    steps = the slips of one flow (the dashboard sends the strategy's slips per flow): the rows of the step table,
    and in the simulated runs a flow is banked after that many wins in a row (default: rows
    strategies.compound.calculator_steps, flows never banked)."""
    if steps is not None and steps > cfg("strategies.flows.max_slips_per_flow"):
        raise HTTPException(400, f"At most {cfg('strategies.flows.max_slips_per_flow')} slips per flow")
    if starting_bet <= 0 or odds <= 1 or not 0 <= reinvest_pct <= 100:
        raise HTTPException(400, "starting bet > 0, odds > 1 and reinvest 0-100% please")
    if chance is None:
        chance = min(1.0, (1 + cfg("strategies.compound.default_value")) / odds)
    if not 0 < chance <= 1:
        raise HTTPException(400, "chance must be between 0 and 1")
    if wallet is None:
        async with AsyncSessionFactory() as session:
            wallet = await stake_wallet(session)
        wallet = round(wallet, 2) if wallet is not None else cfg("strategies.starter_defaults.bankroll_start")
    c = cfg("strategies.compound")
    return {
        "starting_bet": starting_bet, "odds": odds, "reinvest_pct": reinvest_pct, "chance": chance,
        "break_even_chance": round(1 / odds, 4),
        "steps": ladder_table(starting_bet, odds, reinvest_pct, chance, steps or c["calculator_steps"]),
        "simulation": ladder_simulation(starting_bet, odds, reinvest_pct, chance, c["simulate_bets"],
                                        c["simulate_runs"], wallet, c["simulate_seed"], max_steps=steps),
        "max_bet": Limits.from_env().max_bet,
    }


@router.get("/bets")
async def bets(strategy_id: int | None = None, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    """The bet ledger: every strategy bet, with every leg's own result (won / lost / void / open, from
    our final scores and, for real bets, Stake's own leg status) and Stake's own slip result."""
    from backend.api.routes_bet_results import legs_by_bet

    home, away = aliased(Team), aliased(Team)
    async with AsyncSessionFactory() as session:
        query = (select(StrategyBet, Strategy.name, Match, home.name, away.name, StakeOrder.status)
                 .join(Strategy, Strategy.id == StrategyBet.strategy_id)
                 .join(Match, Match.id == StrategyBet.match_id)
                 .join(home, home.id == Match.home_team_id).join(away, away.id == Match.away_team_id)
                 .join(StakeOrder, StakeOrder.id == StrategyBet.stake_order_id, isouter=True)
                 .order_by(StrategyBet.id.desc()).limit(limit))
        if strategy_id:
            query = query.where(StrategyBet.strategy_id == strategy_id)
        if status:
            query = query.where(StrategyBet.status == status)
        rows = (await session.execute(query)).all()
        legs = await legs_by_bet(session, {b.id for b, *_ in rows})

    def summary(bet_legs: list[dict[str, Any]]) -> dict[str, int]:
        return {s: sum(1 for leg in bet_legs if leg["status"] == s) for s in ("won", "lost", "void", "open")}

    return [{
        "id": b.id, "strategy": name, "match": f"{h} v {a}", "date": m.match_date, "kickoff_at": m.kickoff_at,
        "score": None if m.home_goals is None else f"{m.home_goals}–{m.away_goals}",
        "market": b.market, "selection": b.selection, "mode": b.mode, "p_model": b.p_model, "price": b.price,
        "price_source": b.price_source, "edge": b.edge, "stake": b.stake, "status": b.status, "profit": b.profit,
        "order_status": order_status, "created_at": b.created_at, "settled_at": b.settled_at,
        "legs": legs.get(b.id, []), "leg_summary": summary(legs.get(b.id, [])),
        "stake_result": b.stake_result, "stake_payout": b.stake_payout, "mismatch": b.mismatch,
    } for b, name, m, h, a, order_status in rows]


async def settled_totals(session) -> dict[str, dict[str, float]]:
    """Every settled bet of every strategy, archived ones too, with real and pretend money apart. The ledger page lists
    only its newest bets: adding those up left out older losses and showed a profit on real money (2026-12-24)."""
    from backend.strategies.engine import REAL_MODES

    real = StrategyBet.mode.in_(REAL_MODES)
    rows = (await session.execute(
        select(real, func.count(), func.sum(StrategyBet.stake), func.coalesce(func.sum(StrategyBet.profit), 0.0))
        .where(StrategyBet.status.in_(["won", "lost"])).group_by(real))).all()
    return {"real" if is_real else "paper": {"bets": bets, "staked": round(staked, 2), "profit": round(profit, 2)}
            for is_real, bets, staked, profit in rows}


@router.get("/bets/totals")
async def bet_totals() -> dict[str, dict[str, float]]:
    async with AsyncSessionFactory() as session:
        return await settled_totals(session)


@router.get("/automation")
async def automation() -> dict[str, Any]:
    async with AsyncSessionFactory() as session:
        row = await session.get(AppSetting, "automation")
    return row.value if row else {}


_SELECTION_LABEL = {("1x2", "home"): "{home} to win", ("1x2", "draw"): "Draw", ("1x2", "away"): "{away} to win",
                    ("ou25", "over"): "Over 2.5 goals", ("ou25", "under"): "Under 2.5 goals",
                    ("btts", "yes"): "Both teams score", ("btts", "no"): "Not both teams score"}


async def _leg_details(session, legs: list) -> list[dict[str, Any]]:
    home, away = aliased(Team), aliased(Team)
    ids = [c.match_id for c in legs]
    rows = {m.id: (m, h, a) for m, h, a in (await session.execute(
        select(Match, home.name, away.name).join(home, home.id == Match.home_team_id)
        .join(away, away.id == Match.away_team_id).where(Match.id.in_(ids)))).all()}
    out = []
    for c in legs:
        m, h, a = rows[c.match_id]
        out.append({"match_id": c.match_id, "match": f"{h} v {a}", "home": h, "away": a,
                    "kickoff_at": m.kickoff_at, "date": m.match_date, "market": c.market, "selection": c.selection,
                    "pick": _SELECTION_LABEL[(c.market, c.selection)].format(home=h, away=a),
                    "p": round(c.p, 4), "p_raw": round(c.p if c.p_raw is None else c.p_raw, 4),
                    "price": c.price, "fair_price": round(1 / c.p, 2),
                    "edge": round(c.edge, 4), "price_source": c.price_source})
    return out


@router.post("/{strategy_id}/preview")
async def preview(strategy_id: int) -> dict[str, Any]:
    """What the strategy would bet right now, without placing anything (also works while it is off)."""
    async with AsyncSessionFactory() as session:
        strategy = await session.get(Strategy, strategy_id)
        if strategy is None:
            raise HTTPException(404, "Strategy not found")
        planned = await plan(session, strategy)
        bets = []
        for item in planned["bets"]:
            if "multi" in item:
                m = item["multi"]
                legs = await _leg_details(session, list(m.legs))
                bets.append({"type": "multi", "legs": legs, "price": m.price, "p": round(m.p, 4),
                             "edge": round(m.edge, 4), "stake": item["stake"],
                             "returns": round(item["stake"] * m.price, 2)})
            else:
                c = item["single"]
                legs = await _leg_details(session, [c])
                bets.append({"type": "single", "legs": legs, "price": c.price, "p": round(c.p, 4),
                             "edge": round(c.edge, 4), "stake": item["stake"],
                             "returns": round(item["stake"] * c.price, 2)})
    return {"strategy": _json(strategy), "analysed": planned["analysed"], "priced": planned["priced"],
            "candidates": planned["candidates"], "available": planned["available"],
            "notes": ([sure_note(sure)] if (sure := planned.get("sure_mode")) and not sure["blocked"] else [])
            + planned["notes"],
            "skipped": planned["skipped"], "made_at": datetime.now(UTC).isoformat(),
            "target_odds": strategy.target_odds if strategy.bet_style == "multi" else None,
            "target_window": target_window(strategy),
            "bets": bets}
