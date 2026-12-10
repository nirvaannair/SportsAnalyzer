"""The growth table on a strategy card shows one row per slip of one flow (2026-12-11)."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from backend.api.routes_strategies import growth
from backend.core.settings import cfg


async def test_rows_follow_the_slips_per_flow() -> None:
    out = await growth(starting_bet=1.0, odds=3.0, reinvest_pct=50.0, wallet=500.0, steps=13)
    assert [r["step"] for r in out["steps"]] == list(range(1, 14))
    default = await growth(starting_bet=1.0, odds=3.0, reinvest_pct=50.0, wallet=500.0)
    assert len(default["steps"]) == cfg("strategies.compound.calculator_steps")  # no strategy limit: the default


@pytest.mark.parametrize(("steps", "status"), [(0, 422), (cfg("strategies.flows.max_slips_per_flow") + 1, 400)])
async def test_rows_stay_within_what_a_strategy_may_be_set_to(steps: int, status: int) -> None:
    from backend.api.main import app

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        answer = await client.get("/api/strategies/growth", params={"steps": steps, "wallet": 500})
    assert answer.status_code == status
