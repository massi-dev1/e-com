"""Versioned event envelopes plus transactional inbox/outbox helpers."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .common import utcnow
from .models.governance import InboxEvent, OutboxEvent


class EventEnvelope(BaseModel):
    model_config = ConfigDict(frozen=True)

    event_id: uuid.UUID = Field(default_factory=uuid.uuid4)
    event_type: str
    event_version: int = Field(default=1, ge=1)
    aggregate_type: str
    aggregate_id: uuid.UUID
    aggregate_version: int | None = Field(default=None, ge=1)
    occurred_at: datetime = Field(default_factory=utcnow)
    correlation_id: uuid.UUID | None = None
    causation_id: uuid.UUID | None = None
    payload: dict[str, Any]


def enqueue_event(
    session: AsyncSession,
    envelope: EventEnvelope,
    *,
    available_at: datetime | None = None,
) -> OutboxEvent:
    """Add an event to the caller's transaction; never commit here."""
    event = OutboxEvent(
        event_id=envelope.event_id,
        event_type=envelope.event_type,
        event_version=envelope.event_version,
        aggregate_type=envelope.aggregate_type,
        aggregate_id=envelope.aggregate_id,
        aggregate_version=envelope.aggregate_version,
        payload=envelope.payload,
        correlation_id=envelope.correlation_id,
        causation_id=envelope.causation_id,
        available_at=available_at or utcnow(),
        publish_state="PENDING",
    )
    session.add(event)
    return event


async def record_inbox_event(
    session: AsyncSession,
    *,
    provider: str,
    account_ref: str | None,
    external_event_key: str,
    payload: dict[str, Any] | None,
    raw_ref: str | None,
    authentication_state: str,
) -> tuple[InboxEvent, bool]:
    """Insert a provider event once; return `(event, created)`."""
    candidate = InboxEvent(
        provider=provider,
        account_ref=account_ref,
        external_event_key=external_event_key,
        payload=payload,
        raw_ref=raw_ref,
        received_at=utcnow(),
        authentication_state=authentication_state,
        processing_state="PENDING",
    )
    try:
        async with session.begin_nested():
            session.add(candidate)
            await session.flush()
        return candidate, True
    except IntegrityError as exc:
        existing = await session.scalar(
            select(InboxEvent).where(
                InboxEvent.provider == provider,
                InboxEvent.account_ref.is_(None)
                if account_ref is None
                else InboxEvent.account_ref == account_ref,
                InboxEvent.external_event_key == external_event_key,
            )
        )
        if existing is None:
            raise RuntimeError(
                "inbox conflict occurred but the existing event is missing"
            ) from exc
        return existing, False
