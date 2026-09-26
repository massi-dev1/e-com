from datetime import UTC
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.common import CursorPageRequest, Money, major_to_minor, round_to_centime, utcnow


def test_utcnow_is_timezone_aware_utc() -> None:
    assert utcnow().tzinfo is UTC


def test_cursor_pagination_defaults_and_limits() -> None:
    assert CursorPageRequest().limit == 25
    with pytest.raises(ValidationError):
        CursorPageRequest(limit=101)


def test_money_uses_integer_minor_units() -> None:
    money = Money(amount_minor=1250, currency="dzd")
    assert money.amount_minor == 1250
    assert money.currency == "DZD"
    with pytest.raises(ValidationError):
        Money(amount_minor=12.5, currency="DZD")
    with pytest.raises(ValidationError):
        Money(amount_minor=True, currency="DZD")


def test_money_rounds_half_up_at_centime_boundary() -> None:
    assert round_to_centime(Decimal("10.125")) == Decimal("10.13")
    assert major_to_minor(Decimal("10.125")) == 1013
    with pytest.raises(TypeError):
        round_to_centime(10.125)
