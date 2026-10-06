"""Catalog, inventory, cart, reservation, allocation, and quote models.

Tables: categories, products, product_translations, variants, media_assets,
        price_versions, stock_locations, stock_balances, inventory_movements,
        inventory_receipts, carts, cart_lines, reservations,
        order_allocations, checkout_quotes.
Spec reference: §6 — Catalog, prices, carts, and inventory.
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
    func,
    literal_column,
)
from sqlalchemy.dialects.postgresql import JSONB, ExcludeConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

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
# CATALOG
# ===================================================================


class Category(MutableMixin, Base):
    """A hierarchical catalog category with Arabic and French labels."""

    __tablename__ = "categories"
    __table_args__ = (
        CheckConstraint(
            "parent_id IS NULL OR parent_id <> id",
            name="parent_not_self",
        ),
    )

    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("categories.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    status: Mapped[str] = mapped_column(String, nullable=False)
    label_ar: Mapped[str] = mapped_column(Text, nullable=False)
    label_fr: Mapped[str] = mapped_column(Text, nullable=False)

    parent: Mapped[Category | None] = relationship(
        "Category",
        back_populates="children",
        remote_side="Category.id",
        foreign_keys=[parent_id],
    )
    children: Mapped[list[Category]] = relationship(
        "Category",
        back_populates="parent",
        passive_deletes=True,
    )
    products: Mapped[list[Product]] = relationship(
        "Product",
        back_populates="category",
        passive_deletes=True,
    )


class Product(MutableMixin, Base):
    """A sale product whose customer-facing text lives in translations."""

    __tablename__ = "products"
    __table_args__ = (
        CheckConstraint(
            "status IN ('DRAFT', 'ACTIVE', 'ARCHIVED')",
            name="status_allowed",
        ),
    )

    category_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("categories.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(String, nullable=False)

    category: Mapped[Category] = relationship(
        "Category",
        back_populates="products",
    )
    translations: Mapped[list[ProductTranslation]] = relationship(
        "ProductTranslation",
        back_populates="product",
        passive_deletes=True,
    )
    variants: Mapped[list[Variant]] = relationship(
        "Variant",
        back_populates="product",
        passive_deletes=True,
    )


class ProductTranslation(MutableMixin, Base):
    """Localized product title and description stored as original text."""

    __tablename__ = "product_translations"
    __table_args__ = (
        UniqueConstraint(
            "product_id",
            "locale",
        ),
    )

    product_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("products.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    locale: Mapped[str] = mapped_column(String, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)

    product: Mapped[Product] = relationship(
        "Product",
        back_populates="translations",
    )


class Variant(MutableMixin, Base):
    """A stock-tracked sale option belonging to one product."""

    __tablename__ = "variants"
    __table_args__ = (
        UniqueConstraint("sku"),
        UniqueConstraint("product_id", "option_values"),
        CheckConstraint(
            "low_stock_threshold IS NULL OR low_stock_threshold >= 0",
            name="low_stock_threshold_nonnegative",
        ),
        CheckConstraint(
            "weight_grams IS NULL OR weight_grams > 0",
            name="weight_grams_positive",
        ),
        CheckConstraint(
            "length_mm IS NULL OR length_mm > 0",
            name="length_mm_positive",
        ),
        CheckConstraint(
            "width_mm IS NULL OR width_mm > 0",
            name="width_mm_positive",
        ),
        CheckConstraint(
            "height_mm IS NULL OR height_mm > 0",
            name="height_mm_positive",
        ),
    )

    product_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("products.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    sku: Mapped[str] = mapped_column(String, nullable=False)
    option_values: Mapped[dict[str, str]] = mapped_column(JSONB, nullable=False)
    weight_grams: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    length_mm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    width_mm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height_mm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    low_stock_threshold: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String, nullable=False)

    product: Mapped[Product] = relationship(
        "Product",
        back_populates="variants",
    )
    prices: Mapped[list[PriceVersion]] = relationship(
        "PriceVersion",
        back_populates="variant",
        passive_deletes=True,
    )
    stock_balances: Mapped[list[StockBalance]] = relationship(
        "StockBalance",
        back_populates="variant",
        passive_deletes=True,
    )


class MediaAsset(MutableMixin, Base):
    """Metadata for a privately stored and safety-scanned media object."""

    __tablename__ = "media_assets"
    __table_args__ = (
        UniqueConstraint("object_key"),
        CheckConstraint("size_bytes >= 0", name="size_bytes_nonnegative"),
    )

    object_key: Mapped[str] = mapped_column(String, nullable=False)
    mime_type: Mapped[str] = mapped_column(String, nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    checksum: Mapped[str] = mapped_column(String, nullable=False)
    scan_state: Mapped[str] = mapped_column(String, nullable=False)
    owner_type: Mapped[str] = mapped_column(String, nullable=False)
    owner_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    purpose: Mapped[str] = mapped_column(String, nullable=False)


class PriceVersion(MutableMixin, Base):
    """A time-bounded customer price for one variant."""

    __tablename__ = "price_versions"

    variant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("variants.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    customer_amount_minor: Mapped[int] = money_column("customer_amount_minor")
    currency: Mapped[str] = currency_column()
    # The specification requires this reference but does not define a
    # physical tax_profiles table, so no foreign key is invented here.
    tax_profile_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    valid_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    valid_to: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    __table_args__ = (
        CheckConstraint(
            "customer_amount_minor >= 0",
            name="customer_amount_nonnegative",
        ),
        CheckConstraint(
            "valid_to IS NULL OR valid_to > valid_from",
            name="valid_interval_ordered",
        ),
        currency_check(),
        ExcludeConstraint(
            ("variant_id", "="),
            (
                func.tstzrange(
                    valid_from,
                    func.coalesce(
                        valid_to,
                        literal_column("'infinity'::timestamptz"),
                    ),
                    literal_column("'[)'"),
                ),
                "&&",
            ),
            name="price_versions_no_overlap",
            using="gist",
        ),
    )

    variant: Mapped[Variant] = relationship(
        "Variant",
        back_populates="prices",
    )


# ===================================================================
# INVENTORY
# ===================================================================


class StockLocation(MutableMixin, Base):
    """A physical location that holds stock (warehouse, back-room, etc.).

    Unique code; exactly one default active location initially.
    """

    __tablename__ = "stock_locations"
    __table_args__ = (
        UniqueConstraint("code"),
        CheckConstraint(
            "state IN ('ACTIVE', 'DISABLED', 'ARCHIVED')",
            name="state_allowed",
        ),
        CheckConstraint(
            "NOT is_default OR state = 'ACTIVE'",
            name="default_location_active",
        ),
        Index(
            "uq_stock_locations_default_active",
            "is_default",
            unique=True,
            postgresql_where="is_default AND state = 'ACTIVE'",
        ),
    )

    code: Mapped[str] = mapped_column(String, nullable=False)
    label: Mapped[str | None] = mapped_column(String, nullable=True)
    address_line1: Mapped[str | None] = mapped_column(String, nullable=True)
    address_line2: Mapped[str | None] = mapped_column(String, nullable=True)
    city: Mapped[str | None] = mapped_column(String, nullable=True)
    wilaya_code: Mapped[str | None] = mapped_column(String, nullable=True)
    state: Mapped[str] = mapped_column(String, nullable=False, server_default="ACTIVE")
    is_default: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false",
    )

    stock_balances: Mapped[list[StockBalance]] = relationship(
        "StockBalance", back_populates="location", passive_deletes=True,
    )


class StockBalance(MutableMixin, Base):
    """Per-variant, per-location inventory balance with bucket accounting.

    available_to_sell = sellable_on_hand - cart_held - order_allocated.
    All buckets are non-negative. cart_held + order_allocated <= sellable_on_hand.
    """

    __tablename__ = "stock_balances"
    __table_args__ = (
        UniqueConstraint("variant_id", "location_id"),
        CheckConstraint("sellable_on_hand >= 0", name="sellable_on_hand_nonneg"),
        CheckConstraint("quarantine >= 0", name="quarantine_nonneg"),
        CheckConstraint("cart_held >= 0", name="cart_held_nonneg"),
        CheckConstraint("order_allocated >= 0", name="order_allocated_nonneg"),
        CheckConstraint("in_transit >= 0", name="in_transit_nonneg"),
        CheckConstraint(
            "cart_held + order_allocated <= sellable_on_hand",
            name="held_plus_allocated_le_on_hand",
        ),
    )

    variant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("variants.id", ondelete="RESTRICT"), nullable=False,
    )
    location_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("stock_locations.id", ondelete="RESTRICT"), nullable=False,
    )
    sellable_on_hand: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0",
    )
    quarantine: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0",
    )
    cart_held: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0",
    )
    order_allocated: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0",
    )
    in_transit: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0",
    )
    # Valuation fields (weighted-average per variant/location)
    sellable_value_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    quarantine_value_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    transit_value_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    valuation_state: Mapped[str | None] = mapped_column(String, nullable=True)

    variant: Mapped[Variant] = relationship("Variant", back_populates="stock_balances")
    location: Mapped[StockLocation] = relationship("StockLocation", back_populates="stock_balances")


class InventoryMovement(AppendOnlyMixin, Base):
    """Append-only ledger of stock movements between buckets/locations.

    Unique business key prevents duplicates. Adjustments need a reason
    and actor.
    """

    __tablename__ = "inventory_movements"
    __table_args__ = (
        UniqueConstraint("business_key"),
        CheckConstraint("quantity > 0", name="quantity_positive"),
    )

    variant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("variants.id", ondelete="RESTRICT"), nullable=False, index=True,
    )
    from_location_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("stock_locations.id"), nullable=True,
    )
    to_location_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("stock_locations.id"), nullable=True,
    )
    from_bucket: Mapped[str | None] = mapped_column(String, nullable=True)
    to_bucket: Mapped[str | None] = mapped_column(String, nullable=True)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    cost_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    source_type: Mapped[str] = mapped_column(String, nullable=False)
    source_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id"), nullable=True,
    )
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    business_key: Mapped[str] = mapped_column(String, nullable=False)


class InventoryReceipt(MutableMixin, Base):
    """Stock receipt with precise unit cost for valuation.

    Missing cost stays unknown — never coerced to zero.
    """

    __tablename__ = "inventory_receipts"
    __table_args__ = (
        CheckConstraint("received_qty > 0", name="received_qty_positive"),
        CheckConstraint(
            "cost_state IN ('UNKNOWN', 'KNOWN', 'PROVISIONAL')",
            name="cost_state_allowed",
        ),
        CheckConstraint(
            "(cost_state = 'KNOWN' AND unit_cost IS NOT NULL AND currency IS NOT NULL) "
            "OR (cost_state <> 'KNOWN' AND unit_cost IS NULL)",
            name="cost_state_shape",
        ),
        CheckConstraint("unit_cost IS NULL OR unit_cost >= 0", name="unit_cost_nonnegative"),
        CheckConstraint(
            "currency IS NULL OR char_length(currency) = 3",
            name="currency_iso_4217",
        ),
    )

    variant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("variants.id", ondelete="RESTRICT"), nullable=False, index=True,
    )
    location_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("stock_locations.id"), nullable=False, index=True,
    )
    received_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_cost: Mapped[Decimal | None] = mapped_column(
        Numeric(precision=20, scale=6), nullable=True,
    )
    allocated_value_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    reference: Mapped[str | None] = mapped_column(String, nullable=True)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )
    cost_state: Mapped[str] = mapped_column(
        String, nullable=False, server_default="UNKNOWN",
    )


# ===================================================================
# CARTS, RESERVATIONS, ALLOCATIONS, QUOTES
# ===================================================================


class Cart(MutableMixin, Base):
    """A customer or guest shopping cart.

    Exactly one owner kind. Mutable by expected version.
    """

    __tablename__ = "carts"
    __table_args__ = (
        CheckConstraint(
            "state IN ('ACTIVE', 'CONVERTING', 'CONVERTED', 'ABANDONED', 'EXPIRED')",
            name="state_allowed",
        ),
        CheckConstraint(
            "(customer_id IS NOT NULL) != (guest_session_id IS NOT NULL)",
            name="exactly_one_owner",
        ),
    )

    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("customers.id"), nullable=True, index=True,
    )
    guest_session_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("guest_sessions.id"), nullable=True, index=True,
    )
    state: Mapped[str] = mapped_column(
        String, nullable=False, server_default="ACTIVE",
    )
    selected_delivery_rate_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("delivery_rates.id"), nullable=True,
    )
    selected_coupon_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("coupons.id"), nullable=True,
    )
    preview_revision: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0",
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )

    lines: Mapped[list[CartLine]] = relationship(
        "CartLine", back_populates="cart", passive_deletes=True,
    )
    quotes: Mapped[list[CheckoutQuote]] = relationship(
        "CheckoutQuote", back_populates="cart", passive_deletes=True,
    )


class CartLine(MutableMixin, Base):
    """One variant entry in a cart. Quantity must be positive."""

    __tablename__ = "cart_lines"
    __table_args__ = (
        UniqueConstraint("cart_id", "variant_id"),
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint("state IN ('ACTIVE', 'REMOVED')", name="state_allowed"),
    )

    cart_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("carts.id", ondelete="CASCADE"), nullable=False, index=True,
    )
    variant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("variants.id", ondelete="RESTRICT"), nullable=False,
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(String, nullable=False, server_default="ACTIVE")
    cart: Mapped[Cart] = relationship("Cart", back_populates="lines")
    reservations: Mapped[list[Reservation]] = relationship(
        "Reservation", back_populates="cart_line", passive_deletes=True,
    )


class Reservation(MutableMixin, Base):
    """Hold on stock for a cart line.

    One live reservation per cart-line/location.
    States: ACTIVE → CONVERTED | RELEASED | EXPIRED.
    """

    __tablename__ = "reservations"
    __table_args__ = (
        CheckConstraint(
            "state IN ('ACTIVE', 'CONVERTED', 'RELEASED', 'EXPIRED')",
            name="state_allowed",
        ),
        CheckConstraint("quantity > 0", name="quantity_positive"),
        Index(
            "ix_reservations_expires_active",
            "expires_at", "id",
            postgresql_where="state = 'ACTIVE'",
        ),
        Index(
            "uq_reservations_live_cart_line_location",
            "cart_line_id", "location_id",
            unique=True,
            postgresql_where="state = 'ACTIVE'",
        ),
    )

    cart_line_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("cart_lines.id"), nullable=False, index=True,
    )
    variant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("variants.id", ondelete="RESTRICT"), nullable=False,
    )
    location_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("stock_locations.id"), nullable=False,
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(
        String, nullable=False, server_default="ACTIVE",
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )
    converted_order_line_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("order_lines.id"), nullable=True,
    )

    cart_line: Mapped[CartLine] = relationship("CartLine", back_populates="reservations")


class OrderAllocation(MutableMixin, Base):
    """Stock allocated to an order line at a specific location.

    One active allocation per order-line/location. Total cannot exceed
    the line's unfulfilled quantity.
    """

    __tablename__ = "order_allocations"
    __table_args__ = (
        CheckConstraint(
            "state IN ('ACTIVE', 'DISPATCHED', 'RELEASED', 'CANCELLED')",
            name="state_allowed",
        ),
        CheckConstraint("quantity > 0", name="quantity_positive"),
        Index("ix_order_allocations_line_state", "order_line_id", "state"),
        Index(
            "uq_order_allocations_active_line_location",
            "order_line_id", "location_id",
            unique=True,
            postgresql_where="state = 'ACTIVE'",
        ),
    )

    order_line_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("order_lines.id"), nullable=False, index=True,
    )
    variant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("variants.id", ondelete="RESTRICT"), nullable=False,
    )
    location_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("stock_locations.id"), nullable=False,
    )
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(
        String, nullable=False, server_default="ACTIVE",
    )
    deadline: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )


class CheckoutQuote(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Immutable server-calculated checkout price snapshot.

    Unique quote hash. Bound to cart owner and version.
    """

    __tablename__ = "checkout_quotes"
    __table_args__ = (
        UniqueConstraint("quote_hash"),
    )

    cart_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("carts.id"), nullable=False, index=True,
    )
    cart_version: Mapped[int] = mapped_column(Integer, nullable=False)
    items_total_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    delivery_total_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    tax_total_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    discount_total_minor: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default="0",
    )
    grand_total_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    rate_versions: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    policy_versions: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    configuration_versions: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    line_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    delivery_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    request_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    courier_estimate_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    signature: Mapped[str] = mapped_column(String, nullable=False, default="")
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )
    quote_hash: Mapped[str] = mapped_column(String, nullable=False)

    cart: Mapped[Cart] = relationship("Cart", back_populates="quotes")


__all__ = [
    "Cart",
    "CartLine",
    "Category",
    "CheckoutQuote",
    "InventoryMovement",
    "InventoryReceipt",
    "MediaAsset",
    "OrderAllocation",
    "PriceVersion",
    "Product",
    "ProductTranslation",
    "Reservation",
    "StockBalance",
    "StockLocation",
    "Variant",
]
