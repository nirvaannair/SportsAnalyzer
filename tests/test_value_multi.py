"""Value multi: the Value bets page as one automatic slip. Every leg is a value bet on its own."""

from backend.core.settings import cfg
from backend.database.models import Strategy
from backend.strategies.core import Candidate, eligible
from backend.strategies.engine import _no_multi_note, choose_multi


def value_multi() -> Strategy:
    starter = next(d for d in cfg("strategies.starters") if d["name"] == cfg("strategies.multi.value_page_strategy"))
    return Strategy(**{"markets": ["1x2", "ou25", "btts"], "leagues": [], "min_price": 1.3, "max_price": 6.0,
                       "max_prob": 1.0, "target_odds": None, **cfg("strategies.starter_defaults"), **starter})


def legs_for(strategy: Strategy, candidates: list[Candidate]) -> list[Candidate]:
    """What gather_candidates keeps for a multi: each leg must pass the strategy's own leg value."""
    return [c for c in candidates if eligible(c, min_edge=strategy.leg_min_edge, min_price=strategy.min_price,
                                              max_price=strategy.max_price, markets=strategy.markets, real_money=False,
                                              min_prob=strategy.min_prob, max_prob=strategy.max_prob)]


def test_the_value_multi_starter() -> None:
    s = value_multi()
    assert s.bet_style == "multi" and s.multi_legs >= 2 and s.leg_min_edge >= 0.05
    assert s.min_edge <= (1 + s.leg_min_edge) ** s.multi_legs - 1  # legs that pass always make a slip that passes


def test_every_leg_is_a_value_bet_one_per_match_best_first() -> None:
    s = value_multi()
    c = [
        Candidate(1, "ou25", "under", 0.501, 2.37, "market_avg", None),   # +18.7%
        Candidate(1, "1x2", "draw", 0.218, 5.51, "market_avg", None),     # long shot: below the chance floor
        Candidate(2, "ou25", "under", 0.542, 2.10, "market_avg", None),   # +13.8%
        Candidate(3, "ou25", "under", 0.476, 2.34, "market_avg", None),   # +11.4%
        Candidate(4, "1x2", "home", 0.478, 2.26, "market_avg", None),     # +8.0%
        Candidate(5, "ou25", "under", 0.50, 2.06, "market_avg", None),    # +3%: not a value bet
    ]
    multi = choose_multi(s, legs_for(s, c))
    assert multi is not None and len(multi.legs) == s.multi_legs
    assert [leg.match_id for leg in multi.legs] == [1, 2, 3]  # best value first, one leg per match
    assert all(leg.edge >= s.leg_min_edge and leg.p >= s.min_prob for leg in multi.legs)
    assert multi.edge >= s.min_edge
    too_few = legs_for(s, c[:2])
    assert choose_multi(s, too_few) is None
    assert "each leg 5%+ value" in _no_multi_note(s)
