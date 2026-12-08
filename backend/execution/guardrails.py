"""Money safety rules for real Stake bets. Enforced by the local app, not by the browser helper.

Every check runs again at the moment a bet is handed to the helper, so a stale approval
or a changed setting can never push a bet past the limits.

Optional limits from .env. A limit that is missing (or blank) is not applied; the owner removed the per-bet, total and
daily limits on 2026-12-05, so real stakes are capped only by the Stake wallet and STAKE_APPROVAL_ABOVE:
    STAKE_MAX_BET=1              per bet, in STAKE_CURRENCY
    STAKE_TEST_BUDGET=20         total that may ever be sent to Stake
    STAKE_MAX_BETS_PER_DAY=10
    STAKE_APPROVAL_ABOVE=3000    bets above this always wait for your click, even in Auto mode; when missing,
                                 stake.default_approval_above in config/settings.toml applies (never "no approval")
A value that isn't a finite number of 0 or more ("abc", "nan", "inf", "-5") blocks every real bet, with a
message saying which, rather than being ignored (code review R13).
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from backend.core.settings import cfg

LIMIT_NAMES = {"max_bet": "STAKE_MAX_BET", "budget": "STAKE_TEST_BUDGET", "max_bets_per_day": "STAKE_MAX_BETS_PER_DAY",
               "approval_above": "STAKE_APPROVAL_ABOVE"}


@dataclass(frozen=True)
class Limits:
    max_bet: float | None  # None = no per-bet limit
    budget: float | None  # None = no total limit
    max_bets_per_day: int | None  # None = no daily limit
    currency: str
    approval_above: float | None = None  # from .env, else stake.default_approval_above
    invalid: tuple[str, ...] = ()  # .env names whose value isn't a number

    @classmethod
    def from_env(cls) -> Limits:
        invalid: list[str] = []

        def number(field: str) -> float | None:
            name = LIMIT_NAMES[field]
            raw = os.getenv(name, "").strip()
            if not raw:
                return None
            try:
                value = float(raw)
            except ValueError:
                value = math.nan
            if not math.isfinite(value) or value < 0:  # "nan" or "inf" would silently switch a limit off (R13)
                invalid.append(name)
                return None
            return value

        per_day = number("max_bets_per_day")
        return cls(
            max_bet=number("max_bet"),
            budget=number("budget"),
            max_bets_per_day=int(per_day) if per_day is not None else None,
            currency=(os.getenv("STAKE_CURRENCY", "inr").strip().lower() or "inr"),
            approval_above=approval if (approval := number("approval_above")) is not None
            else float(cfg("stake.default_approval_above")),
            invalid=tuple(invalid),
        )

    def budget_left(self, spent_total: float) -> float | None:
        return None if self.budget is None else max(0.0, self.budget - spent_total)


@dataclass(frozen=True)
class Exposure:
    spent_total: float  # amount already sent or placed (all time)
    bets_today: int


class GuardrailError(ValueError):
    """A bet that must not be placed. The message is shown on the dashboard."""


def check_new_order(amount: float, currency: str, limits: Limits) -> None:
    if limits.invalid:
        raise GuardrailError(f"{', '.join(limits.invalid)} in .env is not a usable number: fix or remove it.")
    if amount <= 0:
        raise GuardrailError("Stake must be more than zero.")
    if currency.lower() != limits.currency:
        raise GuardrailError(f"Only {limits.currency.upper()} bets are allowed.")
    if limits.max_bet is not None and amount > limits.max_bet:
        raise GuardrailError(f"₹{amount:g} is above the per-bet limit of ₹{limits.max_bet:g}.")


def check_dispatch(amount: float, currency: str, limits: Limits, exposure: Exposure, enabled: bool) -> None:
    """Final gate before a bet goes to the helper."""
    if not enabled:
        raise GuardrailError("Execution is switched off on the Stake page.")
    check_new_order(amount, currency, limits)
    if limits.budget is not None and exposure.spent_total + amount > limits.budget + 1e-9:
        raise GuardrailError(
            f"Budget reached: ₹{exposure.spent_total:g} of ₹{limits.budget:g} already used.")
    if limits.max_bets_per_day is not None and exposure.bets_today >= limits.max_bets_per_day:
        raise GuardrailError(f"Daily limit reached ({limits.max_bets_per_day} bets).")


def needs_approval(amount: float, limits: Limits) -> bool:
    """Large bets always wait for a human click, whatever the strategy's mode."""
    return limits.approval_above is not None and amount > limits.approval_above


def day_start(now: datetime | None = None) -> datetime:
    """Midnight of the owner's day (app.day_timezone), as a UTC time: the one day boundary for every daily count."""
    local = (now or datetime.now(UTC)).astimezone(ZoneInfo(cfg("app.day_timezone")))
    return local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
