"""Approvals page: GET /api/approvals, the real-money bets waiting for the owner's click. Read-only; the logic lives in
backend/approvals.py and the clicks go to /api/stake/orders/{id}/approve and /reject."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from backend.approvals import view
from backend.database.engine import AsyncSessionFactory

router = APIRouter(prefix="/api/approvals")


@router.get("")
async def approvals() -> dict[str, Any]:
    async with AsyncSessionFactory() as session:
        return await view(session)
