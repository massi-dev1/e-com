"""Small shared types for UUIDs, UTC time, cursor pagination, and money."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

_CENTIME = Decimal("0.01")


def utcnow() -> datetime:
    """Return a timezone-aware UTC instant."""
    return datetime.now(UTC)


def parse_uuid(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("invalid UUID") from exc


class CursorPageRequest(BaseModel):
    """API-04 cursor pagination: default 25 and maximum 100."""

    cursor: str | None = None
    limit: int = Field(default=25, ge=1, le=100)


class CursorPage[T](BaseModel):
    items: list[T]
    next_cursor: str | None = None


class ExpectedVersion(BaseModel):
    expected_version: StrictInt = Field(ge=1)


class Money(BaseModel):
    """API money representation: integer centimes plus ISO currency."""

    model_config = ConfigDict(frozen=True)

    amount_minor: StrictInt
    currency: str = Field(min_length=3, max_length=3)

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, value: str) -> str:
        normalized = value.upper()
        if not normalized.isalpha():
            raise ValueError("currency must contain three letters")
        return normalized


def round_to_centime(value: Decimal | str | int) -> Decimal:
    """Round a major-unit intermediate using the FIN-01 half-up rule."""
    if isinstance(value, bool) or isinstance(value, float):
        raise TypeError("money calculations require Decimal, str, or int")
    return Decimal(value).quantize(_CENTIME, rounding=ROUND_HALF_UP)


def major_to_minor(value: Decimal | str | int) -> int:
    """Convert a major-unit Decimal intermediate to integer centimes."""
    return int(round_to_centime(value) * 100)
