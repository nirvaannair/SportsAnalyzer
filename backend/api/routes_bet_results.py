"""Results page: every leg we bet on with its own result, where the models are right and wrong,
and the selected-pick correction the strategies bet with."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query
from sqlalchemy import select

from backend.core.settings import cfg
from backend.database.engine import AsyncSessionFactory
from backend.database.models import BetLeg, Strategy
from backend.database.sql import any_of
from backend.evaluation.bet_summary import summary as build_summary

router = APIRouter(prefix="/api/bet-results")


@router.get("/summary")
async def summary(source: str = Query("bets", pattern="^(bets|real|paper|forward|picks)$")) -> dict[str, Any]:
    async with AsyncSessionFactory() as session:
        return await build_summary(session, source)


def leg_json(leg: BetLeg, strategy: str | None = None) -> dict[str, Any]:
    return {"id": leg.id, "label": leg.label, "strategy": strategy, "strategy_bet_id": leg.strategy_bet_id,
            "stake_order_id": leg.stake_order_id, "leg_index": leg.leg_index, "legs_total": leg.legs_total,
            "mode": leg.mode, "model": leg.model, "league": leg.league, "match_id": leg.match_id,
            "market": leg.market, "selection": leg.selection, "p_model": leg.p_model, "p_used": leg.p_used,
            "price": leg.price, "status": leg.status, "our_result": leg.our_result, "stake_result": leg.stake_result,
            "stake_status": leg.stake_status, "mismatch": leg.mismatch, "slip_status": leg.slip_status,
            "score": None if leg.home_goals is None else f"{leg.home_goals}–{leg.away_goals}",
            "kickoff_at": leg.kickoff_at, "decided_at": leg.decided_at}


@router.get("/legs")
async def legs(status: str | None = Query(None, pattern="^(open|won|lost|void)$"),
               money: str | None = Query(None, pattern="^(real|paper)$"),
               limit: int | None = Query(None, ge=1, le=2000)) -> list[dict[str, Any]]:
    async with AsyncSessionFactory() as session:
        query = (select(BetLeg, Strategy.name).join(Strategy, Strategy.id == BetLeg.strategy_id, isouter=True)
                 .order_by(BetLeg.kickoff_at.desc().nulls_last(), BetLeg.id.desc())
                 .limit(limit or cfg("bets.legs_shown")))
        if status:
            query = query.where(BetLeg.status == status)
        if money == "real":
            query = query.where(BetLeg.mode.in_(["approve", "auto", "manual"]))
        elif money == "paper":
            query = query.where(BetLeg.mode == "paper")
        rows = (await session.execute(query)).all()
        from backend.evaluation.reference_prices import closing_values

        closes = await closing_values(session, [(leg.match_id, leg.market, leg.selection, leg.price) for leg, _ in rows])
    return [{**leg_json(leg, name), "close_price": c["close"], "clv": c["clv"]} for (leg, name), c in zip(rows, closes, strict=True)]


@router.get("/learning")
async def learning() -> dict[str, Any]:
    """Where final scores and settled bets go: predictions, the pick correction and training (Overview page)."""
    from backend.evaluation.learning import learning_status

    async with AsyncSessionFactory() as session:
        return await learning_status(session)


@router.get("/calibration")
async def calibration() -> dict[str, Any]:
    """The selected-pick correction (fitted on settled picks) and its cross-validated check."""
    from backend.evaluation.picks import load_state
    from backend.forward import calibrations

    async with AsyncSessionFactory() as session:
        state = await load_state(session)
        temperatures = await calibrations(session)
    state.pop("settings", None)
    state.pop("signature", None)
    return {**state, "settings": {k: cfg(f"picks.{k}") for k in ("enabled", "apply_to_strategies", "min_picks")},
            "value_min_edge": cfg("forward.value_min_edge"), "temperatures": temperatures}


@router.post("/refresh")
async def refresh() -> dict[str, Any]:
    """Re-read every leg's result now and refit the correction (also done every automation cycle)."""
    from backend.bet_results import sync
    from backend.evaluation.picks import refresh as refit
    from backend.strategies.engine import cycle_lock

    async with AsyncSessionFactory() as session, cycle_lock(session):  # never alongside a strategy cycle
        legs = await sync(session)
        picks = await refit(session, force=True)
        await session.commit()
    return {"legs": legs, "picks": picks}


async def legs_by_bet(session, bet_ids: set[int]) -> dict[int, list[dict[str, Any]]]:
    """Leg results for strategy bets (Bet ledger, Autopilot)."""
    if not bet_ids:
        return {}
    out: dict[int, list[dict[str, Any]]] = {}
    for leg in (await session.execute(select(BetLeg).where(any_of(BetLeg.strategy_bet_id, bet_ids))
                                      .order_by(BetLeg.leg_index))).scalars():
        out.setdefault(leg.strategy_bet_id, []).append(leg_json(leg))
    return out


async def legs_by_order(session, order_ids: set[int]) -> dict[int, list[dict[str, Any]]]:
    if not order_ids:
        return {}
    out: dict[int, list[dict[str, Any]]] = {}
    for leg in (await session.execute(select(BetLeg).where(any_of(BetLeg.stake_order_id, order_ids))
                                      .order_by(BetLeg.leg_index))).scalars():
        out.setdefault(leg.stake_order_id, []).append(leg_json(leg))
    return out

