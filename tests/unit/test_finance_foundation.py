import uuid

import pytest

from app.services.finance import JournalLineDraft, validate_journal_lines


def _line(*, debit: int = 0, credit: int = 0, currency: str = "DZD") -> JournalLineDraft:
    return JournalLineDraft(
        account_id=uuid.uuid4(),
        debit_minor=debit,
        credit_minor=credit,
        currency=currency,
    )


def test_balanced_journal_is_accepted() -> None:
    currency = validate_journal_lines([_line(debit=1000), _line(credit=1000)])
    assert currency == "DZD"


@pytest.mark.parametrize(
    "lines",
    [
        [],
        [_line(debit=1000), _line(credit=900)],
        [_line(debit=1000, credit=1000), _line(credit=1000)],
        [_line(debit=1000), _line(credit=1000, currency="EUR")],
    ],
)
def test_invalid_journal_is_rejected(lines: list[JournalLineDraft]) -> None:
    with pytest.raises(ValueError):
        validate_journal_lines(lines)


def test_boolean_is_not_a_money_amount() -> None:
    with pytest.raises(TypeError):
        validate_journal_lines([_line(debit=True), _line(credit=1)])
