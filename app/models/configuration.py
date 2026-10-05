"""Configuration-owned SQLAlchemy models.

Tables: business_profile, verified_domains, configuration_versions, policy_versions.
Spec reference: §4 — Configuration and published policy.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    literal_column,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, MutableMixin


# ---------------------------------------------------------------------------
# business_profile
# ---------------------------------------------------------------------------

class BusinessProfile(MutableMixin, Base):
    """Single-row business identity and lifecycle configuration.

    Only one active row should exist. Currency cannot change after any
    financial activity has been recorded.
    """

    __tablename__ = "business_profile"
    __table_args__ = (
        CheckConstraint(
            "lifecycle_state IN ('SETUP', 'ACTIVE', 'CHECKOUT_PAUSED', 'ARCHIVED')",
            name="lifecycle_state_allowed",
        ),
        CheckConstraint(
            "char_length(currency) = 3",
            name="currency_iso_4217",
        ),
        Index(
            "uq_business_profile_current",
            literal_column("(1)"),
            unique=True,
            postgresql_where="lifecycle_state <> 'ARCHIVED'",
        ),
    )

    legal_name: Mapped[str] = mapped_column(Text, nullable=False)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    legal_form: Mapped[str | None] = mapped_column(String, nullable=True)
    registration_id: Mapped[str | None] = mapped_column(String, nullable=True)
    tax_id: Mapped[str | None] = mapped_column(String, nullable=True)
    support_email: Mapped[str | None] = mapped_column(String, nullable=True)
    support_phone: Mapped[str | None] = mapped_column(String, nullable=True)
    privacy_email: Mapped[str | None] = mapped_column(String, nullable=True)
    address_snapshot: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    timezone: Mapped[str] = mapped_column(
        String, nullable=False, server_default="Africa/Algiers",
    )
    lifecycle_state: Mapped[str] = mapped_column(
        String, nullable=False, server_default="SETUP",
    )


# ---------------------------------------------------------------------------
# verified_domains
# ---------------------------------------------------------------------------

class VerifiedDomain(MutableMixin, Base):
    """A domain hostname verified for use in store links and emails."""

    __tablename__ = "verified_domains"
    __table_args__ = (
        UniqueConstraint("hostname"),
        CheckConstraint(
            "verification_state IN ('PENDING', 'VERIFIED', 'FAILED')",
            name="verification_state_allowed",
        ),
    )

    hostname: Mapped[str] = mapped_column(String, nullable=False)
    purpose: Mapped[str] = mapped_column(String, nullable=False)
    verification_state: Mapped[str] = mapped_column(String, nullable=False)
    verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    disabled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )


# ---------------------------------------------------------------------------
# configuration_versions
# ---------------------------------------------------------------------------

class ConfigurationVersion(MutableMixin, Base):
    """Versioned, schema-validated configuration payload.

    Published payloads are immutable once referenced.
    """

    __tablename__ = "configuration_versions"
    __table_args__ = (
        UniqueConstraint("family", "revision"),
        Index(
            "uq_configuration_versions_published_family",
            "family",
            unique=True,
            postgresql_where=text("status = 'PUBLISHED'"),
        ),
        CheckConstraint(
            "status IN ('DRAFT', 'VALIDATED', 'PUBLISHED', 'SUPERSEDED')",
            name="status_allowed",
        ),
        CheckConstraint("revision > 0", name="revision_positive"),
        CheckConstraint(
            "status NOT IN ('PUBLISHED', 'SUPERSEDED') OR effective_at IS NOT NULL",
            name="published_requires_effective_at",
        ),
    )

    family: Mapped[str] = mapped_column(String, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    schema_version: Mapped[str] = mapped_column(String, nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(
        String, nullable=False, server_default="DRAFT",
    )
    effective_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    author_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id"), nullable=True,
    )
    change_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


# ---------------------------------------------------------------------------
# policy_versions
# ---------------------------------------------------------------------------

class PolicyVersion(MutableMixin, Base):
    """Scoped, time-effective merchant or legal policy.

    Variant overrides category, then store default. Reject equally
    ranked overlapping rules.
    """

    __tablename__ = "policy_versions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('DRAFT', 'VALIDATED', 'PUBLISHED', 'SUPERSEDED')",
            name="status_allowed",
        ),
        CheckConstraint(
            "(CASE WHEN product_id IS NULL THEN 0 ELSE 1 END + "
            "CASE WHEN category_id IS NULL THEN 0 ELSE 1 END + "
            "CASE WHEN variant_id IS NULL THEN 0 ELSE 1 END) <= 1",
            name="at_most_one_scope",
        ),
        CheckConstraint(
            "status NOT IN ('PUBLISHED', 'SUPERSEDED') OR effective_at IS NOT NULL",
            name="published_requires_effective_at",
        ),
        Index(
            "ix_policy_versions_kind_scope_effective",
            "kind", "effective_at",
        ),
        Index(
            "uq_policy_versions_published_scope",
            "kind",
            "product_id",
            "category_id",
            "variant_id",
            unique=True,
            postgresql_where=text("status = 'PUBLISHED'"),
            postgresql_nulls_not_distinct=True,
        ),
    )

    kind: Mapped[str] = mapped_column(String, nullable=False)
    product_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("products.id"), nullable=True,
    )
    category_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("categories.id"), nullable=True,
    )
    variant_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("variants.id"), nullable=True,
    )
    terms: Mapped[dict] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(
        String, nullable=False, server_default="DRAFT",
    )
    effective_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    author_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id"), nullable=True,
    )
    change_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


__all__ = [
    "BusinessProfile",
    "ConfigurationVersion",
    "PolicyVersion",
    "VerifiedDomain",
]
