"""Order, geography, courier, shipment, tracking, and claim models.

Tables: orders, order_lines, order_amendments, order_events, order_notes,
        geography_versions, wilayas, communes, courier_accounts,
        courier_location_mappings, delivery_rates, pickup_points,
        shipments, shipment_items, shipment_events, courier_operations.
Spec reference: §7 — Orders, geography, shipping, and tracking.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import (
    AppendOnlyMixin,
    Base,
    MutableMixin,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
    VersionMixin,
    currency_check,
    currency_column,
    money_column,
)


# ===================================================================
# ORDERS
# ===================================================================


class Order(MutableMixin, Base):
    """A placed customer order with immutable monetary snapshots.

    Independent state columns for decision, fulfillment, collection,
    and reconciliation — never one editable status column.
    """

    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("order_number"),
        UniqueConstraint("accepted_quote_id"),
        CheckConstraint(
            "decision_state IN ('PLACED', 'PENDING_REVIEW', 'STOCK_RECHECK_REQUIRED', "
            "'CONFIRMED', 'CANCELLED', 'CLOSED')",
            name="decision_state_allowed",
        ),
        CheckConstraint(
            "fulfillment_projection IN ('UNFULFILLED', 'PARTIALLY_PACKED', 'PACKED', "
            "'PARTIALLY_SHIPPED', 'SHIPPED', 'PARTIALLY_DELIVERED', 'DELIVERED', "
            "'REFUSED', 'FAILED', 'RESOLVED_MIXED')",
            name="fulfillment_projection_allowed",
        ),
        CheckConstraint(
            "collection_state IN ('UNPAID', 'PARTIALLY_PAID', 'PAID', 'OVERPAID', 'DISPUTED')",
            name="collection_state_allowed",
        ),
        CheckConstraint(
            "reconciliation_state IN ('NOT_DUE', 'OPEN', 'PARTIALLY_RECONCILED', "
            "'RECONCILED', 'DISPUTED')",
            name="reconciliation_state_allowed",
        ),
        currency_check(),
        Index("ix_orders_placed", "placed_at", "id"),
        Index("ix_orders_customer_placed", "customer_id", "placed_at", "id"),
    )

    order_number: Mapped[str] = mapped_column(String, nullable=False)
    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("customers.id"),
        nullable=False,
    )
    # Immutable contact/address snapshots
    contact_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    address_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    # Independent state axes
    decision_state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="PLACED",
    )
    fulfillment_projection: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="UNFULFILLED",
    )
    collection_state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="UNPAID",
    )
    reconciliation_state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="NOT_DUE",
    )
    # Money
    currency: Mapped[str] = currency_column()
    items_total_minor: Mapped[int] = money_column("items_total_minor")
    delivery_total_minor: Mapped[int] = money_column("delivery_total_minor")
    tax_total_minor: Mapped[int] = money_column("tax_total_minor")
    discount_total_minor: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default="0",
    )
    grand_total_minor: Mapped[int] = money_column("grand_total_minor")
    # Quote and placement
    accepted_quote_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("checkout_quotes.id"),
        nullable=True,
    )
    placed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    # Policy/terms/delivery snapshots
    policy_snapshot: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    terms_snapshot: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    delivery_snapshot: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    risk_snapshot: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Closure
    closed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    closure_reason: Mapped[str | None] = mapped_column(String, nullable=True)

    lines: Mapped[list[OrderLine]] = relationship(
        "OrderLine",
        back_populates="order",
        passive_deletes=True,
    )
    events: Mapped[list[OrderEvent]] = relationship(
        "OrderEvent",
        back_populates="order",
        passive_deletes=True,
    )
    notes: Mapped[list[OrderNote]] = relationship(
        "OrderNote",
        back_populates="order",
        passive_deletes=True,
    )
    shipments: Mapped[list[Shipment]] = relationship(
        "Shipment",
        back_populates="order",
        passive_deletes=True,
    )


class OrderLine(MutableMixin, Base):
    """One item in an order — immutable commercial snapshot.

    Quantity positive; quantity/value corrections use amendments/credits.
    """

    __tablename__ = "order_lines"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint("unit_price_minor >= 0", name="unit_price_nonneg"),
        CheckConstraint("net_amount_minor >= 0", name="net_nonneg"),
        CheckConstraint("gross_amount_minor >= 0", name="gross_nonneg"),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("orders.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    variant_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("variants.id", ondelete="RESTRICT"),
        nullable=True,
    )
    sku_snapshot: Mapped[str | None] = mapped_column(String, nullable=True)
    title_snapshot: Mapped[str | None] = mapped_column(Text, nullable=True)
    options_snapshot: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price_minor: Mapped[int] = money_column("unit_price_minor")
    discount_allocation_minor: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default="0",
    )
    tax_minor: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default="0",
    )
    net_amount_minor: Mapped[int] = money_column("net_amount_minor")
    gross_amount_minor: Mapped[int] = money_column("gross_amount_minor")
    estimated_cost_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    cost_state: Mapped[str | None] = mapped_column(String, nullable=True)

    order: Mapped[Order] = relationship("Order", back_populates="lines")


class OrderAmendment(AppendOnlyMixin, Base):
    """Append-only record of an order amendment.

    No dispatched-line price rewrite.
    """

    __tablename__ = "order_amendments"

    order_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("orders.id"),
        nullable=False,
        index=True,
    )
    previous_version: Mapped[int] = mapped_column(Integer, nullable=False)
    new_version: Mapped[int] = mapped_column(Integer, nullable=False)
    changes: Mapped[dict] = mapped_column(JSONB, nullable=False)
    customer_acceptance_evidence: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
    )
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("users.id"),
        nullable=True,
    )
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class OrderEvent(AppendOnlyMixin, Base):
    """Append-only event log for order lifecycle transitions.

    Unique event business key prevents duplicates.
    """

    __tablename__ = "order_events"
    __table_args__ = (UniqueConstraint("business_key"),)

    order_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("orders.id"),
        nullable=False,
        index=True,
    )
    event_type: Mapped[str] = mapped_column(String, nullable=False)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("users.id"),
        nullable=True,
    )
    payload_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="1",
    )
    payload: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    business_key: Mapped[str] = mapped_column(String, nullable=False)

    order: Mapped[Order] = relationship("Order", back_populates="events")


class OrderNote(MutableMixin, Base):
    """Staff or system note attached to an order.

    Internal by default; edits create linked history rather than
    erasing evidence.
    """

    __tablename__ = "order_notes"
    __table_args__ = (
        CheckConstraint(
            "visibility IN ('INTERNAL', 'CUSTOMER')",
            name="visibility_allowed",
        ),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("orders.id"),
        nullable=False,
        index=True,
    )
    author_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id"),
        nullable=False,
    )
    visibility: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="INTERNAL",
    )
    body: Mapped[str] = mapped_column(Text, nullable=False)
    edit_of_note_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("order_notes.id"),
        nullable=True,
    )

    order: Mapped[Order] = relationship("Order", back_populates="notes")


class OrderAccessGrant(MutableMixin, Base):
    """Hashed guest capability scoped to one order."""

    __tablename__ = "order_access_grants"
    __table_args__ = (
        UniqueConstraint("token_hash"),
        CheckConstraint("jsonb_array_length(scopes) > 0", name="scopes_nonempty"),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("orders.id"), nullable=False, index=True
    )
    guest_session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("guest_sessions.id"), nullable=False, index=True
    )
    token_hash: Mapped[str] = mapped_column(String, nullable=False)
    scopes: Mapped[list] = mapped_column(JSONB, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TrackingAccess(MutableMixin, Base):
    """Bounded high-entropy access ID for the public tracking projection."""

    __tablename__ = "tracking_accesses"

    order_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("orders.id"), nullable=False, index=True
    )
    source_grant_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("order_access_grants.id"), nullable=True
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class OrderCancellationRequest(MutableMixin, Base):
    """Customer or staff request to cancel all or selected unfulfilled quantities."""

    __tablename__ = "order_cancellation_requests"
    __table_args__ = (
        CheckConstraint(
            "state IN ('PENDING', 'APPROVED', 'REJECTED', 'COMPLETED', 'EXCEPTION')",
            name="state_allowed",
        ),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("orders.id"), nullable=False, index=True
    )
    requester_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id"), nullable=True
    )
    access_grant_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("order_access_grants.id"), nullable=True
    )
    requested_lines: Mapped[list] = mapped_column(JSONB, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(String, nullable=False, server_default="PENDING")
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id"), nullable=True
    )


class PackingRecord(MutableMixin, Base):
    """Evidence that line quantities were packed; stock remains allocated until handover."""

    __tablename__ = "packing_records"
    __table_args__ = (CheckConstraint("state IN ('ACTIVE', 'VOIDED')", name="state_allowed"),)

    order_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("orders.id"), nullable=False, index=True
    )
    location_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("stock_locations.id"), nullable=False
    )
    actor_user_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("users.id"), nullable=False)
    evidence_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    packed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    state: Mapped[str] = mapped_column(String, nullable=False, server_default="ACTIVE")


class PackingItem(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One packed line quantity in a packing record."""

    __tablename__ = "packing_items"
    __table_args__ = (
        UniqueConstraint("packing_record_id", "order_line_id"),
        CheckConstraint("quantity > 0", name="quantity_positive"),
    )

    packing_record_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("packing_records.id"), nullable=False, index=True
    )
    order_line_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("order_lines.id"), nullable=False, index=True
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)


# ===================================================================
# GEOGRAPHY
# ===================================================================


class GeographyVersion(MutableMixin, Base):
    """A versioned snapshot of Algerian administrative geography.

    No hard-coded wilaya count.
    """

    __tablename__ = "geography_versions"
    __table_args__ = (UniqueConstraint("source", "version_code"),)

    source: Mapped[str] = mapped_column(String, nullable=False)
    version_code: Mapped[str] = mapped_column(String, nullable=False)
    valid_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    valid_to: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    wilayas: Mapped[list[Wilaya]] = relationship(
        "Wilaya",
        back_populates="geography_version",
        passive_deletes=True,
    )


class Wilaya(MutableMixin, Base):
    """An Algerian wilaya (province) with Arabic and French names.

    Historical identities retained via predecessor reference.
    """

    __tablename__ = "wilayas"
    __table_args__ = (
        UniqueConstraint("geography_version_id", "official_code"),
        UniqueConstraint("id", "geography_version_id"),
    )

    geography_version_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("geography_versions.id"),
        nullable=False,
        index=True,
    )
    stable_id: Mapped[str] = mapped_column(String, nullable=False)
    official_code: Mapped[str] = mapped_column(String, nullable=False)
    name_ar: Mapped[str] = mapped_column(Text, nullable=False)
    name_fr: Mapped[str] = mapped_column(Text, nullable=False)
    valid_from: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    valid_to: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    predecessor_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("wilayas.id"),
        nullable=True,
    )

    geography_version: Mapped[GeographyVersion] = relationship(
        "GeographyVersion",
        back_populates="wilayas",
    )
    communes: Mapped[list[Commune]] = relationship(
        "Commune",
        back_populates="wilaya",
        passive_deletes=True,
    )


class Commune(MutableMixin, Base):
    """An Algerian commune belonging to one wilaya, with Arabic/French names."""

    __tablename__ = "communes"
    __table_args__ = (
        UniqueConstraint("geography_version_id", "official_code"),
        ForeignKeyConstraint(
            ["wilaya_id", "geography_version_id"],
            ["wilayas.id", "wilayas.geography_version_id"],
            ondelete="RESTRICT",
        ),
    )

    geography_version_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("geography_versions.id"),
        nullable=False,
        index=True,
    )
    wilaya_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        nullable=False,
        index=True,
    )
    stable_id: Mapped[str] = mapped_column(String, nullable=False)
    official_code: Mapped[str] = mapped_column(String, nullable=False)
    name_ar: Mapped[str] = mapped_column(Text, nullable=False)
    name_fr: Mapped[str] = mapped_column(Text, nullable=False)
    valid_from: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    valid_to: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    predecessor_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("communes.id"),
        nullable=True,
    )

    wilaya: Mapped[Wilaya] = relationship("Wilaya", back_populates="communes")


# ===================================================================
# COURIER CONFIGURATION
# ===================================================================


class CourierAccount(MutableMixin, Base):
    """Integration credentials and configuration for one courier provider.

    Cannot enable until verified; credentials remain write-only.
    """

    __tablename__ = "courier_accounts"
    __table_args__ = (
        CheckConstraint(
            "NOT enabled OR verified_at IS NOT NULL",
            name="enabled_requires_verification",
        ),
    )

    adapter_type: Mapped[str] = mapped_column(String, nullable=False)
    adapter_version: Mapped[str | None] = mapped_column(String, nullable=True)
    encrypted_credentials: Mapped[str | None] = mapped_column(String, nullable=True)
    capabilities: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    contract_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    callback_identity: Mapped[str | None] = mapped_column(String, nullable=True)
    enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default="false",
    )
    verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class CourierLocationMapping(MutableMixin, Base):
    """Maps local geography to courier-specific area codes.

    Unique active mapping in account/local scope; never guess by name.
    """

    __tablename__ = "courier_location_mappings"
    __table_args__ = (
        Index(
            "uq_courier_loc_map_active",
            "courier_account_id",
            "geography_version_id",
            "local_area_id",
            unique=True,
            postgresql_where="valid_to IS NULL",
        ),
    )

    courier_account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("courier_accounts.id"),
        nullable=False,
        index=True,
    )
    geography_version_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("geography_versions.id"),
        nullable=True,
    )
    local_area_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    external_code: Mapped[str] = mapped_column(String, nullable=False)
    external_label: Mapped[str | None] = mapped_column(String, nullable=True)
    valid_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    valid_to: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class DeliveryRate(MutableMixin, Base):
    """Customer or courier delivery pricing by origin/destination/method/weight.

    Kind is CUSTOMER or COURIER_ESTIMATE. Deterministic selection; reject
    conflicting active matches.
    """

    __tablename__ = "delivery_rates"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('CUSTOMER', 'COURIER_ESTIMATE')",
            name="kind_allowed",
        ),
        CheckConstraint("base_amount_minor >= 0", name="base_amount_nonnegative"),
        CheckConstraint(
            "extra_weight_amount_minor >= 0",
            name="extra_weight_amount_nonnegative",
        ),
        CheckConstraint(
            "weight_min_grams IS NULL OR weight_min_grams >= 0",
            name="weight_min_nonnegative",
        ),
        CheckConstraint(
            "weight_max_grams IS NULL OR weight_max_grams > 0",
            name="weight_max_positive",
        ),
        CheckConstraint(
            "weight_min_grams IS NULL OR weight_max_grams IS NULL "
            "OR weight_max_grams > weight_min_grams",
            name="weight_band_ordered",
        ),
        CheckConstraint(
            "effective_to IS NULL OR effective_to > effective_from",
            name="effective_interval_ordered",
        ),
        CheckConstraint(
            "kind <> 'COURIER_ESTIMATE' OR courier_account_id IS NOT NULL",
            name="courier_estimate_requires_account",
        ),
        CheckConstraint(
            "state IN ('DRAFT', 'PUBLISHED', 'DISABLED')",
            name="state_allowed",
        ),
        CheckConstraint(
            "cod_amount_minor >= 0 AND insurance_amount_minor >= 0",
            name="components_nonnegative",
        ),
        currency_check(),
    )

    kind: Mapped[str] = mapped_column(String, nullable=False)
    courier_account_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("courier_accounts.id"),
        nullable=True,
        index=True,
    )
    origin_area_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    destination_area_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    delivery_method: Mapped[str | None] = mapped_column(String, nullable=True)
    weight_min_grams: Mapped[int | None] = mapped_column(Integer, nullable=True)
    weight_max_grams: Mapped[int | None] = mapped_column(Integer, nullable=True)
    base_amount_minor: Mapped[int] = money_column("base_amount_minor")
    extra_weight_amount_minor: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default="0",
    )
    currency: Mapped[str] = currency_column()
    effective_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    effective_to: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    contract_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    source_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    state: Mapped[str] = mapped_column(String, nullable=False, server_default="DRAFT")
    cod_amount_minor: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default="0",
    )
    insurance_amount_minor: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default="0",
    )
    is_fallback: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default="false",
    )
    promise_min_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    promise_max_days: Mapped[int | None] = mapped_column(Integer, nullable=True)


class ServiceabilityRule(MutableMixin, Base):
    """Explicit published delivery eligibility; absence means unsupported."""

    __tablename__ = "serviceability_rules"
    __table_args__ = (
        CheckConstraint(
            "state IN ('DRAFT', 'PUBLISHED', 'DISABLED')",
            name="state_allowed",
        ),
        CheckConstraint(
            "weight_min_grams IS NULL OR weight_min_grams >= 0",
            name="weight_min",
        ),
        CheckConstraint(
            "weight_max_grams IS NULL OR weight_max_grams > 0",
            name="weight_max",
        ),
        CheckConstraint(
            "weight_min_grams IS NULL OR weight_max_grams IS NULL OR "
            "weight_max_grams > weight_min_grams",
            name="weight_ordered",
        ),
    )

    courier_account_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("courier_accounts.id"),
        nullable=True,
        index=True,
    )
    origin_area_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    destination_area_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        nullable=False,
        index=True,
    )
    delivery_method: Mapped[str] = mapped_column(String, nullable=False)
    weight_min_grams: Mapped[int | None] = mapped_column(Integer, nullable=True)
    weight_max_grams: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cod_supported: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default="true",
    )
    state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="DRAFT",
    )
    effective_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    effective_to: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class PickupPoint(MutableMixin, Base):
    """Courier-managed pickup/stopdesk location.

    Unique (courier_account_id, external_code).
    """

    __tablename__ = "pickup_points"
    __table_args__ = (UniqueConstraint("courier_account_id", "external_code"),)

    courier_account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("courier_accounts.id"),
        nullable=False,
        index=True,
    )
    external_code: Mapped[str] = mapped_column(String, nullable=False)
    area_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    label_ar: Mapped[str | None] = mapped_column(Text, nullable=True)
    label_fr: Mapped[str | None] = mapped_column(Text, nullable=True)
    address: Mapped[str | None] = mapped_column(Text, nullable=True)
    enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default="true",
    )
    last_synced_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


# ===================================================================
# SHIPMENTS & TRACKING
# ===================================================================


class Shipment(MutableMixin, Base):
    """A physical shipment of order items via a courier.

    Independent booking and physical state columns. Unique external ref
    per courier account.
    """

    __tablename__ = "shipments"
    __table_args__ = (
        UniqueConstraint("courier_account_id", "external_ref"),
        CheckConstraint(
            "direction IN ('OUTBOUND', 'RETURN')",
            name="direction_allowed",
        ),
        CheckConstraint(
            "booking_state IN ('NOT_REQUESTED', 'QUEUED', 'SUBMITTING', 'BOOKED', "
            "'UNCERTAIN', 'FAILED', 'CANCEL_REQUESTED', 'CANCELLED')",
            name="booking_state_allowed",
        ),
        CheckConstraint(
            "physical_state IN ('READY', 'HANDED_OVER', 'IN_TRANSIT', "
            "'OUT_FOR_DELIVERY', 'AVAILABLE_AT_STOPDESK', 'DELIVERED', "
            "'REFUSED', 'DELIVERY_FAILED', 'RTO_IN_TRANSIT', 'RTO_RECEIVED', "
            "'LOST', 'DAMAGED')",
            name="physical_state_allowed",
        ),
        currency_check(),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("orders.id"),
        nullable=False,
        index=True,
    )
    direction: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="OUTBOUND",
    )
    purpose: Mapped[str | None] = mapped_column(String, nullable=True)
    courier_account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("courier_accounts.id"),
        nullable=False,
    )
    external_ref: Mapped[str] = mapped_column(String, nullable=False)
    provider_tracking_id: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
        index=True,
    )
    booking_state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="NOT_REQUESTED",
    )
    physical_state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="READY",
    )
    cod_request_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    currency: Mapped[str] = currency_column()
    issued_cost_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    delivery_method: Mapped[str | None] = mapped_column(String, nullable=True)
    request_snapshot: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    last_tracking_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    booked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    handed_over_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    delivered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    order: Mapped[Order] = relationship("Order", back_populates="shipments")
    items: Mapped[list[ShipmentItem]] = relationship(
        "ShipmentItem",
        back_populates="shipment",
        passive_deletes=True,
    )
    events: Mapped[list[ShipmentEvent]] = relationship(
        "ShipmentEvent",
        back_populates="shipment",
        passive_deletes=True,
    )


class ShipmentItem(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One order-line item included in a shipment.

    Unique shipment/line row; sum dispatched cannot exceed eligible allocation.
    """

    __tablename__ = "shipment_items"
    __table_args__ = (
        UniqueConstraint("shipment_id", "order_line_id"),
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint(
            "issue_cost_minor IS NULL OR issue_cost_minor >= 0",
            name="issue_cost_nonneg",
        ),
        CheckConstraint(
            "delivered_qty >= 0 AND refused_qty >= 0 AND rto_received_qty >= 0 "
            "AND lost_qty >= 0 AND damaged_qty >= 0",
            name="outcome_quantities_nonnegative",
        ),
        CheckConstraint(
            "delivered_qty + rto_received_qty + lost_qty + damaged_qty <= quantity "
            "AND refused_qty <= quantity",
            name="outcomes_within_quantity",
        ),
    )

    shipment_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("shipments.id"),
        nullable=False,
        index=True,
    )
    order_line_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("order_lines.id"),
        nullable=False,
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    issue_cost_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    delivered_qty: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    refused_qty: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    rto_received_qty: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    lost_qty: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    damaged_qty: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")

    shipment: Mapped[Shipment] = relationship("Shipment", back_populates="items")


class ShipmentEvent(AppendOnlyMixin, Base):
    """Courier tracking event — append-only.

    Unique (courier_account_id, provider_event_key). Retains both provider
    occurrence time and local receipt time. Unknown statuses enter a
    mapping-review queue.
    """

    __tablename__ = "shipment_events"
    __table_args__ = (UniqueConstraint("courier_account_id", "provider_event_key"),)

    shipment_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("shipments.id"),
        nullable=False,
        index=True,
    )
    courier_account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("courier_accounts.id"),
        nullable=False,
    )
    provider_event_key: Mapped[str] = mapped_column(String, nullable=False)
    raw_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    normalized_status: Mapped[str | None] = mapped_column(String, nullable=True)
    mapping_version: Mapped[str | None] = mapped_column(String, nullable=True)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    processing_state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="PENDING",
    )

    shipment: Mapped[Shipment] = relationship("Shipment", back_populates="events")


class CourierOperation(MutableMixin, Base):
    """Idempotent courier API operation (booking, cancellation, etc.).

    Unique operation identity. UNCERTAIN prevents blind retry.
    """

    __tablename__ = "courier_operations"
    __table_args__ = (
        CheckConstraint(
            "state IN ('PENDING', 'SUBMITTING', 'SUCCEEDED', 'FAILED', 'UNCERTAIN', 'CANCELLED')",
            name="state_allowed",
        ),
        Index(
            "ix_courier_ops_pending_retry",
            "next_attempt_at",
            "id",
            postgresql_where="state IN ('PENDING', 'FAILED')",
        ),
    )

    operation_type: Mapped[str] = mapped_column(String, nullable=False)
    courier_account_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("courier_accounts.id"), nullable=True, index=True
    )
    shipment_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("shipments.id"), nullable=True, index=True
    )
    local_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    business_key: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    provider_key: Mapped[str | None] = mapped_column(String, nullable=True)
    payload_hash: Mapped[str | None] = mapped_column(String, nullable=True)
    state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="PENDING",
    )
    attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="0",
    )
    next_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    response_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    evidence_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    request_snapshot: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)


__all__ = [
    "Commune",
    "CourierAccount",
    "CourierLocationMapping",
    "CourierOperation",
    "DeliveryRate",
    "GeographyVersion",
    "Order",
    "OrderAccessGrant",
    "OrderAmendment",
    "OrderCancellationRequest",
    "OrderEvent",
    "OrderLine",
    "OrderNote",
    "PackingItem",
    "PackingRecord",
    "PickupPoint",
    "Shipment",
    "ServiceabilityRule",
    "ShipmentEvent",
    "ShipmentItem",
    "TrackingAccess",
    "Wilaya",
]
