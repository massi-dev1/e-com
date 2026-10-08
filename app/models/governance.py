"""Privacy, audit, idempotency, inbox/outbox, job, report, and export models.

Tables: privacy_requests, legal_holds, processing_register,
        processing_access_log, audit_events, idempotency_records,
        outbox_events, inbox_events, handler_executions, job_runs,
        report_snapshots, financial_periods, export_jobs.
Spec reference: §12 — Privacy, audit, async work, and reporting.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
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
from sqlalchemy.dialects.postgresql import ExcludeConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func, literal_column

from .base import (
    AppendOnlyMixin,
    Base,
    MutableMixin,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
)


# ===================================================================
# PRIVACY & LEGAL
# ===================================================================


class PrivacyRequest(MutableMixin, Base):
    """Data-subject privacy request (access, erasure, rectification).

    Background workflow; legal-hold evaluation precedes destructive action.
    """

    __tablename__ = "privacy_requests"
    __table_args__ = (
        CheckConstraint(
            "state IN ('PENDING', 'VERIFYING', 'PROCESSING', 'COMPLETED', 'REJECTED', 'BLOCKED')",
            name="state_allowed",
        ),
    )

    request_type: Mapped[str] = mapped_column(String, nullable=False)
    subject_type: Mapped[str] = mapped_column(String, nullable=False)
    subject_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    verification_state: Mapped[str] = mapped_column(String, nullable=False)
    verification_evidence_ref: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
    )
    due_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="PENDING",
    )
    action_evidence_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    completion_summary: Mapped[str | None] = mapped_column(Text, nullable=True)


class LegalHold(MutableMixin, Base):
    """Legal hold blocking deletion/anonymization of subject data.

    Active hold blocks affected deletion jobs, not unrelated access controls.
    """

    __tablename__ = "legal_holds"
    __table_args__ = (
        CheckConstraint(
            "state IN ('ACTIVE', 'RELEASED', 'EXPIRED')",
            name="state_allowed",
        ),
    )

    subject_type: Mapped[str] = mapped_column(String, nullable=False)
    subject_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    scope: Mapped[str | None] = mapped_column(String, nullable=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    authority: Mapped[str | None] = mapped_column(String, nullable=True)
    starts_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    ends_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="ACTIVE",
    )


class ProcessingRegister(MutableMixin, Base):
    """Versioned data-processing activity register.

    Governance record based on reviewed privacy profile.
    """

    __tablename__ = "processing_register"

    purpose: Mapped[str] = mapped_column(String, nullable=False)
    data_categories: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    recipients: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    processors: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    lawful_basis: Mapped[str | None] = mapped_column(String, nullable=True)
    retention: Mapped[str | None] = mapped_column(String, nullable=True)
    transfer_basis: Mapped[str | None] = mapped_column(String, nullable=True)
    owner: Mapped[str | None] = mapped_column(String, nullable=True)
    register_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="1",
    )


class ProcessingAccessLog(AppendOnlyMixin, Base):
    """Log of data access for processing-register accountability.

    Do not copy the viewed PII into the log.
    """

    __tablename__ = "processing_access_log"

    actor_type: Mapped[str] = mapped_column(String, nullable=False)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    purpose: Mapped[str] = mapped_column(String, nullable=False)
    object_type: Mapped[str] = mapped_column(String, nullable=False)
    object_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    data_class: Mapped[str | None] = mapped_column(String, nullable=True)
    action: Mapped[str] = mapped_column(String, nullable=False)
    result: Mapped[str | None] = mapped_column(String, nullable=True)
    correlation_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)


# ===================================================================
# AUDIT
# ===================================================================


class AuditEvent(AppendOnlyMixin, Base):
    """Append-only security/business audit trail.

    Excludes passwords, tokens, OTPs, secrets, and unnecessary PII.
    """

    __tablename__ = "audit_events"
    __table_args__ = (
        Index(
            "ix_audit_events_object",
            "object_type",
            "object_id",
            "occurred_at",
        ),
        Index(
            "ix_audit_events_actor",
            "actor_user_id",
            "occurred_at",
        ),
    )

    actor_type: Mapped[str] = mapped_column(String, nullable=False)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("users.id"),
        nullable=True,
    )
    source: Mapped[str | None] = mapped_column(String, nullable=True)
    action: Mapped[str] = mapped_column(String, nullable=False)
    object_type: Mapped[str] = mapped_column(String, nullable=False)
    object_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    before_diff: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    after_diff: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    correlation_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        nullable=True,
        index=True,
    )
    request_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)


# ===================================================================
# IDEMPOTENCY
# ===================================================================


class IdempotencyRecord(MutableMixin, Base):
    """Scoped idempotency key record.

    Unique (scope, route, key). Different payload with same key is conflict.
    Durable business uniqueness outlives replay cache.
    """

    __tablename__ = "idempotency_records"
    __table_args__ = (
        UniqueConstraint("scope", "route", "idempotency_key"),
        CheckConstraint(
            "state IN ('IN_PROGRESS', 'COMPLETED', 'FAILED', 'EXPIRED')",
            name="state_allowed",
        ),
    )

    scope: Mapped[str] = mapped_column(String, nullable=False)
    route: Mapped[str] = mapped_column(String, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String, nullable=False)
    request_hash: Mapped[str | None] = mapped_column(String, nullable=True)
    state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="IN_PROGRESS",
    )
    response_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    response_body_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    response_ciphertext: Mapped[str | None] = mapped_column(Text, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    business_result_type: Mapped[str | None] = mapped_column(String, nullable=True)
    business_result_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)


# ===================================================================
# OUTBOX / INBOX / HANDLERS
# ===================================================================


class OutboxEvent(MutableMixin, Base):
    """Transactional outbox event — written in same transaction as business change.

    Unpublished partial index supports dispatcher.
    """

    __tablename__ = "outbox_events"
    __table_args__ = (
        UniqueConstraint("event_id"),
        Index(
            "ix_outbox_events_unpublished",
            "available_at",
            "id",
            postgresql_where="publish_state = 'PENDING'",
        ),
        CheckConstraint(
            "publish_state IN ('PENDING', 'PROCESSING', 'PUBLISHED', 'FAILED', 'DEAD_LETTER')",
            name="publish_state_allowed",
        ),
        CheckConstraint("publish_attempts >= 0", name="publish_attempts_nonnegative"),
        Index(
            "ix_outbox_events_reclaimable_lease",
            "publish_lease_expires_at",
            "id",
            postgresql_where="publish_state = 'PROCESSING'",
        ),
    )

    event_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        nullable=False,
        default=uuid.uuid4,
    )
    event_type: Mapped[str] = mapped_column(String, nullable=False)
    event_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="1",
    )
    aggregate_type: Mapped[str] = mapped_column(String, nullable=False)
    aggregate_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    aggregate_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    correlation_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    causation_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    publish_state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="PENDING",
    )
    publish_lease_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    publish_lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    publish_attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="0",
    )

    handler_executions: Mapped[list[HandlerExecution]] = relationship(
        "HandlerExecution",
        back_populates="outbox_event",
        passive_deletes=True,
        foreign_keys="HandlerExecution.outbox_event_id",
    )


class InboxEvent(MutableMixin, Base):
    """Inbound event from an external provider/courier.

    Unique provider/account/event identity. Invalid events cannot
    mutate business data.
    """

    __tablename__ = "inbox_events"
    __table_args__ = (
        UniqueConstraint(
            "provider",
            "account_ref",
            "external_event_key",
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint(
            "authentication_state IN ('PENDING', 'AUTHENTICATED', 'REJECTED')",
            name="authentication_state_allowed",
        ),
        CheckConstraint(
            "processing_state IN ('PENDING', 'PROCESSING', 'SUCCEEDED', 'FAILED', 'DEAD_LETTER')",
            name="processing_state_allowed",
        ),
    )

    provider: Mapped[str] = mapped_column(String, nullable=False)
    account_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    external_event_key: Mapped[str] = mapped_column(String, nullable=False)
    payload: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    raw_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    authentication_state: Mapped[str] = mapped_column(String, nullable=False)
    processing_state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="PENDING",
    )

    handler_executions: Mapped[list[HandlerExecution]] = relationship(
        "HandlerExecution",
        back_populates="inbox_event",
        passive_deletes=True,
        foreign_keys="HandlerExecution.inbox_event_id",
    )


class HandlerExecution(MutableMixin, Base):
    """Idempotent handler execution for an outbox or inbox event.

    Unique (event_id, handler_name). Duplicate delivery becomes no-op.
    """

    __tablename__ = "handler_executions"
    __table_args__ = (
        CheckConstraint(
            "state IN ('PENDING', 'PROCESSING', 'SUCCEEDED', 'FAILED', 'DEAD_LETTER')",
            name="state_allowed",
        ),
        CheckConstraint(
            "(outbox_event_id IS NOT NULL) != (inbox_event_id IS NOT NULL)",
            name="exactly_one_event",
        ),
        CheckConstraint("attempts >= 0", name="attempts_nonnegative"),
        Index(
            "uq_handler_executions_outbox_handler",
            "outbox_event_id",
            "handler_name",
            unique=True,
            postgresql_where="outbox_event_id IS NOT NULL",
        ),
        Index(
            "uq_handler_executions_inbox_handler",
            "inbox_event_id",
            "handler_name",
            unique=True,
            postgresql_where="inbox_event_id IS NOT NULL",
        ),
        Index(
            "ix_handler_executions_reclaimable_lease",
            "lease_expires_at",
            "id",
            postgresql_where="state = 'PROCESSING'",
        ),
        Index(
            "ix_handler_executions_retry",
            "next_attempt_at",
            "id",
            postgresql_where="state IN ('PENDING', 'FAILED')",
        ),
    )

    outbox_event_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("outbox_events.id"),
        nullable=True,
        index=True,
    )
    inbox_event_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("inbox_events.id"),
        nullable=True,
        index=True,
    )
    handler_name: Mapped[str] = mapped_column(String, nullable=False)
    handler_version: Mapped[str | None] = mapped_column(String, nullable=True)
    state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="PENDING",
    )
    lease_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="0",
    )
    last_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    next_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    result: Mapped[str | None] = mapped_column(String, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    outbox_event: Mapped[OutboxEvent | None] = relationship(
        "OutboxEvent",
        back_populates="handler_executions",
        foreign_keys=[outbox_event_id],
    )
    inbox_event: Mapped[InboxEvent | None] = relationship(
        "InboxEvent",
        back_populates="handler_executions",
        foreign_keys=[inbox_event_id],
    )


# ===================================================================
# JOBS
# ===================================================================


class JobRun(MutableMixin, Base):
    """Durable, queryable background job execution record.

    No indefinite invisible processing state.
    """

    __tablename__ = "job_runs"
    __table_args__ = (
        UniqueConstraint("job_type", "business_key"),
        CheckConstraint(
            "state IN ('PENDING', 'PROCESSING', 'SUCCEEDED', 'FAILED', 'CANCELLED', 'DEAD_LETTER')",
            name="state_allowed",
        ),
    )

    job_type: Mapped[str] = mapped_column(String, nullable=False)
    subject_type: Mapped[str | None] = mapped_column(String, nullable=True)
    subject_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    business_key: Mapped[str] = mapped_column(String, nullable=False)
    state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="PENDING",
    )
    progress: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    lease_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="0",
    )
    next_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    result: Mapped[str | None] = mapped_column(String, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    authorization_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("users.id"),
        nullable=True,
        index=True,
    )
    authorization_security_version: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )


# ===================================================================
# REPORTING
# ===================================================================


class ReportSnapshot(MutableMixin, Base):
    """Versioned, reconstructible report output.

    Immutable versioned output. Freshness and completeness are tracked.
    """

    __tablename__ = "report_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "report_type",
            "source_revision",
            "report_version",
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint("report_version > 0", name="report_version_positive"),
    )

    report_type: Mapped[str] = mapped_column(String, nullable=False)
    parameters: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    date_basis: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    source_revision: Mapped[str | None] = mapped_column(String, nullable=True)
    freshness_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    is_complete: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default="false",
    )
    object_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    result: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    report_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default="1",
    )


class FinancialPeriod(MutableMixin, Base):
    """Accounting period for close/lock workflow.

    Late events create disclosed adjustment/new report revision;
    no silent rewrite.
    """

    __tablename__ = "financial_periods"
    __table_args__ = (
        CheckConstraint(
            "state IN ('OPEN', 'CLOSING', 'CLOSED', 'REOPENED')",
            name="state_allowed",
        ),
        CheckConstraint("period_end > period_start", name="period_ordered"),
        ExcludeConstraint(
            (
                func.tstzrange(
                    literal_column("period_start"),
                    literal_column("period_end"),
                    literal_column("'[)'"),
                ),
                "&&",
            ),
            name="financial_periods_no_overlap",
            using="gist",
        ),
    )

    period_start: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    period_end: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="OPEN",
    )
    closed_source_revision: Mapped[str | None] = mapped_column(
        String,
        nullable=True,
    )
    closed_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("users.id"),
        nullable=True,
    )
    closed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class ExportJob(MutableMixin, Base):
    """Data export job with authorization recheck at download.

    CSV output must neutralize formula execution.
    """

    __tablename__ = "export_jobs"
    __table_args__ = (
        CheckConstraint(
            "state IN ('PENDING', 'PROCESSING', 'SUCCEEDED', 'FAILED', 'EXPIRED', 'CANCELLED')",
            name="state_allowed",
        ),
    )

    requester_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id"),
        nullable=False,
        index=True,
    )
    export_type: Mapped[str] = mapped_column(String, nullable=False)
    business_key: Mapped[str | None] = mapped_column(String, nullable=True, unique=True)
    output_format: Mapped[str] = mapped_column(String, nullable=False, server_default="CSV")
    filters: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    authorization_scope_snapshot: Mapped[dict | None] = mapped_column(
        JSONB,
        nullable=True,
    )
    state: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default="PENDING",
    )
    progress: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    errors: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    object_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    checksum: Mapped[str | None] = mapped_column(String, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class DownloadAccess(MutableMixin, Base):
    """Hashed, expiring capability for one private document or export."""

    __tablename__ = "download_accesses"
    __table_args__ = (
        UniqueConstraint("token_hash"),
        CheckConstraint(
            "(document_id IS NOT NULL) != (export_job_id IS NOT NULL)",
            name="exactly_one_resource",
        ),
    )

    document_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("documents.id"), nullable=True, index=True
    )
    export_job_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("export_jobs.id"), nullable=True, index=True
    )
    token_hash: Mapped[str] = mapped_column(String, nullable=False)
    requester_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id"), nullable=True, index=True
    )
    source_order_grant_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("order_access_grants.id"), nullable=True
    )
    authorization_security_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


__all__ = [
    "AuditEvent",
    "DownloadAccess",
    "ExportJob",
    "FinancialPeriod",
    "HandlerExecution",
    "IdempotencyRecord",
    "InboxEvent",
    "JobRun",
    "LegalHold",
    "OutboxEvent",
    "PrivacyRequest",
    "ProcessingAccessLog",
    "ProcessingRegister",
    "ReportSnapshot",
]
