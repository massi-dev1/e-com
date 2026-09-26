"""Minimal liveness and configurable dependency-readiness endpoints."""

import logging

from fastapi import APIRouter
from fastapi.responses import JSONResponse, Response
from sqlalchemy import text

from app.config import settings
from app.database import SessionLocal
from app.rabbitmq import get_rabbitmq_channel
from app.redis_client import get_redis

logger = logging.getLogger("app.health")
router = APIRouter(prefix="/health", tags=["health"])


@router.get("/live")
async def live() -> dict[str, str]:
    """Always 200 while the process runs. Does NOT touch any dependency."""
    return {"status": "ok"}


@router.get("/ready")
async def ready() -> Response:
    """Return coarse readiness without exposing dependency topology or errors."""
    try:
        async with SessionLocal() as session:
            await session.execute(text("SELECT 1"))
    except Exception:
        logger.warning("Readiness check failed: database unreachable", exc_info=True)
        return JSONResponse(status_code=503, content={"status": "unavailable"})

    if settings.readiness_check_redis:
        try:
            await get_redis().ping()
        except Exception:
            logger.warning("Readiness check failed: Redis unreachable", exc_info=True)
            return JSONResponse(status_code=503, content={"status": "unavailable"})

    if settings.readiness_check_rabbitmq:
        try:
            channel = await get_rabbitmq_channel()
            if channel.is_closed:
                raise RuntimeError("RabbitMQ readiness channel is closed")
        except Exception:
            logger.warning("Readiness check failed: RabbitMQ unreachable", exc_info=True)
            return JSONResponse(status_code=503, content={"status": "unavailable"})

    return JSONResponse(content={"status": "ready"})
"""
@router.get("/ready")
async def ready() -> Response:
    checks: dict[str, str] = {}
    is_ready = True

    try:
        async with SessionLocal() as session:
            await session.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception:
        logger.warning("Readiness check failed: database unreachable", exc_info=True)
        checks["database"] = "unavailable"
        is_ready = False

    if settings.readiness_check_redis:
        try:
            await get_redis().ping()
            checks["redis"] = "ok"
        except Exception:
            logger.warning("Readiness check failed: Redis unreachable", exc_info=True)
            checks["redis"] = "unavailable"
            is_ready = False
    else:
        checks["redis"] = "disabled"

    if settings.readiness_check_rabbitmq:
        try:
            channel = await get_rabbitmq_channel()
            if channel.is_closed:
                raise RuntimeError("RabbitMQ readiness channel is closed")
            checks["rabbitmq"] = "ok"
        except Exception:
            logger.warning("Readiness check failed: RabbitMQ unreachable", exc_info=True)
            checks["rabbitmq"] = "unavailable"
            is_ready = False
    else:
        checks["rabbitmq"] = "disabled"

    return JSONResponse(
        status_code=200 if is_ready else 503,
        content={
            "status": "ready" if is_ready else "unavailable",
            "checks": checks,
        },
    ) """