"""Identity, sessions, staff, roles, verification, and consent models.

Tables: users, customers, customer_contacts, guest_sessions, sessions,
        mfa_factors, recovery_codes, roles, permissions, role_permissions,
        user_roles, staff_invitations, verification_challenges,
        verification_proofs, recovery_requests, consent_records.
Spec reference: §5 — Identity, access, and consent.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from .base import (
    AppendOnlyMixin,
    Base,
    MutableMixin,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
    VersionMixin,
)


# ---------------------------------------------------------------------------
# users
# ---------------------------------------------------------------------------

class User(MutableMixin, Base):
    """A staff or registered identity that can authenticate.

    Partial unique constraint enforces one active login per normalized
    email. Historical actor rows are retained, never hard-deleted.
    """

    __tablename__ = "users"
    __table_args__ = (
        # Partial unique: only one ACTIVE or INVITED or SUSPENDED row per email.
        Index(
            "uq_users_active_email",
            "email",
            unique=True,
            postgresql_where="state NOT IN ('DEACTIVATED')",
        ),
        CheckConstraint(
            "state IN ('INVITED', 'ACTIVE', 'SUSPENDED', 'DEACTIVATED')",
            name="state_allowed",
        ),
    )

    email: Mapped[str] = mapped_column(String, nullable=False)
    password_hash: Mapped[str | None] = mapped_column(String, nullable=True)
    account_type: Mapped[str] = mapped_column(String, nullable=False)
    state: Mapped[str] = mapped_column(String, nullable=False)
    security_version: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="1",
    )
    last_login_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )

    # Relationships
    sessions: Mapped[list[Session]] = relationship(
        "Session", back_populates="user", passive_deletes=True,
    )
    mfa_factors: Mapped[list[MfaFactor]] = relationship(
        "MfaFactor", back_populates="user", passive_deletes=True,
    )
    recovery_codes: Mapped[list[RecoveryCode]] = relationship(
        "RecoveryCode", back_populates="user", passive_deletes=True,
    )
    user_roles: Mapped[list[UserRole]] = relationship(
        "UserRole", back_populates="user", passive_deletes=True,
        foreign_keys="UserRole.user_id",
    )


# ---------------------------------------------------------------------------
# customers
# ---------------------------------------------------------------------------

class Customer(MutableMixin, Base):
    """A customer identity — optionally linked to a registered user.

    Customer UUID is stable and never reused. The unique constraint on
    registered_user_id permits at most one customer per user.
    """

    __tablename__ = "customers"
    __table_args__ = (
        Index(
            "uq_customers_registered_user_id",
            "registered_user_id",
            unique=True,
            postgresql_where="registered_user_id IS NOT NULL",
        ),
        CheckConstraint(
            "state IN ('GUEST', 'REGISTRATION_PENDING', 'ACTIVE', 'RESTRICTED', "
            "'SUSPENDED', 'DELETION_REQUESTED', 'ANONYMIZED')",
            name="state_allowed",
        ),
    )

    registered_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id"), nullable=True,
    )
    preferred_locale: Mapped[str | None] = mapped_column(String, nullable=True)
    state: Mapped[str] = mapped_column(String, nullable=False, server_default="GUEST")

    # Relationships
    registered_user: Mapped[User | None] = relationship("User", foreign_keys=[registered_user_id])
    contacts: Mapped[list[CustomerContact]] = relationship(
        "CustomerContact", back_populates="customer", passive_deletes=True,
    )


# ---------------------------------------------------------------------------
# customer_contacts
# ---------------------------------------------------------------------------

class CustomerContact(MutableMixin, Base):
    """Verified contact entries (phone, email) for a customer.

    Maintains binding history; contact reassignment is controlled.
    Partial unique constraint on active normalized phone.
    """

    __tablename__ = "customer_contacts"
    __table_args__ = (
        Index(
            "uq_customer_contacts_active_phone",
            "normalized_value",
            unique=True,
            postgresql_where="type = 'PHONE' AND valid_to IS NULL",
        ),
        CheckConstraint("type IN ('PHONE', 'EMAIL')", name="type_allowed"),
        CheckConstraint(
            "valid_to IS NULL OR valid_to > valid_from",
            name="valid_interval_ordered",
        ),
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("customers.id"), nullable=False, index=True,
    )
    type: Mapped[str] = mapped_column(String, nullable=False)
    normalized_value: Mapped[str] = mapped_column(String, nullable=False)
    verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    valid_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
    )
    valid_to: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    binding_evidence_ref: Mapped[str | None] = mapped_column(String, nullable=True)

    customer: Mapped[Customer] = relationship("Customer", back_populates="contacts")


# ---------------------------------------------------------------------------
# guest_sessions
# ---------------------------------------------------------------------------

class GuestSession(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A guest (unauthenticated) browsing session with optional customer link.

    Customer link alone grants no historical access.
    """

    __tablename__ = "guest_sessions"
    __table_args__ = (
        UniqueConstraint("token_hash"),
    )

    token_hash: Mapped[str] = mapped_column(String, nullable=False)
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("customers.id"), nullable=True, index=True,
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )
    last_seen_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )


# ---------------------------------------------------------------------------
# sessions
# ---------------------------------------------------------------------------

class Session(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """An authenticated user session.

    Revoked, expired, or stale-security-version sessions are rejected.
    """

    __tablename__ = "sessions"
    __table_args__ = (
        UniqueConstraint("token_hash"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id"), nullable=False, index=True,
    )
    token_hash: Mapped[str] = mapped_column(String, nullable=False)
    last_seen_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    absolute_expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    security_version: Mapped[int] = mapped_column(Integer, nullable=False)
    elevation_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )

    user: Mapped[User] = relationship("User", back_populates="sessions")


# ---------------------------------------------------------------------------
# mfa_factors
# ---------------------------------------------------------------------------

class MfaFactor(MutableMixin, Base):
    """Multi-factor authentication factor (TOTP, WebAuthn, etc.).

    Active staff/owner requires a verified factor. Recovery and
    replacement are audited.
    """

    __tablename__ = "mfa_factors"

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id"), nullable=False, index=True,
    )
    factor_type: Mapped[str] = mapped_column(String, nullable=False)
    encrypted_secret: Mapped[str | None] = mapped_column(String, nullable=True)
    provider_reference: Mapped[str | None] = mapped_column(String, nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    disabled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )

    user: Mapped[User] = relationship("User", back_populates="mfa_factors")


# ---------------------------------------------------------------------------
# recovery_codes
# ---------------------------------------------------------------------------

class RecoveryCode(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One-time recovery code for MFA bypass.

    Consumed once under row lock; unique (user_id, code_hash).
    """

    __tablename__ = "recovery_codes"
    __table_args__ = (
        UniqueConstraint("user_id", "code_hash"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id"), nullable=False, index=True,
    )
    code_hash: Mapped[str] = mapped_column(String, nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )

    user: Mapped[User] = relationship("User", back_populates="recovery_codes")


# ---------------------------------------------------------------------------
# roles
# ---------------------------------------------------------------------------

class Role(MutableMixin, Base):
    """Named role that aggregates permissions.

    Templates are ordinary starting roles, not hard-coded authority.
    """

    __tablename__ = "roles"
    __table_args__ = (
        Index(
            "uq_roles_active_name",
            "name",
            unique=True,
            postgresql_where="state = 'ACTIVE'",
        ),
        CheckConstraint(
            "state IN ('ACTIVE', 'DISABLED')",
            name="state_allowed",
        ),
    )

    name: Mapped[str] = mapped_column(String, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    state: Mapped[str] = mapped_column(String, nullable=False, server_default="ACTIVE")
    grantable_scope: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    role_permissions: Mapped[list[RolePermission]] = relationship(
        "RolePermission", back_populates="role", passive_deletes=True,
    )


# ---------------------------------------------------------------------------
# permissions
# ---------------------------------------------------------------------------

class Permission(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A single permission key following IAM-01 through IAM-12 vocabulary."""

    __tablename__ = "permissions"
    __table_args__ = (
        UniqueConstraint("key"),
    )

    key: Mapped[str] = mapped_column(String, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    role_permissions: Mapped[list[RolePermission]] = relationship(
        "RolePermission", back_populates="permission", passive_deletes=True,
    )


# ---------------------------------------------------------------------------
# role_permissions
# ---------------------------------------------------------------------------

class RolePermission(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Grants a permission to a role. No duplicate grants."""

    __tablename__ = "role_permissions"
    __table_args__ = (
        UniqueConstraint("role_id", "permission_id"),
    )

    role_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("roles.id", ondelete="CASCADE"), nullable=False,
    )
    permission_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("permissions.id", ondelete="CASCADE"), nullable=False,
    )

    role: Mapped[Role] = relationship("Role", back_populates="role_permissions")
    permission: Mapped[Permission] = relationship("Permission", back_populates="role_permissions")


# ---------------------------------------------------------------------------
# user_roles
# ---------------------------------------------------------------------------

class UserRole(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Assigns a role to a user, optionally scoped.

    One active assignment per user/role/scope. Ownership is separately
    protected.
    """

    __tablename__ = "user_roles"
    __table_args__ = (
        Index(
            "uq_user_roles_active",
            "user_id", "role_id",
            unique=True,
            postgresql_where="revoked_at IS NULL",
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id"), nullable=False, index=True,
    )
    role_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("roles.id"), nullable=False, index=True,
    )
    record_scope: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    granted_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id"), nullable=True,
    )
    granted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )

    user: Mapped[User] = relationship(
        "User", back_populates="user_roles", foreign_keys=[user_id],
    )
    role: Mapped[Role] = relationship("Role")


# ---------------------------------------------------------------------------
# staff_invitations
# ---------------------------------------------------------------------------

class StaffInvitation(MutableMixin, Base):
    """Invitation for a staff member to join.

    Unique token hash; POST acceptance consumes once. Resend revokes
    prior token. Default 48-hour expiry.
    """

    __tablename__ = "staff_invitations"
    __table_args__ = (
        UniqueConstraint("token_hash"),
        CheckConstraint(
            "status IN ('PENDING', 'ACCEPTED', 'EXPIRED', 'REVOKED')",
            name="status_allowed",
        ),
    )

    recipient_email: Mapped[str] = mapped_column(String, nullable=False, index=True)
    roles_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    token_hash: Mapped[str] = mapped_column(String, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )
    inviter_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id"), nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String, nullable=False, server_default="PENDING",
    )
    accepted_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id"), nullable=True,
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )


# ---------------------------------------------------------------------------
# verification_challenges
# ---------------------------------------------------------------------------

class VerificationChallenge(MutableMixin, Base):
    """Phone/email OTP challenge bound to one purpose and subject.

    No raw OTP stored; uses an HMAC-backed verifier. Attempts and
    consumption updated atomically.
    """

    __tablename__ = "verification_challenges"

    purpose: Mapped[str] = mapped_column(String, nullable=False)
    phone: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    bound_subject_type: Mapped[str | None] = mapped_column(String, nullable=True)
    bound_subject_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    bound_session_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    bound_checkout_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    request_ip_hash: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    verifier: Mapped[str] = mapped_column(String, nullable=False)
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0",
    )
    request_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="1",
    )
    evidence_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )
    consumed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )


# ---------------------------------------------------------------------------
# verification_proofs
# ---------------------------------------------------------------------------

class VerificationProof(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Proof of a successful challenge. One-use consumption in checkout.

    One proof per successful challenge; consumption occurs in checkout
    transaction.
    """

    __tablename__ = "verification_proofs"
    __table_args__ = (UniqueConstraint("challenge_id"),)

    challenge_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("verification_challenges.id"), nullable=False, index=True,
    )
    purpose: Mapped[str] = mapped_column(String, nullable=False)
    bound_subject_type: Mapped[str | None] = mapped_column(String, nullable=True)
    bound_subject_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    bound_session_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    bound_checkout_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )
    consumed_order_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("orders.id"), nullable=True,
    )
    consumed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    consumed_purpose: Mapped[str | None] = mapped_column(String, nullable=True)


# ---------------------------------------------------------------------------
# recovery_requests
# ---------------------------------------------------------------------------

class RecoveryRequest(MutableMixin, Base):
    """Account-recovery request requiring evidence and review.

    Never reassign an account solely from control of a phone.
    """

    __tablename__ = "recovery_requests"
    __table_args__ = (
        CheckConstraint(
            "state IN ('PENDING', 'UNDER_REVIEW', 'APPROVED', 'REJECTED', 'EXPIRED')",
            name="state_allowed",
        ),
    )

    subject_type: Mapped[str] = mapped_column(String, nullable=False)
    subject_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    purpose: Mapped[str] = mapped_column(String, nullable=False)
    state: Mapped[str] = mapped_column(
        String, nullable=False, server_default="PENDING",
    )
    evidence_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    evidence_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewer_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id"), nullable=True,
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )
    decision_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )


# ---------------------------------------------------------------------------
# consent_records
# ---------------------------------------------------------------------------

class ConsentRecord(AppendOnlyMixin, Base):
    """Append-only grant/revoke events for consent tracking.

    Current consent is derived from the latest event per purpose.
    Minimizes IP evidence.
    """

    __tablename__ = "consent_records"

    subject_type: Mapped[str] = mapped_column(String, nullable=False)
    subject_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    session_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    purpose: Mapped[str] = mapped_column(String, nullable=False)
    document_version: Mapped[str | None] = mapped_column(String, nullable=True)
    action: Mapped[str] = mapped_column(String, nullable=False)
    evidence_ref: Mapped[str | None] = mapped_column(String, nullable=True)


__all__ = [
    "ConsentRecord",
    "Customer",
    "CustomerContact",
    "GuestSession",
    "MfaFactor",
    "Permission",
    "RecoveryCode",
    "RecoveryRequest",
    "Role",
    "RolePermission",
    "Session",
    "StaffInvitation",
    "User",
    "UserRole",
    "VerificationChallenge",
    "VerificationProof",
]
