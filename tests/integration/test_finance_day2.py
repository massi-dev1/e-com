from uuid import uuid4

import pytest
from sqlalchemy import select

from app.common import utcnow
from app.models.finance import Account, JournalEntry, JournalLine
from app.services.finance import (
    ExpenseDraft,
    JournalLineDraft,
    post_journal,
    record_expense,
    require_open_accounting_period,
    reverse_journal,
)


@pytest.mark.asyncio
async def test_reversal_posts_immutable_balanced_counter_entry(
    db_session,
    open_financial_period,
) -> None:
    now = utcnow()
    await open_financial_period(db_session, now)
    cash = Account(
        code=f"CASH-{uuid4()}",
        name="Test cash",
        type="ASSET",
        normal_balance="DEBIT",
        currency="DZD",
        state="ACTIVE",
    )
    revenue = Account(
        code=f"REVENUE-{uuid4()}",
        name="Test revenue",
        type="REVENUE",
        normal_balance="CREDIT",
        currency="DZD",
        state="ACTIVE",
    )
    db_session.add_all([cash, revenue])
    await db_session.flush()

    original = await post_journal(
        db_session,
        business_event_key=f"original:{uuid4()}",
        lines=[
            JournalLineDraft(account_id=cash.id, debit_minor=1250),
            JournalLineDraft(account_id=revenue.id, credit_minor=1250),
        ],
        effective_at=now,
    )
    original_id = original.id
    original_lines = [
        (line.account_id, line.debit_minor, line.credit_minor)
        for line in original.lines
    ]

    reversal = await reverse_journal(
        db_session,
        entry_id=original_id,
        business_event_key=f"reversal:{uuid4()}",
        effective_at=now,
    )

    assert reversal.state == "POSTED"
    assert reversal.reversal_of_entry_id == original_id
    assert original.state == "POSTED"
    assert [
        (line.account_id, line.debit_minor, line.credit_minor)
        for line in original.lines
    ] == original_lines
    assert sum(line.debit_minor for line in reversal.lines) == 1250
    assert sum(line.credit_minor for line in reversal.lines) == 1250
    assert {
        (line.account_id, line.debit_minor, line.credit_minor)
        for line in reversal.lines
    } == {
        (account_id, credit, debit)
        for account_id, debit, credit in original_lines
    }

    with pytest.raises(ValueError, match="already has a reversal"):
        await reverse_journal(
            db_session,
            entry_id=original_id,
            business_event_key=f"duplicate-reversal:{uuid4()}",
        )

    stored_original = await db_session.get(JournalEntry, original_id)
    assert stored_original is not None
    assert stored_original.state == "POSTED"
    assert await db_session.get(JournalLine, reversal.lines[0].id) is not None


@pytest.mark.asyncio
async def test_expense_and_open_period_foundations(
    db_session,
    open_financial_period,
) -> None:
    start = utcnow()
    period = await open_financial_period(db_session, start)

    expense = await record_expense(
        db_session,
        ExpenseDraft(
            category="PACKAGING",
            amount_minor=100,
            tax_minor=0,
            currency="dzd",
            effective_at=start,
            source_type="INVOICE",
            source_ref=f"invoice:{uuid4()}",
        ),
    )
    assert expense.actual_state == "ACTUAL"
    assert expense.currency == "DZD"
    assert expense.tax_recoverable_minor is None
    assert await require_open_accounting_period(
        db_session,
        effective_at=start,
    ) == period

    period.state = "CLOSED"
    with pytest.raises(ValueError, match="not open"):
        await require_open_accounting_period(
            db_session,
            effective_at=start,
        )
