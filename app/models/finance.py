"""Ledger, payment, collection, settlement, credit, refund, and expense models.

Tables: accounts, journal_entries, journal_lines, customer_payments,
        payment_allocations, cod_collections, courier_charges,
        settlement_batches, settlement_lines, remittances,
        remittance_allocations, credit_notes, credit_lines,
        refund_previews, refund_obligations, refund_payments, store_credit_entries,
        expenses, ad_spend, cost_allocations.
Spec reference: §9 — Finance and operational ledger.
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
    text,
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
# CHART OF ACCOUNTS
# ===================================================================


class Account(MutableMixin, Base):
    """Ledger account — revenue, expense, asset, liability, or equity.

    Unique code; unique counterparty account where applicable.
    """

    __tablename__ = "accounts"
    __table_args__ = (
        UniqueConstraint("code"),
        CheckConstraint(
            "type IN ('ASSET', 'LIABILITY', 'EQUITY', 'REVENUE', 'EXPENSE')",
            name="type_allowed",
        ),
        CheckConstraint(
            "normal_balance IN ('DEBIT', 'CREDIT')",
            name="normal_balance_allowed",
        ),
        CheckConstraint(
            "state IN ('ACTIVE', 'FROZEN', 'CLOSED')",
            name="state_allowed",
        ),
        currency_check(),
    )

    code: Mapped[str] = mapped_column(String, nullable=False)
    name: Mapped[str] = mapped_column(String, nullable=False)
    type: Mapped[str] = mapped_column(String, nullable=False)
    normal_balance: Mapped[str] = mapped_column(String, nullable=False)
    currency: Mapped[str] = currency_column()
    counterparty_type: Mapped[str | None] = mapped_column(String, nullable=True)
    counterparty_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="ACTIVE",
    )

    journal_lines: Mapped[list[JournalLine]] = relationship(
        "JournalLine",
        back_populates="account",
        passive_deletes=True,
    )


# ===================================================================
# JOURNAL
# ===================================================================


class JournalEntry(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Double-entry journal header.

    Unique business event key. Posted entries are immutable to the
    runtime role. Corrections create reversing entries.
    """

    __tablename__ = "journal_entries"
    __table_args__ = (
        UniqueConstraint("business_event_key"),
        CheckConstraint(
            "state IN ('DRAFT', 'POSTED', 'REVERSED')",
            name="state_allowed",
        ),
        CheckConstraint(
            "reversal_of_entry_id IS NULL OR reversal_of_entry_id <> id",
            name="not_self_reversal",
        ),
        Index(
            "uq_journal_entries_single_reversal",
            "reversal_of_entry_id",
            unique=True,
            postgresql_where=text("reversal_of_entry_id IS NOT NULL"),
        ),
        Index("ix_journal_entries_effective", "effective_at", "id"),
    )

    business_event_key: Mapped[str] = mapped_column(String, nullable=False)
    effective_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    posted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="DRAFT",
    )
    reversal_of_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("journal_entries.id"),
        nullable=True,
    )
    source_type: Mapped[str | None] = mapped_column(String, nullable=True)
    source_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    lines: Mapped[list[JournalLine]] = relationship(
        "JournalLine",
        back_populates="journal_entry",
        passive_deletes=True,
    )


class JournalLine(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One debit or credit leg of a journal entry.

    Exactly one of debit/credit is positive; one currency per entry;
    totals balance at commit (enforced by posting function).
    """

    __tablename__ = "journal_lines"
    __table_args__ = (
        CheckConstraint(
            "(debit_minor >= 0 AND credit_minor = 0) OR (debit_minor = 0 AND credit_minor >= 0)",
            name="one_side_positive",
        ),
        CheckConstraint(
            "debit_minor + credit_minor > 0",
            name="not_both_zero",
        ),
        currency_check(),
        Index(
            "ix_journal_lines_account_entry",
            "account_id",
            "journal_entry_id",
        ),
    )

    journal_entry_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("journal_entries.id"),
        nullable=False,
        index=True,
    )
    account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("accounts.id"),
        nullable=False,
    )
    debit_minor: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default="0",
    )
    credit_minor: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default="0",
    )
    currency: Mapped[str] = currency_column()
    # Source dimensions for reconciliation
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
    shipment_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("shipments.id"),
        nullable=True,
    )
    return_case_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("return_cases.id"),
        nullable=True,
    )

    journal_entry: Mapped[JournalEntry] = relationship(
        "JournalEntry",
        back_populates="lines",
    )
    account: Mapped[Account] = relationship(
        "Account",
        back_populates="journal_lines",
    )


# ===================================================================
# PAYMENTS
# ===================================================================


class CustomerPayment(MutableMixin, Base):
    """Money received from a customer for one or more orders.

    Only CONFIRMED payments affect balances. External reference unique
    within provider/account scope.
    """

    __tablename__ = "customer_payments"
    __table_args__ = (
        CheckConstraint(
            "state IN ('PENDING', 'CONFIRMED', 'FAILED', 'REVERSED')",
            name="state_allowed",
        ),
        CheckConstraint("amount_minor > 0", name="amount_positive"),
        currency_check(),
        CheckConstraint(
            "external_ref IS NULL OR provider IS NOT NULL",
            name="external_ref_requires_provider",
        ),
        Index(
            "uq_customer_payments_external_account",
            "provider",
            "provider_account_ref",
            "external_ref",
            unique=True,
            postgresql_where="external_ref IS NOT NULL AND provider_account_ref IS NOT NULL",
        ),
        Index(
            "uq_customer_payments_external_default_account",
            "provider",
            "external_ref",
            unique=True,
            postgresql_where="external_ref IS NOT NULL AND provider_account_ref IS NULL",
        ),
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("customers.id"),
        nullable=False,
        index=True,
    )
    order_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("orders.id"),
        nullable=True,
        index=True,
    )
    method: Mapped[str] = mapped_column(String, nullable=False)
    provider: Mapped[str | None] = mapped_column(String, nullable=True)
    provider_account_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    amount_minor: Mapped[int] = money_column("amount_minor")
    currency: Mapped[str] = currency_column()
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    external_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    evidence_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="PENDING",
    )

    allocations: Mapped[list[PaymentAllocation]] = relationship(
        "PaymentAllocation",
        back_populates="payment",
        passive_deletes=True,
    )


class PaymentAllocation(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Allocation of a confirmed payment to an order charge.

    Sum allocations cannot exceed confirmed payment amount.
    """

    __tablename__ = "payment_allocations"
    __table_args__ = (
        CheckConstraint("amount_minor > 0", name="amount_positive"),
        UniqueConstraint(
            "payment_id",
            "order_id",
            "charge_ref",
            postgresql_nulls_not_distinct=True,
        ),
    )

    payment_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("customer_payments.id"),
        nullable=False,
        index=True,
    )
    order_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("orders.id"),
        nullable=False,
        index=True,
    )
    charge_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    amount_minor: Mapped[int] = money_column("amount_minor")

    payment: Mapped[CustomerPayment] = relationship(
        "CustomerPayment",
        back_populates="allocations",
    )


# ===================================================================
# COD & COURIER FINANCE
# ===================================================================


class CodCollection(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Cash-on-delivery money collected at shipment delivery.

    Unique provider evidence; never inferred from delivery alone.
    """

    __tablename__ = "cod_collections"
    __table_args__ = (
        CheckConstraint("amount_minor > 0", name="amount_positive"),
        currency_check(),
        Index(
            "uq_cod_collections_provider_evidence",
            "courier_account_id",
            "provider_ref",
            unique=True,
            postgresql_where="provider_ref IS NOT NULL",
        ),
    )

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
        index=True,
    )
    amount_minor: Mapped[int] = money_column("amount_minor")
    currency: Mapped[str] = currency_column()
    collected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    evidence_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    provider_ref: Mapped[str | None] = mapped_column(String, nullable=True)


class CourierCharge(MutableMixin, Base):
    """Fee or cost item charged by a courier.

    Only actual charges post expense; actual source must be unique.
    """

    __tablename__ = "courier_charges"
    __table_args__ = (
        currency_check(),
        Index(
            "uq_courier_charges_actual_source",
            "courier_account_id",
            "source_ref",
            unique=True,
            postgresql_where="estimate_or_actual = 'ACTUAL' AND source_ref IS NOT NULL",
        ),
    )

    courier_account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("courier_accounts.id"),
        nullable=False,
        index=True,
    )
    shipment_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("shipments.id"),
        nullable=True,
        index=True,
    )
    fee_type: Mapped[str] = mapped_column(String, nullable=False)
    amount_minor: Mapped[int] = money_column("amount_minor")
    tax_minor: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default="0",
    )
    currency: Mapped[str] = currency_column()
    estimate_or_actual: Mapped[str] = mapped_column(String, nullable=False)
    source_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    effective_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )


# ===================================================================
# SETTLEMENTS & REMITTANCES
# ===================================================================


class SettlementBatch(MutableMixin, Base):
    """Courier settlement/statement import.

    Unique statement hash in account scope. Import alone does not prove
    remittance.
    """

    __tablename__ = "settlement_batches"
    __table_args__ = (
        UniqueConstraint("courier_account_id", "statement_hash"),
        CheckConstraint(
            "state IN ('IMPORTED', 'MATCHED', 'DISPUTED', 'CLOSED')",
            name="state_allowed",
        ),
    )

    courier_account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("courier_accounts.id"),
        nullable=False,
        index=True,
    )
    statement_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    statement_hash: Mapped[str] = mapped_column(String, nullable=False)
    period_start: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    period_end: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="IMPORTED",
    )
    import_metadata: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    lines: Mapped[list[SettlementLine]] = relationship(
        "SettlementLine",
        back_populates="batch",
        passive_deletes=True,
    )


class SettlementLine(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One component (collection, fee, adjustment) of a settlement batch.

    A component cannot be allocated twice.
    """

    __tablename__ = "settlement_lines"
    __table_args__ = (
        UniqueConstraint(
            "settlement_batch_id",
            "component_type",
            "component_ref",
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint("signed_amount_minor <> 0", name="amount_nonzero"),
        CheckConstraint(
            "match_state IN ('UNMATCHED', 'MATCHED', 'DISPUTED', 'IGNORED')",
            name="match_state_allowed",
        ),
        currency_check(),
    )

    settlement_batch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("settlement_batches.id"),
        nullable=False,
        index=True,
    )
    component_type: Mapped[str] = mapped_column(String, nullable=False)
    component_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    signed_amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = currency_column()
    match_state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="UNMATCHED",
    )

    batch: Mapped[SettlementBatch] = relationship(
        "SettlementBatch",
        back_populates="lines",
    )


class SettlementMatch(AppendOnlyMixin, Base):
    """Immutable allocation of a statement component to an evidenced source."""

    __tablename__ = "settlement_matches"
    __table_args__ = (
        UniqueConstraint("settlement_line_id"),
        UniqueConstraint("target_type", "target_id"),
        UniqueConstraint("business_key"),
        CheckConstraint("amount_minor > 0", name="amount_positive"),
        currency_check(),
    )

    settlement_line_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("settlement_lines.id"),
        nullable=False,
        index=True,
    )
    target_type: Mapped[str] = mapped_column(String, nullable=False)
    target_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    amount_minor: Mapped[int] = money_column("amount_minor")
    currency: Mapped[str] = currency_column()
    business_key: Mapped[str] = mapped_column(String, nullable=False)
    actor_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id"),
        nullable=False,
    )


class SettlementDiscrepancy(MutableMixin, Base):
    """An evidenced settlement mismatch that must not be silently netted."""

    __tablename__ = "settlement_discrepancies"
    __table_args__ = (
        UniqueConstraint("business_key"),
        CheckConstraint("amount_minor <> 0", name="amount_nonzero"),
        CheckConstraint("state IN ('OPEN', 'RESOLVED')", name="state_allowed"),
        currency_check(),
    )

    settlement_batch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("settlement_batches.id"),
        nullable=False,
        index=True,
    )
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = currency_column()
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    state: Mapped[str] = mapped_column(String, nullable=False, server_default="OPEN")
    business_key: Mapped[str] = mapped_column(String, nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Remittance(MutableMixin, Base):
    """Money actually received from a courier via bank transfer or cash.

    Confirmed evidence required; external reference unique in account scope.
    """

    __tablename__ = "remittances"
    __table_args__ = (
        CheckConstraint(
            "state IN ('EXPECTED', 'CONFIRMED', 'DISPUTED')",
            name="state_allowed",
        ),
        CheckConstraint("amount_minor > 0", name="amount_positive"),
        currency_check(),
        Index(
            "uq_remittances_external_ref",
            "courier_account_id",
            "external_ref",
            unique=True,
            postgresql_where="external_ref IS NOT NULL",
        ),
        Index(
            "uq_remittances_bank_ref",
            "courier_account_id",
            "bank_ref",
            unique=True,
            postgresql_where="bank_ref IS NOT NULL",
        ),
    )

    courier_account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("courier_accounts.id"),
        nullable=False,
        index=True,
    )
    amount_minor: Mapped[int] = money_column("amount_minor")
    currency: Mapped[str] = currency_column()
    bank_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    external_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="EXPECTED",
    )

    allocations: Mapped[list[RemittanceAllocation]] = relationship(
        "RemittanceAllocation",
        back_populates="remittance",
        passive_deletes=True,
    )


class RemittanceAllocation(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Allocation of a confirmed remittance to a batch/component.

    Sum cannot exceed confirmed remittance; partial allocations allowed.
    """

    __tablename__ = "remittance_allocations"
    __table_args__ = (
        CheckConstraint("amount_minor > 0", name="amount_positive"),
        CheckConstraint(
            "(settlement_batch_id IS NOT NULL) != (settlement_line_id IS NOT NULL)",
            name="exactly_one_target",
        ),
        UniqueConstraint(
            "remittance_id",
            "settlement_batch_id",
            "settlement_line_id",
            postgresql_nulls_not_distinct=True,
        ),
        Index(
            "uq_remittance_allocations_settlement_line",
            "settlement_line_id",
            unique=True,
            postgresql_where="settlement_line_id IS NOT NULL",
        ),
    )

    remittance_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("remittances.id"),
        nullable=False,
        index=True,
    )
    settlement_batch_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("settlement_batches.id"),
        nullable=True,
    )
    settlement_line_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("settlement_lines.id"),
        nullable=True,
    )
    amount_minor: Mapped[int] = money_column("amount_minor")

    remittance: Mapped[Remittance] = relationship(
        "Remittance",
        back_populates="allocations",
    )


# ===================================================================
# CREDITS & REFUNDS
# ===================================================================


class RefundPreview(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Immutable itemized refund calculation awaiting approval."""

    __tablename__ = "refund_previews"
    __table_args__ = (
        UniqueConstraint("business_key"),
        CheckConstraint("total_minor >= 0", name="total_nonnegative"),
        currency_check(),
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("customers.id"),
        nullable=False,
        index=True,
    )
    order_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("orders.id"),
        nullable=False,
        index=True,
    )
    return_case_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("return_cases.id"),
        nullable=True,
        index=True,
    )
    calculation: Mapped[dict] = mapped_column(JSONB, nullable=False)
    total_minor: Mapped[int] = money_column("total_minor")
    currency: Mapped[str] = currency_column()
    business_key: Mapped[str] = mapped_column(String, nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CreditNote(MutableMixin, Base):
    """Approved credit note for a return case.

    Immutable after approval except linked reversal/correction.
    """

    __tablename__ = "credit_notes"
    __table_args__ = (
        CheckConstraint(
            "state IN ('DRAFT', 'APPROVED', 'REVERSED')",
            name="state_allowed",
        ),
        currency_check(),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("orders.id"),
        nullable=False,
        index=True,
    )
    return_case_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("return_cases.id"),
        nullable=False,
        index=True,
    )
    net_total_minor: Mapped[int] = money_column("net_total_minor")
    tax_total_minor: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default="0",
    )
    gross_total_minor: Mapped[int] = money_column("gross_total_minor")
    currency: Mapped[str] = currency_column()
    legal_basis: Mapped[str | None] = mapped_column(String, nullable=True)
    tax_basis: Mapped[str | None] = mapped_column(String, nullable=True)
    approver_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("users.id"),
        nullable=True,
    )
    approved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="DRAFT",
    )

    credit_lines: Mapped[list[CreditLine]] = relationship(
        "CreditLine",
        back_populates="credit_note",
        passive_deletes=True,
    )


class CreditLine(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One line of a credit note — credits a specific order-line or charge.

    Sum credits per component cannot exceed remaining original eligible charge.
    """

    __tablename__ = "credit_lines"
    __table_args__ = (
        CheckConstraint("quantity >= 0", name="quantity_nonneg"),
        CheckConstraint("net_amount_minor >= 0", name="net_nonneg"),
        CheckConstraint("tax_amount_minor >= 0", name="tax_nonneg"),
        CheckConstraint("gross_amount_minor >= 0", name="gross_nonneg"),
        CheckConstraint(
            "gross_amount_minor = net_amount_minor + tax_amount_minor",
            name="gross_equals_net_plus_tax",
        ),
    )

    credit_note_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("credit_notes.id"),
        nullable=False,
        index=True,
    )
    order_line_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("order_lines.id"),
        nullable=True,
    )
    charge_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    net_amount_minor: Mapped[int] = money_column("net_amount_minor")
    tax_amount_minor: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default="0",
    )
    gross_amount_minor: Mapped[int] = money_column("gross_amount_minor")

    credit_note: Mapped[CreditNote] = relationship(
        "CreditNote",
        back_populates="credit_lines",
    )


class RefundObligation(MutableMixin, Base):
    """Approved amount owed to a customer as a refund.

    Separate sale credit from additional reimbursement. Lock before
    reserving execution capacity.
    """

    __tablename__ = "refund_obligations"
    __table_args__ = (
        CheckConstraint(
            "state IN ('NOT_STARTED', 'APPROVAL_REQUIRED', 'APPROVED', "
            "'PROCESSING', 'UNKNOWN_OUTCOME', 'SUCCEEDED', 'FAILED', 'CANCELLED')",
            name="state_allowed",
        ),
        CheckConstraint("approved_minor >= 0", name="approved_nonneg"),
        CheckConstraint(
            "(return_case_id IS NOT NULL) != (order_id IS NOT NULL)",
            name="exactly_one_business_source",
        ),
        currency_check(),
        Index("ix_refund_obligations_queue", "state", "due_at", "id"),
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("customers.id"),
        nullable=False,
        index=True,
    )
    return_case_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("return_cases.id"),
        nullable=True,
        index=True,
    )
    order_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("orders.id"),
        nullable=True,
        index=True,
    )
    source_credit_note_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("credit_notes.id"),
        nullable=True,
    )
    refund_preview_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("refund_previews.id"),
        nullable=True,
    )
    source_type: Mapped[str | None] = mapped_column(String, nullable=True)
    due_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    approved_minor: Mapped[int] = money_column("approved_minor")
    currency: Mapped[str] = currency_column()
    state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="NOT_STARTED",
    )

    payments: Mapped[list[RefundPayment]] = relationship(
        "RefundPayment",
        back_populates="obligation",
        passive_deletes=True,
    )


class RefundPayment(MutableMixin, Base):
    """Execution of a refund against an approved obligation.

    Completed + processing + unknown-outcome reserved amount cannot
    exceed obligation outstanding. External intent unique.
    """

    __tablename__ = "refund_payments"
    __table_args__ = (
        CheckConstraint(
            "state IN ('PENDING', 'PROCESSING', 'UNKNOWN_OUTCOME', "
            "'SUCCEEDED', 'FAILED', 'CANCELLED')",
            name="state_allowed",
        ),
        CheckConstraint("amount_minor > 0", name="amount_positive"),
        currency_check(),
        Index(
            "uq_refund_payments_external_intent",
            "operation_identity",
            unique=True,
        ),
        Index(
            "uq_refund_payments_provider_ref",
            "method",
            "provider_ref",
            unique=True,
            postgresql_where="provider_ref IS NOT NULL",
        ),
    )

    refund_obligation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("refund_obligations.id"),
        nullable=False,
        index=True,
    )
    method: Mapped[str] = mapped_column(String, nullable=False)
    encrypted_destination_ref: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
    )
    amount_minor: Mapped[int] = money_column("amount_minor")
    currency: Mapped[str] = currency_column()
    provider_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    evidence_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="PENDING",
    )
    operation_identity: Mapped[str] = mapped_column(String, nullable=False)
    submitted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    obligation: Mapped[RefundObligation] = relationship(
        "RefundObligation",
        back_populates="payments",
    )


class StoreCreditEntry(AppendOnlyMixin, Base):
    """Append-only store credit ledger.

    Redemption locked; never treated as a coupon.
    """

    __tablename__ = "store_credit_entries"
    __table_args__ = (
        UniqueConstraint("business_key"),
        CheckConstraint("signed_amount_minor <> 0", name="amount_nonzero"),
        currency_check(),
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("customers.id"),
        nullable=False,
        index=True,
    )
    source_type: Mapped[str | None] = mapped_column(String, nullable=True)
    source_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    business_key: Mapped[str] = mapped_column(String, nullable=False)
    signed_amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = currency_column()
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


# ===================================================================
# EXPENSES & COST ALLOCATIONS
# ===================================================================


class Expense(MutableMixin, Base):
    """An operational expense record.

    One actual source record; missing cost remains explicit.
    """

    __tablename__ = "expenses"
    __table_args__ = (
        currency_check(),
        CheckConstraint("amount_minor >= 0", name="amount_nonnegative"),
        CheckConstraint("tax_minor >= 0", name="tax_nonnegative"),
        CheckConstraint(
            "tax_recoverable_minor IS NULL OR "
            "(tax_recoverable_minor >= 0 AND tax_recoverable_minor <= tax_minor)",
            name="tax_recoverable_within_tax",
        ),
        CheckConstraint(
            "actual_state IN ('ACTUAL', 'ESTIMATED')",
            name="actual_state_allowed",
        ),
        CheckConstraint(
            "period_start IS NULL OR period_end IS NULL OR period_end > period_start",
            name="period_ordered",
        ),
        Index(
            "uq_expenses_actual_source",
            "source_type",
            "source_ref",
            unique=True,
            postgresql_where="actual_state = 'ACTUAL' AND source_ref IS NOT NULL",
        ),
    )

    category: Mapped[str] = mapped_column(String, nullable=False)
    source_type: Mapped[str | None] = mapped_column(String, nullable=True)
    source_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    amount_minor: Mapped[int] = money_column("amount_minor")
    tax_minor: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default="0",
    )
    tax_recoverable_minor: Mapped[int | None] = mapped_column(
        BigInteger,
        nullable=True,
    )
    currency: Mapped[str] = currency_column()
    period_start: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    period_end: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    effective_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    actual_state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="ESTIMATED",
    )


class AdSpend(MutableMixin, Base):
    """Advertising spend record from an ad platform.

    Unique source import identity; represents the real spend pool.
    """

    __tablename__ = "ad_spend"
    __table_args__ = (
        UniqueConstraint("source", "import_ref"),
        currency_check(),
    )

    source: Mapped[str] = mapped_column(String, nullable=False)
    campaign_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    period_start: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    period_end: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    amount_minor: Mapped[int] = money_column("amount_minor")
    currency: Mapped[str] = currency_column()
    import_ref: Mapped[str] = mapped_column(String, nullable=False)
    evidence_ref: Mapped[str | None] = mapped_column(String, nullable=True)


class CostAllocation(MutableMixin, Base):
    """Analytical cost allocation — expense or ad-spend to an order/line.

    Total cannot exceed source amount. Creates no second expense posting.
    """

    __tablename__ = "cost_allocations"
    __table_args__ = (
        CheckConstraint("amount_minor >= 0", name="amount_nonneg"),
        CheckConstraint(
            "(expense_id IS NOT NULL) != (ad_spend_id IS NOT NULL)",
            name="exactly_one_source",
        ),
        CheckConstraint(
            "order_id IS NOT NULL OR order_line_id IS NOT NULL",
            name="target_required",
        ),
    )

    expense_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("expenses.id"),
        nullable=True,
        index=True,
    )
    ad_spend_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("ad_spend.id"),
        nullable=True,
        index=True,
    )
    order_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("orders.id"),
        nullable=True,
        index=True,
    )
    order_line_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("order_lines.id"),
        nullable=True,
    )
    amount_minor: Mapped[int] = money_column("amount_minor")
    method: Mapped[str | None] = mapped_column(String, nullable=True)
    allocation_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="1",
    )


__all__ = [
    "Account",
    "AdSpend",
    "CodCollection",
    "CostAllocation",
    "CourierCharge",
    "CreditLine",
    "CreditNote",
    "CustomerPayment",
    "Expense",
    "JournalEntry",
    "JournalLine",
    "PaymentAllocation",
    "RefundObligation",
    "RefundPayment",
    "RefundPreview",
    "Remittance",
    "RemittanceAllocation",
    "SettlementBatch",
    "SettlementDiscrepancy",
    "SettlementLine",
    "SettlementMatch",
    "StoreCreditEntry",
]
