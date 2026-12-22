"""Flows page (owner, 2026-12-22): every real-money flow on Stake as a chain of its slips, with Stake's own figures,
checked slip by slip and roll by roll, and split into ongoing, lost and cashed-in flows."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from backend import flows
from backend.database.models import StakeOrder, StrategyBet
from backend.strategies import engine
from tests.test_chain_modes import _setup
from tests.test_chain_modes import _slip as _bet
from tests.test_flows import _flow_setup, _patch

STRATEGY = {1: {"name": "Compounder", "reinvest_pct": 50.0, "max_slips_per_flow": 15}}
T0 = datetime(2026, 12, 9, 8, 0, tzinfo=UTC)


def slip(id: int, status: str, stake: float, odds: float, *, chain_from: int | None = None, payout: float | None = None,
         stake_result: str | None = "auto", placed: bool = True, day: int = 0, confirmed_odds: float | None = None,
         amount: float | None = None, roll: dict | None = None) -> dict:
    """A real slip as backend.flows.view hands it to build(): Stake's reply carries the amount and odds it took."""
    result = status if stake_result == "auto" and status != "open" else (None if stake_result == "auto" else stake_result)
    if payout is None and result is not None:
        payout = round(stake * odds, 2) if status == "won" else (stake if status == "void" else 0.0)
    profit = None if status == "open" else ((payout if payout is not None else stake * odds) - stake if status == "won"
                                            else (0.0 if status == "void" else -stake))
    order = {"amount": stake, "status": "placed" if placed else "failed", "stake_bet_id": f"b{id}" if placed else None,
             "placed_price": confirmed_odds or odds,
             "response": {"data": {"sportBet": {"amount": amount if amount is not None else stake,
                                                "potentialMultiplier": confirmed_odds or odds}}} if placed else None}
    at = T0 + timedelta(days=day)
    return {"id": id, "strategy_id": 1, "chain_from": chain_from, "flow_step": 1, "status": status, "stake": stake,
            "price": odds, "profit": None if profit is None else round(profit, 2), "stake_result": result,
            "stake_payout": payout if result is not None else None, "mismatch": False, "created_at": at.isoformat(),
            "settled_at": None if status == "open" else (at + timedelta(days=1)).isoformat(), "legs": [],
            "roll": roll, "order": order}


def statuses(flow: dict) -> list[str]:
    return [c["status"] for n in flow["slips"] for c in n["checks"] + ([n["roll"]["check"]] if n["roll"] else [])]


# ----------------------------------------------------------------------------- the owner's own flow, as on Stake

def owners_flow() -> list[dict]:
    """Compounder's real flow #112 (9-22 Dec): ₹1 at 5.6673 won 5.67, ₹3.33 at 1.7554 won 5.85, ₹4.59 at 2.871 open
    (Stake shows "₹4.59, payout ₹13.18"). Reinvest 50%: 1 + 0.5 x 4.67 = 3.33; 3.33 + 0.5 x 2.52 = 4.59."""
    return [slip(112, "won", 1.0, 5.6673, payout=5.66729568),
            slip(181, "won", 3.33, 1.7554, chain_from=112, payout=5.845482, day=6),
            slip(245, "open", 4.59, 2.871, chain_from=181, day=13)]


def test_the_owners_flow_adds_up_link_by_link() -> None:
    [flow] = flows.build(owners_flow(), STRATEGY)
    assert flow["id"] == 112 and flow["state"] == flows.ONGOING and flow["phase"] == "open" and flow["steps"] == 3
    first, second, third = flow["slips"]
    assert first["roll"]["returned"] == 5.67 and first["roll"]["rolled"] == 3.33 and first["roll"]["kept"] == 2.34
    assert second["roll"]["returned"] == 5.85 and second["roll"]["rolled"] == 4.59 and second["roll"]["kept"] == 1.26
    assert third["roll"] is None and flow["at_stake"] == 4.59 and flow["if_wins"] == 13.18  # Stake: payout ₹13.18
    assert flow["kept"] == 3.6 and flow["start_stake"] == 1.0
    # if it wins: 4.59 + 50% of the 8.59 profit = 8.88 rolls onto slip 4, 4.30 is kept
    assert flow["if_wins_rolls"] == 8.88 and flow["if_wins_keeps"] == 4.3 and not flow["final_slip"]
    assert flow["paid"] == 11.52 and flow["staked"] == 8.92
    # what the flow did to the wallet: Stake paid 5.67 + 5.85 (to the paisa), the stakes were 1 + 3.33 + 4.59
    assert flow["wallet_change"] == round(5.67 + 5.85 - 1 - 3.33 - 4.59, 2) == 2.6
    assert set(statuses(flow)) == {"ok"}


def test_the_wallet_change_of_all_flows_is_stakes_paid_back_minus_stakes_placed() -> None:
    all_slips = owners_flow() + [slip(20, "lost", 1.0, 3.35), slip(30, "won", 2.0, 2.0, day=2)]
    found = flows.build(all_slips, STRATEGY)
    total = flows.summary(found)["wallet_change"]
    paid = sum(round(s["stake_payout"] or 0.0, 2) for s in all_slips)  # each payout to the paisa
    assert total == round(paid - sum(s["stake"] for s in all_slips), 2)


def test_flows_are_split_into_ongoing_lost_and_cashed_in() -> None:
    strategy = {1: {**STRATEGY[1], "max_slips_per_flow": 2}}
    found = {f["id"]: f for f in flows.build([
        slip(1, "lost", 1.0, 3.0),                                       # lost on its first slip
        slip(2, "won", 1.0, 3.0), slip(3, "won", 2.0, 2.0, chain_from=2),  # won slip 2 of 2: banked
        slip(4, "won", 1.0, 2.0, stake_result="cashout", payout=1.5),     # cashed out on Stake
        slip(5, "void", 1.0, 2.0),                                       # refunded
        slip(6, "won", 1.0, 2.0),                                        # won, its next slip not made yet
        slip(7, "won", 1.0, 2.0, stake_result=None),                     # won by the scores, Stake not reported
    ], strategy)}
    assert found[1]["state"] == flows.LOST and found[1]["kept"] == 0 and found[1]["wallet_change"] == -1.0
    assert found[2]["state"] == flows.CASHED and found[2]["phase"] == "banked" and found[2]["kept"] == 1.0 + 4.0
    assert found[4]["phase"] == "cashed_out" and found[4]["kept"] == 1.5
    assert found[5]["phase"] == "refunded" and found[5]["wallet_change"] == 0.0
    assert found[6]["state"] == flows.ONGOING and found[6]["phase"] == "waiting_slip"
    assert found[6]["ready"] == 2.0 and found[6]["will_roll"] == 1.5 and found[6]["will_keep"] == 0.5
    assert found[7]["phase"] == "waiting_payout" and "wait" in statuses(found[7])


def test_a_slip_that_never_reached_stake_is_not_a_flow() -> None:
    assert flows.build([slip(13, "void", 1.0, 9.84, placed=False)], STRATEGY) == []


def test_a_waiting_flow_says_where_it_is_in_the_queue() -> None:
    queue = {1: [{"id": 186, "real": False}, {"id": 191, "real": True}, {"id": 205, "real": True}]}
    [flow] = flows.build([slip(205, "won", 2.0, 1.825)], STRATEGY, queue, {1: "No bet: no slip of 2 matches"})
    assert flow["waiting"]["position"] == 3
    assert flow["waiting"]["ahead"] == [{"id": 186, "real": False}, {"id": 191, "real": True}]
    assert flow["waiting"]["reason"].startswith("No bet")


# ----------------------------------------------------------------------------- the checks

def test_a_stake_that_differs_from_what_stake_took_is_a_problem() -> None:
    [flow] = flows.build([slip(1, "lost", 2.0, 2.0, amount=1.0)], STRATEGY)
    assert flow["slips"][0]["checks"][0] == {"name": "stake", "status": "bad",
                                             "detail": "Stake took ₹1.00; we recorded ₹2.00"}


def test_odds_that_moved_before_the_bet_went_in_are_a_note_and_stakes_odds_pay() -> None:
    [flow] = flows.build([slip(50, "open", 2.0, 10.24, confirmed_odds=10.1351)], STRATEGY)
    odds = next(c for c in flow["slips"][0]["checks"] if c["name"] == "odds")
    assert odds["status"] == "note" and "10.1351" in odds["detail"]
    assert flow["if_wins"] == round(2.0 * 10.1351, 2)


def test_a_payout_that_differs_from_stakes_is_a_problem() -> None:
    bad = slip(1, "won", 1.0, 3.0, payout=2.5)
    bad["profit"] = 2.0  # we recorded 3.00 back; Stake paid 2.50
    [flow] = flows.build([bad], STRATEGY)
    assert next(c for c in flow["slips"][0]["checks"] if c["name"] == "payout")["status"] == "bad"


def test_a_roll_is_checked_against_the_reinvest_recorded_when_it_was_made() -> None:
    recorded = {"from": 1, "returned": 3.0, "reinvest_pct": 100.0, "due": 3.0}
    [flow] = flows.build([slip(1, "won", 1.0, 3.0), slip(2, "open", 3.0, 2.0, chain_from=1, roll=recorded)], STRATEGY)
    assert flow["slips"][0]["roll"]["check"]["status"] == "ok"  # 100% then, though today's setting is 50%
    assert flow["slips"][0]["roll"]["reinvest_pct"] == 100.0 and flow["slips"][0]["roll"]["recorded"]
    # without the record the same roll can only be compared with today's 50%: a note, not a problem
    [old] = flows.build([slip(1, "won", 1.0, 3.0), slip(2, "open", 3.0, 2.0, chain_from=1)], STRATEGY)
    assert old["slips"][0]["roll"]["check"]["status"] == "note"
    assert old["slips"][0]["roll"]["reinvest_pct"] == 100


def test_a_trimmed_roll_is_a_note_and_more_than_the_return_is_a_problem() -> None:
    [trimmed] = flows.build([slip(1, "won", 1.0, 3.0), slip(2, "open", 1.5, 2.0, chain_from=1)], STRATEGY)
    assert trimmed["slips"][0]["roll"]["check"]["status"] == "note"  # 2.00 was due (50%), a cap made it 1.50
    [over] = flows.build([slip(1, "won", 1.0, 3.0), slip(2, "open", 3.5, 2.0, chain_from=1)], STRATEGY)
    assert over["slips"][0]["roll"]["check"]["status"] == "bad"


def test_expected_roll_matches_the_engine() -> None:
    from backend.strategies.core import chain_next_stake

    assert flows.expected_roll(1.0, 4.67, 50) == chain_next_stake(1.0, 4.67, 50) == 3.33
    assert flows.expected_roll(3.33, 2.52, 50) == 4.59


# ----------------------------------------------------------------------------- the engine records each roll

async def test_the_engine_records_how_a_rolled_stake_was_worked_out(db_session, monkeypatch) -> None:
    s = await _flow_setup(db_session, slips=3, flows=1)
    _patch(monkeypatch, s)
    first = _bet(s, "paper", "won", profit=2.0)
    db_session.add(first)
    await db_session.flush()
    await engine.generate(db_session, s["strategy"])
    bet = (await db_session.execute(StrategyBet.__table__.select().where(StrategyBet.chain_from == first.id))).one()
    assert bet.roll == {"from": first.id, "returned": 3.0, "reinvest_pct": 100.0, "due": 3.0}


async def test_the_flows_view_reads_real_slips_and_stakes_reply(db_session) -> None:
    s = await _setup(db_session, "auto")
    order = StakeOrder(source="strategy:test", kind="multi", outcome_id="o1", description="test", amount=1.0,
                       currency="inr", status="placed", stake_bet_id="stake-1", placed_price=10.06,
                       response={"data": {"sportBet": {"amount": 1.0, "potentialMultiplier": 10.06}}})
    db_session.add(order)
    await db_session.flush()
    db_session.add(_bet(s, "auto", "won", profit=9.06, stake_result="won", stake_payout=10.06, stake_order_id=order.id))
    db_session.add(_bet(s, "paper", "won", "later", profit=9.06))  # paper: not on Stake, not on the page
    await db_session.flush()
    view = await flows.view(db_session)
    mine = [f for f in view["flows"] if f["strategy_id"] == s["strategy"].id]
    assert len(mine) == 1 and mine[0]["phase"] == "waiting_slip" and mine[0]["ready"] == 10.06
    assert set(statuses(mine[0])) == {"ok"}


def test_the_route_is_served() -> None:
    from backend.api.main import app

    assert "/api/flows" in app.openapi()["paths"]


# ----------------------------------------------------------------------------- migrations when the API starts

def test_the_api_brings_the_schema_up_to_date_without_touching_logging(monkeypatch) -> None:
    import alembic.command

    from backend.database.migrate import upgrade_database

    seen = {}
    monkeypatch.setattr(alembic.command, "upgrade", lambda config, target: seen.update(config=config, target=target))
    upgrade_database()
    assert seen["target"] == "heads"
    assert seen["config"].config_file_name is None  # env.py's fileConfig would switch the API's log handlers off
    assert seen["config"].get_main_option("script_location").replace("\\", "/").endswith("/alembic")


@pytest.mark.parametrize("revision", ["a7c9e1f3b5d7"])
def test_the_roll_migration_follows_the_last_one(revision) -> None:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    from backend.core.config import PROJECT_ROOT

    config = Config()
    config.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    script = ScriptDirectory.from_config(config)
    assert script.get_heads() == [revision]


# ----------------------------------------------------------------------------- paper flows (owner, 2026-12-22)

def paper(id: int, status: str, stake: float, odds: float, **extra) -> dict:
    """A paper slip: no Stake order, no Stake result; a win pays stake x odds."""
    s = slip(id, status, stake, odds, stake_result=None, **extra)
    s.update(order=None, stake_result=None, stake_payout=None)
    return s


def test_paper_flows_are_built_without_stake_and_check_their_own_sums() -> None:
    found = flows.build([paper(1, "won", 1.0, 3.0), paper(2, "open", 2.0, 2.0, chain_from=1),
                         paper(3, "lost", 1.0, 4.0)], STRATEGY, money="paper")
    by_id = {f["id"]: f for f in found}
    assert set(by_id) == {1, 3} and all(f["money"] == "paper" for f in found)
    first = by_id[1]["slips"][0]
    assert [c["name"] for c in first["checks"]] == ["payout"] and first["checks"][0]["status"] == "ok"
    assert first["roll"]["rolled"] == 2.0 and first["roll"]["check"]["status"] == "ok"  # 1 + 50% of 2
    assert by_id[1]["state"] == flows.ONGOING and by_id[1]["if_wins"] == 4.0
    assert by_id[3]["state"] == flows.LOST and by_id[3]["wallet_change"] == -1.0


def test_a_paper_payout_that_doesnt_add_up_is_a_problem() -> None:
    wrong = paper(1, "won", 1.0, 3.0)
    wrong["profit"] = 5.0  # a win at 3.0 pays 3.00, not 6.00
    [flow] = flows.build([wrong], STRATEGY, money="paper")
    assert flow["slips"][0]["checks"][0]["status"] == "bad"


def test_the_real_view_never_shows_paper_and_the_paper_view_never_shows_real() -> None:
    real = slip(1, "lost", 1.0, 3.0)
    assert flows.build([paper(2, "lost", 1.0, 3.0)], STRATEGY) == []  # no Stake order: not a real flow
    assert [f["id"] for f in flows.build([real], STRATEGY)] == [1]


async def test_the_flows_view_serves_paper_flows(db_session) -> None:
    s = await _setup(db_session, "paper")
    db_session.add(_bet(s, "paper", "won", profit=9.06))
    await db_session.flush()
    view = await flows.view(db_session, "paper")
    mine = [f for f in view["flows"] if f["strategy_id"] == s["strategy"].id]
    assert view["money"] == "paper" and len(mine) == 1 and mine[0]["money"] == "paper"
    assert not [f for f in (await flows.view(db_session, "real"))["flows"] if f["strategy_id"] == s["strategy"].id]
