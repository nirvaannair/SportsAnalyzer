"""Strategy maths: bankroll with compounding, stake sizing, picking and settling bets.

Pure functions only (no database), so every money rule is unit-tested.

Compounding: each strategy has a pot (money it bets from) and a banked amount.
When a bet wins, `reinvest_pct`% of the profit goes back into the pot and the rest is
banked (locked away). A losing stake comes out of the pot. 100% = full compounding,
0% = flat (all winnings banked).
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from backend.core.settings import cfg

MARKETS = ("1x2", "ou25", "btts")
SELECTIONS = {"1x2": ("home", "draw", "away"), "ou25": ("over", "under"), "btts": ("yes", "no")}


@dataclass(frozen=True)
class Bankroll:
    pot: float  # available to bet (before open stakes)
    banked: float  # locked profit
    open_stakes: float
    peak_pot: float
    profit: float  # total settled profit

    @property
    def available(self) -> float:
        return max(0.0, self.pot - self.open_stakes)

    @property
    def drawdown_pct(self) -> float:
        return 0.0 if self.peak_pot <= 0 else max(0.0, (self.peak_pot - self.pot) / self.peak_pot * 100)


def bankroll(start: float, reinvest_pct: float, settled_profits: Iterable[float],
             open_stakes: Iterable[float] = (), peak_from: int = 0) -> Bankroll:
    """Replay settled profits in order (oldest first). The peak counts from the `peak_from`-th profit on (Resume
    resets it to the pot at that point), so the drawdown stop measures only what was lost since."""
    share = min(max(reinvest_pct, 0.0), 100.0) / 100.0
    profits = list(settled_profits)
    pot, banked, peak, total = start, 0.0, start, 0.0
    for i, p in enumerate(profits):
        if i == peak_from:
            peak = pot
        total += p
        if p > 0:
            pot += p * share
            banked += p * (1 - share)
        else:
            pot += p
        peak = max(peak, pot)
    if peak_from >= len(profits):
        peak = pot
    return Bankroll(pot=round(pot, 2), banked=round(banked, 2), open_stakes=round(sum(open_stakes), 2),
                    peak_pot=round(peak, 2), profit=round(total, 2))


def kelly_fraction_full(p: float, price: float) -> float:
    """Full Kelly share of bankroll for a bet at decimal `price` with win probability p."""
    if price <= 1:
        return 0.0
    return max(0.0, (p * price - 1) / (price - 1))


def round_down(amount: float, step: float) -> float:
    """`amount` rounded down to a whole number of `step`s (Stake's stake increment), never up: a stake never goes
    above what the pot, the wallet or a limit allows."""
    if step <= 0:
        return amount
    decimals = max(0, -math.floor(math.log10(step)))
    return round(math.floor(amount / step + 1e-9) * step, decimals)


def stake_size(kind: str, available: float, p: float, price: float, *, stake_pct: float,
               kelly_fraction: float, max_stake: float) -> float:
    """Stake in ₹, rounded down to whole rupees; 0 means "don't bet"."""
    if kind == "kelly":
        raw = kelly_fraction * kelly_fraction_full(p, price) * available
    else:  # flat: a fixed share of the current pot (compounds automatically as the pot grows)
        raw = stake_pct / 100.0 * available
    stake = min(raw, max_stake, available)
    stake = float(int(stake))  # whole rupees
    return stake if stake >= cfg("strategies.min_stake") else 0.0


@dataclass(frozen=True)
class Candidate:
    match_id: int
    market: str
    selection: str
    p: float
    price: float
    price_source: str
    outcome_id: str | None  # Stake outcome, needed for real bets
    p_raw: float | None = None  # the model's own chance, before the selected-pick correction (p is what bets use)
    # Simple setup: the lowest and highest chance the check models give this pick (after their own correction),
    # and how many of them have it. None when not checked.
    models_low: float | None = None
    models_high: float | None = None
    models_n: int = 0
    p_untempered: float | None = None  # p_raw before the forward-test temperature (code review L9)

    @property
    def edge(self) -> float:
        return self.p * self.price - 1

    @property
    def own_edge(self) -> float:
        """Value by the model's own chance, before the selected-pick correction."""
        return (self.p if self.p_raw is None else self.p_raw) * self.price - 1


def very_sure(picks: Iterable[Any], min_chance: float, min_edge: float) -> list[Any]:
    """Only the picks (singles or whole multi slips) the models are very sure of and that are still value:
    chance (after the selected-pick correction) >= min_chance and chance x price - 1 >= min_edge."""
    return [c for c in picks if c.p >= min_chance and c.edge >= min_edge]


def best_per_market(candidates: Iterable[Candidate]) -> list[Candidate]:
    """At most one selection per match and market: the one with the biggest edge."""
    best: dict[tuple[int, str], Candidate] = {}
    for c in candidates:
        key = (c.match_id, c.market)
        if key not in best or c.edge > best[key].edge:
            best[key] = c
    return sorted(best.values(), key=lambda c: c.edge, reverse=True)


def ineligible_reasons(c: Candidate, *, min_edge: float, min_price: float, max_price: float,
                       markets: Iterable[str], real_money: bool, min_prob: float = 0.0,
                       max_prob: float = 1.0) -> list[str]:
    """Every strategy rule this selection fails (empty = it may be bet): "market", "band" (confidence band),
    "price" (odds range), "edge" (value) and "outcome" (real bets need a Stake outcome to bet on)."""
    failed = []
    if c.market not in set(markets):
        failed.append("market")
    if not (min_prob <= c.p <= max_prob):
        failed.append("band")
    if not (min_price <= c.price <= max_price):
        failed.append("price")
    if c.edge < min_edge:
        failed.append("edge")
    if real_money and not c.outcome_id:
        failed.append("outcome")
    return failed


def eligible(c: Candidate, *, min_edge: float, min_price: float, max_price: float,
             markets: Iterable[str], real_money: bool, min_prob: float = 0.0, max_prob: float = 1.0) -> bool:
    """Value check plus the strategy's confidence band (e.g. only 20-60% outcomes)."""
    return not ineligible_reasons(c, min_edge=min_edge, min_price=min_price, max_price=max_price, markets=markets,
                                  real_money=real_money, min_prob=min_prob, max_prob=max_prob)


def won(market: str, selection: str, home_goals: int, away_goals: int) -> bool:
    if market == "1x2":
        result = "home" if home_goals > away_goals else "draw" if home_goals == away_goals else "away"
        return selection == result
    if market == "ou25":
        return (home_goals + away_goals >= 3) == (selection == "over")
    if market == "btts":
        return (home_goals > 0 and away_goals > 0) == (selection == "yes")
    raise ValueError(f"Unknown market {market}")


def settle_profit(stake: float, price: float, is_win: bool) -> float:
    return round(stake * (price - 1), 2) if is_win else -stake


@dataclass(frozen=True)
class Multi:
    legs: tuple[Candidate, ...]

    @property
    def p(self) -> float:
        result = 1.0
        for leg in self.legs:
            result *= leg.p
        return result

    @property
    def price(self) -> float:
        result = 1.0
        for leg in self.legs:
            result *= leg.price
        return round(result, 3)

    @property
    def edge(self) -> float:
        return self.p * self.price - 1


def build_multi(candidates: Iterable[Candidate], legs: int, *, min_leg_edge: float = 0.0,
                min_edge: float = 0.0) -> Multi | None:
    """Best `legs` selections from different matches, each with positive value; None if not worth it.

    Legs from different matches are treated as independent (no same-match combinations).
    """
    chosen: list[Candidate] = []
    used: set[int] = set()
    for c in sorted(candidates, key=lambda c: c.edge, reverse=True):
        if c.match_id in used or c.edge < min_leg_edge:
            continue
        chosen.append(c)
        used.add(c.match_id)
        if len(chosen) == legs:
            break
    if len(chosen) < max(2, legs):
        return None
    multi = Multi(tuple(chosen))
    return multi if multi.edge >= min_edge else None


def multi_result(leg_results: Iterable[bool | None]) -> bool | None:
    """Won only if every leg won; lost as soon as any leg lost; None while undecided."""
    results = list(leg_results)
    if any(r is False for r in results):
        return False
    if all(r is True for r in results):
        return True
    return None


def build_target_multi(candidates: Iterable[Candidate], target_odds: float, *, tolerance: float,
                       min_legs: int, max_legs: int, price_step: float, min_edge: float = 0.0) -> Multi | None:
    """The best slip whose total odds land within `tolerance` of `target_odds`.

    Looks at every candidate (one leg per match at most) and keeps, for each number of legs and each
    total-odds level (log odds rounded to `price_step`), the combination with the highest chance of
    winning. Among slips inside the odds window it returns the one with the highest expected value
    (chance x odds), so a slip that pays a little more or less than the target can still win if the
    models like it more. None when nothing fits or the best slip's value is below `min_edge`.
    """
    import math

    lo, hi = math.log(target_odds * (1 - tolerance)), math.log(target_odds * (1 + tolerance))
    states = _slip_states(candidates, hi, max_legs, price_step)
    best_multi: Multi | None = None
    for (n, _), (_, legs) in states.items():
        if n < min_legs:
            continue
        multi = Multi(legs)
        if not lo <= math.log(multi.price) <= hi:
            continue
        if best_multi is None or multi.p * multi.price > best_multi.p * best_multi.price:
            best_multi = multi
    return best_multi if best_multi is not None and best_multi.edge >= min_edge else None


def _slip_states(candidates: Iterable[Candidate], hi: float, max_legs: int,
                 price_step: float) -> dict[tuple[int, int], tuple[float, tuple[Candidate, ...]]]:
    """For each number of legs and total-odds level (log odds rounded to `price_step`, at most `hi`), the
    combination (one leg per match at most) with the highest chance of winning: (sum of log chances, legs)."""
    import math

    by_match: dict[int, list[Candidate]] = {}
    for c in candidates:
        if c.price > 1 and c.p > 0 and math.log(c.price) <= hi:
            by_match.setdefault(c.match_id, []).append(c)
    states: dict[tuple[int, int], tuple[float, tuple[Candidate, ...]]] = {(0, 0): (0.0, ())}
    for options in by_match.values():
        updates: dict[tuple[int, int], tuple[float, tuple[Candidate, ...]]] = {}
        for (n, level), (logp, legs) in states.items():
            if n >= max_legs:
                continue
            for c in options:
                new_level = level + round(math.log(c.price) / price_step)
                if new_level * price_step > hi:
                    continue
                key, value = (n + 1, new_level), logp + math.log(c.p)
                best = updates.get(key) or states.get(key)
                if best is None or value > best[0]:
                    updates[key] = (value, (*legs, c))
        for key, value in updates.items():
            if key not in states or value[0] > states[key][0]:
                states[key] = value
    return states


def best_chance_multi(candidates: Iterable[Candidate], max_odds: float, *, min_legs: int, max_legs: int,
                      price_step: float, prefer_more: bool = False) -> Multi | None:
    """The simple setup: the slip with the HIGHEST CHANCE OF WINNING whose total odds are AT MOST `max_odds`, with
    min_legs to max_legs matches (both = the owner's "N matches"), one leg per match at most, any market.

    Owner, 2026-12-09: the total odds are a ceiling, not a floor ("Total odds at max"): the likeliest picks are taken
    as long as the slip stays at or under those odds. Value is checked per leg before this (engine.leg_value_floor,
    owner 2026-12-19): the candidates are the picks with value. None when no slip of
    that many matches fits under the ceiling (each pick is also inside the strategy's odds per match).
    `prefer_more`: as many matches as fit come first, the best chance second ("3 matches, else 2").
    """
    import math

    candidates = list(candidates)
    hi = math.log(max_odds)
    best: Multi | None = None
    for (n, _), (_, legs) in _slip_states(candidates, hi, max_legs, price_step).items():
        if n < min_legs:
            continue
        multi = Multi(legs)
        if multi.price > max_odds:  # odds levels are rounded: check the real total
            continue
        if best is None or (prefer_more and n > len(best.legs)) or (
                (not prefer_more or n == len(best.legs)) and multi.p > best.p):
            best = multi
    return best


def likeliest_multi(candidates: Iterable[Candidate], legs: int, fewest: int | None = None) -> Multi | None:
    """The simple setup with a number of matches instead of odds: the likeliest pick of each match (any market),
    then the `legs` likeliest of those, or as many as there are down to `fewest`. None when there are fewer."""
    best: dict[int, Candidate] = {}
    for c in candidates:
        if c.match_id not in best or c.p > best[c.match_id].p:
            best[c.match_id] = c
    chosen = sorted(best.values(), key=lambda c: c.p, reverse=True)[:legs]
    return Multi(tuple(chosen)) if len(chosen) >= max(2, fewest or legs) else None


# ----------------------------------------------------------------------------- compounding ladder

def chain_next_stake(won_stake: float, won_profit: float, reinvest_pct: float) -> float:
    """Compounding chain (simple setup): after a winning slip, the next slip of its chain stakes the winning stake plus
    `reinvest_pct` of its profit (100% = the whole return rides on). A loss ends the chain; new chains start at the
    starting stake."""
    share = min(max(reinvest_pct, 0.0), 100.0) / 100.0
    return round(won_stake + share * max(won_profit, 0.0), 2)


def ladder_position(starting_bet: float, reinvest_pct: float, settled: Iterable[tuple[str, float, float]],
                    max_steps: int | None = None) -> tuple[float, int]:
    """Next stake of a compounding ladder and which step of its flow it is, replaying settled bets (status, stake,
    profit) oldest first.

    Start at `starting_bet` (step 1). After a win the next stake is the last stake plus `reinvest_pct` of that
    win's profit (the rest is banked) and the step goes up; after a loss it goes back to the starting bet and step 1;
    a void bet changes nothing. After `max_steps` wins in a row the flow is over: everything is banked and the next
    bet starts a new flow at the starting bet. With 100% reinvested at 5x odds: 1 -> 5 -> 25 -> 125.
    """
    share = min(max(reinvest_pct, 0.0), 100.0) / 100.0
    stake, step = starting_bet, 1
    for status, bet_stake, profit in settled:
        if status == "won":
            stake, step = bet_stake + share * profit, step + 1
            if max_steps is not None and step > max_steps:
                stake, step = starting_bet, 1
        elif status == "lost":
            stake, step = starting_bet, 1
    return round(stake, 2), step


def ladder_next_stake(starting_bet: float, reinvest_pct: float,
                      settled: Iterable[tuple[str, float, float]], max_steps: int | None = None) -> float:
    """Next stake of a compounding ladder (ladder_position without the step)."""
    return ladder_position(starting_bet, reinvest_pct, settled, max_steps)[0]


def ladder_table(starting_bet: float, odds: float, reinvest_pct: float, chance: float,
                 steps: int) -> list[dict[str, float]]:
    """Step by step, if every bet wins: stake, returns, banked so far, and the chance of getting there."""
    share = min(max(reinvest_pct, 0.0), 100.0) / 100.0
    stake, banked, rows = starting_bet, 0.0, []
    for step in range(1, steps + 1):
        profit = stake * (odds - 1)
        banked += profit * (1 - share)
        rows.append({"step": step, "stake": round(stake, 2), "returns": round(stake * odds, 2),
                     "profit": round(profit, 2), "banked": round(banked, 2),
                     "next_stake": round(stake + profit * share, 2),
                     # what you'd walk away with if you stopped after this win: banked + the next stake
                     "walk_away": round(banked + stake + profit * share, 2),
                     "chance_to_win_all": round(chance ** step, 6)})
        stake += profit * share
    return rows


def ladder_simulation(starting_bet: float, odds: float, reinvest_pct: float, chance: float, bets: int,
                      runs: int, wallet: float, seed: int, max_steps: int | None = None) -> dict[str, Any]:
    """Many simulated runs of `bets` ladder bets at `chance` per bet, starting from `wallet`.
    A run stops when the wallet can't cover the next stake. After `max_steps` wins in a row the flow is over: its
    winnings are banked and the next bet starts again at the starting bet. Returns the spread of final money."""
    import numpy as np

    share = min(max(reinvest_pct, 0.0), 100.0) / 100.0
    rng = np.random.default_rng(seed)
    wins = rng.random((runs, bets)) < chance
    finals, peaks, busts, longest = [], [], 0, []
    for row in wins:
        money, stake, best, streak, top = wallet, starting_bet, wallet, 0, 0
        for won_bet in row:
            if stake > money:
                busts += 1
                break
            money -= stake
            if won_bet:
                money += stake * odds
                stake += stake * (odds - 1) * share
                streak += 1
                top = max(top, streak)
                if max_steps is not None and streak >= max_steps:  # the flow is over: bank it, start again
                    stake, streak = starting_bet, 0
            else:
                stake, streak = starting_bet, 0
            best = max(best, money)
        finals.append(money)
        peaks.append(best)
        longest.append(top)
    finals_a = np.array(finals)
    q = lambda v: round(float(np.percentile(finals_a, v)), 2)  # noqa: E731
    return {"bets": bets, "runs": runs, "wallet": wallet, "chance": chance,
            "median": q(50), "p10": q(10), "p90": q(90), "mean": round(float(finals_a.mean()), 2),
            "chance_up": round(float((finals_a > wallet).mean()), 4), "chance_bust": round(busts / runs, 4),
            "median_longest_streak": int(np.median(longest)),
            "expected_value_per_bet": round(chance * odds - 1, 4)}
