"""Paper slips may take legs at higher odds than real ones (owner, 2026-12-19): today's only value legs were draws at
3.3-5.2, above the 3.0 limit per match. Real slips keep each strategy's own limit."""

from backend.core.settings import cfg
from backend.database.models import Strategy
from backend.strategies.core import Candidate, ineligible_reasons
from backend.strategies.engine import leg_max_price


def _strategy(**extra) -> Strategy:
    fields = dict(name="x", kind="chain", mode="paper", enabled=True, model="ml_ensemble", bankroll_start=500,
                  reinvest_pct=100, max_stake=500, min_price=1.2, max_price=3.0, min_prob=0.0, max_prob=1.0,
                  bet_style="multi", multi_legs=2, target_odds=None, starting_bet=1, markets=["1x2"],
                  drawdown_stop_pct=100, pick_by="chance", max_slips_per_flow=5, min_edge=0.05, leg_min_edge=None)
    return Strategy(**{**fields, **extra})


def _fails_price(s: Strategy, real: bool) -> bool:
    draw = Candidate(1, "1x2", "draw", 0.29, 3.7, "stake", "o")  # 0.29 x 3.7 = 1.07: value, above 3.0
    return "price" in ineligible_reasons(draw, min_edge=0.0, min_price=s.min_price, max_price=leg_max_price(s, real),
                                         markets=s.markets, real_money=real)


def test_paper_slips_take_value_draws_above_the_real_limit() -> None:
    s = _strategy()
    assert leg_max_price(s, real=False) == cfg("strategies.simple.paper_max_price") > s.max_price
    assert not _fails_price(s, real=False)


def test_real_slips_keep_the_strategys_own_limit() -> None:
    s = _strategy(mode="approve")
    assert leg_max_price(s, real=True) == 3.0
    assert _fails_price(s, real=True)


def test_a_higher_own_limit_is_kept_and_value_strategies_are_unchanged() -> None:
    assert leg_max_price(_strategy(max_price=8.0), real=False) == 8.0
    assert leg_max_price(_strategy(pick_by="value"), real=False) == 3.0
