"""Value on every leg of a simple-setup slip (owner, 2026-12-19).

Until then the simple setup took the likeliest legs with no value rule, and by the app's own corrected chances its
slips were expected to lose 25-37% of the stake. Now a pick goes on a slip only when its corrected chance x price - 1
is at least strategies.simple.min_leg_value; the best chance still decides among those picks."""

from backend.core import settings as settings_module
from backend.core.settings import cfg
from backend.database.models import Strategy
from backend.strategies.core import Candidate, best_chance_multi, ineligible_reasons
from backend.strategies.engine import _no_multi_note, has_value_rule, leg_value_floor


def _strategy(**extra) -> Strategy:
    fields = dict(name="x", kind="chain", mode="paper", enabled=True, model="ml_ensemble", bankroll_start=500,
                  reinvest_pct=100, max_stake=500, min_price=1.2, max_price=3.0, min_prob=0.0, max_prob=1.0,
                  bet_style="multi", multi_legs=2, target_odds=4, starting_bet=1, markets=["1x2", "ou25", "btts"],
                  drawdown_stop_pct=100, pick_by="chance", max_slips_per_flow=5, min_edge=0.05, leg_min_edge=None)
    return Strategy(**{**fields, **extra})


def _c(match: int, p: float, price: float) -> Candidate:
    return Candidate(match, "1x2", "home", p, price, "stake", "o")


def _passes(c: Candidate, floor: float) -> bool:
    return not ineligible_reasons(c, min_edge=floor, min_price=1.0, max_price=10.0, markets=["1x2"], real_money=False)


def test_the_simple_setup_needs_value_on_every_leg() -> None:
    s = _strategy()
    assert cfg("strategies.simple.min_leg_value") == 0.0
    assert leg_value_floor(s) == 0.0 and has_value_rule(s)
    assert _passes(_c(1, 0.55, 1.90), leg_value_floor(s))  # 0.55 x 1.90 = 1.045: value
    assert not _passes(_c(2, 0.70, 1.35), leg_value_floor(s))  # likelier, but 0.70 x 1.35 = 0.945: no value


def test_the_likeliest_slip_is_chosen_among_the_value_legs() -> None:
    floor = leg_value_floor(_strategy())
    picks = [_c(1, 0.80, 1.20), _c(2, 0.78, 1.22), _c(3, 0.55, 1.90), _c(4, 0.50, 2.10)]  # 1, 2: no value
    value = [c for c in picks if _passes(c, floor)]
    slip = best_chance_multi(value, 4.5, min_legs=2, max_legs=2, price_step=cfg("strategies.multi.price_step"))
    assert {leg.match_id for leg in slip.legs} == {3, 4}
    assert slip.p * slip.price >= 1  # value on every leg = value on the whole slip
    old = best_chance_multi(picks, 4.5, min_legs=2, max_legs=2, price_step=cfg("strategies.multi.price_step"))
    assert {leg.match_id for leg in old.legs} == {1, 2} and old.p * old.price < 1  # what the old rule bet


def test_minus_one_switches_the_rule_off_and_value_strategies_keep_theirs() -> None:
    with settings_module.trial({"strategies": {"simple": {"min_leg_value": -1.0}}}):
        s = _strategy()
        assert not has_value_rule(s) and _passes(_c(2, 0.70, 1.35), leg_value_floor(s))
        assert "value" not in _no_multi_note(s)
    assert "value on every leg" in _no_multi_note(_strategy())
    assert leg_value_floor(_strategy(pick_by="value", bet_style="singles")) == 0.05
    assert leg_value_floor(_strategy(pick_by="value", leg_min_edge=0.02)) == 0.02
    assert leg_value_floor(_strategy(pick_by="value")) == cfg("strategies.multi.min_leg_edge")


def test_the_note_says_why_there_is_no_slip() -> None:
    """Owner, 2026-12-24: every strategy ended at 0 picks and the note only said "no slip of 3 matches ..."."""
    s = _strategy(multi_legs=3, target_odds=4.5)
    draws = [_c(1, 0.311, 3.3), _c(2, 0.274, 4.1), _c(3, 0.231, 4.4)]
    note = _no_multi_note(s, draws)
    # a slip may have fewer matches than set (2026-12-25), so the shortest two decide
    assert "3 matches have a pick" in note and "shortest 2 together are 13.5 total odds" in note and "at most 4.5" in note
    one = _no_multi_note(s, draws[:1])
    assert one.startswith("only 1 match has a pick that passes every rule") and one.endswith("needs at least 2")
    # two picks of one match are one match: a slip takes one pick per match
    assert _no_multi_note(s, [draws[0], _c(1, 0.5, 2.2)]).startswith("only 1 match has")
    assert "stays at or under" in _no_multi_note(s)  # without the picks: the general sentence
