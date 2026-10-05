from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.common import utcnow
from app.database import SessionLocal
from app.events import EventEnvelope, enqueue_event, record_inbox_event
from app.models.governance import InboxEvent, OutboxEvent
from app.outbox_dispatcher import (
    claim_outbox_batch,
    dispatch_claimed_event,
)


@pytest.mark.asyncio
async def test_outbox_failure_is_retried_then_published(
    migrated_test_database: None,
) -> None:
    now = utcnow()

    async with SessionLocal() as session:
        event = enqueue_event(
            session,
            EventEnvelope(
                event_type="test.retry",
                aggregate_type="test",
                aggregate_id=uuid4(),
                payload={"test": True},
            ),
            available_at=now,
        )
        await session.commit()
        event_id = event.id

    async with SessionLocal() as session:
        lease_id, events = await claim_outbox_batch(
            session,
            now=now,
        )
        await session.commit()

        async def failing_publisher(_: OutboxEvent) -> None:
            raise RuntimeError("temporary provider failure")

        published = await dispatch_claimed_event(
            session,
            event=events[0],
            lease_id=lease_id,
            publisher=failing_publisher,
            now=now,
        )
        assert published is False

    async with SessionLocal() as session:
        stored = await session.get(OutboxEvent, event_id)
        assert stored is not None
        assert stored.publish_state == "PENDING"
        assert stored.publish_attempts == 1
        retry_at = stored.available_at

        _, too_early = await claim_outbox_batch(
            session,
            now=retry_at - timedelta(microseconds=1),
        )
        assert too_early == []

        lease_id, retry_events = await claim_outbox_batch(
            session,
            now=retry_at,
        )
        await session.commit()

        published_ids: list = []

        async def successful_publisher(item: OutboxEvent) -> None:
            published_ids.append(item.event_id)

        published = await dispatch_claimed_event(
            session,
            event=retry_events[0],
            lease_id=lease_id,
            publisher=successful_publisher,
            now=retry_at,
        )

        assert published is True
        assert published_ids == [retry_events[0].event_id]

    async with SessionLocal() as session:
        stored = await session.get(OutboxEvent, event_id)
        assert stored is not None
        assert stored.publish_state == "PUBLISHED"
        assert stored.publish_attempts == 2


@pytest.mark.asyncio
async def test_duplicate_inbox_delivery_creates_one_event(
    migrated_test_database: None,
) -> None:
    external_key = f"provider-event-{uuid4()}"

    async def deliver():
        async with SessionLocal() as session:
            event, created = await record_inbox_event(
                session,
                provider="test-provider",
                account_ref="test-account",
                external_event_key=external_key,
                payload={"status": "DELIVERED"},
                raw_ref=None,
                authentication_state="AUTHENTICATED",
            )
            await session.commit()
            return event.id, created

    first = await deliver()
    second = await deliver()

    assert first[0] == second[0]
    assert first[1] is True
    assert second[1] is False

    async with SessionLocal() as session:
        count = await session.scalar(
            select(func.count(InboxEvent.id)).where(
                InboxEvent.provider == "test-provider",
                InboxEvent.account_ref == "test-account",
                InboxEvent.external_event_key == external_key,
            )
        )
        assert count == 1