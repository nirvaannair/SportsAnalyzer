"""A slip on most match days (owner, 2026-12-25: "it is still not making any bets").

The simple setup looks for a slip in steps: the strategy's number of matches with value after the pick correction, else
fewer matches with the same value, else the fewest matches with value by the model's own chance. Never the last step
while "only very sure" applies."""

from collections import Counter

import pytest

from backend.core import settings as settings_module
from backend.database.models import BetLeg
from backend.evaluation.performance import _value_kinds
from backend.slips import _checks, first_rule, strategy_view
from backend.strategies import engine
from backend.strategies.core import Candidate
from tests.test_chain_modes import _setup, _slip
from tests.test_slip_value_rule import _strategy


def _c(match: int, p: float, price: float, own: float | None = None) -> Candidate:
    return Candidate(match, "1x2", "home", p, price, "stake", f"o{match}", p_raw=own, models_low=p, models_high=p,
                     models_n=4)


def _off(**simple):
    return settings_module.trial({"strategies": {"simple": simple}})


def _legs(multi) -> set[int]:
    return {leg.match_id for leg in multi.legs}


# ----------------------------------------------------------------------------- step 1 and 2: how many matches

def test_the_set_number_of_matches_when_they_fit_else_fewer() -> None:
    s = _strategy(multi_legs=3, target_odds=4.5)
    two = [_c(1, 0.50, 2.10), _c(2, 0.50, 2.05), _c(3, 0.27, 4.00)]  # all three: 17.2 total odds
    assert _legs(engine.choose_multi(s, two)) == {1, 2}
    # a third match that fits is taken, although two matches alone would win more often
    assert _legs(engine.choose_multi(s, [*two, _c(4, 0.97, 1.04)])) == {1, 2, 4}
    assert engine.choose_multi(s, two[:1]) is None  # one match is no slip
    no_limit = _strategy(multi_legs=3, target_odds=None)
    assert _legs(engine.choose_multi(no_limit, two[1:])) == {2, 3}
    assert engine.choose_multi(no_limit, two[:1]) is None


def test_exactly_that_many_when_fewer_matches_is_switched_off() -> None:
    s = _strategy(multi_legs=3, target_odds=4.5)
    picks = [_c(1, 0.50, 2.10), _c(2, 0.50, 2.05), _c(3, 0.27, 4.00)]
    with _off(fewer_matches=False):
        assert engine.fewest_legs(s) == 3 and engine.choose_multi(s, picks) is None
        assert engine._no_multi_note(s, picks[:2]).endswith("a slip needs 3")
    assert engine.fewest_legs(s) == 2
    assert engine.fewest_legs(_strategy(multi_legs=2)) == 2


# ----------------------------------------------------------------------------- step 3: the model's own chance

async def test_picks_are_sorted_by_the_value_they_have(db_session, monkeypatch) -> None:
    s = (await _setup(db_session, "paper"))["strategy"]
    s.min_price, s.max_price, s.min_prob, s.max_prob, s.markets = 1.2, 3.0, 0.0, 1.0, ["1x2"]
    own = {1: 0.70, 2: 0.60, 3: 0.50, 4: 0.20}  # the model's own chance; the correction takes 6 points off
    prices = {1: 1.70, 2: 1.80, 3: 1.70, 4: 7.00}

    async def predictions(session, model):
        return [{"match_id": m, "league": "CHM1", "p": {("1x2", "home"): p}} for m, p in own.items()]

    async def stake(session, ids, real=False, rejected=None):
        return {(m, "1x2", "home"): (price, f"o{m}") for m, price in prices.items()}

    async def none(session, ids):
        return {}

    async def corrector(session):
        return lambda model, market, league, p, p_fit, selection: p - 0.06

    monkeypatch.setattr(engine, "upcoming_predictions", predictions)
    monkeypatch.setattr(engine, "stake_prices", stake)
    monkeypatch.setattr(engine, "market_prices", none)
    monkeypatch.setattr("backend.evaluation.picks.corrector", corrector)
    found = await engine.gather_candidates(db_session, s, real=False)
    assert [c.match_id for c in found["candidates"]] == [1]  # 0.64 x 1.70 = 1.09
    # 0.60 x 1.80 = 1.08, but 0.54 x 1.80 = 0.97. Match 3 has no value at all, match 4 is over the odds limit too.
    assert [c.match_id for c in found["own_value"]] == [2]
    with _off(own_value_step=False):
        assert (await engine.gather_candidates(db_session, s, real=False))["own_value"] == []


def _gathers(monkeypatch, candidates: list[Candidate], own_value: list[Candidate]) -> None:
    async def gather(session, strategy, real, trace=None):
        if trace is not None:
            trace += [{"match_id": c.match_id, "league": "CHM1", "market": c.market, "selection": c.selection,
                       "p_raw": c.p_raw, "stage": "priced", "candidate": c, "failed": failed}
                      for picks, failed in ((candidates, []), (own_value, ["edge"])) for c in picks]
        return {"candidates": list(candidates), "own_value": list(own_value), "analysed": 5, "priced": 5,
                "rejected": Counter(), "match_ids": [c.match_id for c in [*candidates, *own_value]], "leg_edge": 0.0}

    monkeypatch.setattr(engine, "gather_candidates", gather)


VALUE = [_c(1, 0.50, 2.10, own=0.55)]
OWN = [_c(2, 0.60, 1.60, own=0.66), _c(3, 0.45, 2.10, own=0.50), _c(4, 0.62, 1.55, own=0.67)]


async def _ready(session, legs: int = 3, odds: float = 4.5):
    s = await _setup(session, "paper")
    s["strategy"].enabled, s["strategy"].multi_legs, s["strategy"].target_odds = True, legs, odds
    s["strategy"].starting_bet = 1.0
    await session.flush()
    return s["strategy"]


async def test_the_last_step_makes_the_smallest_slip_from_own_value(db_session, monkeypatch) -> None:
    strategy = await _ready(db_session)
    _gathers(monkeypatch, VALUE, OWN)
    planned = await engine.plan(db_session, strategy)
    multi = planned["bets"][0]["multi"]
    assert _legs(multi) == {2, 4}  # two matches, the likeliest pair, although three would fit under 4.5
    assert planned["own_floor"] == 0.0 and planned["candidates"] == 4 and planned["why"] is None
    assert any("model's own chance" in n for n in planned["notes"])
    with _off(own_value_step=False):
        planned = await engine.plan(db_session, strategy)
        assert planned["bets"] == [] and planned["own_floor"] is None
        assert planned["why"].startswith("only 1 match has a pick") and planned["why"].endswith("needs at least 2")


async def test_value_after_the_correction_always_comes_first(db_session, monkeypatch) -> None:
    strategy = await _ready(db_session)
    _gathers(monkeypatch, [*VALUE, _c(5, 0.49, 2.12, own=0.54)], OWN)
    planned = await engine.plan(db_session, strategy)
    assert _legs(planned["bets"][0]["multi"]) == {1, 5}  # less likely than matches 2 and 4, but with value
    assert planned["own_floor"] is None and planned["candidates"] == 2 and planned["notes"] == []


async def test_the_reason_says_that_every_step_was_tried(db_session, monkeypatch) -> None:
    strategy = await _ready(db_session)
    _gathers(monkeypatch, [], OWN[:1])
    why = (await engine.plan(db_session, strategy))["why"]
    assert why.startswith("only 1 match has a pick") and "by the model's own chance" in why
    _gathers(monkeypatch, [], [_c(2, 0.35, 2.60, own=0.40), _c(3, 0.45, 2.10, own=0.50)])
    why = (await engine.plan(db_session, strategy))["why"]
    assert "the shortest 2 together are 5.5 total odds" in why and "at most 4.5" in why


async def test_only_very_sure_never_takes_the_last_step(db_session, monkeypatch) -> None:
    strategy = await _ready(db_session)
    _gathers(monkeypatch, [], [_c(1, 0.92, 1.05, own=0.97), _c(2, 0.93, 1.05, own=0.98)])

    async def sure(session, reading=None):
        return {"min_chance": 0.8, "min_edge": 0.03, "blocked": None, "wallet": 6000.0, "above": 5000.0}

    monkeypatch.setattr(engine, "sure_rule", sure)
    planned = await engine.plan(db_session, strategy)
    assert planned["bets"] == [] and planned["own_floor"] is None


# ----------------------------------------------------------------------------- what the pages say

def test_a_pick_of_the_last_step_passes_on_the_bet_slips_page() -> None:
    row = {"candidate": OWN[0], "failed": ["edge"]}
    assert first_rule(row, 0.0) == "correction" and first_rule(row, 0.0, own_floor=0.0) is None
    assert first_rule({"candidate": OWN[0], "failed": ["edge", "agree"]}, 0.0, own_floor=0.0) == "agree"
    assert first_rule({"candidate": _c(9, 0.40, 1.60, own=0.45), "failed": ["edge"]}, 0.0, own_floor=0.0) == "no_value"
    view = {"league_name": "Serie B", "stake_name": "A - B", "price_age_minutes": 5.0, "p_raw": 0.66}
    text = " ".join(_checks(OWN[0], _strategy(), 0.0, False, view, None, 0.0))
    assert "Value +5.6% by the model's own chance, -4.0% after the pick correction" in text


@pytest.mark.parametrize("on", [True, False])
async def test_the_funnel_adds_up_in_every_step(db_session, monkeypatch, on) -> None:
    from datetime import UTC, datetime

    s = await _setup(db_session, "paper")
    strategy, ids = s["strategy"], [s["match"].id, s["later"].id]
    strategy.enabled, strategy.multi_legs, strategy.target_odds, strategy.starting_bet = True, 3, 4.5, 1.0
    await db_session.flush()
    _gathers(monkeypatch, [_c(ids[0], 0.50, 2.10, own=0.55)], [_c(ids[1], 0.60, 1.60, own=0.66)])
    with _off(own_value_step=on):
        view = await strategy_view(db_session, strategy, set(ids), True, datetime.now(UTC))
    steps = {f["key"]: f for f in view["funnel"]}
    assert steps["value"]["count"] == steps["rules"]["count"] == (2 if on else 1)
    assert ("own chance" in steps["value"]["label"]) is on and steps["chosen"]["count"] == (2 if on else 0)
    assert sum(row["count"] for row in view["selections"] if row["key"] not in ("candidates", "chosen")) == \
        view["selections"][-1]["count"]
    assert view["rules"]["own_floor"] == (0.0 if on else None) and view["rules"]["fewest_legs"] == 2


async def test_the_report_sorts_picks_by_their_value_each_once(db_session) -> None:
    s = await _setup(db_session, "paper")
    legs = [("match", 0.55, 0.60, "lost"), ("later", 0.45, 0.52, "won")]  # used and own chance, at odds of 2.0
    slips = [_slip(s, "paper", "lost", "match"), _slip(s, "paper", "lost", "later")]
    for bet in slips:  # two strategies with the same slip
        bet.legs = [{"match_id": s[m].id, "market": "1x2", "selection": "home", "p": p, "p_raw": own, "price": 2.0}
                    for m, p, own, _ in legs]
    db_session.add_all(slips)
    await db_session.flush()
    for bet in slips:
        for index, (which, used, own, status) in enumerate(legs):
            db_session.add(BetLeg(
                strategy_bet_id=bet.id, leg_index=index, legs_total=2, mode="paper", strategy_id=s["strategy"].id,
                match_id=s[which].id, market="1x2", selection="home", label="leg", price=2.0, p_model=own, p_used=used,
                slip_status="lost", status=status))
    await db_session.flush()
    picks = await _value_kinds(db_session)
    assert picks.set_index("value")["profit"].to_dict() == {"corrected": -1.0, "own": 1.0}
