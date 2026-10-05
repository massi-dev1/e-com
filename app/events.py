"""Versioned event envelopes plus transactional inbox/outbox helpers."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .common import utcnow
from .models.governance import AuditEvent, HandlerExecution, InboxEvent, OutboxEvent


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


def record_audit_event(
    session: AsyncSession,
    *,
    actor_type: str,
    actor_user_id: uuid.UUID | None,
    action: str,
    object_type: str,
    object_id: uuid.UUID | None,
    after_diff: dict[str, Any] | None = None,
    reason: str | None = None,
) -> AuditEvent:
    """Add a minimized audit record to the caller's transaction."""
    event = AuditEvent(
        occurred_at=utcnow(),
        actor_type=actor_type,
        actor_user_id=actor_user_id,
        source="API",
        action=action,
        object_type=object_type,
        object_id=object_id,
        after_diff=after_diff,
        reason=reason,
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
            raise RuntimeError("inbox conflict occurred but the existing event is missing") from exc
        return existing, False


async def claim_handler_execution(
    session: AsyncSession,
    *,
    handler_name: str,
    handler_version: str,
    inbox_event_id: uuid.UUID | None = None,
    outbox_event_id: uuid.UUID | None = None,
    lease_duration: timedelta = timedelta(seconds=30),
    now: datetime | None = None,
) -> tuple[HandlerExecution, bool]:
    """Claim one handler/event identity; completed duplicates are no-ops."""
    if (inbox_event_id is None) == (outbox_event_id is None):
        raise ValueError("exactly one event identity is required")
    now = now or utcnow()
    candidate = HandlerExecution(
        inbox_event_id=inbox_event_id,
        outbox_event_id=outbox_event_id,
        handler_name=handler_name,
        handler_version=handler_version,
        state="PROCESSING",
        lease_id=uuid.uuid4(),
        lease_expires_at=now + lease_duration,
        attempts=1,
        last_attempt_at=now,
    )
    try:
        async with session.begin_nested():
            session.add(candidate)
            await session.flush()
        return candidate, True
    except IntegrityError:
        conditions = [HandlerExecution.handler_name == handler_name]
        if inbox_event_id is not None:
            conditions.append(HandlerExecution.inbox_event_id == inbox_event_id)
        else:
            conditions.append(HandlerExecution.outbox_event_id == outbox_event_id)
        existing = await session.scalar(
            select(HandlerExecution).where(*conditions).with_for_update()
        )
        if existing is None:
            raise RuntimeError(
                "handler execution conflict without an existing row"
            ) from None
        if existing.state == "SUCCEEDED":
            return existing, False
        if existing.state == "PROCESSING" and existing.lease_expires_at:
            if existing.lease_expires_at > now:
                return existing, False
        existing.state = "PROCESSING"
        existing.handler_version = handler_version
        existing.lease_id = uuid.uuid4()
        existing.lease_expires_at = now + lease_duration
        existing.attempts += 1
        existing.last_attempt_at = now
        existing.error = None
        await session.flush()
        return existing, True


def complete_handler_execution(execution: HandlerExecution, *, result: str | None = None) -> None:
    execution.state = "SUCCEEDED"
    execution.result = result
    execution.error = None
    execution.lease_id = None
    execution.lease_expires_at = None


def fail_handler_execution(
    execution: HandlerExecution,
    *,
    error: str,
    retry_at: datetime | None,
    dead_letter: bool = False,
) -> None:
    execution.state = "DEAD_LETTER" if dead_letter else "FAILED"
    execution.error = error[:4000]
    execution.next_attempt_at = retry_at
    execution.lease_id = None
    execution.lease_expires_at = None
