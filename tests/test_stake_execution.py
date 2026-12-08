import pytest

from backend.core.settings import cfg
from backend.execution.guardrails import (
    Exposure,
    GuardrailError,
    Limits,
    check_dispatch,
    check_new_order,
    needs_approval,
)
from backend.execution.stake_requests import (
    TemplateError,
    active_bet_list,
    bet_result,
    build_bet_request,
    describe_operation,
    extract_outcomes,
    is_bet_mutation,
)

LIMITS = Limits(max_bet=1.0, budget=20.0, max_bets_per_day=10, currency="inr")


def test_new_order_limits() -> None:
    check_new_order(1.0, "inr", LIMITS)
    for amount in (0, -1, 1.01, 500):
        with pytest.raises(GuardrailError):
            check_new_order(amount, "inr", LIMITS)
    with pytest.raises(GuardrailError):
        check_new_order(1.0, "btc", LIMITS)


def test_dispatch_limits() -> None:
    fresh = Exposure(spent_total=0, bets_today=0)
    check_dispatch(1.0, "inr", LIMITS, fresh, enabled=True)
    with pytest.raises(GuardrailError, match="switched off"):
        check_dispatch(1.0, "inr", LIMITS, fresh, enabled=False)
    with pytest.raises(GuardrailError, match="Budget"):
        check_dispatch(1.0, "inr", LIMITS, Exposure(spent_total=19.5, bets_today=0), enabled=True)
    with pytest.raises(GuardrailError, match="Daily"):
        check_dispatch(1.0, "inr", LIMITS, Exposure(spent_total=0, bets_today=10), enabled=True)


def test_limits_from_env(monkeypatch) -> None:
    monkeypatch.setenv("STAKE_MAX_BET", "2")
    monkeypatch.setenv("STAKE_TEST_BUDGET", "oops")
    monkeypatch.setenv("STAKE_MAX_BETS_PER_DAY", "4")
    monkeypatch.setenv("STAKE_APPROVAL_ABOVE", "3000")
    limits = Limits.from_env()
    assert (limits.max_bet, limits.budget, limits.max_bets_per_day) == (2.0, None, 4)
    assert limits.approval_above == 3000 and limits.currency == "inr"
    # A limit that isn't a number blocks every real bet instead of being ignored.
    assert limits.invalid == ("STAKE_TEST_BUDGET",)
    with pytest.raises(GuardrailError, match="STAKE_TEST_BUDGET"):
        check_new_order(1.0, "inr", limits)


def test_missing_limits_are_not_applied(monkeypatch) -> None:
    """Owner, 2026-12-05: per-bet, total and daily limits removed from .env = no such limit (the wallet caps)."""
    for name in ("STAKE_MAX_BET", "STAKE_TEST_BUDGET", "STAKE_MAX_BETS_PER_DAY", "STAKE_APPROVAL_ABOVE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("STAKE_MAX_BET", "")  # blank counts as missing
    limits = Limits.from_env()
    assert (limits.max_bet, limits.budget, limits.max_bets_per_day, limits.invalid) == (None, None, None, ())
    check_dispatch(2500.0, "inr", limits, Exposure(spent_total=100_000, bets_today=500), enabled=True)
    assert limits.budget_left(15.0) is None
    with pytest.raises(GuardrailError, match="switched off"):
        check_dispatch(1.0, "inr", limits, Exposure(spent_total=0, bets_today=0), enabled=False)
    # The approval rule is never dropped: without STAKE_APPROVAL_ABOVE the settings default applies.
    assert limits.approval_above == cfg("stake.default_approval_above")
    assert needs_approval(limits.approval_above + 1, limits) and not needs_approval(limits.approval_above, limits)


SAMPLE = {
    "amount": 1, "currency": "inr", "outcomeIds": ["old-outcome"], "oddsChange": "none",
    "identifier": "abc123", "betType": "sports",
}


def test_build_bet_request_swaps_only_bet_fields() -> None:
    body = build_bet_request("SportBet", "mutation SportBet { x }", SAMPLE, "new-outcome", 1.0, "inr")
    v = body["variables"]
    assert v["outcomeIds"] == ["new-outcome"] and v["amount"] == 1.0 and v["currency"] == "inr"
    assert v["identifier"] != "abc123" and v["betType"] == "sports"
    # The options in stake.bet_options are pinned, whatever the bet placed by hand used (code review R4).
    assert v["oddsChange"] == cfg("stake.bet_options")["oddsChange"]
    assert SAMPLE["outcomeIds"] == ["old-outcome"] and SAMPLE["oddsChange"] == "none"  # template not mutated


def test_build_refuses_unrecognised_template() -> None:
    with pytest.raises(TemplateError):
        build_bet_request("X", "mutation X { y }", {"foo": 1}, "o", 1.0, "inr")


def test_bet_mutation_detection() -> None:
    name = cfg("stake.bet_operation")
    assert is_bet_mutation(name, "mutation")
    assert not is_bet_mutation(name, "query")
    assert not is_bet_mutation("UserBalances", "query")
    # Cash-out requests mention "Bet" but must never be used to place a bet; nor may any other "bet" mutation (R5).
    assert not is_bet_mutation("SportBetPreview_CashoutSportBet", "mutation")
    assert not is_bet_mutation("SportBet", "mutation")
    assert not is_bet_mutation("CasinoBet", "mutation")


def test_active_bet_list_only_from_own_list() -> None:
    assert active_bet_list({"data": {"user": {"activeSportBets": [{"id": 1}]}}}) == [{"id": 1}]
    assert active_bet_list({"data": {"user": {"activeSportBets": []}}}) == []
    assert active_bet_list({"data": {"highrollerSportBets": [{"id": 1}]}}) is None
    assert active_bet_list({"errors": [{"message": "x"}]}) is None


def test_extract_outcomes_from_nested_response() -> None:
    data = {"sportFixture": {"name": "Arsenal - Chelsea", "groups": [{"markets": [
        {"name": "1x2", "outcomes": [
            {"id": "o1", "name": "Arsenal", "odds": 1.9, "active": True},
            {"id": "o2", "name": "draw", "odds": 3.6, "active": True},
        ]}]}]}}
    found = extract_outcomes(data)
    assert [(o["outcome_id"], o["market_name"], o["fixture_name"]) for o in found] == [
        ("o1", "1x2", "Arsenal - Chelsea"), ("o2", "1x2", "Arsenal - Chelsea")]


def test_bet_result_parsing() -> None:
    assert bet_result({"data": {"sportBet": {"id": "b1"}}}) == (True, "b1", "Placed")
    assert bet_result({"errors": [{"message": "insufficientBalance"}]})[0] is False
    assert bet_result({"data": {"sportBet": None}})[0] is False


def test_describe_operation_without_operation_name() -> None:
    assert describe_operation(None, "mutation SportBet($amount: Float!) { sportBet(amount: $amount) { id } }") == (
        "SportBet", "mutation")
    assert describe_operation(None, "  mutation { sportBet(amount: 1) { id } }") == ("sportBet", "mutation")
    assert describe_operation(None, "query { user { id } }") == ("user", "query")
    assert describe_operation("Given", "query Other { x }") == ("Given", "query")
    assert describe_operation(None, "{ user { id } }") == ("user", "query")
    assert describe_operation(None, "not graphql") is None


def test_idempotency_key_keeps_uuid_format() -> None:
    sample = {"amount": 1, "currency": "inr", "outcomeIds": ["a"], "idempotencyKey": "e12e06f8-8ade-4d9e-a3f8-3a3266e50a8f"}
    v = build_bet_request("BetSlipFooter_SportBet", "mutation X { y }", sample, "b", 1.0, "inr")["variables"]
    import re
    assert re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", v["idempotencyKey"])
    assert v["idempotencyKey"] != sample["idempotencyKey"] and v["outcomeIds"] == ["b"]


def test_multi_keeps_stake_shield_switch_off() -> None:
    """Stake's learned multi request (2026-11-25) carries a true/false "stakeShieldEnabled" switch. It used to be
    overwritten with the stake (1), and Stake refused every multi: "Boolean cannot represent a non boolean value"."""
    sample = {"amount": 1, "betType": "sports", "currency": "inr", "provider": "betradar", "identifier": "",
              "oddsChange": "higher", "outcomeIds": ["a", "b", "c", "d"],
              "idempotencyKey": "d3cda7d4-5ecb-42b5-af6a-e40dd1775e17", "stakeShieldEnabled": False}
    v = build_bet_request("BetSlipFooter_SportBet", "mutation X { y }", sample, ["x", "y", "z"], 1.0, "inr")["variables"]
    assert v["stakeShieldEnabled"] is False
    assert v["amount"] == 1.0 and v["outcomeIds"] == ["x", "y", "z"] and v["currency"] == "inr"
    assert v["provider"] == "betradar" and v["oddsChange"] == "higher" and v["identifier"] == ""
    # A switch named like an amount is still never replaced; a real amount field is.
    v = build_bet_request("X", "mutation X { y }", {"stake": 1, "stakeEnabled": True, "currency": "inr",
                                                     "outcomeIds": ["a"]}, "b", 1.0, "inr")["variables"]
    assert v["stakeEnabled"] is True and v["stake"] == 1.0
