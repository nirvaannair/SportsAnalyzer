"""Stake execution: dashboard controls + endpoints for the SportsAnalyzer browser helper.

Flow for one bet:
  dashboard creates order (pending_approval) -> user clicks Approve (approved)
  -> helper asks /helper/next; guardrails re-checked; order handed over (sent)
  -> helper posts Stake's answer to /helper/orders/{id}/result (placed | failed)

Nothing here can place a bet by itself: the helper only runs in the user's own browser,
only while execution is switched on, and only for orders the user approved.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import PROJECT_ROOT
from backend.core.settings import cfg
from backend.database.engine import AsyncSessionFactory
from backend.database.models import (
    AppSetting,
    StakeBet,
    StakeFixture,
    StakeOperation,
    StakeOrder,
    StakeOutcome,
    StrategyBet,
)
from backend.execution.guardrails import (
    Exposure,
    GuardrailError,
    Limits,
    check_dispatch,
    day_start,
)
from backend.execution.orders import (
    bet_operation,
    cashout_operation,
    create_cashout_order,
    create_stake_order,
)
from backend.execution.reconcile import (
    APPROVED_BY_HAND,
    AUTO_APPROVED,
    HELD_PREFIX,
    classify_answer,
    dispatch_problem,
    placed_multiplier,
    price_problem,
    record_placed_price,
    reopen_voided_slip,
    sweep_unanswered,
)
from backend.execution.stake_link import link_stake_fixtures, store_parsed
from backend.execution.stake_parse import parse_payload, parse_start
from backend.execution.stake_requests import (
    MULTI_SUFFIX,
    TemplateError,
    active_bet_list,
    bet_result,
    build_bet_request,
    cashout_view,
    describe_operation,
    is_settled_list,
    order_seed,
    parse_sport_bets,
    template_name,
)
from backend.integrations.base import ProviderRequestContext
from backend.integrations.postgres_raw_repository import PostgresRawPayloadRepository
from backend.integrations.raw import RawPayload
from backend.results import apply_stake_answer, stake_result_requests

router = APIRouter(prefix="/api/stake")

_SECRET_KEYS = ("token", "authorization", "cookie", "password", "session")  # anywhere in the name
# Whole words of a name (camelCase / snake_case split), so `vipInfo` isn't a "pin" (code review S7).
_SECRET_WORDS = frozenset({"secret", "apikey", "otp", "totp", "tfa", "2fa", "mfa", "pin", "passcode", "passphrase",
                           "credential", "credentials", "seed", "mnemonic", "signature"})
# A "code" is secret when it is the whole name or sits next to one of these (qrCodeUrl, twoFactorCode); a
# countryCode or bonusCodeId is not.
_CODE_WORDS = frozenset({"qr", "verification", "verify", "auth", "two", "factor", "recovery", "backup", "sms",
                         "email", "security", "reset", "confirm", "confirmation", "login", "otp", "tfa", "2fa"})


# ----------------------------------------------------------------------------- helpers

async def _get(session: AsyncSession, key: str, default: Any = None) -> Any:
    row = await session.get(AppSetting, key)
    return default if row is None else row.value


async def _put(session: AsyncSession, key: str, value: Any) -> None:
    statement = insert(AppSetting).values(key=key, value=value)
    await session.execute(statement.on_conflict_do_update(
        index_elements=["key"], set_={"value": statement.excluded.value, "updated_at": func.now()}))


def _words(name: str) -> list[str]:
    return [w.lower() for w in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+[a-z]*", name.replace("2FA", "2fa"))]


def secret_name(name: str) -> bool:
    """A key that may hold a secret: dropped from anything the helper sends before it is stored."""
    lowered = name.lower()
    if any(s in lowered for s in _SECRET_KEYS):
        return True
    words = _words(name)
    joined = {a + b for a, b in zip(words, words[1:], strict=False)}  # apiKey, api_key -> apikey
    if (set(words) | joined) & _SECRET_WORDS:
        return True
    return "code" in words and (words == ["code"] or bool(set(words) & _CODE_WORDS))


def _scrub(node: Any) -> Any:
    """Drop anything secret-looking from data the helper sends (defence in depth)."""
    if isinstance(node, dict):
        return {k: _scrub(v) for k, v in node.items() if not secret_name(str(k))}
    if isinstance(node, list):
        return [_scrub(v) for v in node]
    return node


async def _exposure(session: AsyncSession) -> Exposure:
    """Every order ever handed to Stake counts, whatever its result: if unsure, assume it was spent."""
    spent = (await session.execute(select(func.coalesce(func.sum(StakeOrder.amount), 0.0))
                                   .where(StakeOrder.sent_at.is_not(None)))).scalar_one()
    bets_today = (await session.execute(select(func.count()).select_from(StakeOrder).where(
        StakeOrder.sent_at >= day_start()))).scalar_one()
    return Exposure(spent_total=float(spent), bets_today=int(bets_today))


async def _owner_id(session: AsyncSession) -> str | None:
    """Your Stake user id, as the helper last read it with your balance (None until a helper from 0.1.10)."""
    return (await _get(session, "stake_helper", {}) or {}).get("user_id")


def _order_json(o: StakeOrder) -> dict[str, Any]:
    return {c: getattr(o, c) for c in (
        "id", "created_at", "source", "kind", "outcome_id", "outcome_ids", "description", "amount", "currency",
        "min_price", "price_at_creation", "target_bet_id", "status",
        "status_detail", "request_preview", "stake_bet_id", "placed_price", "approved_at", "sent_at", "finished_at")}


# ----------------------------------------------------------------------------- dashboard

@router.get("/status")
async def status() -> dict[str, Any]:
    limits = Limits.from_env()
    async with AsyncSessionFactory() as session:
        helper = await _get(session, "stake_helper", {})
        enabled = bool(await _get(session, "stake_execution_enabled", False))
        learn = bool(await _get(session, "stake_learn_mode", False))
        exposure = await _exposure(session)
        bet_op = await bet_operation(session)
        multi_op = await bet_operation(session, multi=True)
        cash_op = await cashout_operation(session)
        bet_list_op = await _get(session, "stake_bet_list_op")
        counts = dict((await session.execute(
            select(StakeOrder.status, func.count()).group_by(StakeOrder.status))).all())
    last_seen = helper.get("last_seen")
    connected = bool(last_seen) and (
        datetime.now(UTC) - datetime.fromisoformat(last_seen)).total_seconds() < cfg("stake.helper_stale_seconds")
    return {
        "helper": {**helper, "connected": connected, "latest_version": (latest := helper_latest_version()),
                   "outdated": helper_outdated(helper.get("version"), latest)},
        "execution_enabled": enabled, "learn_mode": learn,
        "limits": vars(limits), "spent_total": exposure.spent_total, "bets_today": exposure.bets_today,
        "budget_left": limits.budget_left(exposure.spent_total),  # None = no total limit
        "bet_request_learned": bet_op is not None,
        "bet_operation": bet_op.operation_name if bet_op else None,
        "multi_request_learned": multi_op is not None,
        "cashout_request_learned": cash_op is not None,
        "bet_list_learned": bool(bet_list_op),
        "orders_by_status": counts,
    }


class SettingsBody(BaseModel):
    execution_enabled: bool | None = None
    learn_mode: bool | None = None


@router.post("/settings")
async def settings(body: SettingsBody) -> dict[str, Any]:
    async with AsyncSessionFactory() as session:
        if body.execution_enabled is not None:
            await _put(session, "stake_execution_enabled", body.execution_enabled)
        if body.learn_mode is not None:
            await _put(session, "stake_learn_mode", body.learn_mode)
        await session.commit()
    return {"ok": True}


@router.get("/outcomes")
async def outcomes(q: str = "", main_markets: bool = True, limit: int = 120,
                   include_started: bool = False, linked_only: bool = True) -> list[dict[str, Any]]:
    """Outcomes seen on Stake, for matches in our leagues first (1X2 / totals / BTTS by default).
    Matches that have kicked off are left out unless include_started (their prices can't be bet), and so are
    fixtures not linked to one of our matches unless linked_only is off: a bet on one is always blocked before it
    is sent (code review R13)."""
    async with AsyncSessionFactory() as session:
        query = (select(StakeOutcome, StakeFixture)
                 .join(StakeFixture, StakeFixture.id == StakeOutcome.stake_fixture_id, isouter=True)
                 .order_by(StakeFixture.league_code.is_(None), StakeFixture.start_time, StakeOutcome.market_code,
                           StakeOutcome.specifiers, StakeOutcome.id)
                 .limit(limit))
        if linked_only:
            query = query.where(StakeFixture.match_id.is_not(None))
        if not include_started:
            query = query.where((StakeFixture.start_time.is_(None)) | (StakeFixture.start_time > func.now()))
        if main_markets:
            query = query.where(StakeOutcome.selection.is_not(None), StakeFixture.league_code.is_not(None),
                                (StakeOutcome.market_code != "18") | (StakeOutcome.specifiers == "total=2.5"))
        if q:
            like = f"%{q}%"
            query = query.where(StakeOutcome.fixture_name.ilike(like) | StakeOutcome.name.ilike(like)
                                | StakeOutcome.market_name.ilike(like))
        rows = (await session.execute(query)).all()
    return [{"outcome_id": o.outcome_id, "fixture": o.fixture_name, "market": o.market_name, "name": o.name,
             "selection": o.selection, "price": o.price, "active": o.active, "seen_at": o.seen_at,
             "league": f.league_code if f else None, "start_time": f.start_time if f else None,
             "match_id": f.match_id if f else None} for o, f in rows]


@router.get("/orders")
async def orders(limit: int = 50) -> list[dict[str, Any]]:
    async with AsyncSessionFactory() as session:
        rows = (await session.execute(select(StakeOrder).order_by(StakeOrder.id.desc()).limit(limit))).scalars()
        return [_order_json(o) for o in rows]


class NewOrder(BaseModel):
    outcome_id: str
    amount: float = 1.0
    min_price: float | None = None


@router.post("/orders")
async def create_order(body: NewOrder) -> dict[str, Any]:
    async with AsyncSessionFactory() as session:
        outcome = (await session.execute(select(StakeOutcome).where(
            StakeOutcome.outcome_id == body.outcome_id))).scalar_one_or_none()
        if outcome is None:
            raise HTTPException(404, "Unknown Stake outcome. Open the match on Stake with Learn mode on first.")
        try:
            order = await create_stake_order(session, outcome, body.amount, source="manual_test", auto_approve=False)
        except GuardrailError as exc:
            raise HTTPException(400, str(exc)) from exc
        await session.commit()
        return _order_json(order)


async def _transition(order_id: int, allowed: tuple[str, ...], new_status: str, **values: Any) -> dict[str, Any]:
    async with AsyncSessionFactory() as session:
        # Locked while it changes, so the helper taking it or an expiry can't overwrite this change (R6).
        order = await session.get(StakeOrder, order_id, with_for_update=True)
        if order is None:
            raise HTTPException(404, "Order not found")
        if order.status not in allowed:
            raise HTTPException(409, f"Order is {order.status}")
        order.status = new_status
        for key, value in values.items():
            setattr(order, key, value)
        await session.commit()
        return _order_json(order)


@router.post("/orders/{order_id}/approve")
async def approve(order_id: int) -> dict[str, Any]:
    return await _transition(order_id, ("pending_approval",), "approved", approved_at=datetime.now(UTC),
                             status_detail=APPROVED_BY_HAND)


@router.post("/orders/{order_id}/reject")
async def reject(order_id: int) -> dict[str, Any]:
    return await _transition(order_id, ("pending_approval", "approved"), "rejected",
                             finished_at=datetime.now(UTC), status_detail="Rejected by you")


# ----------------------------------------------------------------------------- helper

class Heartbeat(BaseModel):
    version: str
    host: str
    balances: dict[str, dict[str, float]] | None = None
    token_source: str | None = None
    error: str | None = None
    hook: dict[str, int] | None = None  # in-page listener counters (diagnostics only)
    user_id: str | None = None  # your Stake user id: only bet lists under it are yours (code review R13)


def helper_latest_version() -> str | None:
    """The helper version on disk (extension/manifest.json), i.e. what Chrome loads when the extension reloads."""
    try:
        return json.loads((PROJECT_ROOT / "extension" / "manifest.json").read_text(encoding="utf-8")).get("version")
    except (OSError, ValueError):
        return None


def version_tuple(version: str | None) -> tuple[int, ...]:
    try:
        return tuple(int(part) for part in (version or "").split("."))
    except ValueError:
        return ()


def helper_outdated(running: str | None, latest: str | None) -> bool:
    return bool(running and latest) and version_tuple(running) < version_tuple(latest)


def _self_update_flags() -> dict[str, Any]:
    """What the helper needs to update itself (stake.helper_self_update)."""
    if not cfg("stake.helper_self_update"):
        return {"latest_version": None}
    return {"latest_version": helper_latest_version(), "update_reload_seconds": cfg("stake.helper_update_reload_seconds"),
            "update_retry_minutes": cfg("stake.helper_update_retry_minutes")}


def _log_helper_changes(before: dict[str, Any], body: Heartbeat) -> None:
    """Helper connects, upgrades, starts or stops reporting an error: one event each (not one per heartbeat)."""
    log = logging.getLogger("sportsanalyzer.helper")
    seen = before.get("last_seen")
    gone = not seen or datetime.now(UTC) - datetime.fromisoformat(seen) > timedelta(minutes=cfg("logs.helper_silent_minutes"))
    if gone or before.get("version") != body.version:
        log.info("Stake helper connected (version %s, %s)", body.version, body.host,
                 extra={"context": {"version": body.version, "host": body.host, "token_source": body.token_source}})
    if body.error and body.error != before.get("error"):
        log.warning("Stake helper reports: %s", body.error)
    elif before.get("error") and not body.error:
        log.info("Stake helper error cleared (was: %s)", before.get("error"))


def kept_balances(before: dict[str, Any], balances: dict[str, Any] | None, now: str) -> tuple[Any, str | None]:
    """(balances, when they were read) to store. A heartbeat without a balance (a logged-out tab, a token refresh,
    a Stake hiccup) keeps the last good reading and its time: it must not switch the wallet cap or "only very sure"
    off (code review R2). Readings from before balances_at existed take the heartbeat time they came with."""
    if balances:
        return balances, now
    kept = before.get("balances")
    return kept, (before.get("balances_at") or (before.get("last_seen") if kept else None))


@router.post("/helper/heartbeat")
async def heartbeat(body: Heartbeat, request: Request) -> dict[str, Any]:
    if not getattr(request.state, "helper", False):
        # No helper secret (a helper older than v0.1.11, or not the helper at all): only what is needed to load the
        # new version. Nothing is stored and no Stake request is handed out (backend/api/guard.py, code review S1).
        return {"learn_mode": False, "execution_enabled": False, "bet_list_request": None, "price_requests": [],
                "result_requests": [], **_self_update_flags()}
    async with AsyncSessionFactory() as session:
        before = await _get(session, "stake_helper", {}) or {}
        _log_helper_changes(before, body)
        now = datetime.now(UTC).isoformat()
        balances, balances_at = kept_balances(before, body.balances, now)
        await _put(session, "stake_helper", {
            "last_seen": now, "version": body.version, "host": body.host,
            "balances": balances, "balances_at": balances_at, "token_source": body.token_source,
            "error": body.error, "hook": body.hook, "user_id": body.user_id or before.get("user_id"),
        })
        learn = bool(await _get(session, "stake_learn_mode", False))
        enabled = bool(await _get(session, "stake_execution_enabled", False))
        # Your Active bets once a minute; every stake.settled_list_minutes your Settled bets instead
        # (each real bet's result and each leg's result). Both read-only.
        bet_list_request = None
        active, settled = await bet_list_ops(session)
        op = settled if settled is not None and await _settled_list_due(session) else active
        if op is not None:
            variables = dict(op.sample_variables or {})
            if "limit" in variables:  # all of them, not just the first few
                variables["limit"] = cfg("stake.settled_list_limit") if op is settled else cfg("stake.active_list_limit")
            bet_list_request = {"operationName": op.operation_name, "query": op.query, "variables": variables}
        price_requests = await _price_requests_if_due(session)
        result_requests = await stake_result_requests(session)
        await session.commit()
    return {"learn_mode": learn, "execution_enabled": enabled, "poll_seconds": cfg("stake.helper_poll_seconds"),
            "request_timeout_seconds": cfg("stake.helper_request_timeout_seconds"),
            "watchdog_seconds": cfg("stake.helper_watchdog_seconds"),
            "bet_list_request": bet_list_request, "bet_list_every_seconds": cfg("stake.helper_bet_list_every_seconds"),
            "price_requests": price_requests, "result_requests": result_requests, **_self_update_flags()}


async def bet_list_ops(session: AsyncSession) -> tuple[StakeOperation | None, StakeOperation | None]:
    """(Active-bets request, Settled-bets request), both learned in Learn mode from My Bets.

    Until 2026-12-03 both shared one slot, so opening My Bets -> Settled replaced the Active list
    the helper refreshes. A Settled-looking request found in the Active slot is moved to its own
    slot and the Active slot falls back to stake.active_list_operation."""
    words = cfg("stake.settled_list_words")
    active_name = await _get(session, "stake_bet_list_op")
    settled_name = await _get(session, "stake_settled_list_op")
    wanted = {n for n in (active_name, settled_name, cfg("stake.active_list_operation")) if n}
    ops = {op.operation_name: op for op in (await session.execute(
        select(StakeOperation).where(StakeOperation.operation_name.in_(wanted)))).scalars()}
    active = ops.get(active_name) if active_name else None
    fallback = ops.get(cfg("stake.active_list_operation"))
    if fallback is not None and is_settled_list(fallback.sample_variables, words):
        fallback = None
    if active is not None and is_settled_list(active.sample_variables, words):
        if not settled_name:
            settled_name = active.operation_name
            await _put(session, "stake_settled_list_op", settled_name)
        active = fallback
        if fallback is not None:
            await _put(session, "stake_bet_list_op", fallback.operation_name)
    elif active is None:
        active = fallback
    return active, ops.get(settled_name) if settled_name else None


async def _settled_list_due(session: AsyncSession) -> bool:
    last = await _get(session, "stake_settled_list_at")
    return not last or datetime.now(UTC) - datetime.fromisoformat(last) >= timedelta(
        minutes=cfg("stake.settled_list_minutes"))


def takes_variable(query: str | None, name: str) -> bool:
    """Whether a learned query declares this variable (Stake refuses a request with one it doesn't declare)."""
    return re.search(rf"\${re.escape(name)}\s*:", query or "") is not None


async def _price_requests_if_due(session) -> list[dict[str, Any]] | None:
    """Stake's own tournament request for each league, once every stake.price_refresh_minutes.
    Built from the request learned in Learn mode (same query; only the league, the market group and how many matches
    and markets to list change). Without a number of matches Stake's query lists the first 10 of a league."""
    last = await _get(session, "stake_price_refresh_at")
    now = datetime.now(UTC)
    if last and now - datetime.fromisoformat(last) < timedelta(minutes=cfg("stake.price_refresh_minutes")):
        return None
    op = (await session.execute(select(StakeOperation).where(
        StakeOperation.operation_name == cfg("stake.price_refresh_operation")))).scalar_one_or_none()
    if op is None:
        return None
    previous = await _get(session, "stake_price_refresh_result") or {}
    if previous.get("asked") and not previous.get("answers"):
        # The helper drops an answer without data (a refused request), so nothing else would show it.
        logging.getLogger("sportsanalyzer.helper").warning(
            "Stake answered none of the %d price requests of the last refresh: prices are not being updated",
            previous["asked"])
    matches = cfg("stake.price_refresh_fixture_limit") if takes_variable(op.query, "limit") else None
    requests = []
    for league in cfg("leagues"):
        if not league.get("stake_slug"):
            continue
        category, tournament = league["stake_slug"].split("/", 1)
        limits = cfg("stake.price_refresh_market_limits") or {}
        for group in cfg("stake.price_refresh_groups"):
            variables = {**(op.sample_variables or {}), "sport": cfg("stake.price_refresh_sport"),
                         "category": category, "tournament": tournament, "group": group}
            if matches is not None:
                variables["limit"] = matches
            if group in limits and "marketLimit" in variables:
                variables["marketLimit"] = limits[group]
            requests.append({"operationName": op.operation_name, "query": op.query, "variables": variables})
    await _put(session, "stake_price_refresh_at", now.isoformat())
    await _put(session, "stake_price_refresh_result", {
        "started_at": now.isoformat(), "at": None, "asked": len(requests), "answers": 0, "fixture_limit": matches,
        "fixtures": 0, "outcomes": 0, "leagues": {}})
    return requests or None


def add_price_answer(total: dict[str, Any], data: dict[str, Any], fixtures: list[dict[str, Any]], outcomes: int,
                     now: datetime) -> str | None:
    """Adds one answer (one league and market group) to the running totals of this refresh. Returns a warning when
    the list was cut off at the number of matches we asked for while matches we could bet on may be missing."""
    tournament = data.get("slugTournament") or {}
    slugs = ((tournament.get("category") or {}).get("slug"), tournament.get("slug"))
    league = "/".join(str(slug) for slug in slugs if slug) or "?"  # as stake_slug in the settings
    listed = tournament.get("activeFixtureCount")
    leagues = total.setdefault("leagues", {})
    seen = leagues.get(league) or {"listed": None, "read": 0}
    limit, read = total.get("fixture_limit"), len(fixtures)
    last = max((f["start_time"] for f in fixtures if f.get("start_time")), default=None)
    cut_off = bool(limit and read >= limit and isinstance(listed, int) and listed > read
                   and last is not None and last < now + timedelta(days=cfg("strategies.lookahead_days")))
    row = {"listed": listed if isinstance(listed, int) else seen["listed"], "read": max(seen["read"], read),
           "cut_off": cut_off or bool(seen.get("cut_off"))}
    leagues[league] = row
    total.update(at=now.isoformat(), answers=(total.get("answers") or 0) + 1,
                 fixtures=sum(r["read"] for r in leagues.values()), outcomes=(total.get("outcomes") or 0) + outcomes)
    if not cut_off or seen.get("cut_off"):
        return None  # said once per league and refresh
    return (f"Stake lists {row['listed']} matches in {league} but only the first {read} were read, up to "
            f"{last:%a %d %b}: raise stake.price_refresh_fixture_limit")


class PriceAnswer(BaseModel):
    data: dict[str, Any] | None = None


@router.post("/helper/prices")
async def helper_prices(body: PriceAnswer) -> dict[str, Any]:
    """One answer to a price-refresh request: fixtures and prices (no Learn mode needed; read-only)."""
    data = _scrub(body.data or {})
    fixtures, outcomes = parse_payload(data)
    async with AsyncSessionFactory() as session:
        await store_parsed(session, fixtures, outcomes)
        await link_stake_fixtures(session)
        total = dict(await _get(session, "stake_price_refresh_result") or {})
        if warning := add_price_answer(total, data, fixtures, len(outcomes), datetime.now(UTC)):
            logging.getLogger("sportsanalyzer.helper").warning(warning)
        await _put(session, "stake_price_refresh_result", total)
        await session.commit()
    return {"fixtures": len(fixtures), "outcomes": len(outcomes)}


class ResultAnswer(BaseModel):
    fixture_id: str
    data: dict[str, Any] | None = None


@router.post("/helper/results")
async def helper_results(body: ResultAnswer) -> dict[str, Any]:
    """Stake's fixture page for one finished fixture: the final score (read-only; never bets)."""
    async with AsyncSessionFactory() as session:
        result = await apply_stake_answer(session, body.fixture_id, _scrub(body.data or {}))
        await session.commit()
    return result


class Captured(BaseModel):
    operations: list[dict[str, Any]] = []
    responses: list[dict[str, Any]] = []


@router.post("/helper/captured")
async def captured(body: Captured) -> dict[str, Any]:
    async with AsyncSessionFactory() as session:
        if not await _get(session, "stake_learn_mode", False):
            return {"stored": 0, "outcomes": 0, "note": "Learn mode is off"}
        stored = 0
        for op in body.operations:
            query = str(op.get("query") or "")
            described = describe_operation(op.get("operationName"), query)
            if described is None:
                continue
            name, kind = described
            name = template_name(name, kind, op.get("variables") or {})
            statement = insert(StakeOperation).values(
                operation_name=name[:128], kind=kind, query=query, sample_variables=_scrub(op.get("variables") or {}))
            await session.execute(statement.on_conflict_do_update(
                index_elements=["operation_name"],
                set_={"query": statement.excluded.query, "sample_variables": statement.excluded.sample_variables,
                      "seen_count": StakeOperation.seen_count + 1, "last_seen_at": func.now()}))
            stored += 1
        outcomes_seen = 0
        raw_repo = PostgresRawPayloadRepository(session)
        for response in body.responses:
            data = _scrub(response.get("data"))
            fixtures, outcomes = parse_payload(data)
            bets = parse_sport_bets(data, await _owner_id(session))
            if data and (fixtures or outcomes or bets):
                # Raw first, like every other source: kept untouched so Stake's fixture/market
                # structure can be parsed properly (and re-parsed later) without re-capturing. Only answers
                # that carry fixtures, prices or your own bets are kept: account, wallet and profile answers
                # are not (code review S7).
                described = describe_operation(response.get("operationName"), "")
                name = (response.get("operationName") or (described[0] if described else None)
                        or next(iter(data), "unknown"))
                await raw_repo.store_if_new(RawPayload.from_request_context(
                    ProviderRequestContext(provider_name="stake", endpoint=f"graphql/{name}"[:200],
                                           requested_at=datetime.now(UTC), request_id=str(uuid4())),
                    data))
            await store_parsed(session, fixtures, outcomes)
            outcomes_seen += len(outcomes)
            if bets:
                await _store_stake_bets(session, bets)
                if response.get("operationName"):  # remember it: the helper re-runs it
                    # My Bets -> Active (refreshed every minute) or another own-bets list such as
                    # Settled (refreshed every stake.settled_list_minutes, for results).
                    key = "stake_bet_list_op" if active_bet_list(data) is not None else "stake_settled_list_op"
                    await _put(session, key, response["operationName"])
        await link_stake_fixtures(session)
        await session.commit()
    return {"stored": stored, "outcomes": outcomes_seen}


@router.post("/helper/next")
async def next_order() -> dict[str, Any]:
    """Hand the next approved order to the helper, if every guardrail still allows it.

    Cash-outs go first: they only take money off the table and don't wait for Execution (code review R13). Each bet
    is then checked again: its strategy and the approval threshold (R7), every leg on Stake, and its price (R3). An
    order the owner approved by hand waits through problems that can clear up before kick-off (a suspended market, a
    price that fell); everything else that fails is blocked, and its slip is voided at the next settle."""
    from backend.core import shutdown
    from backend.execution.bettable import order_problems

    if shutdown.stopping():  # Stop everything was pressed: nothing new goes out
        return {"order": None, "reason": "the app is stopping"}
    limits = Limits.from_env()
    async with AsyncSessionFactory() as session:
        # An order "sent" but never answered becomes "unknown" (never re-sent: it may have gone through; R1).
        await sweep_unanswered(session)
        # skip_locked: an order a cancel or an expiry is changing right now is left alone, not waited for (R6)
        queue = (await session.execute(select(StakeOrder).where(StakeOrder.status == "approved")
                                       .order_by(StakeOrder.kind != "cashout", StakeOrder.approved_at)
                                       .with_for_update(skip_locked=True))).scalars().all()
        enabled = bool(await _get(session, "stake_execution_enabled", False))
        reason = None
        for order in queue:
            if order.kind == "cashout":
                # Your own click. The helper presses Stake's own Cashout button: Stake's exact value, Stake's own flow.
                order.status, order.sent_at = "sent", datetime.now(UTC)
                await session.commit()
                preview = order.request_preview or {}
                return {"order": {"id": order.id, "kind": "cashout", "description": order.description,
                                  "iid": preview.get("iid"), "bet_id": preview.get("bet_id"),
                                  "estimate": preview.get("estimate")}}
            if not enabled:
                reason = "Execution is off"
                break  # left approved; they go out once Execution is on
            op = await bet_operation(session, multi=order.kind == "multi")
            if op is None:
                reason = "Bet request not learned yet"
                continue
            stop = await dispatch_problem(session, order, limits)  # the strategy or the threshold changed since (R7)
            if stop is not None:
                order.status, order.status_detail = stop
                if order.status == "rejected":
                    order.finished_at = datetime.now(UTC)
                else:
                    order.approved_at = None
                reason = order.status_detail
                continue
            # Every leg right before sending: open on Stake, not kicked off, same fixture; then the price (R3).
            check = await order_problems(session, list(order.outcome_ids or []) if order.kind == "multi"
                                         else [order.outcome_id])
            price = None if check.problems else await price_problem(session, order, check.price)
            problems = check.problems + ([price] if price else [])
            if problems:
                text = "; ".join(problems)
                if order.status_detail != AUTO_APPROVED and (check.can_clear or not check.problems):
                    # approved by you: it waits (until kick-off, when settle expires it) rather than being lost
                    order.status_detail = f"{HELD_PREFIX}{text}"[:500]
                else:
                    order.status, order.finished_at = "blocked", datetime.now(UTC)
                    order.status_detail = f"Not sent: {text}"[:500]
                reason = text
                continue
            try:
                check_dispatch(order.amount, order.currency, limits, await _exposure(session), enabled)
                outcome = order.outcome_ids if order.kind == "multi" else order.outcome_id
                request = build_bet_request(op.operation_name.replace(MULTI_SUFFIX, ""), op.query,
                                            op.sample_variables, outcome, order.amount, order.currency,
                                            identifier_seed=order_seed(order))
            except (GuardrailError, TemplateError) as exc:
                order.status, order.status_detail, order.finished_at = "blocked", str(exc), datetime.now(UTC)
                reason = str(exc)
                continue
            order.status, order.sent_at, order.request_preview = "sent", datetime.now(UTC), request["variables"]
            await session.commit()
            return {"order": {"id": order.id, "description": order.description, "amount": order.amount,
                              "currency": order.currency, "min_price": order.min_price, "request": request}}
        await session.commit()
        return {"order": None, **({"reason": reason} if reason else {})}


class OrderResult(BaseModel):
    response: dict[str, Any] | None = None
    error: str | None = None


@router.post("/helper/orders/{order_id}/result")
async def order_result(order_id: int, body: OrderResult) -> dict[str, Any]:
    """The helper's answer for an order it was given. Late answers (the order already "unknown", or given up) are
    still taken, and an answer that comes again changes nothing, so the helper can retry until it gets through (R1)."""
    async with AsyncSessionFactory() as session:
        order = await session.get(StakeOrder, order_id, with_for_update=True)  # one change at a time (R6)
        if order is None:
            raise HTTPException(404, "Order not found")
        if order.status in ("pending_approval", "approved", "blocked", "rejected"):
            raise HTTPException(409, f"Order is {order.status}: it was never sent")
        response = _scrub(body.response or {})
        now = datetime.now(UTC)
        if order.kind == "cashout":
            if order.status != "sent":
                return _order_json(order)  # already decided
            data = (body.response or {}).get("data") or {}
            result = data.get("cashoutSportBet") if isinstance(data, dict) else None
            ok = bool(result) and not (body.response or {}).get("errors")
            if ok:
                payout = result.get("payout")
                order.status = "placed"
                order.status_detail = f"Cashed out for ₹{payout:g}" if isinstance(payout, int | float) else "Cashed out"
                order.placed_price = payout if isinstance(payout, int | float) else None
            else:
                message = bet_result(response)[2] if body.response else (body.error or "Error")
                order.status, order.status_detail = "failed", body.error or message
            order.response, order.finished_at = response, now
            await session.commit()
            return _order_json(order)

        state, bet_id, message = classify_answer(body.response, body.error)
        if order.status == "placed" or (state != "placed" and order.status == "failed"):
            return _order_json(order)  # the same answer again, or nothing new
        if state == "placed":
            was = order.status
            order.status, order.stake_bet_id, order.finished_at = "placed", bet_id, now
            order.status_detail = message if was == "sent" else f"Placed (Stake's answer came late; was {was})"
            await record_placed_price(session, order, placed_multiplier(body.response))
            if was == "failed":  # given up on, but Stake did take it: its slip is real money again
                await reopen_voided_slip(session, order)
        elif state == "failed":
            order.status, order.status_detail, order.finished_at = "failed", message, now
        else:  # no clear answer: Stake may have taken it; matched against your Stake bets (reconcile)
            order.status = "unknown"
            order.status_detail = f"{message}: matching it against your Stake bets (it is never sent again)"
        order.response = response or order.response
        await session.commit()
        return _order_json(order)


# ----------------------------------------------------------------------------- your Stake bets, payouts, cash-out

async def _store_stake_bets(session: AsyncSession, bets: list[dict[str, Any]]) -> None:
    for b in bets:
        values = {**b}
        values["placed_at"] = parse_start(values.pop("placed_at", None))  # Stake uses "Wed, 25 Nov 2026 12:11:39 GMT"
        statement = insert(StakeBet).values(**values)
        await session.execute(statement.on_conflict_do_update(
            index_elements=["id"], set_={k: statement.excluded[k] for k in values if k != "id"}))


class BetList(BaseModel):
    data: dict[str, Any] | None = None


@router.post("/helper/bets")
async def helper_bets(body: BetList) -> dict[str, Any]:
    """The helper re-runs your Stake "My Bets" request every minute (Active, or every few minutes
    Settled); this stores the result. Results per bet and per leg are read from it by
    backend/bet_results.py at the next cycle."""
    data = _scrub(body.data or {})
    listed = active_bet_list(data)
    closed = 0
    async with AsyncSessionFactory() as session:
        bets = parse_sport_bets(data, await _owner_id(session))
        await _store_stake_bets(session, bets)
        if listed is None:  # not the Active list: the Settled one was read
            await _put(session, "stake_settled_list_at", datetime.now(UTC).isoformat())
        else:  # orders with no answer are given up only once this list has been read well after them (R1)
            await _put(session, "stake_active_list_at", datetime.now(UTC).isoformat())
        # A bet that has left Stake's active list is settled (or cashed out). Only trust a full
        # list: one that is really the active list and shorter than the requested page size.
        if listed is not None and len(listed) < cfg("stake.active_list_limit"):
            seen = {b["id"] for b in bets}
            for bet in (await session.execute(select(StakeBet))).scalars().all():
                if bet.id not in seen and _is_open(bet):
                    bet.active, bet.status = False, "closed"
                    closed += 1
        await session.commit()
    return {"bets": len(bets), "closed": closed}


def _is_open(b: StakeBet) -> bool:
    if b.active is not None:
        return bool(b.active)
    return (b.status or "").lower() in ("active", "pending", "open", "confirmed")


@router.get("/bets")
async def stake_bets(open_only: bool = True) -> list[dict[str, Any]]:
    async with AsyncSessionFactory() as session:
        rows = (await session.execute(select(StakeBet).order_by(StakeBet.placed_at.desc().nulls_last()))).scalars().all()
    out = []
    for b in rows:
        if open_only and not _is_open(b):
            continue
        amount = b.amount or 0.0
        view = cashout_view(b.raw or {})
        legs = view["legs"]
        title = (f"{len(legs)}-leg multi" if len(legs) > 1
                 else f"{(legs[0]['selection'] if legs else None) or b.description or b.id}")
        out.append({
            "id": b.id, "status": b.status, "open": _is_open(b), "amount": amount, "currency": b.currency,
            "title": title, "legs": legs, "placed_at": b.placed_at, "updated_at": b.updated_at,
            "potential_payout": round(amount * b.potential_multiplier, 2) if b.potential_multiplier else None,
            "cashout_available": view["available"], "cashout_reason": view["reason"],
            "cashout_estimate": (round(amount * view["estimate_multiplier"], 2)
                                 if view["estimate_multiplier"] is not None else None),
        })
    return out


@router.post("/bets/{bet_id}/cashout")
async def cashout(bet_id: str) -> dict[str, Any]:
    """Your click: the helper opens the bet on Stake and presses Stake's own Cashout button."""
    async with AsyncSessionFactory() as session:
        bet = await session.get(StakeBet, bet_id)
        if bet is None or not _is_open(bet):
            raise HTTPException(404, "No open Stake bet with that id")
        view = cashout_view(bet.raw or {})
        if not view["available"]:
            raise HTTPException(409, f"Stake isn't offering a cash-out right now: {view['reason']}")
        busy = (await session.execute(select(func.count()).select_from(StakeOrder).where(
            StakeOrder.kind == "cashout", StakeOrder.target_bet_id == bet_id,
            StakeOrder.status.in_(["approved", "sent"])))).scalar_one()
        if busy:
            raise HTTPException(409, "A cash-out for this bet is already in progress")
        legs = view["legs"]
        title = f"{len(legs)}-leg multi" if len(legs) > 1 else (legs[0]["selection"] if legs else bet.id)
        estimate = round((bet.amount or 0) * view["estimate_multiplier"], 2) if view["estimate_multiplier"] else None
        try:
            order = await create_cashout_order(session, bet, title, estimate)
        except TemplateError as exc:
            raise HTTPException(409, str(exc)) from exc
        await session.commit()
        return _order_json(order)


@router.get("/exposure")
async def exposure() -> dict[str, Any]:
    """What is in play right now: stakes and estimated total payout, real (Stake) and paper."""
    async with AsyncSessionFactory() as session:
        real = [b for b in (await session.execute(select(StakeBet))).scalars().all() if _is_open(b)]
        paper = (await session.execute(select(StrategyBet).where(
            StrategyBet.status == "open", StrategyBet.mode == "paper"))).scalars().all()
        pending = (await session.execute(select(StakeOrder).where(
            StakeOrder.status.in_(["pending_approval", "approved", "sent"]), StakeOrder.kind != "cashout"))).scalars().all()
    real_stake = sum(b.amount or 0 for b in real)
    real_payout = sum((b.amount or 0) * (b.potential_multiplier or 0) for b in real)
    real_cashout = 0.0
    for b in real:
        view = cashout_view(b.raw or {})
        if view["estimate_multiplier"] is not None:
            real_cashout += (b.amount or 0) * view["estimate_multiplier"]
    return {
        "real": {"bets": len(real), "stake": round(real_stake, 2), "potential_payout": round(real_payout, 2),
                 "cashout_value": round(real_cashout, 2)},
        "pending_orders": {"count": len(pending), "stake": round(sum(o.amount for o in pending), 2),
                           "potential_payout": round(sum(o.amount * (o.price_at_creation or 0) for o in pending), 2)},
        "paper": {"bets": len(paper), "stake": round(sum(b.stake for b in paper), 2),
                  "potential_payout": round(sum(b.stake * b.price for b in paper), 2)},
    }
