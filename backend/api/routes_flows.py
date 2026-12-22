"""Flows page: GET /api/flows, every real-money flow on Stake as a chain of its slips, with Stake's own figures and
the checks of each slip and each roll between two slips. Read-only; the logic lives in backend/flows.py."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from backend.database.engine import AsyncSessionFactory
from backend.flows import view

router = APIRouter(prefix="/api/flows")


@router.get("")
async def flows() -> dict[str, Any]:
    async with AsyncSessionFactory() as session:
        return await view(session)
