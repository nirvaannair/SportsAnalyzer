"""How the app learns from results (Overview page, "Learning from results"): one place that says where every final
score and every settled bet goes.

1. New final scores -> the next prediction refresh (automation.refresh_after_new_results): form, Elo, Dixon-Coles,
   league tables and stakes are rebuilt from every result before strategies bet again.
2. Settled bet legs and forward-test picks -> the pick correction, refitted before strategies bet, also when a training
   run replaced the back-test (picks.live_weight: a live pick counts that many back-test picks; in a market without a
   back-test only legs that were value picks count, once each), and the forward test's calibration.
3. Finished matches -> new training rows: the models retrain every training.retrain_every_days, or sooner after
   training.retrain_after_new_results new results.
Bookmaker prices never become model inputs: a bet's result teaches the models only through its match's score."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.settings import cfg
from backend.database.models import AppSetting, BetLeg, Match, StrategyBet, TrainingRun

REAL = ("approve", "auto", "manual")


async def _counts(session: AsyncSession, model, money_column) -> dict[str, dict[str, int]]:
    real = money_column.in_(REAL)
    rows = (await session.execute(select(real, model.status, func.count()).group_by(real, model.status))).all()
    out: dict[str, dict[str, int]] = {"real": {}, "paper": {}}
    for is_real, status, n in rows:
        out["real" if is_real else "paper"][status] = int(n)
    return out


async def learning_status(session: AsyncSession) -> dict[str, Any]:
    finished = select(func.count(), func.max(Match.kickoff_at)).where(
        Match.status == "finished", Match.home_goals.is_not(None))
    n_finished, last_result = (await session.execute(finished)).one()
    automation = await session.get(AppSetting, "automation")
    refresh = (automation.value or {}).get("last_refresh") if automation else None
    cycle = ((automation.value or {}).get("last_cycle") or {}) if automation else {}

    run = (await session.execute(select(TrainingRun).where(TrainingRun.status == "finished")
                                 .order_by(TrainingRun.finished_at.desc()).limit(1))).scalars().first()
    since = None
    if run is not None and run.started_at is not None:
        since = int((await session.execute(select(func.count()).select_from(Match).where(
            Match.status == "finished", Match.home_goals.is_not(None),
            Match.match_date >= run.started_at.date()))).scalar_one())
    every, after = cfg("training.retrain_every_days"), cfg("training.retrain_after_new_results")

    picks = await session.get(AppSetting, "pick_calibration")
    state = dict(picks.value) if picks and isinstance(picks.value, dict) else {}
    sources = state.get("sources") or {}
    return {
        "results": {"finished": int(n_finished), "last_result": last_result},
        "predictions": {"last_refresh": (refresh or {}).get("at"), "new_results": (refresh or {}).get("new_results"),
                        "every_hours": cfg("automation.refresh_hours"),
                        "after_new_results": cfg("automation.refresh_after_new_results"),
                        "gap_minutes": cfg("automation.refresh_after_results_gap_minutes")},
        "training": {"last_run": None if run is None else run.id,
                     "finished_at": None if run is None else run.finished_at,
                     "results_since": since, "every_days": every, "after_new_results": after,
                     "next_by": None if run is None or not every or run.started_at is None
                     else run.started_at + timedelta(days=every),
                     "waits_for": cycle.get("retrain_waits_for")},  # a due run waits while the computer is busy
        "correction": {"active": bool(state.get("active")), "fitted_at": state.get("fitted_at"),
                       "live_picks": int(sum(v for k, v in sources.items() if k != "backtest")),
                       "bet_legs": int(sources.get("bets", 0)), "forward_picks": int(sources.get("forward", 0)),
                       "backtest_picks": int(sources.get("backtest", 0)), "live_weight": cfg("picks.live_weight"),
                       "gain": (state.get("check") or {}).get("gain"),
                       "by_source": state.get("check_by_source") or {}},
        "bets": {"legs": await _counts(session, BetLeg, BetLeg.mode),
                 "slips": await _counts(session, StrategyBet, StrategyBet.mode)},
    }
