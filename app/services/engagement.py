"""Day 6 engagement, consent, notification, and marketing workflows."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common import utcnow
from app.config import settings
from app.errors import AppError, ErrorCode
from app.events import EventEnvelope, enqueue_event, record_audit_event
from app.integrations.meta import meta_adapter
from app.models.catalog_inventory import Product, StockBalance, Variant
from app.models.engagement import (
    InAppNotification,
    MarketingEvent,
    NotificationAttempt,
    NotificationIntent,
    ProductSuggestion,
    PushSubscription,
    StockSubscription,
    WishlistItem,
)
from app.models.governance import OutboxEvent
from app.models.identity import ConsentRecord, Customer
from app.security import seal_value

SUPPORTED_LOCALES = {"ar", "fr"}
MARKETING_EVENT_NAMES = {
    "PageView",
    "ViewContent",
    "Search",
    "AddToCart",
    "InitiateCheckout",
    "Purchase",
    "OrderDelivered",
}


def effective_locale(locale: str | None) -> str:
    return locale if locale in SUPPORTED_LOCALES else "fr"


async def set_wishlist(
    session: AsyncSession, *, customer_id: uuid.UUID, product_id: uuid.UUID, active: bool
) -> WishlistItem:
    product = await session.get(Product, product_id)
    if product is None or product.status == "ARCHIVED":
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Product was not found.", 404)
    row = await session.scalar(
        select(WishlistItem)
        .where(WishlistItem.customer_id == customer_id, WishlistItem.product_id == product_id)
        .order_by(WishlistItem.created_at.desc())
        .limit(1)
        .with_for_update()
    )
    state = "ACTIVE" if active else "REMOVED"
    if row is None:
        row = WishlistItem(customer_id=customer_id, product_id=product_id, state=state)
        session.add(row)
    else:
        row.state = state
    await session.flush()
    return row


async def set_restock_subscription(
    session: AsyncSession, *, customer_id: uuid.UUID, variant_id: uuid.UUID, active: bool
) -> StockSubscription:
    variant = await session.get(Variant, variant_id)
    if variant is None or variant.status != "ACTIVE":
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Variant was not found.", 404)
    if active:
        available = int(
            await session.scalar(
                select(
                    func.coalesce(
                        func.sum(
                            StockBalance.sellable_on_hand
                            - StockBalance.cart_held
                            - StockBalance.order_allocated
                        ),
                        0,
                    )
                ).where(StockBalance.variant_id == variant_id)
            )
            or 0
        )
        if available > 0:
            raise AppError(
                ErrorCode.VERSION_CONFLICT,
                "The variant is already available and cannot receive a restock subscription.",
                409,
            )
    row = await session.scalar(
        select(StockSubscription)
        .where(
            StockSubscription.customer_id == customer_id,
            StockSubscription.variant_id == variant_id,
        )
        .order_by(StockSubscription.created_at.desc())
        .limit(1)
        .with_for_update()
    )
    if row is None:
        row = StockSubscription(
            customer_id=customer_id,
            variant_id=variant_id,
            state="ACTIVE" if active else "UNSUBSCRIBED",
        )
        session.add(row)
    elif active:
        row.state = "ACTIVE"
        row.notification_state = None
        row.notified_at = None
        row.source_event_id = None
        row.notification_intent_id = None
        row.provider_accepted_at = None
        row.last_failure_at = None
    else:
        row.state = "UNSUBSCRIBED"
    await session.flush()
    return row


async def create_suggestion(
    session: AsyncSession,
    *,
    subject: str,
    media_refs: list[str],
    customer_id: uuid.UUID | None,
    guest_session_id: uuid.UUID | None,
) -> ProductSuggestion:
    if (customer_id is None) == (guest_session_id is None):
        raise AppError(ErrorCode.AUTH_REQUIRED, "A customer or guest session is required.", 401)
    if any(len(item) > 500 for item in media_refs):
        raise AppError(ErrorCode.VALIDATION_ERROR, "A media reference is too long.", 422)
    row = ProductSuggestion(
        subject=subject.strip(),
        customer_id=customer_id,
        session_id=guest_session_id,
        media_refs=media_refs,
        status="SUBMITTED",
    )
    session.add(row)
    await session.flush()
    return row


async def moderate_suggestion(
    session: AsyncSession,
    *,
    suggestion_id: uuid.UUID,
    expected_version: int,
    status: str,
    response: str | None,
    linked_product_id: uuid.UUID | None,
    actor_user_id: uuid.UUID,
) -> ProductSuggestion:
    row = await session.scalar(
        select(ProductSuggestion).where(ProductSuggestion.id == suggestion_id).with_for_update()
    )
    if row is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Suggestion was not found.", 404)
    if row.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The suggestion has changed.",
            409,
            current_version=row.version,
        )
    if linked_product_id is not None and await session.get(Product, linked_product_id) is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Linked product was not found.", 404)
    row.status = status
    row.response = response.strip() if response else None
    row.linked_product_id = linked_product_id
    record_audit_event(
        session,
        actor_type="USER",
        actor_user_id=actor_user_id,
        action="suggestion.moderate",
        object_type="product_suggestion",
        object_id=row.id,
        after_diff={"status": status, "linked_product_id": str(linked_product_id)},
    )
    await session.flush()
    return row


async def record_consent(
    session: AsyncSession,
    *,
    subject_type: str,
    subject_id: uuid.UUID,
    session_id: uuid.UUID | None,
    purpose: str,
    action: str,
    document_version: str | None,
    evidence_ref: str | None,
) -> ConsentRecord:
    row = ConsentRecord(
        occurred_at=utcnow(),
        subject_type=subject_type,
        subject_id=subject_id,
        session_id=session_id,
        purpose=purpose,
        document_version=document_version,
        action=action,
        evidence_ref=evidence_ref,
    )
    session.add(row)
    await session.flush()
    return row


async def current_consent(
    session: AsyncSession, *, subject_type: str, subject_id: uuid.UUID, purpose: str
) -> ConsentRecord | None:
    return await session.scalar(
        select(ConsentRecord)
        .where(
            ConsentRecord.subject_type == subject_type,
            ConsentRecord.subject_id == subject_id,
            ConsentRecord.purpose == purpose,
        )
        .order_by(ConsentRecord.occurred_at.desc(), ConsentRecord.id.desc())
        .limit(1)
    )


async def has_consent(
    session: AsyncSession, *, subject_type: str, subject_id: uuid.UUID, purpose: str
) -> bool:
    latest = await current_consent(
        session, subject_type=subject_type, subject_id=subject_id, purpose=purpose
    )
    return latest is not None and latest.action == "GRANT"


async def create_notification_intent(
    session: AsyncSession,
    *,
    recipient_type: str,
    recipient_id: uuid.UUID | None,
    channel: str,
    purpose: str,
    source_event_type: str,
    source_event_id: uuid.UUID,
    locale: str | None,
    template_version: str,
    quota_class: str = "TRANSACTIONAL",
    consent_purpose: str | None = None,
    consent_evidence_ref: str | None = None,
    daily_quota: int = 20,
    expires_at=None,
) -> NotificationIntent:
    if quota_class not in {"AUTHENTICATION", "TRANSACTIONAL", "MARKETING"}:
        raise ValueError("invalid notification quota class")
    if quota_class == "MARKETING" and not consent_purpose:
        raise ValueError("marketing notification requires a consent purpose")
    if not template_version:
        raise ValueError("notification template version is required")
    locale = effective_locale(locale)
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
            NotificationIntent.quota_class == quota_class,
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
        quota_class=quota_class,
        consent_purpose=consent_purpose,
        consent_evidence_ref=consent_evidence_ref,
        expires_at=expires_at,
        state=state,
        suppressed_reason="QUOTA_EXCEEDED" if state == "SUPPRESSED" else None,
        dedup_key=dedup_key,
    )
    session.add(row)
    await session.flush()
    return row


async def queue_restock_notifications(
    session: AsyncSession, *, variant_id: uuid.UUID, source_event_id: uuid.UUID
) -> list[NotificationIntent]:
    available = int(
        await session.scalar(
            select(
                func.coalesce(
                    func.sum(
                        StockBalance.sellable_on_hand
                        - StockBalance.cart_held
                        - StockBalance.order_allocated
                    ),
                    0,
                )
            ).where(StockBalance.variant_id == variant_id)
        )
        or 0
    )
    if available <= 0:
        return []
    subscriptions = list(
        (
            await session.scalars(
                select(StockSubscription)
                .where(
                    StockSubscription.variant_id == variant_id,
                    StockSubscription.state == "ACTIVE",
                    StockSubscription.notification_intent_id.is_(None),
                )
                .order_by(StockSubscription.id)
                .with_for_update()
            )
        ).all()
    )
    intents: list[NotificationIntent] = []
    for subscription in subscriptions:
        customer = await session.get(Customer, subscription.customer_id)
        intent = await create_notification_intent(
            session,
            recipient_type="CUSTOMER",
            recipient_id=subscription.customer_id,
            channel="IN_APP",
            purpose="RESTOCK",
            source_event_type="INVENTORY_AVAILABLE",
            source_event_id=source_event_id,
            locale=customer.preferred_locale if customer else "fr",
            template_version="restock-v1",
            quota_class="TRANSACTIONAL",
        )
        subscription.notification_state = "QUEUED"
        subscription.source_event_id = source_event_id
        subscription.notification_intent_id = intent.id
        intents.append(intent)
    await session.flush()
    return intents


async def deliver_notification_intent(
    session: AsyncSession, *, intent_id: uuid.UUID, provider_accepts: bool = True
) -> NotificationIntent:
    intent = await session.scalar(
        select(NotificationIntent).where(NotificationIntent.id == intent_id).with_for_update()
    )
    if intent is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Notification intent was not found.", 404)
    if intent.state in {"DELIVERED", "SUPPRESSED", "EXPIRED"}:
        return intent
    now = utcnow()
    if intent.expires_at is not None and intent.expires_at <= now:
        intent.state = "EXPIRED"
        return intent
    if intent.quota_class == "MARKETING" and (
        intent.recipient_id is None
        or not await has_consent(
            session,
            subject_type=intent.recipient_type,
            subject_id=intent.recipient_id,
            purpose=intent.consent_purpose or "MARKETING",
        )
    ):
        intent.state = "SUPPRESSED"
        intent.suppressed_reason = "CONSENT_WITHDRAWN"
        return intent
    attempt_number = (
        int(
            await session.scalar(
                select(func.coalesce(func.max(NotificationAttempt.attempt_number), 0)).where(
                    NotificationAttempt.notification_intent_id == intent.id
                )
            )
            or 0
        )
        + 1
    )
    session.add(
        NotificationAttempt(
            occurred_at=now,
            notification_intent_id=intent.id,
            provider="LOCAL" if intent.channel == "IN_APP" else "TEST",
            attempt_number=attempt_number,
            state="ACCEPTED" if provider_accepts else "FAILED",
            submitted_at=now,
            error_code=None if provider_accepts else "TEST_FAILURE",
            external_ref=f"notification:{intent.id}:{attempt_number}" if provider_accepts else None,
        )
    )
    subscription = await session.scalar(
        select(StockSubscription).where(StockSubscription.notification_intent_id == intent.id)
    )
    if provider_accepts:
        intent.state = "DELIVERED" if intent.channel == "IN_APP" else "SUBMITTED"
        if intent.channel == "IN_APP" and intent.recipient_id is not None:
            exists = await session.scalar(
                select(InAppNotification).where(
                    InAppNotification.customer_id == intent.recipient_id,
                    InAppNotification.source_intent_id == intent.id,
                )
            )
            if exists is None:
                session.add(
                    InAppNotification(
                        customer_id=intent.recipient_id,
                        source_intent_id=intent.id,
                        source_event_id=intent.source_event_id,
                        payload={
                            "purpose": intent.purpose,
                            "locale": intent.locale,
                            "template_version": intent.template_version,
                        },
                    )
                )
        if subscription is not None:
            subscription.state = "NOTIFIED"
            subscription.notification_state = "ACCEPTED"
            subscription.notified_at = now
            subscription.provider_accepted_at = now
    else:
        intent.state = "FAILED"
        if subscription is not None:
            subscription.notification_state = "FAILED"
            subscription.last_failure_at = now
    await session.flush()
    return intent


async def record_notification_delivery_failure(
    session: AsyncSession, *, intent_id: uuid.UUID, error_code: str
) -> NotificationIntent:
    """Record a failure reported after provider acceptance without resubscribing."""
    intent = await session.scalar(
        select(NotificationIntent).where(NotificationIntent.id == intent_id).with_for_update()
    )
    if intent is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Notification intent was not found.", 404)
    attempt_number = (
        int(
            await session.scalar(
                select(func.coalesce(func.max(NotificationAttempt.attempt_number), 0)).where(
                    NotificationAttempt.notification_intent_id == intent.id
                )
            )
            or 0
        )
        + 1
    )
    now = utcnow()
    session.add(
        NotificationAttempt(
            occurred_at=now,
            notification_intent_id=intent.id,
            provider="TEST",
            attempt_number=attempt_number,
            state="FAILED",
            error_code=error_code[:100],
        )
    )
    intent.state = "FAILED"
    subscription = await session.scalar(
        select(StockSubscription).where(StockSubscription.notification_intent_id == intent.id)
    )
    if subscription is not None:
        subscription.notification_state = "DELIVERY_FAILED"
        subscription.last_failure_at = now
        # State stays NOTIFIED; explicit customer resubscription is required.
    await session.flush()
    return intent


async def register_push_subscription(
    session: AsyncSession, *, customer_id: uuid.UUID, endpoint: str, keys: dict[str, str]
) -> PushSubscription:
    encrypted_endpoint = seal_value(
        settings.session_secret.get_secret_value(), endpoint, context="push-endpoint"
    )
    endpoint_hash = hashlib.sha256(endpoint.encode()).hexdigest()
    encrypted_keys = seal_value(
        settings.session_secret.get_secret_value(),
        json.dumps(keys, sort_keys=True),
        context="push-keys",
    )
    existing = await session.scalar(
        select(PushSubscription)
        .where(PushSubscription.endpoint_hash == endpoint_hash)
        .order_by(PushSubscription.created_at.desc())
        .limit(1)
        .with_for_update()
    )
    if existing is not None:
        if existing.customer_id != customer_id and existing.state == "ACTIVE":
            raise AppError(
                ErrorCode.VERSION_CONFLICT,
                "This push endpoint is already registered.",
                409,
            )
        existing.customer_id = customer_id
        existing.encrypted_endpoint = encrypted_endpoint
        existing.encrypted_keys = encrypted_keys
        existing.state = "ACTIVE"
        existing.revoked_at = None
        await session.flush()
        return existing
    row = PushSubscription(
        customer_id=customer_id,
        encrypted_endpoint=encrypted_endpoint,
        endpoint_hash=endpoint_hash,
        encrypted_keys=encrypted_keys,
        state="ACTIVE",
    )
    session.add(row)
    await session.flush()
    return row


async def create_marketing_event(
    session: AsyncSession,
    *,
    event_name: str,
    event_id: str,
    subject_type: str | None,
    subject_id: uuid.UUID | None,
    quote_id: uuid.UUID | None,
    order_id: uuid.UUID | None,
    source: str,
    consent_ref: str | None,
    payload: dict | None = None,
) -> MarketingEvent:
    if event_name not in MARKETING_EVENT_NAMES:
        raise AppError(ErrorCode.VALIDATION_ERROR, "Marketing event name is not allowed.", 422)
    existing = await session.scalar(
        select(MarketingEvent).where(
            MarketingEvent.event_name == event_name, MarketingEvent.event_id == event_id
        )
    )
    if existing is not None:
        if source == "SERVER":
            existing.subject_type = subject_type
            existing.subject_id = subject_id
            existing.quote_id = quote_id
            existing.order_id = order_id
            existing.consent_ref = consent_ref
            existing.source = "BROWSER+SERVER" if existing.source == "BROWSER" else source
            existing.payload = payload
            existing.state = "QUEUED" if consent_ref else "SUPPRESSED"
            existing.suppressed_reason = None if consent_ref else "CONSENT_REQUIRED"
            await session.flush()
        return existing
    row = MarketingEvent(
        event_name=event_name,
        event_id=event_id,
        subject_type=subject_type,
        subject_id=subject_id,
        order_id=order_id,
        quote_id=quote_id,
        consent_ref=consent_ref,
        source=source,
        state="QUEUED" if consent_ref else "SUPPRESSED",
        suppressed_reason=None if consent_ref else "CONSENT_REQUIRED",
        payload=payload or {},
    )
    session.add(row)
    await session.flush()
    return row


async def deliver_marketing_event(
    session: AsyncSession, *, marketing_event_id: uuid.UUID
) -> MarketingEvent:
    row = await session.scalar(
        select(MarketingEvent).where(MarketingEvent.id == marketing_event_id).with_for_update()
    )
    if row is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Marketing event was not found.", 404)
    if row.state in {"ACCEPTED", "SUPPRESSED"}:
        return row
    if row.subject_id is not None and not await has_consent(
        session,
        subject_type=row.subject_type or "CUSTOMER",
        subject_id=row.subject_id,
        purpose="MARKETING",
    ):
        row.state = "SUPPRESSED"
        row.suppressed_reason = "CONSENT_WITHDRAWN"
        return row
    result = await meta_adapter().send_event(
        event_id=row.event_id,
        event_name=row.event_name,
        payload=row.payload or {"order_id": str(row.order_id) if row.order_id else None},
        consent_evidence_ref=row.consent_ref or "",
    )
    row.state = "ACCEPTED" if result.accepted else "FAILED"
    row.provider_reference = result.provider_reference
    row.provider_result = "ACCEPTED" if result.accepted else "FAILED"
    row.accepted_at = utcnow() if result.accepted else None
    await session.flush()
    return row


async def queue_announcement(
    session: AsyncSession,
    *,
    actor_user_id: uuid.UUID,
    purpose: str,
    channel: str,
    locale: str,
    template_version: str,
    subject: str,
    body: str,
) -> uuid.UUID:
    announcement_id = uuid.uuid4()
    enqueue_event(
        session,
        EventEnvelope(
            event_type="ANNOUNCEMENT_REQUESTED",
            aggregate_type="announcement",
            aggregate_id=announcement_id,
            payload={
                "purpose": purpose,
                "channel": channel,
                "locale": effective_locale(locale),
                "template_version": template_version,
                "subject": subject,
                "body": body,
            },
        ),
    )
    record_audit_event(
        session,
        actor_type="USER",
        actor_user_id=actor_user_id,
        action="announcement.queue",
        object_type="announcement",
        object_id=announcement_id,
        after_diff={"purpose": purpose, "channel": channel},
    )
    await session.flush()
    return announcement_id


async def process_announcement(session: AsyncSession, *, announcement_id: uuid.UUID) -> int:
    """Fan out a durable announcement while filtering current consent."""
    event = await session.scalar(
        select(OutboxEvent).where(
            OutboxEvent.aggregate_type == "announcement",
            OutboxEvent.aggregate_id == announcement_id,
            OutboxEvent.event_type == "ANNOUNCEMENT_REQUESTED",
        )
    )
    if event is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Announcement was not found.", 404)
    payload = event.payload or {}
    customers = list(
        (
            await session.scalars(
                select(Customer).where(Customer.state.in_(["ACTIVE", "RESTRICTED"]))
            )
        ).all()
    )
    count = 0
    for customer in customers:
        consent = None
        if payload.get("purpose") == "MARKETING":
            consent = await current_consent(
                session,
                subject_type="CUSTOMER",
                subject_id=customer.id,
                purpose="MARKETING",
            )
            if consent is None or consent.action != "GRANT":
                continue
        await create_notification_intent(
            session,
            recipient_type="CUSTOMER",
            recipient_id=customer.id,
            channel=payload["channel"],
            purpose="ANNOUNCEMENT",
            source_event_type=event.event_type,
            source_event_id=event.event_id,
            locale=customer.preferred_locale or payload.get("locale"),
            template_version=payload["template_version"],
            quota_class=("MARKETING" if payload.get("purpose") == "MARKETING" else "TRANSACTIONAL"),
            consent_purpose="MARKETING" if consent else None,
            consent_evidence_ref=str(consent.id) if consent else None,
        )
        count += 1
    await session.flush()
    return count
