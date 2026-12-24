"""Approvals page: GET /api/approvals, the real-money bets waiting for the owner's click. The
logic lives in backend/approvals.py and the clicks go to /api/stake/orders/{id}/approve and /reject. POST
/api/approvals/test-notification shows a Windows notification like the one a waiting bet brings."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from backend.approvals import view
from backend.core import notify
from backend.database.engine import AsyncSessionFactory

router = APIRouter(prefix="/api/approvals")


@router.get("")
async def approvals() -> dict[str, Any]:
    async with AsyncSessionFactory() as session:
        return await view(session)


@router.post("/test-notification")
async def test_notification() -> dict[str, Any]:
    shown, why = await notify.show("This is a test", ["A bet that needs your approval looks like this.",
                                                      "Nothing is waiting for you."], "/approvals")
    return {"shown": shown, "why": why}
