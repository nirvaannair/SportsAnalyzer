"""The dashboard's Notifications page (backend/notifications.py): GET /api/notifications, and POST
/api/notifications/read once they have been seen."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel

from backend.database.engine import AsyncSessionFactory
from backend.notifications import mark_read, view

router = APIRouter(prefix="/api/notifications")


class Seen(BaseModel):
    up_to: int


@router.get("")
async def notifications() -> dict[str, Any]:
    async with AsyncSessionFactory() as session:
        return await view(session)


@router.post("/read")
async def read(body: Seen) -> dict[str, Any]:
    async with AsyncSessionFactory() as session:
        await mark_read(session, body.up_to)
        await session.commit()
        return await view(session)
