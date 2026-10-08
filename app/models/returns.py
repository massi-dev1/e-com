"""Return, inspection, exchange, repair, and courier claim models.

Tables: return_cases, return_items, return_inspections, exchanges,
        repair_cases, courier_claims.
Spec reference: §8 — Returns, inspections, exchanges, repairs, and claims.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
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
    Base,
    MutableMixin,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
    currency_check,
    currency_column,
    money_column,
)


# ---------------------------------------------------------------------------
# return_cases
# ---------------------------------------------------------------------------


class ReturnCase(MutableMixin, Base):
    """A return request/case against a fulfilled order.

    Multiple cases per order are allowed, but overlapping eligible
    quantity/value is prohibited under order-line lock.
    Decision precedence: legal remedy → merchant policy → approved goodwill.
    """

    __tablename__ = "return_cases"
    __table_args__ = (
        CheckConstraint(
            "status IN ('REQUESTED', 'UNDER_REVIEW', 'APPROVED', 'REJECTED', "
            "'AWAITING_HANDOVER', 'IN_TRANSIT', 'RECEIVED', 'INSPECTED', "
            "'RESOLUTION_PENDING', 'RESOLVED', 'WITHDRAWN')",
            name="status_allowed",
        ),
        Index("ix_return_cases_queue", "status", "deadline", "id"),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("orders.id"),
        nullable=False,
        index=True,
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("customers.id"),
        nullable=False,
        index=True,
    )
    case_type: Mapped[str] = mapped_column(String, nullable=False)
    reason: Mapped[str] = mapped_column(String, nullable=False)
    reason_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    requested_remedy: Mapped[str | None] = mapped_column(String, nullable=True)
    status: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="REQUESTED",
    )
    # Policy/legal profile versions used for decision
    policy_version_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("policy_versions.id"),
        nullable=True,
    )
    legal_profile_version: Mapped[str | None] = mapped_column(String, nullable=True)
    decision_basis: Mapped[str | None] = mapped_column(String, nullable=True)
    decision_evidence_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    # Key dates
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    delivery_date: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    dispatched_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    received_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    deadline: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    authorization_snapshot: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    authorized_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    handover_evidence_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    handed_over_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    resolution_snapshot: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    items: Mapped[list[ReturnItem]] = relationship(
        "ReturnItem",
        back_populates="return_case",
        passive_deletes=True,
    )


# ---------------------------------------------------------------------------
# return_items
# ---------------------------------------------------------------------------


class ReturnItem(MutableMixin, Base):
    """One order-line item in a return case.

    Quantities non-negative; each stage cannot exceed prior stage or
    remaining line eligibility.
    """

    __tablename__ = "return_items"
    __table_args__ = (
        UniqueConstraint("return_case_id", "order_line_id"),
        CheckConstraint("requested_qty >= 0", name="requested_qty_nonneg"),
        CheckConstraint("approved_qty >= 0", name="approved_qty_nonneg"),
        CheckConstraint("dispatched_qty >= 0", name="dispatched_qty_nonneg"),
        CheckConstraint("received_qty >= 0", name="received_qty_nonneg"),
        CheckConstraint("inspected_qty >= 0", name="inspected_qty_nonneg"),
        CheckConstraint("credited_qty >= 0", name="credited_qty_nonneg"),
        CheckConstraint(
            "approved_qty <= requested_qty",
            name="approved_le_requested",
        ),
        CheckConstraint(
            "dispatched_qty <= approved_qty",
            name="dispatched_le_approved",
        ),
        CheckConstraint(
            "received_qty <= dispatched_qty",
            name="received_le_dispatched",
        ),
        CheckConstraint(
            "inspected_qty <= received_qty",
            name="inspected_le_received",
        ),
        CheckConstraint(
            "credited_qty <= approved_qty",
            name="credited_le_approved",
        ),
    )

    return_case_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("return_cases.id"),
        nullable=False,
        index=True,
    )
    order_line_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("order_lines.id"),
        nullable=False,
    )
    requested_qty: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="0",
    )
    approved_qty: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="0",
    )
    dispatched_qty: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="0",
    )
    received_qty: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="0",
    )
    inspected_qty: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="0",
    )
    credited_qty: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="0",
    )

    return_case: Mapped[ReturnCase] = relationship(
        "ReturnCase",
        back_populates="items",
    )
    inspections: Mapped[list[ReturnInspection]] = relationship(
        "ReturnInspection",
        back_populates="return_item",
        passive_deletes=True,
    )


# ---------------------------------------------------------------------------
# return_inspections
# ---------------------------------------------------------------------------


class ReturnInspection(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Physical inspection of a returned item.

    Inspection rows partition received quantity without overlap.
    Returned stock enters quarantine first.
    """

    __tablename__ = "return_inspections"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="quantity_positive"),
        CheckConstraint(
            "recoverable_cost_minor IS NULL OR recoverable_cost_minor >= 0",
            name="recoverable_cost_nonneg",
        ),
    )

    return_item_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("return_items.id"),
        nullable=False,
        index=True,
    )
    condition: Mapped[str] = mapped_column(String, nullable=False)
    disposition: Mapped[str] = mapped_column(String, nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    recoverable_cost_minor: Mapped[int | None] = mapped_column(
        BigInteger,
        nullable=True,
    )
    inspector_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id"),
        nullable=False,
    )
    evidence_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    evidence_photos_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    inspected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )

    return_item: Mapped[ReturnItem] = relationship(
        "ReturnItem",
        back_populates="inspections",
    )


# ---------------------------------------------------------------------------
# exchanges
# ---------------------------------------------------------------------------


class Exchange(MutableMixin, Base):
    """Exchange resolution for a return case.

    Original credit allocated once across exchange, refund, or store credit.
    """

    __tablename__ = "exchanges"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING', 'QUOTE_READY', 'ACCEPTED', 'FULFILLED', 'CANCELLED', 'EXPIRED')",
            name="status_allowed",
        ),
        CheckConstraint("credit_applied_minor >= 0", name="credit_applied_nonnegative"),
        currency_check(),
    )

    return_case_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("return_cases.id"),
        nullable=False,
        index=True,
    )
    replacement_order_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("orders.id"),
        nullable=True,
    )
    credit_applied_minor: Mapped[int] = money_column("credit_applied_minor")
    difference_due_minor: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default="0",
    )
    currency: Mapped[str] = currency_column()
    quote_snapshot: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    quote_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="PENDING",
    )


# ---------------------------------------------------------------------------
# repair_cases
# ---------------------------------------------------------------------------


class RepairCase(MutableMixin, Base):
    """Repair resolution for a return case.

    Repair status cannot silently expire an existing refund/complaint obligation.
    """

    __tablename__ = "repair_cases"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING', 'IN_REPAIR', 'REPAIRED', 'RETURNED_TO_CUSTOMER', "
            "'FAILED', 'CANCELLED')",
            name="status_allowed",
        ),
        CheckConstraint(
            "cost_minor IS NULL OR cost_minor >= 0",
            name="cost_nonnegative",
        ),
        CheckConstraint(
            "(cost_minor IS NULL) = (currency IS NULL)",
            name="cost_currency_pair",
        ),
        CheckConstraint(
            "currency IS NULL OR char_length(currency) = 3",
            name="currency_iso_4217",
        ),
    )

    return_case_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("return_cases.id"),
        nullable=False,
        index=True,
    )
    provider_name: Mapped[str | None] = mapped_column(String, nullable=True)
    provider_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    status: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="PENDING",
    )
    promised_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    cost_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    resolution: Mapped[str | None] = mapped_column(Text, nullable=True)
    communication_ref: Mapped[str | None] = mapped_column(String, nullable=True)


# ---------------------------------------------------------------------------
# courier_claims
# ---------------------------------------------------------------------------


class CourierClaim(MutableMixin, Base):
    """Insurance/damage claim against a courier for a shipment.

    Customer remedy remains independent of claim success.
    """

    __tablename__ = "courier_claims"
    __table_args__ = (
        CheckConstraint(
            "status IN ('DRAFT', 'SUBMITTED', 'UNDER_REVIEW', 'APPROVED', "
            "'PARTIALLY_APPROVED', 'REJECTED', 'PAID', 'CLOSED')",
            name="status_allowed",
        ),
        CheckConstraint("claimed_amount_minor >= 0", name="claimed_nonnegative"),
        CheckConstraint(
            "approved_amount_minor IS NULL OR approved_amount_minor >= 0",
            name="approved_nonnegative",
        ),
        CheckConstraint(
            "paid_amount_minor IS NULL OR paid_amount_minor >= 0",
            name="paid_nonnegative",
        ),
        CheckConstraint(
            "approved_amount_minor IS NULL OR approved_amount_minor <= claimed_amount_minor",
            name="approved_le_claimed",
        ),
        CheckConstraint(
            "paid_amount_minor IS NULL OR "
            "(approved_amount_minor IS NOT NULL AND paid_amount_minor <= approved_amount_minor)",
            name="paid_le_approved",
        ),
        currency_check(),
    )

    shipment_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("shipments.id"),
        nullable=False,
        index=True,
    )
    reason: Mapped[str] = mapped_column(String, nullable=False)
    evidence_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    submitted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    deadline: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    claimed_amount_minor: Mapped[int] = money_column("claimed_amount_minor")
    approved_amount_minor: Mapped[int | None] = mapped_column(
        BigInteger,
        nullable=True,
    )
    paid_amount_minor: Mapped[int | None] = mapped_column(
        BigInteger,
        nullable=True,
    )
    currency: Mapped[str] = currency_column()
    status: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="DRAFT",
    )


__all__ = [
    "CourierClaim",
    "Exchange",
    "RepairCase",
    "ReturnCase",
    "ReturnInspection",
    "ReturnItem",
]
