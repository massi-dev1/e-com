"""Balanced double-entry journal validation and posting foundation."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common import utcnow
from app.models.finance import Account, Expense, JournalEntry, JournalLine
from app.models.governance import FinancialPeriod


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
    return row


def settlement_discrepancy_identity(
    *, courier_account_id, statement_hash: str, component_type: str, component_ref: str | None
) -> str:
    """Stable review identity; it never infers a missing money amount."""
    return ":".join(
        [str(courier_account_id), statement_hash, component_type, component_ref or "<none>"]
    )
