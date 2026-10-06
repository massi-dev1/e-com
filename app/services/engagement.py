"""Wishlist, restock, suggestions, notifications, marketing, and documents."""

import hashlib
from datetime import timedelta

from sqlalchemy import func, select

from app.common import utcnow
from app.models.engagement import NotificationIntent


async def create_notification_intent(
    session,
    *,
    recipient_type: str,
    recipient_id,
    channel: str,
    purpose: str,
    source_event_type: str,
    source_event_id,
    locale: str,
    template_version: str,
    daily_quota: int = 20,
):
    if locale not in {"ar", "fr"}:
        raise ValueError("notification locale must be ar or fr")
    if not template_version:
        raise ValueError("notification template version is required")
    identity = ":".join(
        [
            recipient_type,
            str(recipient_id),
            channel,
            purpose,
            str(source_event_id),
            template_version,
        ]
    )
    dedup_key = hashlib.sha256(identity.encode()).hexdigest()
    existing = await session.scalar(
        select(NotificationIntent).where(NotificationIntent.dedup_key == dedup_key)
    )
    if existing is not None:
        return existing
    since = utcnow() - timedelta(days=1)
    count = await session.scalar(
        select(func.count())
        .select_from(NotificationIntent)
        .where(
            NotificationIntent.recipient_type == recipient_type,
            NotificationIntent.recipient_id == recipient_id,
            NotificationIntent.channel == channel,
            NotificationIntent.created_at >= since,
        )
    )
    state = "SUPPRESSED" if int(count or 0) >= daily_quota else "QUEUED"
    row = NotificationIntent(
        recipient_type=recipient_type,
        recipient_id=recipient_id,
        channel=channel,
        purpose=purpose,
        source_event_type=source_event_type,
        source_event_id=source_event_id,
        locale=locale,
        template_version=template_version,
        state=state,
        dedup_key=dedup_key,
    )
    session.add(row)
    await session.flush()
    return row
