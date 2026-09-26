"""Balanced double-entry journal validation and posting foundation."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common import utcnow
from app.models.finance import Account, JournalEntry, JournalLine


@dataclass(frozen=True)
class JournalLineDraft:
    account_id: uuid.UUID
    debit_minor: int = 0
    credit_minor: int = 0
    currency: str = "DZD"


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
    """Post in the caller's transaction; database immutability arrives in WP-04."""
    currency = validate_journal_lines(lines)
    account_ids = {line.account_id for line in lines}
    accounts = list(
        (
            await session.scalars(
                select(Account).where(
                    Account.id.in_(account_ids),
                    Account.state == "ACTIVE",
                    Account.currency == currency,
                )
            )
        ).all()
    )
    if {account.id for account in accounts} != account_ids:
        raise ValueError("journal references a missing, inactive, or wrong-currency account")

    entry = JournalEntry(
        business_event_key=business_event_key,
        effective_at=effective_at or utcnow(),
        posted_at=utcnow(),
        state="POSTED",
        description=description,
    )
    entry.lines = [
        JournalLine(
            account_id=line.account_id,
            debit_minor=line.debit_minor,
            credit_minor=line.credit_minor,
            currency=currency,
        )
        for line in lines
    ]
    session.add(entry)
    await session.flush()
    return entry
