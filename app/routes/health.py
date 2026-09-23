"""Liveness and database-readiness endpoints."""

from fastapi import APIRouter

router = APIRouter(prefix="/health", tags=["health"])


@router.get("/live")
async def live() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/ready")
async def ready() -> dict[str, str]:
    # Import lazily so liveness remains available even when a database driver
    # is missing or the database initialization path is unhealthy.
    from sqlalchemy import text

    from app.database import SessionLocal

    async with SessionLocal() as db:
        await db.execute(text("SELECT 1"))
    return {"status": "ready"}
