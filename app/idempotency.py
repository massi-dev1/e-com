"""PostgreSQL-backed idempotency claim, replay, and conflict helpers."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from fastapi import status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .common import utcnow
from .errors import AppError, ErrorCode
from .models.governance import IdempotencyRecord

MINIMUM_REPLAY_WINDOW = timedelta(hours=72)


def request_hash(payload: Any) -> str:
    """Hash a normalized JSON-compatible request payload."""
    normalized = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(normalized).hexdigest()


class ClaimDisposition(StrEnum):
    ACQUIRED = "ACQUIRED"
    REPLAY = "REPLAY"
    IN_PROGRESS = "IN_PROGRESS"
    FAILED = "FAILED"


@dataclass(frozen=True)
class IdempotencyClaim:
    disposition: ClaimDisposition
    record: IdempotencyRecord


async def claim_idempotency(
    session: AsyncSession,
    *,
    scope: str,
    route: str,
    key: str,
    fingerprint: str,
    now: datetime | None = None,
) -> IdempotencyClaim:
    """Claim a key without committing the caller's business transaction."""
    if not scope or not route or not key:
        raise ValueError("scope, route, and key are required")
    if len(key) > 255:
        raise ValueError("idempotency key is too long")

    now = now or utcnow()
    candidate = IdempotencyRecord(
        scope=scope,
        route=route,
        idempotency_key=key,
        request_hash=fingerprint,
        state="IN_PROGRESS",
        expires_at=now + MINIMUM_REPLAY_WINDOW,
    )

    try:
        async with session.begin_nested():
            session.add(candidate)
            await session.flush()
        return IdempotencyClaim(ClaimDisposition.ACQUIRED, candidate)
    except IntegrityError:
        pass

    existing = await session.scalar(
        select(IdempotencyRecord)
        .where(
            IdempotencyRecord.scope == scope,
            IdempotencyRecord.route == route,
            IdempotencyRecord.idempotency_key == key,
        )
        .with_for_update()
    )
    if existing is None:
        raise RuntimeError("idempotency conflict occurred but the existing record is missing")
    if existing.request_hash != fingerprint:
        raise AppError(
            ErrorCode.IDEMPOTENCY_CONFLICT,
            "The idempotency key was already used with a different request.",
            status.HTTP_409_CONFLICT,
        )

    if existing.state in {"FAILED", "EXPIRED"}:
        existing.state = "IN_PROGRESS"
        existing.response_status = None
        existing.response_body_ref = None
        existing.business_result_type = None
        existing.business_result_id = None
        existing.expires_at = now + MINIMUM_REPLAY_WINDOW
        await session.flush()
        return IdempotencyClaim(ClaimDisposition.ACQUIRED, existing)

    disposition = {
        "COMPLETED": ClaimDisposition.REPLAY,
        "IN_PROGRESS": ClaimDisposition.IN_PROGRESS,
    }[existing.state]
    return IdempotencyClaim(disposition, existing)


def complete_idempotency(
    record: IdempotencyRecord,
    *,
    response_status: int,
    response_body_ref: str | None,
    business_result_type: str,
    business_result_id: uuid.UUID,
) -> None:
    """Attach the durable result before the caller commits its transaction."""
    record.state = "COMPLETED"
    record.response_status = response_status
    record.response_body_ref = response_body_ref
    record.business_result_type = business_result_type
    record.business_result_id = business_result_id


def fail_idempotency(record: IdempotencyRecord) -> None:
    record.state = "FAILED"
