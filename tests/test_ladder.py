"""Compounding ladder: next stake, the 'every bet wins' table, and the simulation."""

from __future__ import annotations

from backend.strategies.core import ladder_next_stake, ladder_simulation, ladder_table


def test_full_reinvest_multiplies_by_the_odds() -> None:
    history = [("won", 1.0, 4.0), ("won", 5.0, 20.0)]
    assert ladder_next_stake(1.0, 100, history) == 25.0


def test_partial_reinvest_banks_the_rest_and_a_loss_resets() -> None:
    assert ladder_next_stake(1.0, 25, [("won", 1.0, 4.0)]) == 2.0  # 1 + 25% of 4
    assert ladder_next_stake(1.0, 25, [("won", 1.0, 4.0), ("lost", 2.0, -2.0)]) == 1.0
    assert ladder_next_stake(1.0, 25, [("won", 1.0, 4.0), ("void", 2.0, 0.0)]) == 2.0


def test_table_steps() -> None:
    rows = ladder_table(1.0, 5.0, 100, 0.2, 3)
    assert [r["stake"] for r in rows] == [1.0, 5.0, 25.0]
    assert rows[-1]["returns"] == 125.0 and rows[-1]["banked"] == 0.0
    assert abs(rows[2]["chance_to_win_all"] - 0.008) < 1e-9
    half = ladder_table(1.0, 5.0, 50, 0.2, 2)
    assert half[0]["banked"] == 2.0 and half[1]["stake"] == 3.0


def test_simulation_is_repeatable_and_sane() -> None:
    a = ladder_simulation(1.0, 5.0, 100, 0.21, 50, 300, 100.0, 7)
    b = ladder_simulation(1.0, 5.0, 100, 0.21, 50, 300, 100.0, 7)
    assert a == b
    assert a["p10"] <= a["median"] <= a["p90"]
    assert 0 <= a["chance_up"] <= 1
