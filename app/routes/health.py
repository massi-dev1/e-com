"""Minimal liveness and configurable dependency-readiness endpoints."""

import logging

from fastapi import APIRouter
from fastapi.responses import JSONResponse, Response
from sqlalchemy import text

from app.config import settings
from app.database import SessionLocal
from app.errors import AppError, ErrorCode
from app.rabbitmq import get_rabbitmq_channel
from app.redis_client import get_redis

logger = logging.getLogger("app.health")
router = APIRouter(prefix="/health", tags=["health"])


@router.get("/live")
async def live() -> dict[str, str]:
    """Always 200 while the process runs. Does NOT touch any dependency."""
    return {"status": "ok"}


@router.get("/ready", response_model=dict[str, str])
async def ready() -> Response:
    """Return coarse readiness without exposing dependency topology or errors."""
    try:
        async with SessionLocal() as session:
            await session.execute(text("SELECT 1"))
    except Exception:
        logger.warning("Readiness check failed: database unreachable", exc_info=True)
        raise AppError(
            ErrorCode.DEPENDENCY_UNAVAILABLE,
            "The service is not ready.",
            503,
            retryable=True,
        ) from None

    if settings.readiness_check_redis:
        try:
            await get_redis().ping()
        except Exception:
            logger.warning("Readiness check failed: Redis unreachable", exc_info=True)
            raise AppError(
                ErrorCode.DEPENDENCY_UNAVAILABLE,
                "The service is not ready.",
                503,
                retryable=True,
            ) from None

    if settings.readiness_check_rabbitmq:
        try:
            channel = await get_rabbitmq_channel()
            if channel.is_closed:
                raise RuntimeError("RabbitMQ readiness channel is closed")
        except Exception:
            logger.warning("Readiness check failed: RabbitMQ unreachable", exc_info=True)
            raise AppError(
                ErrorCode.DEPENDENCY_UNAVAILABLE,
                "The service is not ready.",
                503,
                retryable=True,
            ) from None

    return JSONResponse(content={"status": "ready"})
