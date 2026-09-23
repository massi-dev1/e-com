"""Shared SQLAlchemy base classes and column helpers.

The project specification requires UUID primary keys, UTC-aware timestamps,
optimistic versions for mutable aggregates, occurrence/recording timestamps
for append-only records, integer minor units for money, and trace identifiers
for mutations.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Integer, MetaData, String, Uuid
from sqlalchemy.orm import DeclarativeBase, Mapped, MappedColumn, declared_attr, mapped_column
from sqlalchemy.sql import func


# Predictable names make Alembic migrations stable and easy to review.
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Base class inherited by every SQLAlchemy model."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class UUIDPrimaryKeyMixin:
    """Adds the UUID primary key required for every table."""

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)


class TimestampMixin:
    """Adds creation and last-update timestamps to mutable records."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class VersionMixin:
    """Adds SQLAlchemy optimistic locking to a mutable aggregate."""

    version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default="1",
    )

    @declared_attr.directive
    def __mapper_args__(cls) -> dict[str, object]:
        return {"version_id_col": cls.version}


class MutableMixin(UUIDPrimaryKeyMixin, TimestampMixin, VersionMixin):
    """Common fields for a normal mutable aggregate."""


class AppendOnlyMixin(UUIDPrimaryKeyMixin):
    """Common fields for immutable events and ledger-style records."""

    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class TraceMixin:
    """Identifies the source, actor, and request behind a mutation."""

    source: Mapped[str] = mapped_column(String, nullable=False)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    correlation_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        nullable=True,
        index=True,
    )


def money_column(name: str, *, nullable: bool = False) -> MappedColumn[int]:
    """Create a signed bigint column containing monetary minor units."""

    return mapped_column(name, BigInteger, nullable=nullable)


def currency_column(name: str = "currency", *, nullable: bool = False) -> MappedColumn[str]:
    """Create a three-character ISO currency-code column."""

    return mapped_column(name, String(3), nullable=nullable)


def currency_check(column_name: str = "currency") -> CheckConstraint:
    """Return a new currency constraint suitable for one model table."""

    return CheckConstraint(
        f"char_length({column_name}) = 3",
        name=f"{column_name}_iso_4217",
    )


__all__ = [
    "AppendOnlyMixin",
    "Base",
    "MutableMixin",
    "TimestampMixin",
    "TraceMixin",
    "UUIDPrimaryKeyMixin",
    "VersionMixin",
    "currency_check",
    "currency_column",
    "money_column",
]
