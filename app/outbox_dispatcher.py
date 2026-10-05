"""Lease-based transactional outbox dispatcher primitives."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from .common import utcnow
from .database import SessionLocal, dispose_engine
from .models.governance import OutboxEvent
from .observability import configure_logging
from .rabbitmq import close_rabbitmq, get_rabbitmq_channel

Publisher = Callable[[OutboxEvent], Awaitable[None]]
logger = logging.getLogger("app.outbox")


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


def retry_delay(attempt: int) -> timedelta:
    """Bounded exponential retry: 2, 4, 8... up to 15 minutes."""
    seconds = min(2 ** max(attempt, 1), 15 * 60)
    return timedelta(seconds=seconds)


async def dispatch_claimed_event(
    session: AsyncSession,
    *,
    event: OutboxEvent,
    lease_id: uuid.UUID,
    publisher: Publisher,
    max_attempts: int = 8,
    now: datetime | None = None,
) -> bool:
    now = now or utcnow()

    try:
        await publisher(event)
    except Exception:
        release_for_retry(
            event,
            lease_id=lease_id,
            retry_at=now + retry_delay(event.publish_attempts),
            dead_letter=event.publish_attempts >= max_attempts,
        )
        await session.commit()
        return False

    mark_published(event, lease_id=lease_id)
    await session.commit()
    return True


async def publish_to_rabbitmq(event: OutboxEvent) -> None:
    """Publish the versioned envelope as a persistent RabbitMQ message."""
    import aio_pika

    channel = await get_rabbitmq_channel()
    await channel.declare_queue("commerce.events", durable=True)
    body = json.dumps(
        {
            "event_id": str(event.event_id),
            "event_type": event.event_type,
            "event_version": event.event_version,
            "aggregate_type": event.aggregate_type,
            "aggregate_id": str(event.aggregate_id),
            "aggregate_version": event.aggregate_version,
            "correlation_id": str(event.correlation_id) if event.correlation_id else None,
            "causation_id": str(event.causation_id) if event.causation_id else None,
            "payload": event.payload,
        },
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    await channel.default_exchange.publish(
        aio_pika.Message(
            body=body,
            content_type="application/json",
            delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
            message_id=str(event.event_id),
            type=event.event_type,
        ),
        routing_key="commerce.events",
    )


async def dispatch_once(*, batch_size: int = 50) -> int:
    """Claim, commit, and publish one bounded batch."""
    async with SessionLocal() as session:
        lease_id, events = await claim_outbox_batch(session, batch_size=batch_size)
        await session.commit()
        for event in events:
            await dispatch_claimed_event(
                session,
                event=event,
                lease_id=lease_id,
                publisher=publish_to_rabbitmq,
            )
        return len(events)


async def run_dispatcher(*, idle_seconds: float = 0.5) -> None:
    """Continuously drain committed outbox rows until cancelled."""
    if idle_seconds <= 0 or idle_seconds > 60:
        raise ValueError("idle_seconds must be between 0 and 60")
    try:
        while True:
            try:
                count = await dispatch_once()
            except Exception:
                logger.exception("outbox_dispatch_cycle_failed")
                count = 0
            if count == 0:
                await asyncio.sleep(idle_seconds)
    finally:
        await close_rabbitmq()
        await dispose_engine()


def main() -> None:
    configure_logging(debug=False)
    try:
        asyncio.run(run_dispatcher())
    except KeyboardInterrupt:
        logger.info("outbox_dispatcher_stopped")


if __name__ == "__main__":
    main()
