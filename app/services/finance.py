"""Balanced double-entry journal validation and posting foundation."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common import utcnow
from app.config import settings
from app.errors import AppError, ErrorCode
from app.events import EventEnvelope, enqueue_event, record_audit_event
from app.models.engagement import Coupon, CouponRedemption
from app.models.finance import (
    Account,
    AdSpend,
    CodCollection,
    CostAllocation,
    CourierCharge,
    CreditLine,
    CreditNote,
    CustomerPayment,
    Expense,
    JournalEntry,
    JournalLine,
    PaymentAllocation,
    RefundObligation,
    RefundPayment,
    RefundPreview,
    Remittance,
    SettlementBatch,
    SettlementDiscrepancy,
    SettlementLine,
    SettlementMatch,
    StoreCreditEntry,
)
from app.models.governance import FinancialPeriod, ReportSnapshot
from app.models.orders_shipping import Order, OrderLine, Shipment
from app.models.returns import ReturnCase, ReturnItem
from app.security import seal_secret


@dataclass(frozen=True)
class JournalLineDraft:
    account_id: uuid.UUID
    debit_minor: int = 0
    credit_minor: int = 0
    currency: str = "DZD"
    order_id: uuid.UUID | None = None
    order_line_id: uuid.UUID | None = None
    shipment_id: uuid.UUID | None = None
    return_case_id: uuid.UUID | None = None


@dataclass(frozen=True)
class ExpenseDraft:
    category: str
    amount_minor: int
    currency: str
    effective_at: datetime
    tax_minor: int = 0
    tax_recoverable_minor: int | None = None
    source_type: str | None = None
    source_ref: str | None = None
    period_start: datetime | None = None
    period_end: datetime | None = None
    actual_state: Literal["ACTUAL", "ESTIMATED"] = "ACTUAL"


@dataclass(frozen=True)
class SettlementLineDraft:
    component_type: str
    component_ref: str | None
    signed_amount_minor: int
    currency: str


@dataclass(frozen=True)
class ContributionResult:
    contribution_status: Literal["COMPLETE", "INCOMPLETE"]
    missing_inputs: tuple[str, ...]
    contribution_minor: int | None
    provisional_contribution_minor: int

    def as_dict(self) -> dict[str, object]:
        return {
            "contribution_status": self.contribution_status,
            "missing_inputs": list(self.missing_inputs),
            "contribution_minor": self.contribution_minor,
            "provisional_contribution_minor": self.provisional_contribution_minor,
        }


def _validate_minor_amount(value: int, field: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{field} must be integer minor units")
    if value < 0:
        raise ValueError(f"{field} must be nonnegative")


def calculate_rto_loss(
    *,
    outbound_minor: int,
    return_minor: int,
    other_courier_minor: int,
    ad_cost_minor: int,
    packaging_minor: int,
    other_variable_minor: int,
    inventory_loss_minor: int,
    compensation_minor: int = 0,
    earned_customer_charges_minor: int = 0,
) -> int:
    """Calculate EQ-21 RTO loss from actual costs and recognized offsets."""
    costs = {
        "outbound_minor": outbound_minor,
        "return_minor": return_minor,
        "other_courier_minor": other_courier_minor,
        "ad_cost_minor": ad_cost_minor,
        "packaging_minor": packaging_minor,
        "other_variable_minor": other_variable_minor,
        "inventory_loss_minor": inventory_loss_minor,
        "compensation_minor": compensation_minor,
        "earned_customer_charges_minor": earned_customer_charges_minor,
    }
    for name, amount in costs.items():
        _validate_minor_amount(amount, name)
    return (
        outbound_minor
        + return_minor
        + other_courier_minor
        + ad_cost_minor
        + packaging_minor
        + other_variable_minor
        + inventory_loss_minor
        - compensation_minor
        - earned_customer_charges_minor
    )


def recoverable_return_value(
    *,
    original_issued_value_minor: int,
    inspected_recoverable_value_minor: int,
) -> int:
    """Cap recoverable inventory value at the amount originally issued."""
    _validate_minor_amount(original_issued_value_minor, "original_issued_value_minor")
    _validate_minor_amount(
        inspected_recoverable_value_minor,
        "inspected_recoverable_value_minor",
    )
    return min(original_issued_value_minor, inspected_recoverable_value_minor)


def settlement_discrepancy(
    *,
    collected_minor: int,
    fees_minor: int,
    bank_received_minor: int,
) -> int:
    """Return signed expected-net minus bank-received settlement difference."""
    _validate_minor_amount(collected_minor, "collected_minor")
    _validate_minor_amount(fees_minor, "fees_minor")
    _validate_minor_amount(bank_received_minor, "bank_received_minor")
    return collected_minor - fees_minor - bank_received_minor


def allocate_largest_remainder(
    total_minor: int,
    weighted_ids: list[tuple[str, int]],
) -> dict[str, int]:
    """Allocate integer minor units exactly, breaking residual ties by stable ID."""
    _validate_minor_amount(total_minor, "total_minor")
    if not weighted_ids:
        raise ValueError("at least one allocation weight is required")
    if len({item_id for item_id, _ in weighted_ids}) != len(weighted_ids):
        raise ValueError("allocation IDs must be unique")
    for _, weight in weighted_ids:
        _validate_minor_amount(weight, "allocation weight")
    weight_total = sum(weight for _, weight in weighted_ids)
    if weight_total <= 0:
        raise ValueError("allocation weights must total more than zero")
    allocations = {
        item_id: total_minor * weight // weight_total for item_id, weight in weighted_ids
    }
    residual = total_minor - sum(allocations.values())
    remainders = sorted(
        ((total_minor * weight % weight_total, item_id) for item_id, weight in weighted_ids),
        key=lambda item: (-item[0], item[1]),
    )
    for _, item_id in remainders[:residual]:
        allocations[item_id] += 1
    return allocations


def calculate_exchange(
    *,
    replacement_gross_minor: int,
    original_credit_minor: int,
    additional_payment_minor: int = 0,
    customer_charge_minor: int = 0,
    replacement_cost_minor: int,
    recovered_original_cost_minor: int,
    new_costs_minor: int,
) -> dict[str, int]:
    values = locals()
    for name, amount in values.items():
        _validate_minor_amount(amount, name)
    balance = (
        replacement_gross_minor
        + customer_charge_minor
        - original_credit_minor
        - additional_payment_minor
    )
    contribution_change = (
        replacement_gross_minor
        - original_credit_minor
        + customer_charge_minor
        - replacement_cost_minor
        + recovered_original_cost_minor
        - new_costs_minor
    )
    return {
        "replacement_balance_minor": balance,
        "customer_collection_minor": max(balance, 0),
        "customer_refund_minor": max(-balance, 0),
        "contribution_change_minor": contribution_change,
    }


def calculate_reward_progress(
    *,
    net_eligible_spend_minor: int,
    target_minor: int,
    prior_issued_count: int = 0,
    highest_consumed_threshold_minor: int = 0,
) -> dict[str, int | float]:
    _validate_minor_amount(net_eligible_spend_minor, "net_eligible_spend_minor")
    _validate_minor_amount(target_minor, "target_minor")
    _validate_minor_amount(prior_issued_count, "prior_issued_count")
    _validate_minor_amount(
        highest_consumed_threshold_minor,
        "highest_consumed_threshold_minor",
    )
    if target_minor == 0:
        raise ValueError("target_minor must be greater than zero")
    backed_milestones = net_eligible_spend_minor // target_minor
    newly_issued = max(0, backed_milestones - prior_issued_count)
    remaining = net_eligible_spend_minor % target_minor
    floor = 10 if prior_issued_count > 0 or backed_milestones > 0 else 0
    bar = floor + (100 - floor) * remaining / target_minor
    return {
        "backed_milestones": backed_milestones,
        "newly_issued": newly_issued,
        "remaining_spend_minor": remaining,
        "bar_percent": bar,
        "backing_deficit_minor": max(
            0,
            highest_consumed_threshold_minor - net_eligible_spend_minor,
        ),
    }


def calculate_refund_due(
    *,
    sale_credit_minor: int,
    unpaid_charge_credit_minor: int = 0,
    customer_service_offset_minor: int = 0,
    exchange_credit_minor: int = 0,
    approved_reimbursements_minor: int = 0,
) -> int:
    """Calculate EQ-29, keeping reimbursements distinct from sale-credit caps."""
    components = {
        "sale_credit_minor": sale_credit_minor,
        "unpaid_charge_credit_minor": unpaid_charge_credit_minor,
        "customer_service_offset_minor": customer_service_offset_minor,
        "exchange_credit_minor": exchange_credit_minor,
        "approved_reimbursements_minor": approved_reimbursements_minor,
    }
    for name, amount in components.items():
        _validate_minor_amount(amount, name)
    due = (
        sale_credit_minor
        - unpaid_charge_credit_minor
        - customer_service_offset_minor
        - exchange_credit_minor
        + approved_reimbursements_minor
    )
    if due < 0:
        raise ValueError("refund offsets exceed the sale credit")
    return due


def calculate_refund_contribution_change(
    *,
    sale_credit_minor: int,
    earned_customer_fee_minor: int,
    recovered_inventory_value_minor: int,
    new_costs_minor: int,
) -> int:
    components = locals()
    for name, amount in components.items():
        _validate_minor_amount(amount, name)
    return (
        -sale_credit_minor
        + earned_customer_fee_minor
        + recovered_inventory_value_minor
        - new_costs_minor
    )


def total_product_issue_cost_minor(costs: list[int | None]) -> int | None:
    """Sum recorded shipment issue costs, preserving any unknown line cost."""
    if not costs:
        raise ValueError("at least one product issue cost is required")
    for cost in costs:
        if cost is not None:
            _validate_minor_amount(cost, "product issue cost")
    if any(cost is None for cost in costs):
        return None
    return sum(cost for cost in costs if cost is not None)


def calculate_contribution(
    *,
    revenue_minor: int,
    product_cost_minor: int | None,
    courier_cost_minor: int | None,
    ad_cost_minor: int | None,
    variable_cost_minor: int | None,
    compensation_minor: int | None,
) -> ContributionResult:
    """Calculate EQ-15 without presenting missing cost data as final profit."""
    _validate_minor_amount(revenue_minor, "revenue_minor")
    components = (
        ("PRODUCT_COST", product_cost_minor, -1),
        ("COURIER_COST", courier_cost_minor, -1),
        ("AD_SPEND", ad_cost_minor, -1),
        ("VARIABLE_COST", variable_cost_minor, -1),
        ("COMPENSATION", compensation_minor, 1),
    )

    missing: list[str] = []
    subtotal = revenue_minor
    for name, amount, sign in components:
        if amount is None:
            missing.append(name)
            continue
        _validate_minor_amount(amount, name.lower())
        subtotal += sign * amount

    complete = not missing
    return ContributionResult(
        contribution_status="COMPLETE" if complete else "INCOMPLETE",
        missing_inputs=tuple(missing),
        contribution_minor=subtotal if complete else None,
        provisional_contribution_minor=subtotal,
    )


async def record_contribution_snapshot(
    session: AsyncSession,
    *,
    order_id: uuid.UUID,
    source_revision: str,
    revenue_minor: int,
    product_cost_minor: int | None,
    courier_cost_minor: int | None,
    ad_cost_minor: int | None,
    variable_cost_minor: int | None,
    compensation_minor: int | None = 0,
) -> ReportSnapshot:
    """Append a versioned contribution result without inventing missing costs."""
    if await session.get(Order, order_id) is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Order was not found.", 404)
    result = calculate_contribution(
        revenue_minor=revenue_minor,
        product_cost_minor=product_cost_minor,
        courier_cost_minor=courier_cost_minor,
        ad_cost_minor=ad_cost_minor,
        variable_cost_minor=variable_cost_minor,
        compensation_minor=compensation_minor,
    )
    revision = f"{source_revision}:order:{order_id}"
    existing = await session.scalar(
        select(ReportSnapshot).where(
            ReportSnapshot.report_type == "ORDER_CONTRIBUTION",
            ReportSnapshot.source_revision == revision,
        )
    )
    if existing is not None:
        return existing
    latest = int(
        await session.scalar(
            select(func.coalesce(func.max(ReportSnapshot.report_version), 0)).where(
                ReportSnapshot.report_type == "ORDER_CONTRIBUTION",
                ReportSnapshot.parameters["order_id"].astext == str(order_id),
            )
        )
        or 0
    )
    snapshot = ReportSnapshot(
        report_type="ORDER_CONTRIBUTION",
        parameters={"order_id": str(order_id)},
        source_revision=revision,
        freshness_at=utcnow(),
        is_complete=result.contribution_status == "COMPLETE",
        result=result.as_dict(),
        report_version=latest + 1,
    )
    session.add(snapshot)
    await session.flush()
    return snapshot


async def allocate_ad_spend(
    session: AsyncSession,
    *,
    ad_spend_id: uuid.UUID,
    allocations: list[dict],
    method: str,
) -> dict:
    """Allocate one real spend pool without creating or duplicating expense."""
    spend = await session.scalar(select(AdSpend).where(AdSpend.id == ad_spend_id).with_for_update())
    if spend is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Advertising spend was not found.", 404)
    existing_total = int(
        await session.scalar(
            select(func.coalesce(func.sum(CostAllocation.amount_minor), 0)).where(
                CostAllocation.ad_spend_id == spend.id
            )
        )
        or 0
    )
    requested = sum(int(item["amount_minor"]) for item in allocations)
    if requested < 0 or existing_total + requested > spend.amount_minor:
        raise AppError("COST_ALLOCATION_EXCEEDED", "Cost allocation exceeds the source pool.", 409)
    for item in allocations:
        amount = int(item["amount_minor"])
        if amount <= 0 or not (item.get("order_id") or item.get("order_line_id")):
            raise AppError(ErrorCode.VALIDATION_ERROR, "Cost allocation is invalid.", 422)
        session.add(
            CostAllocation(
                ad_spend_id=spend.id,
                order_id=item.get("order_id"),
                order_line_id=item.get("order_line_id"),
                amount_minor=amount,
                method=method,
                allocation_version=1,
            )
        )
    await session.flush()
    allocated = existing_total + requested
    return {
        "source_amount_minor": spend.amount_minor,
        "allocated_minor": allocated,
        "unallocated_minor": spend.amount_minor - allocated,
        "currency": spend.currency,
    }


async def allocate_cost_source(
    session: AsyncSession,
    *,
    source_type: str,
    source_id: uuid.UUID,
    expected_version: int,
    allocations: list[dict],
    method: str,
) -> dict:
    """Versioned allocation for an evidenced expense or ad-spend pool."""
    if source_type == "AD_SPEND":
        source = await session.scalar(
            select(AdSpend).where(AdSpend.id == source_id).with_for_update()
        )
        source_filter = CostAllocation.ad_spend_id == source_id
        source_values = {"ad_spend_id": source_id}
    elif source_type == "EXPENSE":
        source = await session.scalar(
            select(Expense).where(Expense.id == source_id).with_for_update()
        )
        source_filter = CostAllocation.expense_id == source_id
        source_values = {"expense_id": source_id}
    else:
        raise AppError(ErrorCode.VALIDATION_ERROR, "Cost source type is invalid.", 422)
    if source is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Cost source was not found.", 404)
    if source.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The cost source has changed.",
            409,
            current_version=source.version,
        )
    existing_total = int(
        await session.scalar(
            select(func.coalesce(func.sum(CostAllocation.amount_minor), 0)).where(source_filter)
        )
        or 0
    )
    requested = sum(int(item["amount_minor"]) for item in allocations)
    if requested <= 0 or existing_total + requested > source.amount_minor:
        raise AppError("COST_ALLOCATION_EXCEEDED", "Cost allocation exceeds the source pool.", 409)
    next_version = (
        int(
            await session.scalar(
                select(func.coalesce(func.max(CostAllocation.allocation_version), 0)).where(
                    source_filter
                )
            )
            or 0
        )
        + 1
    )
    for item in allocations:
        if not (item.get("order_id") or item.get("order_line_id")):
            raise AppError(ErrorCode.VALIDATION_ERROR, "Cost allocation target is required.", 422)
        session.add(
            CostAllocation(
                **source_values,
                order_id=item.get("order_id"),
                order_line_id=item.get("order_line_id"),
                amount_minor=int(item["amount_minor"]),
                method=method,
                allocation_version=next_version,
            )
        )
    await session.flush()
    allocated = existing_total + requested
    return {
        "source_type": source_type,
        "source_id": str(source.id),
        "source_amount_minor": source.amount_minor,
        "allocated_minor": allocated,
        "unallocated_minor": source.amount_minor - allocated,
        "currency": source.currency,
        "allocation_version": next_version,
    }


def validate_journal_lines(lines: list[JournalLineDraft]) -> str:
    if not lines:
        raise ValueError("journal requires at least one line")
    currencies = {line.currency.upper() for line in lines}
    if len(currencies) != 1:
        raise ValueError("journal lines must use one currency")
    for line in lines:
        values = (line.debit_minor, line.credit_minor)
        if any(isinstance(value, bool) or not isinstance(value, int) for value in values):
            raise TypeError("journal amounts must be integer minor units")
        if (line.debit_minor > 0) == (line.credit_minor > 0):
            raise ValueError("each journal line must have exactly one positive side")
    if sum(line.debit_minor for line in lines) != sum(line.credit_minor for line in lines):
        raise ValueError("journal is not balanced")
    return next(iter(currencies))


async def post_journal(
    session: AsyncSession,
    *,
    business_event_key: str,
    lines: list[JournalLineDraft],
    effective_at: datetime | None = None,
    description: str | None = None,
) -> JournalEntry:
    return await _post_journal(
        session,
        business_event_key=business_event_key,
        lines=lines,
        effective_at=effective_at,
        description=description,
    )


async def reverse_journal(
    session: AsyncSession,
    *,
    entry_id: uuid.UUID,
    business_event_key: str,
    effective_at: datetime | None = None,
    description: str | None = None,
) -> JournalEntry:
    """Post an immutable counter-entry; the original posted entry is untouched."""
    original = await session.scalar(
        select(JournalEntry).where(JournalEntry.id == entry_id).with_for_update()
    )
    if original is None or original.state != "POSTED":
        raise ValueError("only a posted journal entry can be reversed")
    if original.reversal_of_entry_id is not None:
        raise ValueError("a reversal entry cannot itself be reversed")

    existing_reversal = await session.scalar(
        select(JournalEntry.id).where(JournalEntry.reversal_of_entry_id == entry_id)
    )
    if existing_reversal is not None:
        raise ValueError("journal entry already has a reversal")

    original_lines = list(
        (
            await session.scalars(
                select(JournalLine)
                .where(JournalLine.journal_entry_id == entry_id)
                .order_by(JournalLine.id)
            )
        ).all()
    )
    if not original_lines:
        raise ValueError("posted journal entry has no lines")

    reversal_lines = [
        JournalLineDraft(
            account_id=line.account_id,
            debit_minor=line.credit_minor,
            credit_minor=line.debit_minor,
            currency=line.currency,
            order_id=line.order_id,
            order_line_id=line.order_line_id,
            shipment_id=line.shipment_id,
            return_case_id=line.return_case_id,
        )
        for line in original_lines
    ]
    return await _post_journal(
        session,
        business_event_key=business_event_key,
        lines=reversal_lines,
        effective_at=effective_at or utcnow(),
        description=description or f"Reversal of {original.business_event_key}",
        reversal_of_entry_id=original.id,
        source_type=original.source_type,
        source_id=original.source_id,
        require_active_accounts=False,
    )


async def _post_journal(
    session: AsyncSession,
    *,
    business_event_key: str,
    lines: list[JournalLineDraft],
    effective_at: datetime | None,
    description: str | None,
    reversal_of_entry_id: uuid.UUID | None = None,
    source_type: str | None = None,
    source_id: uuid.UUID | None = None,
    require_active_accounts: bool = True,
) -> JournalEntry:
    currency = validate_journal_lines(lines)
    posting_time = effective_at or utcnow()
    await require_open_accounting_period(session, effective_at=posting_time)
    account_ids = {line.account_id for line in lines}

    account_conditions = [
        Account.id.in_(account_ids),
        Account.currency == currency,
    ]
    if require_active_accounts:
        account_conditions.append(Account.state == "ACTIVE")
    accounts = list((await session.scalars(select(Account).where(*account_conditions))).all())
    if {account.id for account in accounts} != account_ids:
        raise ValueError("journal references a missing, inactive, or wrong-currency account")

    entry = JournalEntry(
        business_event_key=business_event_key,
        effective_at=posting_time,
        posted_at=None,
        state="DRAFT",
        reversal_of_entry_id=reversal_of_entry_id,
        source_type=source_type,
        source_id=source_id,
        description=description,
    )
    entry.lines = [
        JournalLine(
            account_id=line.account_id,
            debit_minor=line.debit_minor,
            credit_minor=line.credit_minor,
            currency=currency,
            order_id=line.order_id,
            order_line_id=line.order_line_id,
            shipment_id=line.shipment_id,
            return_case_id=line.return_case_id,
        )
        for line in lines
    ]

    session.add(entry)
    await session.flush()

    # The database trigger validates balance before allowing this transition.
    entry.state = "POSTED"
    entry.posted_at = utcnow()
    await session.flush()
    return entry


async def record_expense(
    session: AsyncSession,
    draft: ExpenseDraft,
) -> Expense:
    """Validate and persist an expense using only the existing expense fields."""
    if not draft.category.strip():
        raise ValueError("expense category is required")
    _validate_minor_amount(draft.amount_minor, "amount_minor")
    _validate_minor_amount(draft.tax_minor, "tax_minor")
    if draft.tax_recoverable_minor is not None:
        _validate_minor_amount(
            draft.tax_recoverable_minor,
            "tax_recoverable_minor",
        )
        if draft.tax_recoverable_minor > draft.tax_minor:
            raise ValueError("recoverable tax cannot exceed recorded tax")
    currency = draft.currency.upper()
    if len(currency) != 3 or not currency.isascii() or not currency.isalpha():
        raise ValueError("expense currency must be a three-letter code")
    if draft.source_ref is not None and not draft.source_type:
        raise ValueError("source_type is required when source_ref is provided")
    if draft.actual_state not in {"ACTUAL", "ESTIMATED"}:
        raise ValueError("expense state must be ACTUAL or ESTIMATED")
    for name, value in (
        ("effective_at", draft.effective_at),
        ("period_start", draft.period_start),
        ("period_end", draft.period_end),
    ):
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError(f"{name} must be timezone-aware")
    if (
        draft.period_start is not None
        and draft.period_end is not None
        and draft.period_end <= draft.period_start
    ):
        raise ValueError("expense period_end must be after period_start")

    await require_open_accounting_period(session, effective_at=draft.effective_at)

    expense = Expense(
        category=draft.category.strip(),
        source_type=draft.source_type,
        source_ref=draft.source_ref,
        amount_minor=draft.amount_minor,
        tax_minor=draft.tax_minor,
        tax_recoverable_minor=draft.tax_recoverable_minor,
        currency=currency,
        period_start=draft.period_start,
        period_end=draft.period_end,
        effective_at=draft.effective_at,
        actual_state=draft.actual_state,
    )
    session.add(expense)
    await session.flush()
    return expense


async def require_open_accounting_period(
    session: AsyncSession,
    *,
    effective_at: datetime,
) -> FinancialPeriod:
    """Return the period that accepts postings at this effective timestamp."""
    if effective_at.tzinfo is None or effective_at.utcoffset() is None:
        raise ValueError("effective_at must be timezone-aware")
    period = await session.scalar(
        select(FinancialPeriod)
        .where(
            FinancialPeriod.period_start <= effective_at,
            FinancialPeriod.period_end > effective_at,
        )
        .with_for_update()
    )
    if period is None:
        raise ValueError("no accounting period covers the effective timestamp")
    if period.state not in {"OPEN", "REOPENED"}:
        raise ValueError("accounting period is not open for postings")
    return period


# Day 3 courier settlement primitives intentionally record only supplied,
# evidenced amounts. They never derive cash collection from shipment state.
async def record_cod_collection(
    session: AsyncSession,
    *,
    shipment_id,
    courier_account_id,
    amount_minor: int,
    currency: str,
    collected_at: datetime,
    provider_ref: str | None,
    evidence_ref: str | None,
):
    from app.models.finance import CodCollection

    if amount_minor <= 0 or not (provider_ref or evidence_ref):
        raise ValueError("COD collection requires a positive evidenced amount")
    shipment = await session.get(Shipment, shipment_id)
    if shipment is None or shipment.courier_account_id != courier_account_id:
        raise AppError(ErrorCode.VALIDATION_ERROR, "COD shipment/account is invalid.", 422)
    existing = await session.scalar(
        select(CodCollection).where(
            CodCollection.courier_account_id == courier_account_id,
            CodCollection.provider_ref == provider_ref,
        )
    )
    if existing:
        if (
            existing.shipment_id != shipment_id
            or existing.amount_minor != amount_minor
            or existing.currency != currency.upper()
        ):
            raise AppError("DUPLICATE_EVIDENCE_CONFLICT", "COD evidence conflicts.", 409)
        return existing
    row = CodCollection(
        shipment_id=shipment_id,
        courier_account_id=courier_account_id,
        amount_minor=amount_minor,
        currency=currency.upper(),
        collected_at=collected_at,
        provider_ref=provider_ref,
        evidence_ref=evidence_ref,
    )
    session.add(row)
    await session.flush()
    if shipment:
        order = await session.get(Order, shipment.order_id, with_for_update=True)
        collected = int(
            await session.scalar(
                select(func.coalesce(func.sum(CodCollection.amount_minor), 0))
                .join(Shipment, Shipment.id == CodCollection.shipment_id)
                .where(Shipment.order_id == order.id)
            )
            or 0
        )
        order.collection_state = (
            "PAID"
            if collected == order.grand_total_minor
            else "OVERPAID"
            if collected > order.grand_total_minor
            else "PARTIALLY_PAID"
        )
        from app.services.documents import issue_collection_confirmation

        await issue_collection_confirmation(
            session,
            order=order,
            source_type="COD_COLLECTION",
            source_id=row.id,
            amount_minor=row.amount_minor,
            evidence_ref=row.provider_ref or row.evidence_ref,
        )
    enqueue_event(
        session,
        EventEnvelope(
            event_type="finance.cod_collection_recorded",
            aggregate_type="cod_collection",
            aggregate_id=row.id,
            payload={"shipment_id": str(shipment_id), "amount_minor": amount_minor},
        ),
    )
    return row


async def record_courier_charge(
    session: AsyncSession,
    *,
    courier_account_id,
    shipment_id,
    fee_type: str,
    amount_minor: int,
    tax_minor: int,
    currency: str,
    estimate_or_actual: str,
    source_ref: str | None,
    effective_at: datetime,
):
    from app.models.finance import CourierCharge

    if amount_minor < 0 or tax_minor < 0:
        raise ValueError("courier charge amounts cannot be negative")
    if estimate_or_actual not in {"ESTIMATE", "ACTUAL"}:
        raise ValueError("courier charge must be ESTIMATE or ACTUAL")
    if estimate_or_actual == "ACTUAL" and not source_ref:
        raise ValueError("actual courier charge requires a source reference")
    existing = await session.scalar(
        select(CourierCharge).where(
            CourierCharge.courier_account_id == courier_account_id,
            CourierCharge.source_ref == source_ref,
            CourierCharge.estimate_or_actual == "ACTUAL",
        )
    )
    if existing:
        if (
            existing.shipment_id != shipment_id
            or existing.amount_minor != amount_minor
            or existing.fee_type != fee_type
        ):
            raise AppError("DUPLICATE_EVIDENCE_CONFLICT", "Courier charge evidence conflicts.", 409)
        return existing
    row = CourierCharge(
        courier_account_id=courier_account_id,
        shipment_id=shipment_id,
        fee_type=fee_type,
        amount_minor=amount_minor,
        tax_minor=tax_minor,
        currency=currency.upper(),
        estimate_or_actual=estimate_or_actual,
        source_ref=source_ref,
        effective_at=effective_at,
    )
    session.add(row)
    await session.flush()
    enqueue_event(
        session,
        EventEnvelope(
            event_type="finance.courier_charge_recorded",
            aggregate_type="courier_charge",
            aggregate_id=row.id,
            aggregate_version=row.version,
            payload={"shipment_id": str(shipment_id) if shipment_id else None},
        ),
    )
    return row


async def lock_refund_capacity(session: AsyncSession, *, obligation_id, requested_minor: int):
    from sqlalchemy import func

    from app.models.finance import RefundObligation, RefundPayment

    if requested_minor <= 0:
        raise ValueError("refund amount must be positive")
    obligation = await session.scalar(
        select(RefundObligation).where(RefundObligation.id == obligation_id).with_for_update()
    )
    if obligation is None:
        raise ValueError("refund obligation was not found")
    reserved = await session.scalar(
        select(func.coalesce(func.sum(RefundPayment.amount_minor), 0)).where(
            RefundPayment.refund_obligation_id == obligation.id,
            RefundPayment.state.in_(["PENDING", "PROCESSING", "UNKNOWN_OUTCOME", "SUCCEEDED"]),
        )
    )
    if int(reserved or 0) + requested_minor > obligation.approved_minor:
        raise ValueError("refund execution would exceed approved capacity")
    return obligation


async def import_settlement_statement(
    session: AsyncSession,
    *,
    courier_account_id,
    statement_hash: str,
    statement_ref: str | None,
    period_start: datetime,
    period_end: datetime,
    lines: list[SettlementLineDraft],
    import_metadata: dict | None = None,
):
    from app.models.finance import SettlementBatch, SettlementLine

    if not statement_hash or period_end <= period_start or not lines:
        raise ValueError("settlement statement identity, period and lines are required")
    existing = await session.scalar(
        select(SettlementBatch).where(
            SettlementBatch.courier_account_id == courier_account_id,
            SettlementBatch.statement_hash == statement_hash,
        )
    )
    if existing is not None:
        return existing
    batch = SettlementBatch(
        courier_account_id=courier_account_id,
        statement_ref=statement_ref,
        statement_hash=statement_hash,
        period_start=period_start,
        period_end=period_end,
        state="IMPORTED",
        import_metadata=import_metadata,
    )
    session.add(batch)
    await session.flush()
    identities: set[tuple[str, str | None]] = set()
    for line in lines:
        identity = (line.component_type, line.component_ref)
        if identity in identities or line.signed_amount_minor == 0:
            raise ValueError("settlement lines require unique non-zero component identities")
        identities.add(identity)
        session.add(
            SettlementLine(
                settlement_batch_id=batch.id,
                component_type=line.component_type,
                component_ref=line.component_ref,
                signed_amount_minor=line.signed_amount_minor,
                currency=line.currency.upper(),
                match_state="UNMATCHED",
            )
        )
    await session.flush()
    enqueue_event(
        session,
        EventEnvelope(
            event_type="settlement.imported",
            aggregate_type="settlement_batch",
            aggregate_id=batch.id,
            aggregate_version=batch.version,
            payload={"statement_hash": statement_hash},
        ),
    )
    return batch


async def record_remittance(
    session: AsyncSession,
    *,
    courier_account_id,
    amount_minor: int,
    currency: str,
    received_at: datetime,
    state: str,
    bank_ref: str | None,
    external_ref: str | None,
):
    from app.models.finance import Remittance

    if amount_minor <= 0 or state not in {"EXPECTED", "CONFIRMED", "DISPUTED"}:
        raise ValueError("remittance amount or state is invalid")
    if state == "CONFIRMED" and not (bank_ref or external_ref):
        raise ValueError("confirmed remittance requires external evidence")
    existing = await session.scalar(
        select(Remittance).where(
            Remittance.courier_account_id == courier_account_id,
            or_(
                Remittance.external_ref == external_ref if external_ref is not None else False,
                Remittance.bank_ref == bank_ref if bank_ref is not None else False,
            ),
        )
    )
    if existing:
        if existing.amount_minor != amount_minor or existing.currency != currency.upper():
            raise AppError("DUPLICATE_EVIDENCE_CONFLICT", "Remittance evidence conflicts.", 409)
        return existing
    row = Remittance(
        courier_account_id=courier_account_id,
        amount_minor=amount_minor,
        currency=currency.upper(),
        bank_ref=bank_ref,
        external_ref=external_ref,
        received_at=received_at,
        state=state,
    )
    session.add(row)
    await session.flush()
    enqueue_event(
        session,
        EventEnvelope(
            event_type="finance.remittance_recorded",
            aggregate_type="remittance",
            aggregate_id=row.id,
            aggregate_version=row.version,
            payload={"amount_minor": amount_minor},
        ),
    )
    return row


def settlement_discrepancy_identity(
    *, courier_account_id, statement_hash: str, component_type: str, component_ref: str | None
) -> str:
    """Stable review identity; it never infers a missing money amount."""
    return ":".join(
        [str(courier_account_id), statement_hash, component_type, component_ref or "<none>"]
    )


async def create_refund_preview(
    session: AsyncSession,
    *,
    return_case_id,
    components: dict,
    currency: str,
    business_key: str,
    expires_at: datetime | None,
) -> RefundPreview:
    case = await session.scalar(
        select(ReturnCase).where(ReturnCase.id == return_case_id).with_for_update()
    )
    if case is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Return case was not found.", 404)
    if case.status not in {"INSPECTED", "RESOLUTION_PENDING", "RESOLVED"}:
        raise AppError("RETURN_STATE_CONFLICT", "The return is not ready for refunding.", 409)
    items = list(
        (
            await session.scalars(
                select(ReturnItem)
                .where(ReturnItem.return_case_id == case.id)
                .order_by(ReturnItem.order_line_id)
                .with_for_update()
            )
        ).all()
    )
    lines = {
        row.id: row
        for row in (
            await session.scalars(
                select(OrderLine).where(OrderLine.order_id == case.order_id).with_for_update()
            )
        ).all()
    }
    eligible_sale = sum(
        (lines[item.order_line_id].net_amount_minor * item.approved_qty)
        // lines[item.order_line_id].quantity
        for item in items
    )
    eligible_tax = sum(
        (lines[item.order_line_id].tax_minor * item.approved_qty)
        // lines[item.order_line_id].quantity
        for item in items
    )
    order = await session.get(Order, case.order_id)
    previously_credited_net = int(
        await session.scalar(
            select(func.coalesce(func.sum(CreditLine.net_amount_minor), 0))
            .join(CreditNote, CreditNote.id == CreditLine.credit_note_id)
            .where(CreditNote.order_id == case.order_id, CreditNote.state == "APPROVED")
        )
        or 0
    )
    previously_credited_tax = int(
        await session.scalar(
            select(func.coalesce(func.sum(CreditLine.tax_amount_minor), 0))
            .join(CreditNote, CreditNote.id == CreditLine.credit_note_id)
            .where(CreditNote.order_id == case.order_id, CreditNote.state == "APPROVED")
        )
        or 0
    )
    remaining_sale_cap = max(0, eligible_sale - previously_credited_net)
    remaining_tax_cap = max(0, eligible_tax - previously_credited_tax)
    delivery_cap = order.delivery_total_minor
    sale_credit = int(components["sale_credit_minor"])
    delivery_credit = int(components["refundable_delivery_minor"])
    tax_credit = int(components["tax_credit_minor"])
    deduction = int(components["permitted_deduction_minor"])
    sale_total = sale_credit + delivery_credit + tax_credit
    if (
        sale_credit > remaining_sale_cap
        or tax_credit > remaining_tax_cap
        or delivery_credit > delivery_cap
        or deduction > sale_total
    ):
        raise AppError(
            "REFUND_CAP_EXCEEDED",
            "The sale credit exceeds the remaining eligible charges.",
            409,
        )
    sale_due = calculate_refund_due(
        sale_credit_minor=sale_total,
        unpaid_charge_credit_minor=int(components["unpaid_charge_credit_minor"]),
        customer_service_offset_minor=deduction,
        exchange_credit_minor=int(components["exchange_credit_minor"]),
    )
    reimbursement = int(components["transport_reimbursement_minor"])
    goodwill = int(components["goodwill_minor"])
    calculation = {
        **components,
        "eligible_sale_cap_minor": remaining_sale_cap,
        "eligible_tax_cap_minor": remaining_tax_cap,
        "eligible_delivery_cap_minor": delivery_cap,
        "sale_refund_due_minor": sale_due,
        "reimbursement_due_minor": reimbursement,
        "goodwill_due_minor": goodwill,
    }
    preview = RefundPreview(
        customer_id=case.customer_id,
        order_id=case.order_id,
        return_case_id=case.id,
        calculation=calculation,
        total_minor=sale_due + reimbursement + goodwill,
        currency=currency.upper(),
        business_key=business_key,
        expires_at=expires_at,
    )
    session.add(preview)
    await session.flush()
    enqueue_event(
        session,
        EventEnvelope(
            event_type="refund.preview_created",
            aggregate_type="refund_preview",
            aggregate_id=preview.id,
            payload={"return_case_id": str(case.id)},
        ),
    )
    return preview


async def create_refund_obligation(
    session: AsyncSession,
    *,
    preview_id,
    component: str,
    amount_minor: int,
    due_at: datetime | None,
) -> RefundObligation:
    preview = await session.scalar(
        select(RefundPreview).where(RefundPreview.id == preview_id).with_for_update()
    )
    if preview is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Refund preview was not found.", 404)
    if preview.expires_at and preview.expires_at <= utcnow():
        raise AppError("REFUND_PREVIEW_EXPIRED", "The refund preview has expired.", 409)
    component_keys = {
        "SALE_REFUND": "sale_refund_due_minor",
        "TRANSPORT_REIMBURSEMENT": "reimbursement_due_minor",
        "GOODWILL": "goodwill_due_minor",
    }
    limit = int(preview.calculation.get(component_keys[component], 0))
    existing = int(
        await session.scalar(
            select(func.coalesce(func.sum(RefundObligation.approved_minor), 0)).where(
                RefundObligation.refund_preview_id == preview.id,
                RefundObligation.source_type == component,
                RefundObligation.state != "CANCELLED",
            )
        )
        or 0
    )
    if amount_minor <= 0 or existing or amount_minor != limit:
        raise AppError("REFUND_CAP_EXCEEDED", "The obligation exceeds the frozen preview.", 409)
    obligation = RefundObligation(
        customer_id=preview.customer_id,
        return_case_id=preview.return_case_id,
        refund_preview_id=preview.id,
        source_type=component,
        due_at=due_at,
        approved_minor=amount_minor,
        currency=preview.currency,
        state="APPROVAL_REQUIRED",
    )
    session.add(obligation)
    await session.flush()
    enqueue_event(
        session,
        EventEnvelope(
            event_type="refund.obligation_created",
            aggregate_type="refund_obligation",
            aggregate_id=obligation.id,
            aggregate_version=obligation.version,
            payload={"source_type": component, "amount_minor": amount_minor},
        ),
    )
    return obligation


async def refund_payload(session: AsyncSession, obligation: RefundObligation) -> dict:
    reserved = int(
        await session.scalar(
            select(func.coalesce(func.sum(RefundPayment.amount_minor), 0)).where(
                RefundPayment.refund_obligation_id == obligation.id,
                RefundPayment.state.in_(["PENDING", "PROCESSING", "UNKNOWN_OUTCOME", "SUCCEEDED"]),
            )
        )
        or 0
    )
    return {
        "id": obligation.id,
        "customer_id": obligation.customer_id,
        "return_case_id": obligation.return_case_id,
        "source_type": obligation.source_type,
        "approved_minor": obligation.approved_minor,
        "reserved_minor": reserved,
        "currency": obligation.currency,
        "state": obligation.state,
        "due_at": obligation.due_at,
        "version": obligation.version,
    }


async def approve_refund(
    session: AsyncSession,
    *,
    obligation_id,
    expected_version: int,
    actor_user_id,
    reason: str,
) -> RefundObligation:
    obligation = await session.scalar(
        select(RefundObligation).where(RefundObligation.id == obligation_id).with_for_update()
    )
    if obligation is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Refund obligation was not found.", 404)
    if obligation.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The refund has changed.",
            409,
            current_version=obligation.version,
        )
    if obligation.state != "APPROVAL_REQUIRED":
        raise AppError("REFUND_STATE_CONFLICT", "The refund cannot be approved.", 409)
    if obligation.source_type == "SALE_REFUND" and obligation.source_credit_note_id is None:
        preview = await session.get(RefundPreview, obligation.refund_preview_id)
        case = await session.scalar(
            select(ReturnCase).where(ReturnCase.id == obligation.return_case_id).with_for_update()
        )
        calculation = preview.calculation
        sale_credit = int(calculation["sale_credit_minor"])
        delivery_credit = int(calculation["refundable_delivery_minor"])
        tax_credit = int(calculation["tax_credit_minor"])
        note = CreditNote(
            order_id=case.order_id,
            return_case_id=case.id,
            net_total_minor=sale_credit + delivery_credit,
            tax_total_minor=tax_credit,
            gross_total_minor=sale_credit + delivery_credit + tax_credit,
            currency=obligation.currency,
            legal_basis=case.decision_basis,
            approver_user_id=actor_user_id,
            approved_at=utcnow(),
            state="APPROVED",
        )
        session.add(note)
        await session.flush()
        items = list(
            (
                await session.scalars(
                    select(ReturnItem)
                    .where(ReturnItem.return_case_id == case.id)
                    .order_by(ReturnItem.order_line_id)
                    .with_for_update()
                )
            ).all()
        )
        lines = {
            row.id: row
            for row in (
                await session.scalars(select(OrderLine).where(OrderLine.order_id == case.order_id))
            ).all()
        }
        weights = [
            (str(item.id), lines[item.order_line_id].net_amount_minor * item.approved_qty)
            for item in items
        ]
        net_allocations = allocate_largest_remainder(sale_credit, weights) if sale_credit else {}
        tax_weights = [
            (str(item.id), max(1, lines[item.order_line_id].tax_minor * item.approved_qty))
            for item in items
        ]
        tax_allocations = allocate_largest_remainder(tax_credit, tax_weights) if tax_credit else {}
        for item in items:
            net = net_allocations.get(str(item.id), 0)
            tax = tax_allocations.get(str(item.id), 0)
            session.add(
                CreditLine(
                    credit_note_id=note.id,
                    order_line_id=item.order_line_id,
                    quantity=item.approved_qty,
                    net_amount_minor=net,
                    tax_amount_minor=tax,
                    gross_amount_minor=net + tax,
                )
            )
            item.credited_qty = item.approved_qty
        if delivery_credit:
            session.add(
                CreditLine(
                    credit_note_id=note.id,
                    charge_ref="DELIVERY",
                    quantity=0,
                    net_amount_minor=delivery_credit,
                    tax_amount_minor=0,
                    gross_amount_minor=delivery_credit,
                )
            )
        obligation.source_credit_note_id = note.id
    obligation.state = "APPROVED"
    record_audit_event(
        session,
        actor_type="USER",
        actor_user_id=actor_user_id,
        action="refund.approve",
        object_type="refund_obligation",
        object_id=obligation.id,
        after_diff={"state": "APPROVED", "amount_minor": obligation.approved_minor},
        reason=reason,
    )
    enqueue_event(
        session,
        EventEnvelope(
            event_type="refund.approved",
            aggregate_type="refund_obligation",
            aggregate_id=obligation.id,
            aggregate_version=obligation.version,
            payload={"amount_minor": obligation.approved_minor},
        ),
    )
    await session.flush()
    return obligation


async def execute_refund(
    session: AsyncSession,
    *,
    obligation_id,
    expected_version: int,
    method: str,
    amount_minor: int,
    verified_destination_ref: str | None,
    operation_identity: str,
    actor_user_id,
    reason: str,
) -> tuple[RefundObligation, RefundPayment]:
    try:
        obligation = await lock_refund_capacity(
            session, obligation_id=obligation_id, requested_minor=amount_minor
        )
    except ValueError as exc:
        raise AppError("REFUND_CAP_EXCEEDED", str(exc), 409) from exc
    if obligation.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The refund has changed.",
            409,
            current_version=obligation.version,
        )
    if obligation.state not in {"APPROVED", "PROCESSING", "FAILED"}:
        raise AppError("REFUND_STATE_CONFLICT", "The refund cannot be executed.", 409)
    payment = RefundPayment(
        refund_obligation_id=obligation.id,
        method=method,
        encrypted_destination_ref=(
            seal_secret(settings.session_secret.get_secret_value(), verified_destination_ref)
            if verified_destination_ref
            else None
        ),
        amount_minor=amount_minor,
        currency=obligation.currency,
        state="PROCESSING",
        operation_identity=operation_identity,
        submitted_at=utcnow(),
    )
    session.add(payment)
    obligation.state = "PROCESSING"
    record_audit_event(
        session,
        actor_type="USER",
        actor_user_id=actor_user_id,
        action="refund.execute",
        object_type="refund_obligation",
        object_id=obligation.id,
        after_diff={"method": method, "amount_minor": amount_minor},
        reason=reason,
    )
    enqueue_event(
        session,
        EventEnvelope(
            event_type="refund.execution_requested",
            aggregate_type="refund_obligation",
            aggregate_id=obligation.id,
            aggregate_version=obligation.version,
            payload={"payment_id": str(payment.id), "method": method},
        ),
    )
    await session.flush()
    return obligation, payment


async def record_refund_outcome(
    session: AsyncSession,
    *,
    obligation_id,
    expected_version: int,
    outcome: str,
    external_ref: str | None,
    evidence_ref: str | None,
    completed_at: datetime | None,
    actor_user_id,
) -> RefundObligation:
    obligation = await session.scalar(
        select(RefundObligation).where(RefundObligation.id == obligation_id).with_for_update()
    )
    if obligation is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Refund obligation was not found.", 404)
    if obligation.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The refund has changed.",
            409,
            current_version=obligation.version,
        )
    payment = await session.scalar(
        select(RefundPayment)
        .where(
            RefundPayment.refund_obligation_id == obligation.id,
            RefundPayment.state.in_(["PROCESSING", "UNKNOWN_OUTCOME"]),
        )
        .order_by(RefundPayment.created_at.desc())
        .with_for_update()
    )
    if payment is None:
        raise AppError("REFUND_STATE_CONFLICT", "No processing refund operation exists.", 409)
    payment.state = outcome
    payment.provider_ref = external_ref
    payment.evidence_ref = evidence_ref
    payment.completed_at = completed_at or (utcnow() if outcome != "UNKNOWN_OUTCOME" else None)
    if outcome == "SUCCEEDED":
        succeeded_before = int(
            await session.scalar(
                select(func.coalesce(func.sum(RefundPayment.amount_minor), 0)).where(
                    RefundPayment.refund_obligation_id == obligation.id,
                    RefundPayment.id != payment.id,
                    RefundPayment.state == "SUCCEEDED",
                )
            )
            or 0
        )
        obligation.state = (
            "SUCCEEDED"
            if succeeded_before + payment.amount_minor == obligation.approved_minor
            else "APPROVED"
        )
    else:
        obligation.state = outcome
    if outcome == "SUCCEEDED" and payment.method == "STORE_CREDIT":
        session.add(
            StoreCreditEntry(
                occurred_at=payment.completed_at or utcnow(),
                customer_id=obligation.customer_id,
                source_type="REFUND_OBLIGATION",
                source_id=obligation.id,
                business_key=f"refund:{payment.id}:store-credit",
                signed_amount_minor=payment.amount_minor,
                currency=payment.currency,
            )
        )
    if outcome == "SUCCEEDED" and obligation.source_type == "SALE_REFUND":
        from app.services import rewards_risk

        preview = await session.get(RefundPreview, obligation.refund_preview_id)
        await rewards_risk.reverse_rewards_for_credit(
            session,
            customer_id=obligation.customer_id,
            order_id=preview.order_id,
            return_case_id=obligation.return_case_id,
            credited_minor=int(preview.calculation.get("sale_credit_minor", 0)),
        )
        case = await session.get(ReturnCase, obligation.return_case_id)
        merchant_fault = case.reason.upper() in {
            "DEFECTIVE",
            "DAMAGED",
            "WRONG_ITEM",
            "NONCONFORMING",
            "COURIER_FAULT",
        }
        ordered_qty = int(
            await session.scalar(
                select(func.coalesce(func.sum(OrderLine.quantity), 0)).where(
                    OrderLine.order_id == preview.order_id
                )
            )
            or 0
        )
        credited_qty = int(
            await session.scalar(
                select(func.coalesce(func.sum(ReturnItem.credited_qty), 0))
                .join(ReturnCase, ReturnCase.id == ReturnItem.return_case_id)
                .where(
                    ReturnCase.order_id == preview.order_id,
                    ReturnCase.status.not_in(["REJECTED", "WITHDRAWN"]),
                )
            )
            or 0
        )
        if merchant_fault and credited_qty >= ordered_qty:
            redemption = await session.scalar(
                select(CouponRedemption)
                .where(
                    CouponRedemption.order_id == preview.order_id,
                    CouponRedemption.state == "CONSUMED",
                )
                .with_for_update()
            )
            if redemption:
                coupon = await session.get(Coupon, redemption.coupon_id, with_for_update=True)
                redemption.state = "RESTORED"
                redemption.restoration_ref = f"return:{case.id}"
                if coupon.expires_at is None or coupon.expires_at > utcnow():
                    coupon.state = "ACTIVE"
    if obligation.state == "SUCCEEDED" and obligation.return_case_id:
        unresolved = int(
            await session.scalar(
                select(func.count(RefundObligation.id)).where(
                    RefundObligation.return_case_id == obligation.return_case_id,
                    RefundObligation.id != obligation.id,
                    RefundObligation.state.not_in(["SUCCEEDED", "CANCELLED"]),
                )
            )
            or 0
        )
        if unresolved == 0:
            case = await session.get(ReturnCase, obligation.return_case_id, with_for_update=True)
            if case and (case.resolution_snapshot or {}).get("type") in {"REFUND", "GOODWILL"}:
                case.status = "RESOLVED"
    record_audit_event(
        session,
        actor_type="USER",
        actor_user_id=actor_user_id,
        action="refund.record_outcome",
        object_type="refund_obligation",
        object_id=obligation.id,
        after_diff={"state": outcome, "payment_id": str(payment.id)},
    )
    enqueue_event(
        session,
        EventEnvelope(
            event_type="refund.outcome_recorded",
            aggregate_type="refund_obligation",
            aggregate_id=obligation.id,
            aggregate_version=obligation.version,
            payload={"state": outcome, "payment_id": str(payment.id)},
        ),
    )
    await session.flush()
    return obligation


async def record_manual_payment(session: AsyncSession, *, body) -> CustomerPayment:
    existing = await session.scalar(
        select(CustomerPayment).where(
            CustomerPayment.provider == (body.provider or "MANUAL"),
            CustomerPayment.provider_account_ref.is_(None)
            if body.provider_account_ref is None
            else CustomerPayment.provider_account_ref == body.provider_account_ref,
            CustomerPayment.external_ref == body.external_ref,
        )
    )
    if existing:
        if existing.customer_id != body.customer_id or existing.amount_minor != body.amount_minor:
            raise AppError("DUPLICATE_EVIDENCE_CONFLICT", "Payment evidence conflicts.", 409)
        return existing
    payment = CustomerPayment(
        customer_id=body.customer_id,
        order_id=body.order_id,
        method=body.method,
        provider=body.provider or "MANUAL",
        provider_account_ref=body.provider_account_ref,
        amount_minor=body.amount_minor,
        currency=body.currency.upper(),
        received_at=body.received_at,
        external_ref=body.external_ref,
        evidence_ref=body.evidence_ref,
        state="CONFIRMED",
    )
    session.add(payment)
    await session.flush()
    allocated = 0
    for item in body.allocations:
        if body.order_id and item.order_id != body.order_id:
            raise AppError(ErrorCode.VALIDATION_ERROR, "Payment allocation order is invalid.", 422)
        allocated += item.amount_minor
        session.add(
            PaymentAllocation(
                payment_id=payment.id,
                order_id=item.order_id,
                charge_ref=item.charge_ref,
                amount_minor=item.amount_minor,
            )
        )
    if allocated > payment.amount_minor:
        raise AppError(ErrorCode.VALIDATION_ERROR, "Payment allocations exceed the payment.", 422)
    affected = {item.order_id for item in body.allocations}
    if body.order_id:
        affected.add(body.order_id)
    for order_id in affected:
        order = await session.get(Order, order_id, with_for_update=True)
        if order:
            received = int(
                await session.scalar(
                    select(func.coalesce(func.sum(PaymentAllocation.amount_minor), 0))
                    .join(CustomerPayment, CustomerPayment.id == PaymentAllocation.payment_id)
                    .where(
                        PaymentAllocation.order_id == order.id,
                        CustomerPayment.state == "CONFIRMED",
                    )
                )
                or 0
            )
            order.collection_state = (
                "PAID"
                if received == order.grand_total_minor
                else "OVERPAID"
                if received > order.grand_total_minor
                else "PARTIALLY_PAID"
            )
            from app.services.documents import issue_collection_confirmation

            await issue_collection_confirmation(
                session,
                order=order,
                source_type="MANUAL_PAYMENT",
                source_id=payment.id,
                amount_minor=sum(
                    item.amount_minor for item in body.allocations if item.order_id == order.id
                ),
                evidence_ref=payment.external_ref or payment.evidence_ref,
            )
    enqueue_event(
        session,
        EventEnvelope(
            event_type="finance.manual_payment_recorded",
            aggregate_type="customer_payment",
            aggregate_id=payment.id,
            aggregate_version=payment.version,
            payload={"amount_minor": payment.amount_minor},
        ),
    )
    await session.flush()
    return payment


async def settlement_payload(session: AsyncSession, batch: SettlementBatch) -> dict:
    lines = list(
        (
            await session.scalars(
                select(SettlementLine)
                .where(SettlementLine.settlement_batch_id == batch.id)
                .order_by(SettlementLine.id)
            )
        ).all()
    )
    discrepancies = list(
        (
            await session.scalars(
                select(SettlementDiscrepancy)
                .where(SettlementDiscrepancy.settlement_batch_id == batch.id)
                .order_by(SettlementDiscrepancy.id)
            )
        ).all()
    )
    return {
        "id": batch.id,
        "courier_account_id": batch.courier_account_id,
        "statement_hash": batch.statement_hash,
        "state": batch.state,
        "lines": [
            {
                "id": str(line.id),
                "component_type": line.component_type,
                "component_ref": line.component_ref,
                "signed_amount_minor": line.signed_amount_minor,
                "currency": line.currency,
                "match_state": line.match_state,
            }
            for line in lines
        ],
        "discrepancies": [
            {
                "id": str(row.id),
                "amount_minor": row.amount_minor,
                "currency": row.currency,
                "reason": row.reason,
                "state": row.state,
            }
            for row in discrepancies
        ],
        "version": batch.version,
    }


async def reconcile_settlement(
    session: AsyncSession,
    *,
    batch_id,
    expected_version: int,
    matches: list[dict],
    bank_received_minor: int,
    discrepancy_reason: str | None,
    evidence_ref: str | None,
    actor_user_id,
) -> SettlementBatch:
    batch = await session.scalar(
        select(SettlementBatch).where(SettlementBatch.id == batch_id).with_for_update()
    )
    if batch is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Settlement was not found.", 404)
    if batch.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The settlement has changed.",
            409,
            current_version=batch.version,
        )
    lines = {
        row.id: row
        for row in (
            await session.scalars(
                select(SettlementLine)
                .where(SettlementLine.settlement_batch_id == batch.id)
                .with_for_update()
            )
        ).all()
    }
    model_by_type = {
        "COD_COLLECTION": CodCollection,
        "COURIER_CHARGE": CourierCharge,
        "REMITTANCE": Remittance,
    }
    for match in matches:
        line = lines.get(match["settlement_line_id"])
        if line is None or line.match_state == "MATCHED":
            raise AppError("SETTLEMENT_MATCH_CONFLICT", "A settlement line cannot be matched.", 409)
        if match["amount_minor"] != abs(line.signed_amount_minor):
            raise AppError(
                "SETTLEMENT_MATCH_CONFLICT", "Settlement match amount is not exact.", 409
            )
        target_model = model_by_type.get(match["target_type"])
        if target_model is None:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Settlement target type is invalid.",
                422,
            )
        target = await session.get(target_model, match["target_id"])
        if target is None or target.currency != line.currency:
            raise AppError("SETTLEMENT_MATCH_CONFLICT", "Settlement target is invalid.", 409)
        if target.amount_minor != match["amount_minor"]:
            raise AppError("SETTLEMENT_MATCH_CONFLICT", "Settlement target amount differs.", 409)
        session.add(
            SettlementMatch(
                occurred_at=utcnow(),
                settlement_line_id=line.id,
                target_type=match["target_type"],
                target_id=match["target_id"],
                amount_minor=match["amount_minor"],
                currency=line.currency,
                business_key=f"settlement:{batch.id}:line:{line.id}",
                actor_user_id=actor_user_id,
            )
        )
        line.match_state = "MATCHED"
    collected = sum(
        line.signed_amount_minor for line in lines.values() if line.component_type == "COLLECTION"
    )
    fees = sum(
        abs(line.signed_amount_minor) for line in lines.values() if line.component_type == "FEE"
    )
    credits = sum(
        line.signed_amount_minor for line in lines.values() if line.component_type == "FEE_CREDIT"
    )
    difference = collected - fees + credits - bank_received_minor
    if difference:
        if not discrepancy_reason:
            raise AppError(
                "SETTLEMENT_DISCREPANCY",
                "A settlement discrepancy reason is required.",
                409,
            )
        identity = settlement_discrepancy_identity(
            courier_account_id=batch.courier_account_id,
            statement_hash=batch.statement_hash,
            component_type="NET_REMITTANCE",
            component_ref=None,
        )
        existing = await session.scalar(
            select(SettlementDiscrepancy).where(SettlementDiscrepancy.business_key == identity)
        )
        if existing is None:
            session.add(
                SettlementDiscrepancy(
                    settlement_batch_id=batch.id,
                    amount_minor=difference,
                    currency=next(iter(lines.values())).currency,
                    reason=discrepancy_reason,
                    evidence_ref=evidence_ref,
                    state="OPEN",
                    business_key=identity,
                )
            )
        batch.state = "DISPUTED"
    else:
        batch.state = (
            "MATCHED"
            if all(line.match_state == "MATCHED" for line in lines.values())
            else "IMPORTED"
        )
    await session.flush()
    enqueue_event(
        session,
        EventEnvelope(
            event_type="settlement.reconciled",
            aggregate_type="settlement_batch",
            aggregate_id=batch.id,
            aggregate_version=batch.version,
            payload={"state": batch.state, "discrepancy_minor": difference},
        ),
    )
    return batch


async def close_financial_period(
    session: AsyncSession,
    *,
    period_id,
    expected_version: int,
    source_revision: str,
    actor_user_id,
) -> FinancialPeriod:
    period = await session.scalar(
        select(FinancialPeriod).where(FinancialPeriod.id == period_id).with_for_update()
    )
    if period is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Financial period was not found.", 404)
    if period.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The financial period has changed.",
            409,
            current_version=period.version,
        )
    if period.state not in {"OPEN", "CLOSING", "REOPENED"}:
        raise AppError("PERIOD_STATE_CONFLICT", "The period is already closed.", 409)
    period.state = "CLOSED"
    period.closed_source_revision = source_revision
    period.closed_by = actor_user_id
    period.closed_at = utcnow()
    session.add(
        ReportSnapshot(
            report_type="PERIOD_CLOSE",
            parameters={"period_id": str(period.id)},
            date_basis=period.period_end,
            source_revision=source_revision,
            freshness_at=utcnow(),
            is_complete=True,
            result={"state": "CLOSED"},
            report_version=1,
        )
    )
    await session.flush()
    return period


async def record_finance_adjustment(
    session: AsyncSession,
    *,
    body,
    business_event_key: str,
    actor_user_id,
) -> JournalEntry:
    requested_period = await session.scalar(
        select(FinancialPeriod).where(
            FinancialPeriod.period_start <= body.effective_at,
            FinancialPeriod.period_end > body.effective_at,
        )
    )
    posting_at = body.effective_at
    closed_period = (
        requested_period if requested_period and requested_period.state == "CLOSED" else None
    )
    if closed_period:
        posting_at = utcnow()
    drafts: list[JournalLineDraft] = []
    for raw in body.lines:
        try:
            drafts.append(
                JournalLineDraft(
                    account_id=uuid.UUID(str(raw["account_id"])),
                    debit_minor=int(raw.get("debit_minor", 0)),
                    credit_minor=int(raw.get("credit_minor", 0)),
                    currency=str(raw.get("currency", "DZD")).upper(),
                    order_id=uuid.UUID(str(raw["order_id"])) if raw.get("order_id") else None,
                    shipment_id=(
                        uuid.UUID(str(raw["shipment_id"])) if raw.get("shipment_id") else None
                    ),
                    return_case_id=(
                        uuid.UUID(str(raw["return_case_id"])) if raw.get("return_case_id") else None
                    ),
                )
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise AppError(
                ErrorCode.VALIDATION_ERROR, "Finance adjustment lines are invalid.", 422
            ) from exc
    try:
        entry = await post_journal(
            session,
            business_event_key=business_event_key,
            lines=drafts,
            effective_at=posting_at,
            description=f"{body.reason} Evidence: {body.evidence_ref}",
        )
    except (TypeError, ValueError) as exc:
        raise AppError(ErrorCode.VALIDATION_ERROR, str(exc), 422) from exc
    if closed_period:
        latest = int(
            await session.scalar(
                select(func.coalesce(func.max(ReportSnapshot.report_version), 0)).where(
                    ReportSnapshot.report_type == "PERIOD_CLOSE",
                    ReportSnapshot.parameters["period_id"].astext == str(closed_period.id),
                )
            )
            or 0
        )
        session.add(
            ReportSnapshot(
                report_type="PERIOD_CLOSE",
                parameters={
                    "period_id": str(closed_period.id),
                    "late_adjustment_id": str(entry.id),
                },
                date_basis=closed_period.period_end,
                source_revision=f"{closed_period.closed_source_revision}:adjustment:{entry.id}",
                freshness_at=utcnow(),
                is_complete=True,
                result={"late_adjustment": True, "journal_entry_id": str(entry.id)},
                report_version=latest + 1,
            )
        )
    record_audit_event(
        session,
        actor_type="USER",
        actor_user_id=actor_user_id,
        action="finance.adjustment",
        object_type="journal_entry",
        object_id=entry.id,
        after_diff={"effective_at": posting_at.isoformat(), "late": bool(closed_period)},
        reason=body.reason,
    )
    await session.flush()
    return entry
