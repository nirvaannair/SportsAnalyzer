"""The Odds API: bookmaker prices, used as a PRICE SOURCE ONLY (README §5.0).

Nothing here is ever a model input. Answers are stored untouched in raw_provider_observations first
(collector engine), then parsed into odds_quotes with source "odds_api":
  * bookmaker = the sharp book (settings `sharp_bookmaker`, Pinnacle), "avg" (market average) and
    "max" (best price), for 1X2 ("1x2"), Over/Under 2.5 ("ou25") and both teams to score ("btts");
  * is_closing = False holds the latest price before kickoff. Prices are only written for matches that
    haven't started, so once a match kicks off that row is its last pre-kickoff price, and
    `finalise_closing` copies it to an is_closing = True row: the closing price for closing-line value.

Readers: backend/evaluation/reference_prices.py (Live page, Results page CLV, paper-trading payouts).

Quota: the free plan counts credits per month (markets x regions per /odds request; /events is free).
`plan_due` queues a league's prices only when its next kickoff is near enough (settings `odds_refresh`),
soonest first, and `monthly_allowance` spreads the credits left evenly over the days to the reset.
"""

from __future__ import annotations

import calendar
import json
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from statistics import fmean
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from backend.core.settings import cfg
from backend.database.models import (
    CollectorTask,
    Competition,
    Match,
    OddsQuote,
    ProviderEntityMapping,
    RawProviderObservation,
    StakeFixture,
    Team,
)
from backend.identity.mappings import MappingStatus, ResolutionMethod
from backend.identity.team_resolver import club_names, club_similarity, is_club
from backend.team_scope import league_clubs, team_divisions

NAME = "odds_api"  # provider name and odds_quotes.source


def settings() -> dict[str, Any]:
    return cfg(f"collector.providers.{NAME}")


def sport_keys() -> dict[str, str]:
    """Our league code -> The Odds API sport key ([[leagues]] `odds_api`)."""
    return {lg["code"]: lg["odds_api"] for lg in cfg("leagues") if lg.get("odds_api")}


def league_for(sport_key: str) -> str | None:
    return next((code for code, key in sport_keys().items() if key == sport_key), None)


def sport_of(endpoint: str) -> str | None:
    """'v4/sports/soccer_epl/odds' -> 'soccer_epl'."""
    parts = endpoint.strip("/").split("/")
    return parts[2] if len(parts) > 2 and parts[0] == "v4" and parts[1] == "sports" else None


# --------------------------------------------------------------------------- planning

def events_endpoint(sport: str) -> str:
    return f"v4/sports/{sport}/events"


def odds_endpoint(sport: str) -> str:
    return f"v4/sports/{sport}/odds"


def event_odds_endpoint(sport: str, event_id: str) -> str:
    return f"v4/sports/{sport}/events/{event_id}/odds"


def odds_params() -> dict[str, str]:
    s = settings()
    return {"regions": ",".join(s["regions"]), "markets": ",".join(s["markets"]), "oddsFormat": "decimal"}


def btts_params() -> dict[str, str]:
    s = settings()
    return {"regions": ",".join(s["regions"]), "markets": s["btts"]["market"], "oddsFormat": "decimal"}


def task_cost(kind: str) -> int:
    """Credits a request of this kind costs at most: markets x regions (match lists are free)."""
    s = settings()
    regions = len(s["regions"])
    if kind == s["odds"]["kind"]:
        return len(s["markets"]) * regions
    if kind == s["btts"]["kind"]:
        return regions
    return 0


def refresh_every(hours_to_kickoff: float, tiers: Iterable[Iterable[float]]) -> float | None:
    """Hours between refreshes for a kickoff this far away (first tier whose window holds it); None = too far
    out (or already started) to fetch."""
    if hours_to_kickoff <= 0:
        return None
    for within, every in tiers:
        if hours_to_kickoff <= within:
            return float(every)
    return None


def is_due(hours_to_kickoff: float, last_fetch: datetime | None, now: datetime,
           tiers: Iterable[Iterable[float]]) -> bool:
    every = refresh_every(hours_to_kickoff, tiers)
    if every is None:
        return False
    return last_fetch is None or now - last_fetch >= timedelta(hours=every)


def days_to_reset(today: date, reset_day: int) -> int:
    """Days from today until the plan's credits reset (reset_day of the month; at least 1)."""
    def on(year: int, month: int) -> date:
        return date(year, month, min(reset_day, calendar.monthrange(year, month)[1]))

    this_month = on(today.year, today.month)
    if this_month > today:
        return (this_month - today).days
    year, month = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
    return (on(year, month) - today).days


def monthly_allowance(remaining: int | None, used_today: int, today: date) -> int:
    """Credits the collector may spend today: what was left at the start of the day, minus the reserve,
    spread evenly over the days until the reset."""
    s = settings()
    left = s["monthly_quota"] if remaining is None else int(remaining)
    spendable = max(0, left + used_today - int(s["quota_reserve"]))
    return spendable // days_to_reset(today, int(s["quota_reset_day"]))


async def _upsert_task(session: AsyncSession, kind: str, endpoint: str, params: dict[str, Any], label: str,
                       priority: int) -> bool:
    """Queue (or re-queue) one request; -> True if it is pending now and wasn't before."""
    statement = insert(CollectorTask).values(provider=NAME, kind=kind, endpoint=endpoint, params=params,
                                            label=label, priority=priority, status="pending")
    result = await session.execute(statement.on_conflict_do_update(
        constraint="uq_collector_tasks_request",
        set_={"status": "pending", "attempts": 0, "error": None, "priority": statement.excluded.priority,
              "label": statement.excluded.label},
        where=(CollectorTask.status != "pending") | (CollectorTask.priority != statement.excluded.priority),
    ).returning(CollectorTask.id))
    return result.first() is not None


async def _last_fetches(session: AsyncSession) -> dict[str, datetime]:
    """Endpoint -> when its newest answer was stored. An answer whose parsing failed counts too: it is parsed again
    from the store, never bought again (code review D3)."""
    from backend.collector.engine import PARSE_FAILED

    rows = (await session.execute(
        select(RawProviderObservation.endpoint, func.max(RawProviderObservation.received_at))
        .where(RawProviderObservation.provider_name == NAME,
               RawProviderObservation.status.in_(("stored", "success", PARSE_FAILED)))
        .group_by(RawProviderObservation.endpoint))).all()
    return dict(rows)


async def _upcoming_events(session: AsyncSession, now: datetime) -> list[ProviderEntityMapping]:
    return list((await session.execute(select(ProviderEntityMapping).where(
        ProviderEntityMapping.provider_name == NAME, ProviderEntityMapping.entity_type == "match",
        text("(provider_entity_mappings.context->>'commence_time')::timestamptz > :now").bindparams(now=now),
    ))).scalars())


async def plan_due(session: AsyncSession, now: datetime | None = None) -> dict[str, int]:
    """Queue the price requests that are due: each league's prices by its next kickoff (soonest first), and
    both-teams-to-score prices for Stake-linked matches near kickoff (at most btts.max_per_day a day)."""
    now = now or datetime.now(UTC)
    s = settings()
    events = await _upcoming_events(session, now)
    last = await _last_fetches(session)
    counts = {"odds": 0, "btts": 0}

    next_kickoff: dict[str, datetime] = {}
    for event in events:
        sport, kickoff = event.context.get("sport_key"), _when(event.context.get("commence_time"))
        if sport and kickoff and (sport not in next_kickoff or kickoff < next_kickoff[sport]):
            next_kickoff[sport] = kickoff
    names = {lg["odds_api"]: lg["name"] for lg in cfg("leagues") if lg.get("odds_api")}
    for sport, kickoff in next_kickoff.items():
        if sport not in names:
            continue
        hours = (kickoff - now).total_seconds() / 3600
        endpoint = odds_endpoint(sport)
        if is_due(hours, last.get(endpoint), now, s["odds_refresh"]):
            counts["odds"] += await _upsert_task(
                session, s["odds"]["kind"], endpoint, odds_params(), f"{s['odds']['label']}: {names[sport]}",
                int(s["odds"]["priority"] + hours))

    btts = s["btts"]
    start_of_day = datetime(now.year, now.month, now.day, tzinfo=UTC)
    done_today = (await session.execute(select(func.count()).select_from(RawProviderObservation).where(
        RawProviderObservation.provider_name == NAME, RawProviderObservation.entity_type == btts["kind"],
        RawProviderObservation.received_at >= start_of_day))).scalar_one()
    left = max(0, int(btts["max_per_day"]) - done_today)
    linked = set()
    if btts["only_stake_linked"]:
        linked = set((await session.execute(select(StakeFixture.match_id).where(
            StakeFixture.match_id.is_not(None)))).scalars())
    pending_btts = set((await session.execute(select(CollectorTask.endpoint).where(
        CollectorTask.provider == NAME, CollectorTask.kind == btts["kind"],
        CollectorTask.status == "pending"))).scalars())
    left -= len(pending_btts)
    candidates = []
    for event in events:
        sport, kickoff = event.context.get("sport_key"), _when(event.context.get("commence_time"))
        if event.canonical_id is None or sport not in names or kickoff is None:
            continue
        if btts["only_stake_linked"] and event.canonical_id not in linked:
            continue
        endpoint = event_odds_endpoint(sport, event.provider_entity_id)
        hours = (kickoff - now).total_seconds() / 3600
        if endpoint not in pending_btts and is_due(hours, last.get(endpoint), now, s["btts_refresh"]):
            candidates.append((hours, endpoint, event.provider_label))
    for hours, endpoint, label in sorted(candidates)[: max(0, left)]:
        counts["btts"] += await _upsert_task(session, btts["kind"], endpoint, btts_params(),
                                             f"{btts['label']}: {label}", int(btts["priority"] + hours))
    return counts


# --------------------------------------------------------------------------- parsing prices

def _when(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def selection_of(market: str | None, outcome: dict[str, Any], home: str, away: str,
                 line: float) -> tuple[str, str] | None:
    """(our market, our selection) for one Odds API outcome, or None for anything we don't price."""
    name = str(outcome.get("name") or "")
    low = name.casefold()
    if market == "h2h":
        if name == home:
            return "1x2", "home"
        if name == away:
            return "1x2", "away"
        return ("1x2", "draw") if low == "draw" else None
    if market == "totals":
        try:
            point = float(outcome.get("point"))
        except (TypeError, ValueError):
            return None
        if abs(point - line) > 1e-9 or low not in ("over", "under"):
            return None
        return "ou25", low
    if market == "btts" and low in ("yes", "no"):
        return "btts", low
    return None


def event_quotes(event: dict[str, Any]) -> list[tuple[str, str, str, float]]:
    """(market, selection, bookmaker, price) rows for one event: the sharp book's price, the market average
    and the best price (exchanges left out of those two)."""
    s = settings()
    home, away = str(event.get("home_team") or ""), str(event.get("away_team") or "")
    excluded = set(s["exclude_from_market"])
    books: dict[tuple[str, str], dict[str, float]] = {}
    for book in event.get("bookmakers") or []:
        key = str(book.get("key") or "")
        for market in book.get("markets") or []:
            for outcome in market.get("outcomes") or []:
                pick = selection_of(market.get("key"), outcome, home, away, float(s["ou_line"]))
                try:
                    price = float(outcome.get("price"))
                except (TypeError, ValueError):
                    continue
                if pick is not None and price > 1:
                    books.setdefault(pick, {})[key] = price
    rows = []
    for (market, selection), prices in sorted(books.items()):
        if s["sharp_bookmaker"] in prices:
            rows.append((market, selection, s["sharp_bookmaker"], prices[s["sharp_bookmaker"]]))
        market_prices = [p for k, p in prices.items() if k not in excluded]
        if market_prices:
            rows.append((market, selection, "avg", round(fmean(market_prices), 3)))
            rows.append((market, selection, "max", max(market_prices)))
    return rows


# --------------------------------------------------------------------------- linking matches

async def link_events(session: AsyncSession, sport: str, events: list[dict[str, Any]]) -> dict[str, int]:
    """Odds API event id -> our match id, for the events we can place. Each event is kept as a match mapping
    (provider odds_api); team names placed once are remembered as team mappings, so they need no guessing
    next time. Matching: same league, kickoff date within day_window, both team names similar enough to a name we
    know for the club, closer to it than to any other club of the league, and the match clearly ahead of the
    runner-up (like the Stake fixtures)."""
    league = league_for(sport)
    if league is None:
        return {}
    rules = settings()["match_link"]
    team_ids = dict((await session.execute(select(ProviderEntityMapping.provider_entity_id,
                                                  ProviderEntityMapping.canonical_id).where(
        ProviderEntityMapping.provider_name == NAME, ProviderEntityMapping.entity_type == "team",
        ProviderEntityMapping.status == MappingStatus.ACTIVE.value))).all())
    # Names whose link to a club was undone on Identity review: never that club again by similarity (code review D6).
    not_ids = {name: set(context.get("not", [])) for name, context in (await session.execute(
        select(ProviderEntityMapping.provider_entity_id, ProviderEntityMapping.context).where(
            ProviderEntityMapping.provider_name == NAME, ProviderEntityMapping.entity_type == "team",
            ProviderEntityMapping.status != MappingStatus.ACTIVE.value))).all() if (context or {}).get("not")}
    existing = {m.provider_entity_id: m for m in (await session.execute(select(ProviderEntityMapping).where(
        ProviderEntityMapping.provider_name == NAME, ProviderEntityMapping.entity_type == "match",
        ProviderEntityMapping.provider_entity_id.in_([str(e.get("id")) for e in events if e.get("id")])))).scalars()}
    home_t, away_t = aliased(Team), aliased(Team)
    names = await club_names(session)
    league_names = league_clubs(await team_divisions(session), names, league)
    out: dict[str, int] = {}
    for event in events:
        event_id, kickoff = str(event.get("id") or ""), _when(event.get("commence_time"))
        home, away = str(event.get("home_team") or ""), str(event.get("away_team") or "")
        if not event_id or kickoff is None or not home or not away:
            continue
        context = {"sport_key": sport, "league": league, "commence_time": kickoff.isoformat(),
                   "date": kickoff.date().isoformat(), "home_id": home, "away_id": away}
        mapping = existing.get(event_id)
        if mapping is None:
            mapping = ProviderEntityMapping(provider_name=NAME, entity_type="match", provider_entity_id=event_id,
                                            provider_label=f"{home} v {away}", context=context,
                                            status=MappingStatus.UNRESOLVED.value)
            session.add(mapping)
            existing[event_id] = mapping
        else:
            mapping.context = context
        if mapping.status == MappingStatus.ACTIVE.value and mapping.canonical_id is not None:
            out[event_id] = mapping.canonical_id
            continue
        day = kickoff.date()
        window = timedelta(days=int(rules["day_window"]))
        candidates = (await session.execute(
            select(Match.id, Match.home_team_id, Match.away_team_id, home_t.name, away_t.name)
            .join(Competition, Competition.id == Match.competition_id)
            .join(home_t, home_t.id == Match.home_team_id).join(away_t, away_t.id == Match.away_team_id)
            .where(Competition.code == league, Match.match_date.between(day - window, day + window)))).all()

        def side(name: str, team_id: int, team_name: str) -> float:
            known = team_ids.get(name)
            if known is not None:
                return 1.0 if known == team_id else 0.0
            if team_id in not_ids.get(name, ()):
                return 0.0
            return club_similarity(name, names.get(team_id, (team_name,)))

        scored = sorted(((min(side(home, h_id, h_name), side(away, a_id, a_name)), match_id, h_id, a_id,
                          h_name, a_name) for match_id, h_id, a_id, h_name, a_name in candidates), reverse=True)
        mapping.candidates = [{"match_id": c[1], "label": f"{c[4]} v {c[5]}", "score": round(c[0], 3)}
                              for c in scored[:3]]
        if not scored:
            continue
        best, runner_up = scored[0], scored[1][0] if len(scored) > 1 else 0.0
        if best[0] < rules["min_team_similarity"] or best[0] - runner_up < rules["min_margin"]:
            continue
        clubs = league_names | {best[2]: names[best[2]], best[3]: names[best[3]]}
        if not all(name in team_ids or is_club(name, team_id, clubs, rules["min_team_similarity"])
                   for name, team_id in ((home, best[2]), (away, best[3]))):
            continue
        mapping.canonical_id, mapping.status = best[1], MappingStatus.ACTIVE.value
        mapping.method, mapping.confidence = ResolutionMethod.NAME_AND_CONTEXT.value, round(best[0], 3)
        out[event_id] = best[1]
        for name, team_id in ((home, best[2]), (away, best[3])):
            if name not in team_ids:
                team_ids[name] = team_id
                statement = insert(ProviderEntityMapping).values(
                    provider_name=NAME, entity_type="team", provider_entity_id=name, provider_label=name,
                    context={"league": league}, canonical_id=team_id, status=MappingStatus.ACTIVE.value,
                    method=ResolutionMethod.NAME_AND_CONTEXT.value, confidence=round(best[0], 3))
                await session.execute(statement.on_conflict_do_nothing(constraint="uq_provider_entity_mappings_key"))
    await session.flush()
    return out


# --------------------------------------------------------------------------- storing prices

async def store_quotes(session: AsyncSession, match_id: int, rows: list[tuple[str, str, str, float]],
                       at: datetime) -> int:
    """Latest pre-kickoff prices (is_closing = False) for one match."""
    if not rows:
        return 0
    values = [{"match_id": match_id, "source": NAME, "bookmaker": bookmaker, "market": market,
               "selection": selection, "price": price, "is_closing": False, "captured_at": at}
              for market, selection, bookmaker, price in rows]
    statement = insert(OddsQuote).values(values)
    await session.execute(statement.on_conflict_do_update(
        constraint="uq_odds_quotes_identity",
        set_={"price": statement.excluded.price, "captured_at": statement.excluded.captured_at}))
    return len(values)


async def store_payload(session: AsyncSession, kind: str, endpoint: str, payload: Any,
                        at: datetime | None = None) -> dict[str, int]:
    """Parse one stored answer: link its matches and, for price answers, save the prices of matches that
    haven't kicked off yet (a started match keeps its last pre-kickoff price, the closing one)."""
    at = at or datetime.now(UTC)
    sport = sport_of(endpoint)
    if sport is None:
        return {}
    events = payload if isinstance(payload, list) else [payload] if isinstance(payload, dict) else []
    events = [e for e in events if isinstance(e, dict) and e.get("id")]
    linked = await link_events(session, sport, events)
    counts = {"events": len(events), "linked": len(linked), "quotes": 0}
    if kind == settings()["events"]["kind"]:
        return counts
    for event in events:
        match_id, kickoff = linked.get(str(event["id"])), _when(event.get("commence_time"))
        if match_id is None or kickoff is None or kickoff <= at:
            continue
        counts["quotes"] += await store_quotes(session, match_id, event_quotes(event), at)
    return counts


async def finalise_closing(session: AsyncSession, now: datetime | None = None) -> int:
    """Matches that have kicked off: their last pre-kickoff prices become closing prices (is_closing = True)."""
    now = now or datetime.now(UTC)
    result = await session.execute(text("""
        INSERT INTO odds_quotes (match_id, source, bookmaker, market, selection, price, is_closing, captured_at)
        SELECT q.match_id, q.source, q.bookmaker, q.market, q.selection, q.price, true, q.captured_at
        FROM odds_quotes q JOIN matches m ON m.id = q.match_id
        WHERE q.source = :source AND q.is_closing = false
          AND COALESCE(m.kickoff_at, (m.match_date + 1)::timestamptz) <= :now
        ON CONFLICT ON CONSTRAINT uq_odds_quotes_identity DO NOTHING
    """), {"source": NAME, "now": now})
    return result.rowcount or 0


async def reparse_raw(session: AsyncSession) -> dict[str, int]:
    """Re-read every stored Odds API answer, oldest first (raw first: nothing is fetched again)."""
    totals: dict[str, int] = {}
    rows = (await session.execute(
        select(RawProviderObservation.entity_type, RawProviderObservation.endpoint, RawProviderObservation.payload,
               RawProviderObservation.received_at)
        .where(RawProviderObservation.provider_name == NAME, RawProviderObservation.status.in_(("stored", "success")))
        .order_by(RawProviderObservation.received_at))).all()
    for kind, endpoint, payload, received_at in rows:
        data = json.loads(payload) if isinstance(payload, str) else payload
        for key, value in (await store_payload(session, kind or "", endpoint, data, received_at)).items():
            totals[key] = totals.get(key, 0) + value
    totals["closing"] = await finalise_closing(session)
    return totals


def classify(status_code: int, payload: Any) -> tuple[str, str] | None:
    """The Odds API's own error answers -> (outcome, message); None = let the engine's defaults decide."""
    if status_code == 200 or not isinstance(payload, dict):
        return None
    code = str(payload.get("error_code") or "").upper()
    message = f"HTTP {status_code}: {str(payload.get('message') or code)[:250]}"
    if "USAGE" in code or "QUOTA" in code or "CREDITS" in code:
        return "quota", message
    if "KEY" in code or status_code == 401:
        return "auth", message
    if status_code == 404:
        return "unavailable", message
    if status_code == 422:
        return "failed", message
    return None
