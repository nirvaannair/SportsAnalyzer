"""Reference prices from The Odds API (odds_quotes, source "odds_api"): the sharp price, the market average
and the best price per selection, before kickoff (latest) and at kickoff (closing).

Used ONLY to judge prices (README §5.0): shown next to Stake's on the Live page, as the payout of paper
bets when Stake has no price, and as the closing line that settled picks are scored against (closing-line
value, CLV). Nothing here feeds a model.

CLV of a pick taken at price P, when the market closed at C:
  * clv = P / C - 1: positive = we got a better price than the market closed at;
  * clv_fair = P x fair - 1, fair = the closing chance with the bookmaker's margin taken out (the sharp book's
    prices when its market is complete, else the market average): the pick's expected value if the closing
    line is right.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.settings import cfg
from backend.database.models import OddsQuote
from backend.database.sql import any_of

SOURCE = "odds_api"
MARKET_SELECTIONS = {"1x2": ("home", "draw", "away"), "ou25": ("over", "under"), "btts": ("yes", "no")}


def fair_chances(prices: dict[str, float], market: str) -> dict[str, float] | None:
    """The bookmaker's margin taken out (proportionally) of a complete market; None if a selection is missing."""
    selections = MARKET_SELECTIONS.get(market)
    if not selections or any(not prices.get(s) or prices[s] <= 1 for s in selections):
        return None
    implied = {s: 1 / prices[s] for s in selections}
    total = sum(implied.values())
    return {s: p / total for s, p in implied.items()}


def clv(price: float | None, close: float | None) -> float | None:
    if not price or not close:
        return None
    return price / close - 1


async def reference(session: AsyncSession, match_ids: list[int], closing: bool = False
                    ) -> dict[tuple[int, str, str], dict[str, Any]]:
    """(match, market, selection) -> {sharp, avg, max, fair, close (the preferred price), at}."""
    if not match_ids:
        return {}
    sharp = cfg("collector.providers.odds_api.sharp_bookmaker")
    rows = (await session.execute(
        select(OddsQuote.match_id, OddsQuote.market, OddsQuote.selection, OddsQuote.bookmaker, OddsQuote.price,
               OddsQuote.captured_at)
        .where(OddsQuote.source == SOURCE, any_of(OddsQuote.match_id, match_ids), OddsQuote.is_closing.is_(closing))
    )).all()
    books: dict[tuple[int, str], dict[str, dict[str, float]]] = {}
    when: dict[tuple[int, str, str], datetime] = {}
    for match_id, market, selection, bookmaker, price, at in rows:
        books.setdefault((match_id, market), {}).setdefault(bookmaker, {})[selection] = float(price)
        key = (match_id, market, selection)
        if key not in when or at > when[key]:
            when[key] = at
    out: dict[tuple[int, str, str], dict[str, Any]] = {}
    preference = list(cfg("clv.reference_bookmakers"))
    for (match_id, market), by_book in books.items():
        fair = fair_chances(by_book.get(sharp, {}), market) or fair_chances(by_book.get("avg", {}), market)
        for selection in MARKET_SELECTIONS.get(market, ()):
            entry = {"sharp": by_book.get(sharp, {}).get(selection), "avg": by_book.get("avg", {}).get(selection),
                     "max": by_book.get("max", {}).get(selection), "fair": fair.get(selection) if fair else None,
                     "at": when.get((match_id, market, selection))}
            entry["close"] = next((by_book.get(b, {}).get(selection) for b in preference
                                   if by_book.get(b, {}).get(selection)), None)
            if any(entry[k] for k in ("sharp", "avg", "max")):
                out[(match_id, market, selection)] = entry
    return out


async def closing_values(session: AsyncSession, picks: list[tuple[int, str, str, float | None]]
                         ) -> list[dict[str, float | None]]:
    """CLV for each (match, market, selection, price taken): {close, clv, clv_fair} (None where unknown)."""
    closes = await reference(session, sorted({m for m, *_ in picks if m is not None}), closing=True)
    out = []
    for match_id, market, selection, price in picks:
        entry = closes.get((match_id, market, selection)) or {}
        close, fair = entry.get("close"), entry.get("fair")
        out.append({"close": close, "clv": clv(price, close),
                    "clv_fair": price * fair - 1 if price and fair else None})
    return out
