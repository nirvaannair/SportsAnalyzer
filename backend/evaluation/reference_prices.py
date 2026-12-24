"""Reference prices from The Odds API (odds_quotes, source "odds_api"): the sharp price, the market average
and the best price per selection, before kickoff (latest) and at kickoff (closing).

Used ONLY to judge prices (README §5.0): shown next to Stake's on the Live page, as the payout of paper
bets when Stake has no price, and as the closing line that settled picks are scored against (closing-line
value, CLV). Nothing here feeds a model.

CLV of a pick taken at price P, when the market closed at C:
  * clv = P / C - 1: positive = we got a better price than the market closed at;
  * clv_fair = P x fair - 1, fair = the closing chance with the bookmaker's margin taken out (the sharp book's
    prices when its market is complete, else the market average): the pick's expected value if the closing
    line is right. The pages call it "worth at the closing price"; betting rules are compared by it (README,
    2026-12-25), because it says what a bet is worth after far fewer bets than wins and losses do.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import numpy as np
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.settings import cfg
from backend.database.models import OddsQuote
from backend.database.sql import any_of
from backend.evaluation.metrics import remove_margin

SOURCE = "odds_api"
MARKET_SELECTIONS = {"1x2": ("home", "draw", "away"), "ou25": ("over", "under"), "btts": ("yes", "no")}


def fair_chances(markets: dict[Any, tuple[str, dict[str, float]]]) -> dict[Any, dict[str, float]]:
    """{key: (market, {selection: price})} -> {key: {selection: chance}}, the bookmaker's margin taken out the way the
    rest of the app does it (evaluation.margin_method). Incomplete markets are left out."""
    out: dict[Any, dict[str, float]] = {}
    for market, selections in MARKET_SELECTIONS.items():  # one calculation per market, not one per match
        rows = {key: [prices.get(s) or 0 for s in selections] for key, (m, prices) in markets.items() if m == market}
        rows = {key: row for key, row in rows.items() if min(row) > 1}
        if rows:
            chances = remove_margin(np.array(list(rows.values())))
            out.update({key: dict(zip(selections, map(float, c), strict=True))
                        for key, c in zip(rows, chances, strict=True)})
    return out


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
    fair_by = {book: fair_chances({key: (key[1], by_book.get(book, {})) for key, by_book in books.items()})
               for book in (sharp, "avg")}
    for (match_id, market), by_book in books.items():
        fair = fair_by[sharp].get((match_id, market)) or fair_by["avg"].get((match_id, market))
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
