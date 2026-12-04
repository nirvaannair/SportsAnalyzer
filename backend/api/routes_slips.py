"""Bet slips page: GET /api/slips, how every strategy builds its slip right now (from the Stake fixtures
the helper captured down to the legs), why each leg was picked, why near-misses weren't, and the slips
actually made. Read-only; the logic lives in backend/slips.py and uses the autopilot's own plan()."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from backend.database.engine import AsyncSessionFactory
from backend.slips import view

router = APIRouter(prefix="/api/slips")


@router.get("")
async def slips() -> dict[str, Any]:
    async with AsyncSessionFactory() as session:
        result = await view(session)
        await session.rollback()  # plan() only reads; make sure nothing it touched is ever saved
        return result
