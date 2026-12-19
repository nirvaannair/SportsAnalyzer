"""Value bets page: every priced selection on every upcoming match, ranked by the model's edge.

Edge = chance x price - 1, where the chance is the model's after the selected-pick correction
(backend/evaluation/picks.py: what settled picks taught us about trusting it; the model's own chance
is shown too). Prices are Stake's when captured recently, else the pre-match market average (paper
only). Prices are payouts, never model inputs.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query
from sqlalchemy import select
from sqlalchemy.orm import aliased

from backend.core.leagues import LEAGUES_BY_CODE
from backend.core.settings import cfg
from backend.database.engine import AsyncSessionFactory
from backend.database.models import Match, Team
from backend.strategies.core import MARKETS
from backend.strategies.engine import market_prices, stake_prices, upcoming_predictions

router = APIRouter(prefix="/api/value")


@router.get("")
async def value_bets(model: str | None = None, min_edge: float = Query(0.0, ge=-1, le=10),
                     market: str | None = None, league: str | None = None,
                     source: str | None = Query(None, pattern="^(stake|market_avg)$")) -> dict[str, Any]:
    model = model or cfg("strategies.default_model")
    home, away = aliased(Team), aliased(Team)
    async with AsyncSessionFactory() as session:
        preds = await upcoming_predictions(session, model)
        ids = [p["match_id"] for p in preds]
        from backend.evaluation.picks import corrector

        fix = await corrector(session)
        stake_px = await stake_prices(session, ids)
        market_px = await market_prices(session, ids)
        names = {m.id: (m, h, a) for m, h, a in (await session.execute(
            select(Match, home.name, away.name).join(home, home.id == Match.home_team_id)
            .join(away, away.id == Match.away_team_id).where(Match.id.in_(ids)))).all()} if ids else {}
    rows, priced = [], set()
    for pred in preds:
        if league and pred["league"] != league.upper():
            continue
        m, h, a = names[pred["match_id"]]
        for (mk, selection), p in pred["p"].items():
            if p is None or mk not in MARKETS or (market and mk != market):
                continue
            key = (pred["match_id"], mk, selection)
            if key in stake_px:
                price, src = stake_px[key][0], "stake"
            elif key in market_px:
                price, src = market_px[key], "market_avg"
            else:
                continue
            priced.add(pred["match_id"])
            if source and src != source:
                continue
            raw = float(p)
            p = fix(model, mk, pred["league"], raw, (pred.get("p_untempered") or pred["p"]).get((mk, selection)),
                    selection)  # L9
            edge = p * price - 1
            if edge < min_edge:
                continue
            rows.append({"match_id": m.id, "league": pred["league"],
                         "league_name": LEAGUES_BY_CODE[pred["league"]].name if pred["league"] in LEAGUES_BY_CODE else pred["league"],
                         "home": h, "away": a, "kickoff_at": m.kickoff_at, "date": m.match_date,
                         "market": mk, "selection": selection, "p": round(float(p), 4), "p_raw": round(raw, 4),
                         "edge_raw": round(raw * price - 1, 4), "price": price,
                         "fair_price": round(1 / p, 2) if p else None, "edge": round(edge, 4), "price_source": src})
    rows.sort(key=lambda r: r["edge"], reverse=True)
    return {"model": model, "analysed": len(preds), "priced": len(priced),
            "lookahead_days": cfg("strategies.lookahead_days"), "rows": rows}
