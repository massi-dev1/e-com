"""Reward, coupon, risk, engagement, notification, marketing, and document models.

Tables: reward_accounts, reward_entries, coupons, coupon_redemptions,
        risk_cases, risk_events, wishlist_items, stock_subscriptions,
        product_suggestions, notification_intents, notification_attempts,
        in_app_notifications, push_subscriptions, marketing_events,
        attribution_records, visit_events, documents, document_sequences.
Spec reference: §10 — Rewards, coupons, and risk;
                 §11 — Engagement, notifications, marketing, and documents.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from .base import (
    AppendOnlyMixin,
    Base,
    MutableMixin,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
    currency_check,
    currency_column,
    money_column,
)


# ===================================================================
# REWARDS
# ===================================================================


class RewardAccount(MutableMixin, Base):
    """Per-customer reward progress tracker.

    One per customer. Projections are reconstructible from entries.
    """

    __tablename__ = "reward_accounts"
    __table_args__ = (UniqueConstraint("customer_id"),)

    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("customers.id"),
        nullable=False,
    )
    remaining_qualifying_spend_minor: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default="0",
    )
    backing_deficit_minor: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default="0",
    )
    milestone_sequence: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="0",
    )
    milestone_revision: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="0",
    )

    entries: Mapped[list[RewardEntry]] = relationship(
        "RewardEntry",
        back_populates="reward_account",
        passive_deletes=True,
    )


class RewardEntry(AppendOnlyMixin, Base):
    """Append-only reward ledger entry.

    Unique source event/line effect. Pending checkout entries are not
    spendable.
    """

    __tablename__ = "reward_entries"
    __table_args__ = (UniqueConstraint("business_key"),)

    reward_account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("reward_accounts.id"),
        nullable=False,
        index=True,
    )
    order_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("orders.id"),
        nullable=True,
    )
    order_line_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("order_lines.id"),
        nullable=True,
    )
    return_case_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("return_cases.id"),
        nullable=True,
    )
    entry_type: Mapped[str] = mapped_column(String, nullable=False)
    qualifying_spend_minor: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default="0",
    )
    policy_version_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("policy_versions.id"),
        nullable=True,
    )
    state: Mapped[str] = mapped_column(String, nullable=False)
    business_key: Mapped[str] = mapped_column(String, nullable=False)

    reward_account: Mapped[RewardAccount] = relationship(
        "RewardAccount",
        back_populates="entries",
    )


# ===================================================================
# COUPONS
# ===================================================================


class Coupon(MutableMixin, Base):
    """A customer coupon — earned or assigned.

    One coupon identity per reward milestone. Restoration/reactivation
    never creates a duplicate entitlement.
    """

    __tablename__ = "coupons"
    __table_args__ = (
        CheckConstraint(
            "state IN ('ACTIVE', 'REDEEMED', 'EXPIRED', 'SUSPENDED', 'REVOKED')",
            name="state_allowed",
        ),
        CheckConstraint(
            "value_type IN ('FIXED', 'PERCENTAGE')",
            name="value_type_allowed",
        ),
        CheckConstraint(
            "(value_type = 'FIXED' AND value_minor IS NOT NULL AND value_minor >= 0 "
            "AND rate IS NULL AND currency IS NOT NULL) OR "
            "(value_type = 'PERCENTAGE' AND value_minor IS NULL "
            "AND rate IS NOT NULL AND rate > 0 AND rate <= 1)",
            name="value_shape_valid",
        ),
        CheckConstraint(
            "cap_minor IS NULL OR cap_minor >= 0",
            name="cap_nonnegative",
        ),
        CheckConstraint(
            "minimum_basket_minor IS NULL OR minimum_basket_minor >= 0",
            name="minimum_basket_nonnegative",
        ),
        CheckConstraint(
            "(cap_minor IS NULL AND minimum_basket_minor IS NULL) OR currency IS NOT NULL",
            name="money_terms_require_currency",
        ),
        CheckConstraint(
            "currency IS NULL OR char_length(currency) = 3",
            name="currency_iso_4217",
        ),
        CheckConstraint(
            "milestone_identity IS NULL OR customer_id IS NOT NULL",
            name="milestone_requires_customer",
        ),
        Index(
            "uq_coupons_customer_milestone",
            "customer_id",
            "milestone_identity",
            unique=True,
            postgresql_where="milestone_identity IS NOT NULL",
        ),
    )

    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("customers.id"),
        nullable=True,
        index=True,
    )
    rule_version_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    policy_version_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("policy_versions.id"),
        nullable=True,
    )
    milestone_identity: Mapped[str | None] = mapped_column(String, nullable=True)
    # Value snapshot
    value_type: Mapped[str] = mapped_column(String, nullable=False)
    value_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    rate: Mapped[Decimal | None] = mapped_column(
        Numeric(precision=10, scale=6),
        nullable=True,
    )
    cap_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    minimum_basket_minor: Mapped[int | None] = mapped_column(
        BigInteger,
        nullable=True,
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="ACTIVE",
    )

    redemptions: Mapped[list[CouponRedemption]] = relationship(
        "CouponRedemption",
        back_populates="coupon",
        passive_deletes=True,
    )


class CouponRedemption(MutableMixin, Base):
    """Consumption of a coupon on an order.

    One live redemption for a single-use coupon. Consumption/restoration
    idempotent.
    """

    __tablename__ = "coupon_redemptions"
    __table_args__ = (
        Index(
            "uq_coupon_redemptions_live",
            "coupon_id",
            unique=True,
            postgresql_where="state = 'CONSUMED'",
        ),
        Index(
            "uq_coupon_redemptions_restoration_ref",
            "restoration_ref",
            unique=True,
            postgresql_where="restoration_ref IS NOT NULL",
        ),
        CheckConstraint(
            "state IN ('CONSUMED', 'RESTORED')",
            name="state_allowed",
        ),
    )

    coupon_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("coupons.id"),
        nullable=False,
        index=True,
    )
    order_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("orders.id"),
        nullable=False,
        index=True,
    )
    discount_allocation: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    state: Mapped[str] = mapped_column(String, nullable=False)
    restoration_ref: Mapped[str | None] = mapped_column(String, nullable=True)

    coupon: Mapped[Coupon] = relationship("Coupon", back_populates="redemptions")


# ===================================================================
# RISK
# ===================================================================


class RiskCase(MutableMixin, Base):
    """Customer risk assessment/restriction case.

    Restrictions are reviewable and do not block existing rights.
    """

    __tablename__ = "risk_cases"
    __table_args__ = (
        CheckConstraint(
            "state IN ('OPEN', 'UNDER_REVIEW', 'RESOLVED', 'DISMISSED')",
            name="state_allowed",
        ),
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("customers.id"),
        nullable=False,
        index=True,
    )
    evidence_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    reason: Mapped[str] = mapped_column(String, nullable=False)
    severity: Mapped[str] = mapped_column(String, nullable=False)
    state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="OPEN",
    )
    reviewer_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("users.id"),
        nullable=True,
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    decision: Mapped[str | None] = mapped_column(String, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    events: Mapped[list[RiskEvent]] = relationship(
        "RiskEvent",
        back_populates="risk_case",
        passive_deletes=True,
    )


class RiskEvent(AppendOnlyMixin, Base):
    """Append-only risk event tied to an incident.

    One countable event per distinct incident. Append corrections
    instead of deleting history.
    """

    __tablename__ = "risk_events"

    risk_case_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("risk_cases.id"),
        nullable=False,
        index=True,
    )
    order_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("orders.id"),
        nullable=True,
    )
    shipment_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("shipments.id"),
        nullable=True,
    )
    reason: Mapped[str] = mapped_column(String, nullable=False)
    evidence_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    is_countable: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default="true",
    )
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("users.id"),
        nullable=True,
    )
    correction_of_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("risk_events.id"),
        nullable=True,
    )

    risk_case: Mapped[RiskCase] = relationship("RiskCase", back_populates="events")


# ===================================================================
# ENGAGEMENT
# ===================================================================


class WishlistItem(MutableMixin, Base):
    """Customer wishlist entry. Unique active (customer, product)."""

    __tablename__ = "wishlist_items"
    __table_args__ = (
        Index(
            "uq_wishlist_active",
            "customer_id",
            "product_id",
            unique=True,
            postgresql_where="state = 'ACTIVE'",
        ),
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("customers.id"),
        nullable=False,
        index=True,
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("products.id"),
        nullable=False,
    )
    state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="ACTIVE",
    )


class StockSubscription(MutableMixin, Base):
    """Customer subscription for back-in-stock notifications.

    Unique active (customer, variant). Send only after zero-to-positive
    availability transition and fresh check.
    """

    __tablename__ = "stock_subscriptions"
    __table_args__ = (
        CheckConstraint(
            "state IN ('ACTIVE', 'NOTIFIED', 'UNSUBSCRIBED')",
            name="state_allowed",
        ),
        Index(
            "uq_stock_sub_active",
            "customer_id",
            "variant_id",
            unique=True,
            postgresql_where="state = 'ACTIVE'",
        ),
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("customers.id"),
        nullable=False,
        index=True,
    )
    variant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("variants.id"),
        nullable=False,
    )
    state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="ACTIVE",
    )
    notification_state: Mapped[str | None] = mapped_column(String, nullable=True)
    notified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    source_event_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    notification_intent_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("notification_intents.id"), nullable=True
    )
    provider_accepted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_failure_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ProductSuggestion(MutableMixin, Base):
    """Customer product suggestion with moderation workflow.

    States follow ENG-03. Attachments use validated media records.
    """

    __tablename__ = "product_suggestions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('SUBMITTED', 'UNDER_REVIEW', 'ACCEPTED', 'REJECTED', 'ADDED')",
            name="status_allowed",
        ),
    )

    subject: Mapped[str] = mapped_column(Text, nullable=False)
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("customers.id"),
        nullable=True,
        index=True,
    )
    session_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    media_refs: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    status: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="SUBMITTED",
    )
    response: Mapped[str | None] = mapped_column(Text, nullable=True)
    linked_product_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("products.id"),
        nullable=True,
    )


# ===================================================================
# NOTIFICATIONS
# ===================================================================


class NotificationIntent(MutableMixin, Base):
    """Intention to notify a recipient via a channel.

    Unique dedup key by event/recipient/template purpose.
    """

    __tablename__ = "notification_intents"
    __table_args__ = (
        UniqueConstraint("dedup_key"),
        CheckConstraint(
            "state IN ('QUEUED', 'SUBMITTED', 'DELIVERED', 'FAILED', 'SUPPRESSED', 'EXPIRED')",
            name="state_allowed",
        ),
        CheckConstraint(
            "quota_class IN ('AUTHENTICATION', 'TRANSACTIONAL', 'MARKETING')",
            name="quota_class_allowed",
        ),
        Index("ix_notification_intents_queue", "state", "created_at", "id"),
    )

    recipient_type: Mapped[str] = mapped_column(String, nullable=False)
    recipient_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    channel: Mapped[str] = mapped_column(String, nullable=False)
    purpose: Mapped[str] = mapped_column(String, nullable=False)
    source_event_type: Mapped[str | None] = mapped_column(String, nullable=True)
    source_event_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    locale: Mapped[str | None] = mapped_column(String, nullable=True)
    template_version: Mapped[str | None] = mapped_column(String, nullable=True)
    quota_class: Mapped[str] = mapped_column(String, nullable=False, server_default="TRANSACTIONAL")
    consent_purpose: Mapped[str | None] = mapped_column(String, nullable=True)
    consent_evidence_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    suppressed_reason: Mapped[str | None] = mapped_column(String, nullable=True)
    state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="QUEUED",
    )
    dedup_key: Mapped[str] = mapped_column(String, nullable=False)

    attempts: Mapped[list[NotificationAttempt]] = relationship(
        "NotificationAttempt",
        back_populates="intent",
        passive_deletes=True,
    )


class NotificationAttempt(AppendOnlyMixin, Base):
    """Delivery attempt for a notification intent.

    Provider acceptance and delivery are distinct events.
    """

    __tablename__ = "notification_attempts"
    __table_args__ = (
        UniqueConstraint("notification_intent_id", "attempt_number"),
        CheckConstraint("attempt_number > 0", name="attempt_number_positive"),
    )

    notification_intent_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("notification_intents.id"),
        nullable=False,
        index=True,
    )
    provider: Mapped[str] = mapped_column(String, nullable=False)
    account_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    external_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    evidence_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    state: Mapped[str] = mapped_column(String, nullable=False)
    submitted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    delivered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    error_code: Mapped[str | None] = mapped_column(String, nullable=True)

    intent: Mapped[NotificationIntent] = relationship(
        "NotificationIntent",
        back_populates="attempts",
    )


class InAppNotification(MutableMixin, Base):
    """In-app notification shown to a customer.

    Unique source notification per recipient.
    """

    __tablename__ = "in_app_notifications"
    __table_args__ = (
        Index(
            "uq_in_app_notifications_intent_recipient",
            "customer_id",
            "source_intent_id",
            unique=True,
            postgresql_where="source_intent_id IS NOT NULL",
        ),
        Index(
            "uq_in_app_notifications_event_recipient",
            "customer_id",
            "source_event_id",
            unique=True,
            postgresql_where="source_event_id IS NOT NULL",
        ),
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("customers.id"),
        nullable=False,
        index=True,
    )
    source_intent_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("notification_intents.id"),
        nullable=True,
    )
    source_event_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    payload: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    reference_url: Mapped[str | None] = mapped_column(String, nullable=True)
    read_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class PushSubscription(MutableMixin, Base):
    """Browser push notification subscription.

    Unique active endpoint; future browser push registration only.
    """

    __tablename__ = "push_subscriptions"
    __table_args__ = (
        Index(
            "uq_push_sub_active_endpoint",
            "endpoint_hash",
            unique=True,
            postgresql_where="state = 'ACTIVE'",
        ),
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("customers.id"),
        nullable=False,
        index=True,
    )
    encrypted_endpoint: Mapped[str] = mapped_column(String, nullable=False)
    endpoint_hash: Mapped[str] = mapped_column(String, nullable=False)
    encrypted_keys: Mapped[str | None] = mapped_column(String, nullable=True)
    state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="ACTIVE",
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


# ===================================================================
# MARKETING & ATTRIBUTION
# ===================================================================


class MarketingEvent(MutableMixin, Base):
    """Server-side marketing conversion/event.

    Unique (event_name, event_id). Server retry reuses identity.
    """

    __tablename__ = "marketing_events"
    __table_args__ = (
        UniqueConstraint("event_name", "event_id"),
        CheckConstraint(
            "state IN ('QUEUED', 'ACCEPTED', 'FAILED', 'SUPPRESSED')",
            name="state_allowed",
        ),
    )

    event_id: Mapped[str] = mapped_column(String, nullable=False)
    event_name: Mapped[str] = mapped_column(String, nullable=False)
    subject_type: Mapped[str | None] = mapped_column(String, nullable=True)
    subject_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    order_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("orders.id"),
        nullable=True,
    )
    quote_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("checkout_quotes.id"), nullable=True
    )
    consent_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    source: Mapped[str | None] = mapped_column(String, nullable=True)
    state: Mapped[str] = mapped_column(String, nullable=False)
    provider_result: Mapped[str | None] = mapped_column(String, nullable=True)
    payload: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    provider_reference: Mapped[str | None] = mapped_column(String, nullable=True)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    suppressed_reason: Mapped[str | None] = mapped_column(String, nullable=True)


class AttributionRecord(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Marketing attribution for a session, subject, or order.

    Operational order stays valid without attribution. Default remains
    unassigned until a window is published.
    """

    __tablename__ = "attribution_records"

    subject_type: Mapped[str | None] = mapped_column(String, nullable=True)
    subject_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    session_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    order_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("orders.id"),
        nullable=True,
        index=True,
    )
    campaign_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    click_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    utm_source: Mapped[str | None] = mapped_column(String, nullable=True)
    utm_medium: Mapped[str | None] = mapped_column(String, nullable=True)
    utm_campaign: Mapped[str | None] = mapped_column(String, nullable=True)
    utm_term: Mapped[str | None] = mapped_column(String, nullable=True)
    utm_content: Mapped[str | None] = mapped_column(String, nullable=True)
    attribution_method: Mapped[str | None] = mapped_column(String, nullable=True)
    attribution_version: Mapped[str | None] = mapped_column(String, nullable=True)
    consent_ref: Mapped[str | None] = mapped_column(String, nullable=True)


class VisitEvent(AppendOnlyMixin, Base):
    """Purpose-limited analytics event.

    Retention/purpose controls apply. Not authoritative for orders or
    revenue.
    """

    __tablename__ = "visit_events"

    visit_id: Mapped[str | None] = mapped_column(String, nullable=True)
    session_id: Mapped[str | None] = mapped_column(String, nullable=True)
    event_kind: Mapped[str] = mapped_column(String, nullable=False)
    is_bot: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default="false",
    )
    is_test: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default="false",
    )
    consent_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    dimensions: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


# ===================================================================
# DOCUMENTS
# ===================================================================


class Document(MutableMixin, Base):
    """Issued business document (invoice, credit note, delivery note, etc.).

    Issued documents are immutable; corrections are linked new documents.
    Access is always reauthorized.
    """

    __tablename__ = "documents"
    __table_args__ = (
        Index(
            "uq_documents_issued_number",
            "type",
            "issued_number",
            unique=True,
            postgresql_where="issued_number IS NOT NULL",
        ),
        CheckConstraint(
            "status IN ('DRAFT', 'ISSUED', 'VOIDED', 'CORRECTED')",
            name="status_allowed",
        ),
    )

    type: Mapped[str] = mapped_column(String, nullable=False)
    issued_number: Mapped[str | None] = mapped_column(String, nullable=True)
    order_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("orders.id"),
        nullable=True,
        index=True,
    )
    return_case_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("return_cases.id"),
        nullable=True,
    )
    template_version: Mapped[str | None] = mapped_column(String, nullable=True)
    locale: Mapped[str] = mapped_column(String, nullable=False, server_default="fr")
    job_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("job_runs.id"), nullable=True)
    snapshot: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    object_key: Mapped[str | None] = mapped_column(String, nullable=True)
    checksum: Mapped[str | None] = mapped_column(String, nullable=True)
    status: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="DRAFT",
    )
    issued_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    voided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    correction_of_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("documents.id"),
        nullable=True,
    )


class DocumentSequence(MutableMixin, Base):
    """Serialized document number allocation.

    Issued/void numbers remain auditable. Final fiscal format waits for
    EXT-03.
    """

    __tablename__ = "document_sequences"
    __table_args__ = (
        UniqueConstraint(
            "document_type",
            "profile_scope",
            "period_scope",
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint("next_sequence > 0", name="next_sequence_positive"),
        CheckConstraint(
            "state IN ('ACTIVE', 'CLOSED')",
            name="state_allowed",
        ),
    )

    document_type: Mapped[str] = mapped_column(String, nullable=False)
    profile_scope: Mapped[str | None] = mapped_column(String, nullable=True)
    period_scope: Mapped[str | None] = mapped_column(String, nullable=True)
    next_sequence: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="1",
    )
    state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="ACTIVE",
    )


__all__ = [
    "AttributionRecord",
    "Coupon",
    "CouponRedemption",
    "Document",
    "DocumentSequence",
    "InAppNotification",
    "MarketingEvent",
    "NotificationAttempt",
    "NotificationIntent",
    "ProductSuggestion",
    "PushSubscription",
    "RewardAccount",
    "RewardEntry",
    "RiskCase",
    "RiskEvent",
    "StockSubscription",
    "VisitEvent",
    "WishlistItem",
]
