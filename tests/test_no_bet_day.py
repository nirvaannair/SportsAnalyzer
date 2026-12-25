"""24 December 2026: "No bets have been made the entire day". The rules had found nothing to bet, but the app made that
hard to see and had real gaps on the way: Stake's prices stopped at a league's first 10 matches, the reason shown for a
pick was a side remark, and the strategy card added pretend money to real money."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from backend.api.routes_stake import (
    _get,
    _price_requests_if_due,
    _put,
    add_price_answer,
    takes_variable,
)
from backend.api.routes_strategies import settled_totals, tracker
from backend.autopilot import _reason, latest, record
from backend.core.settings import cfg
from backend.database.models import BetLeg, Match, StakeOperation
from backend.evaluation.performance import _agreement
from backend.slips import _checks, _not_chosen_reason, _rule_text
from backend.strategies import engine
from backend.strategies.core import Candidate
from tests.test_chain_modes import _setup, _slip

QUERY = ("query TournamentIndex($sport: String!, $category: String!, $tournament: String!, $group: String!, "
         "$limit: Int = 10, $marketLimit: Int = 1) { slugTournament { fixtureList(type: active, limit: $limit) { id } } }")
NOW = datetime(2026, 12, 24, 14, 0, tzinfo=UTC)


# ----------------------------------------------------------------------------- every match Stake lists

def test_a_variable_is_sent_only_when_the_query_declares_it() -> None:
    assert takes_variable(QUERY, "limit") and takes_variable(QUERY, "marketLimit")
    assert not takes_variable("query X($marketLimit: Int) { a }", "limit") and not takes_variable(None, "limit")


async def test_the_price_refresh_asks_for_more_than_stakes_first_10_matches(db_session) -> None:
    db_session.add(StakeOperation(operation_name=cfg("stake.price_refresh_operation"), query=QUERY, kind="query",
                                  sample_variables={"group": "winner", "marketLimit": 1}))
    await db_session.flush()
    requests = await _price_requests_if_due(db_session)
    assert requests and all(r["variables"]["limit"] == cfg("stake.price_refresh_fixture_limit") > 12 for r in requests)
    total = await _get(db_session, "stake_price_refresh_result")
    assert total["asked"] == len(requests) and total["answers"] == 0
    assert await _price_requests_if_due(db_session) is None  # not due again yet


async def test_a_refresh_stake_never_answered_is_reported(db_session, caplog) -> None:
    db_session.add(StakeOperation(operation_name=cfg("stake.price_refresh_operation"), query=QUERY, kind="query",
                                  sample_variables={"group": "winner", "marketLimit": 1}))
    await _put(db_session, "stake_price_refresh_result", {"asked": 30, "answers": 0})
    await db_session.flush()
    await _price_requests_if_due(db_session)
    assert "answered none of the 30 price requests" in caplog.text
    caplog.clear()
    await _put(db_session, "stake_price_refresh_result", {"asked": 30, "answers": 30})
    await _put(db_session, "stake_price_refresh_at", (datetime.now(UTC) - timedelta(days=1)).isoformat())
    await _price_requests_if_due(db_session)
    assert "answered none" not in caplog.text


def _answer(listed: int, read: int, days: float) -> tuple[dict, list[dict]]:
    data = {"slugTournament": {"slug": "championship", "category": {"slug": "england"}, "activeFixtureCount": listed}}
    return data, [{"id": str(i), "start_time": NOW + timedelta(days=days)} for i in range(read)]


def test_refresh_totals_count_each_match_once_and_warn_once_when_cut_off() -> None:
    total = {"fixture_limit": 10}
    data, fixtures = _answer(listed=12, read=10, days=2)
    first = add_price_answer(total, data, fixtures, 30, NOW)
    assert "lists 12 matches in england/championship but only the first 10" in first
    assert add_price_answer(total, data, fixtures, 60, NOW) is None  # the next market group: said already
    assert total["answers"] == 2 and total["fixtures"] == 10 and total["outcomes"] == 90
    assert total["leagues"]["england/championship"] == {"listed": 12, "read": 10, "cut_off": True}


def test_no_warning_when_only_far_off_matches_are_left_out() -> None:
    data, fixtures = _answer(listed=36, read=30, days=cfg("strategies.lookahead_days") + 3)
    assert add_price_answer({"fixture_limit": 30}, data, fixtures, 1, NOW) is None
    data, fixtures = _answer(listed=12, read=12, days=1)
    assert add_price_answer({"fixture_limit": 30}, data, fixtures, 1, NOW) is None  # everything was read


# ----------------------------------------------------------------------------- the real reason

def test_the_reason_comes_before_side_remarks() -> None:
    remark, why = "rolls on slip #186's winnings in that slip's own mode", "only 2 matches have a pick; a slip needs 3"
    text = _reason({"created": 0, "notes": [remark, why], "why": why, "candidates": 2, "skipped_prices": "5 closed"})
    assert text == f"No bet: {why}. (Also: {remark}; 5 closed.)"


async def test_a_pick_left_out_is_given_the_reason_not_the_remark(db_session, monkeypatch) -> None:
    s = await _setup(db_session, "auto")
    strategy = s["strategy"]
    strategy.enabled, strategy.multi_legs, strategy.starting_bet = True, 3, 1.0
    db_session.add(_slip(s, "paper", "won", profit=9.06))  # rolls on in its own mode: a remark, not the reason
    await db_session.flush()
    pick = Candidate(s["later"].id, "1x2", "home", 0.9, 1.5, "market_avg", None, p_raw=0.9)

    async def gather(session, strategy, real, trace=None):
        return {"candidates": [pick], "analysed": 2, "priced": 1, "rejected": Counter()}

    monkeypatch.setattr(engine, "gather_candidates", gather)
    planned = await engine.plan(db_session, strategy)
    assert "own mode" in planned["notes"][0] and planned["why"].startswith("only 1 match has a pick")
    assert _not_chosen_reason(strategy, planned, pick, []) == planned["why"]
    result = {**await engine.generate(db_session, strategy), "id": strategy.id, "mode": "auto", "enabled": True}
    await record(db_session, {"strategies": {strategy.name: result}}, "test")
    check = (await latest(db_session))[strategy.id]
    assert check["reason"].startswith("No bet: only 1 match has a pick") and check["analysed"] == 2
    assert check["created"] == 0 and check["candidates"] == 1


def test_no_pick_at_all_reads_as_a_sentence() -> None:
    strategy = SimpleNamespace(pick_by="chance", multi_legs=3, target_odds=4.5, kind="chain", leg_min_edge=0.0, min_edge=0.0)
    assert engine._no_multi_note(strategy, []).startswith("no match has a pick that passes every rule")


async def test_the_reason_names_the_flow_limit(db_session, monkeypatch) -> None:
    s = await _setup(db_session, "paper")
    s["strategy"].enabled, s["strategy"].max_flows_per_day = True, 1
    db_session.add(_slip(s, "paper", "open", "later"))

    async def gather(session, strategy, real, trace=None):
        return {"candidates": [], "analysed": 1, "priced": 1, "rejected": Counter()}

    monkeypatch.setattr(engine, "gather_candidates", gather)
    await db_session.flush()
    planned = await engine.plan(db_session, s["strategy"])
    assert planned["why"].startswith("1 of 1 flow started today") and planned["bets"] == []


# ----------------------------------------------------------------------------- real and pretend money apart

async def test_the_card_never_adds_pretend_money_to_real_money(db_session) -> None:
    s = await _setup(db_session, "auto")
    strategy = s["strategy"]
    strategy.max_slips_per_flow = 5
    matches = [s["match"], s["later"]]
    for n in range(4):
        matches.append(Match(competition_id=s["later"].competition_id, season_id=s["later"].season_id,
                             match_date=s["later"].match_date + timedelta(days=n + 1), status="scheduled",
                             home_team_id=s["later"].home_team_id, away_team_id=s["later"].away_team_id))
    db_session.add_all(matches[2:])
    await db_session.flush()
    for n, match in enumerate(matches):
        s[f"m{n}"] = match
    db_session.add_all([
        _slip(s, "auto", "won", "m0", profit=2.0, stake_result="won"),
        _slip(s, "auto", "lost", "m1", profit=-1.0, stake_result="lost"),
        _slip(s, "auto", "lost", "m2", profit=-0.4, stake_result="cashout"),  # cashed out at a loss: ₹0.60 came back
        _slip(s, "paper", "won", "m3", profit=9.06),
        _slip(s, "paper", "lost", "m4", profit=-1.0),
        _slip(s, "auto", "void", "m5", profit=0.0),
    ])
    await db_session.flush()
    card = await tracker(db_session, strategy)
    assert card["money"] == "real" and (card["slips"], card["won"], card["lost"]) == (3, 1, 2)
    assert card["staked"] == 3.0 and card["returned"] == 3.6 and card["profit"] == 0.6
    assert card["waiting_to_roll"] == 1 and card["waiting_amount"] == 3.0  # the paper win isn't among them
    assert card["other"]["slips"] == 2 and card["other"]["profit"] == 8.06 and len(card["recent"]) == 3
    assert await settled_totals(db_session) == {"real": {"bets": 3, "staked": 3.0, "profit": 0.6},
                                                "paper": {"bets": 2, "staked": 2.0, "profit": 8.06}}
    strategy.mode = "paper"
    card = await tracker(db_session, strategy)
    assert card["money"] == "paper" and card["slips"] == 2 and card["other"]["slips"] == 3


# ----------------------------------------------------------------------------- quick database connections

def test_the_database_address_never_waits_for_ipv6(monkeypatch) -> None:
    """Windows tried localhost as IPv6 first and every new connection took 2 seconds (Docker listens on IPv4)."""
    from backend.core.config import DatabaseSettings

    monkeypatch.setenv("SPORTSANALYZER_DB_URL", "postgresql+asyncpg://user:pw@localhost:5433/app")
    assert DatabaseSettings(_env_file=None).url == "postgresql+asyncpg://user:pw@127.0.0.1:5433/app"
    monkeypatch.setenv("SPORTSANALYZER_DB_URL", "postgresql+asyncpg://user:localhost@db.example:5432/localhost")
    assert DatabaseSettings(_env_file=None).url == "postgresql+asyncpg://user:localhost@db.example:5432/localhost"


# ----------------------------------------------------------------------------- paper may bet what the models dispute

def _disputed(gap: float) -> Candidate:
    return Candidate(1, "btts", "yes", 0.59, 1.9, "stake", "o1", p_raw=0.59, models_low=0.59 - gap, models_high=0.60,
                     models_n=4)


def test_every_slip_may_take_a_pick_another_model_disputes() -> None:
    """Since 2026-12-25 real slips too: the rule cost about 1 point a slip on past seasons."""
    pick = _disputed(0.22)
    assert engine.models_agree(pick, real=True) and engine.models_agree(pick, real=False)
    strategy = SimpleNamespace(model="ml_ensemble", min_price=1.2, max_price=3.0, min_prob=0.0,
                               max_prob=1.0, pick_by="chance", bet_style="multi")
    row = {"league_name": "Premier League", "stake_name": "Everton - Sunderland", "price_age_minutes": 5.0, "p_raw": 0.59}
    assert any("4 models disagree: 37%" in line and line.endswith("(allowed)")
               for line in _checks(pick, strategy, 0.0, True, row, None))


def test_the_agreement_rule_can_be_switched_on_for_real_slips_alone(settings_override) -> None:
    settings_override({"strategies": {"simple": {"real_max_disagreement": 0.1}}})
    pick = _disputed(0.22)
    assert not engine.models_agree(pick) and not engine.models_agree(pick, real=True)
    assert engine.models_agree(pick, real=False)
    assert engine.models_agree(_disputed(0.05), real=True)
    few = Candidate(1, "btts", "yes", 0.59, 1.9, "stake", "o1", models_low=0.5, models_n=1)
    assert not engine.models_agree(few, real=False)  # still needs enough models to have a chance for it
    strategy = SimpleNamespace(model="ml_ensemble", min_price=1.2, max_price=3.0, min_prob=0.0, max_prob=1.0,
                               pick_by="chance", bet_style="multi")
    assert "at most 10% apart" in _rule_text("agree", pick, strategy, 0.0, 3.0)
    row = {"league_name": "Premier League", "stake_name": "Everton - Sunderland", "price_age_minutes": 5.0, "p_raw": 0.59}
    assert any("disagree" in line and "paper slips only" in line for line in _checks(pick, strategy, 0.0, False, row, None))
    assert engine._leg_json(pick)["models_low"] == 0.37  # kept on the slip, to judge the rule later


async def test_the_report_compares_agreed_and_disputed_picks_each_once(db_session) -> None:
    s = await _setup(db_session, "paper")

    def leg(which: str, low: float | None) -> dict:
        return {"match_id": s[which].id, "market": "1x2", "selection": "home", "p": 0.6, "price": 2.0, "models_low": low}

    slips = [_slip(s, "paper", "lost", "match"), _slip(s, "paper", "won", "later", profit=1.0)]
    slips[0].legs, slips[1].legs = [leg("match", 0.58), leg("later", 0.35)], [leg("later", 0.35), leg("match", None)]
    db_session.add_all(slips)
    await db_session.flush()
    for bet in slips:
        for index, item in enumerate(bet.legs):
            db_session.add(BetLeg(
                strategy_bet_id=bet.id, leg_index=index, legs_total=2, mode="paper", strategy_id=s["strategy"].id,
                match_id=item["match_id"], market="1x2", selection="home", label="leg", price=2.0, p_model=0.6, p_used=0.6,
                slip_status=bet.status, status="won" if item["match_id"] == s["later"].id else "lost"))
    await db_session.flush()
    picks = await _agreement(db_session)
    assert sorted(picks["views"]) == ["agreed", "disputed"]  # four legs, two picks
    assert picks.set_index("views")["profit"].to_dict() == {"agreed": -1.0, "disputed": 1.0}
