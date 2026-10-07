"""Scoped PostgreSQL idempotency with encrypted replay responses."""

import hashlib
import json
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common import utcnow
from app.config import settings
from app.errors import AppError, ErrorCode
from app.models.governance import IdempotencyRecord
from app.security import seal_value, unseal_value


@dataclass(frozen=True)
class IdempotencyClaim:
    record: IdempotencyRecord
    replay: dict | None = None


def request_digest(payload: dict) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()
    return hashlib.sha256(encoded).hexdigest()


async def claim(
    db: AsyncSession,
    *,
    scope: str,
    route: str,
    key: str,
    payload: dict,
) -> IdempotencyClaim:
    if not key or len(key) > 255:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "A valid Idempotency-Key header is required.",
            422,
        )
    lock_key = f"idempotency:{scope}:{route}:{key}"
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(lock_key, 0))))
    digest = request_digest(payload)
    existing = await db.scalar(
        select(IdempotencyRecord)
        .where(
            IdempotencyRecord.scope == scope,
            IdempotencyRecord.route == route,
            IdempotencyRecord.idempotency_key == key,
        )
        .with_for_update()
    )
    if existing is not None:
        if existing.request_hash != digest:
            raise AppError(
                ErrorCode.IDEMPOTENCY_CONFLICT,
                "The idempotency key was already used with a different request.",
                409,
            )
        if existing.state == "COMPLETED" and existing.response_ciphertext:
            raw = unseal_value(
                settings.session_secret.get_secret_value(),
                existing.response_ciphertext,
                context="idempotency-response",
            )
            return IdempotencyClaim(existing, json.loads(raw))
        raise AppError(
            ErrorCode.REQUEST_IN_PROGRESS,
            "The original request is still being processed.",
            409,
            retryable=True,
        )
    record = IdempotencyRecord(
        scope=scope,
        route=route,
        idempotency_key=key,
        request_hash=digest,
        state="IN_PROGRESS",
        expires_at=utcnow() + timedelta(hours=settings.idempotency_ttl_hours),
    )
    db.add(record)
    await db.flush()
    return IdempotencyClaim(record)


def complete(
    record: IdempotencyRecord,
    *,
    response_status: int,
    response: dict,
    result_type: str,
    result_id,
) -> None:
    raw = json.dumps(response, sort_keys=True, separators=(",", ":"), default=str)
    record.state = "COMPLETED"
    record.response_status = response_status
    record.response_ciphertext = seal_value(
        settings.session_secret.get_secret_value(),
        raw,
        context="idempotency-response",
    )
    record.business_result_type = result_type
    record.business_result_id = result_id
