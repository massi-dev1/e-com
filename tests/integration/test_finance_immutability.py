from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.common import utcnow
from app.database import SessionLocal, engine
from app.models.finance import Account
from app.services.finance import JournalLineDraft, post_journal


@pytest.mark.asyncio
async def test_at_067_direct_sql_cannot_modify_posted_journal(
    migrated_test_database: None,
    open_financial_period,
) -> None:
    async with SessionLocal() as session:
        now = utcnow()
        await open_financial_period(session, now)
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
        session.add_all([cash, revenue])
        await session.flush()

        entry = await post_journal(
            session,
            business_event_key=f"test:{uuid4()}",
            lines=[
                JournalLineDraft(
                    account_id=cash.id,
                    debit_minor=10_000,
                ),
                JournalLineDraft(
                    account_id=revenue.id,
                    credit_minor=10_000,
                ),
            ],
        )
        await session.commit()

        entry_id = entry.id
        line_id = entry.lines[0].id

    async with engine.connect() as connection:
        transaction = await connection.begin()
        try:
            with pytest.raises(DBAPIError):
                await connection.execute(
                    text(
                        """
                        UPDATE journal_lines
                        SET debit_minor = debit_minor + 1
                        WHERE id = :line_id
                        """
                    ),
                    {"line_id": line_id},
                )
        finally:
            await transaction.rollback()

    async with engine.connect() as connection:
        transaction = await connection.begin()
        try:
            with pytest.raises(DBAPIError):
                await connection.execute(
                    text(
                        """
                        UPDATE journal_entries
                        SET description = 'tampered'
                        WHERE id = :entry_id
                        """
                    ),
                    {"entry_id": entry_id},
                )
        finally:
            await transaction.rollback()

    async with engine.connect() as connection:
        transaction = await connection.begin()
        try:
            with pytest.raises(DBAPIError):
                await connection.execute(
                    text(
                        "DELETE FROM journal_entries WHERE id = :entry_id"
                    ),
                    {"entry_id": entry_id},
                )
        finally:
            await transaction.rollback()
