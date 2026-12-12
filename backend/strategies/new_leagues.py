"""New leagues bet in paper only until they show results (owner, 2026-12-12).

A league with `paper_until_proven = true` in config/settings.toml ([[leagues]]) is left out of every real-money
slip until the strategy's model has proven itself there on live predictions: at least
strategies.new_leagues.min_settled settled 1X2 predictions with a bookmaker closing price to compare, and the model
not clearly behind those prices (its log-loss gap's range is not wholly below zero). Paper slips bet them from day one,
so their record builds up on its own. Nothing needs switching: once a league passes, its real-money bets start by
themselves; if it later falls clearly behind, they stop again.
"""

from __future__ import annotations

from typing import Any

import pandas as pd
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.settings import cfg


def trial_leagues() -> list[str]:
    """Codes of the leagues on trial (paper_until_proven in settings)."""
    return [lg["code"] for lg in cfg("leagues") if lg.get("paper_until_proven")]


async def league_trial(session: AsyncSession, model: str, codes: list[str] | None = None) -> dict[str, dict[str, Any]]:
    """Per league on trial: settled predictions compared, the 1X2 gap to the market (performance.compare: above zero
    = the model predicted better) and whether real money may go on it (`real`), with a reason in words."""
    from backend.database.models import Competition, ForwardPrediction, Match
    from backend.evaluation.metrics import load_prices
    from backend.evaluation.performance import compare, market_losses, model_losses, outcomes

    codes = trial_leagues() if codes is None else codes
    if not codes:
        return {}
    rows = (await session.execute(
        select(ForwardPrediction.match_id, ForwardPrediction.p_home, ForwardPrediction.p_draw, ForwardPrediction.p_away,
               ForwardPrediction.p_over25, ForwardPrediction.p_btts, Match.home_goals, Match.away_goals,
               Competition.code)
        .join(Match, Match.id == ForwardPrediction.match_id)
        .join(Competition, Competition.id == Match.competition_id)
        .where(ForwardPrediction.model == model, ForwardPrediction.settled_at.is_not(None),
               ForwardPrediction.outcome != "void", Competition.code.in_(codes),
               Match.home_goals.is_not(None), Match.away_goals.is_not(None))
    )).all()
    preds = pd.DataFrame(rows, columns=["match_id", "p_home", "p_draw", "p_away", "p_over25", "p_btts", "home_goals",
                                        "away_goals", "league"]).drop_duplicates("match_id")
    need = int(cfg("strategies.new_leagues.min_settled"))
    out: dict[str, dict[str, Any]] = {}
    if not preds.empty:
        results = outcomes(preds)
        market = market_losses(await load_prices(session, [int(m) for m in results["match_id"]]), results)
        mine = model_losses(preds, results).set_index("match_id")
        market = market.set_index("match_id")
    for code in codes:
        ids = preds.loc[preds["league"] == code, "match_id"] if not preds.empty else pd.Series(dtype=int)
        gap = (compare(mine["1x2"].reindex(ids), market["1x2"].reindex(ids)) if len(ids)
               else {"n": 0, "mean": None, "low": None, "high": None, "clear": False})
        n = int(gap["n"])
        if n < need:
            real, why = False, f"new league, paper only: {n} of {need} settled predictions with a closing price"
        elif gap["high"] is not None and gap["high"] < 0:
            real, why = False, (f"new league, paper only: the model is clearly behind the bookmakers there so far "
                                f"({gap['mean']:+.4f} log loss per match over {n})")
        else:
            real, why = True, f"new league cleared for real money after {n} settled predictions"
        out[code] = {"matches": n, "vs_market": gap, "real": real, "why": why}
    return out


async def held_back(session: AsyncSession, model: str) -> dict[str, str]:
    """League code -> why it is still paper only, for the leagues on trial that haven't passed."""
    return {code: t["why"] for code, t in (await league_trial(session, model)).items() if not t["real"]}
