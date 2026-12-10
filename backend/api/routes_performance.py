"""Performance report page: how the models and the bets have really done on matches played after they were predicted
(backend/evaluation/performance.py)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from backend.database.engine import AsyncSessionFactory
from backend.evaluation import performance

router = APIRouter(prefix="/api/performance")


@router.get("/report")
async def report() -> dict[str, Any]:
    async with AsyncSessionFactory() as session:
        return await performance.report(session)
