"""Lease-based transactional outbox dispatcher primitives."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from .common import utcnow
from .models.governance import OutboxEvent

Publisher = Callable[[OutboxEvent], Awaitable[None]]


async def claim_outbox_batch(
    session: AsyncSession,
    *,
    batch_size: int = 50,
    lease_duration: timedelta = timedelta(seconds=30),
    now: datetime | None = None,
) -> tuple[uuid.UUID, list[OutboxEvent]]:
    """Claim available rows with `SKIP LOCKED`; the caller owns the transaction."""
    if batch_size < 1 or batch_size > 500:
        raise ValueError("batch_size must be between 1 and 500")
    now = now or utcnow()
    lease_id = uuid.uuid4()
    rows = list(
        (
            await session.scalars(
                select(OutboxEvent)
                .where(
                    OutboxEvent.available_at <= now,
                    or_(
                        OutboxEvent.publish_state == "PENDING",
                        (
                            (OutboxEvent.publish_state == "PROCESSING")
                            & (OutboxEvent.publish_lease_expires_at < now)
                        ),
                    ),
                )
                .order_by(OutboxEvent.available_at, OutboxEvent.id)
                .limit(batch_size)
                .with_for_update(skip_locked=True)
            )
        ).all()
    )
    for event in rows:
        event.publish_state = "PROCESSING"
        event.publish_lease_id = lease_id
        event.publish_lease_expires_at = now + lease_duration
        event.publish_attempts += 1
    await session.flush()
    return lease_id, rows


def mark_published(event: OutboxEvent, *, lease_id: uuid.UUID) -> None:
    if event.publish_lease_id != lease_id:
        raise ValueError("outbox lease does not match")
    event.publish_state = "PUBLISHED"
    event.publish_lease_id = None
    event.publish_lease_expires_at = None


def release_for_retry(
    event: OutboxEvent,
    *,
    lease_id: uuid.UUID,
    retry_at: datetime,
    dead_letter: bool = False,
) -> None:
    if event.publish_lease_id != lease_id:
        raise ValueError("outbox lease does not match")
    event.publish_state = "DEAD_LETTER" if dead_letter else "PENDING"
    event.available_at = retry_at
    event.publish_lease_id = None
    event.publish_lease_expires_at = None
