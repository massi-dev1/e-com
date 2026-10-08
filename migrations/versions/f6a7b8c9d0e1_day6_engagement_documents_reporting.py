"""Day 6 engagement, notifications, documents, exports and marketing.

Revision ID: f6a7b8c9d0e1
Revises: e5f6a7b8c9d0
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "f6a7b8c9d0e1"
down_revision = "e5f6a7b8c9d0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_check_constraint(
        op.f("ck_stock_subscriptions_state_allowed"),
        "stock_subscriptions",
        "state IN ('ACTIVE', 'NOTIFIED', 'UNSUBSCRIBED')",
    )
    op.add_column("stock_subscriptions", sa.Column("source_event_id", sa.Uuid()))
    op.add_column("stock_subscriptions", sa.Column("notification_intent_id", sa.Uuid()))
    op.add_column(
        "stock_subscriptions", sa.Column("provider_accepted_at", sa.DateTime(timezone=True))
    )
    op.add_column(
        "stock_subscriptions", sa.Column("last_failure_at", sa.DateTime(timezone=True))
    )
    op.create_foreign_key(
        op.f("fk_stock_subscriptions_notification_intent_id_notification_intents"),
        "stock_subscriptions",
        "notification_intents",
        ["notification_intent_id"],
        ["id"],
    )

    op.add_column(
        "notification_intents",
        sa.Column("quota_class", sa.String(), nullable=False, server_default="TRANSACTIONAL"),
    )
    op.add_column("notification_intents", sa.Column("consent_purpose", sa.String()))
    op.add_column("notification_intents", sa.Column("consent_evidence_ref", sa.String()))
    op.add_column(
        "notification_intents", sa.Column("expires_at", sa.DateTime(timezone=True))
    )
    op.add_column("notification_intents", sa.Column("suppressed_reason", sa.String()))
    op.create_check_constraint(
        op.f("ck_notification_intents_quota_class_allowed"),
        "notification_intents",
        "quota_class IN ('AUTHENTICATION', 'TRANSACTIONAL', 'MARKETING')",
    )

    op.drop_index("uq_push_sub_active_endpoint", table_name="push_subscriptions")
    op.add_column("push_subscriptions", sa.Column("endpoint_hash", sa.String(), nullable=True))
    op.execute(
        "UPDATE push_subscriptions SET endpoint_hash = md5(encrypted_endpoint) "
        "WHERE endpoint_hash IS NULL"
    )
    op.alter_column("push_subscriptions", "endpoint_hash", nullable=False)
    op.create_index(
        "uq_push_sub_active_endpoint",
        "push_subscriptions",
        ["endpoint_hash"],
        unique=True,
        postgresql_where=sa.text("state = 'ACTIVE'"),
    )

    op.add_column("marketing_events", sa.Column("quote_id", sa.Uuid()))
    op.add_column("marketing_events", sa.Column("provider_reference", sa.String()))
    op.add_column("marketing_events", sa.Column("accepted_at", sa.DateTime(timezone=True)))
    op.add_column("marketing_events", sa.Column("suppressed_reason", sa.String()))
    op.add_column("marketing_events", sa.Column("payload", postgresql.JSONB()))
    op.create_foreign_key(
        op.f("fk_marketing_events_quote_id_checkout_quotes"),
        "marketing_events",
        "checkout_quotes",
        ["quote_id"],
        ["id"],
    )
    op.create_check_constraint(
        op.f("ck_marketing_events_state_allowed"),
        "marketing_events",
        "state IN ('QUEUED', 'ACCEPTED', 'FAILED', 'SUPPRESSED')",
    )

    op.add_column("documents", sa.Column("locale", sa.String(), nullable=False, server_default="fr"))
    op.add_column("documents", sa.Column("job_id", sa.Uuid()))
    op.create_foreign_key(
        op.f("fk_documents_job_id_job_runs"),
        "documents",
        "job_runs",
        ["job_id"],
        ["id"],
    )

    op.add_column("export_jobs", sa.Column("business_key", sa.String()))
    op.add_column(
        "export_jobs", sa.Column("output_format", sa.String(), nullable=False, server_default="CSV")
    )
    op.create_unique_constraint(op.f("uq_export_jobs_business_key"), "export_jobs", ["business_key"])

    op.create_table(
        "download_accesses",
        sa.Column("document_id", sa.Uuid()),
        sa.Column("export_job_id", sa.Uuid()),
        sa.Column("token_hash", sa.String(), nullable=False),
        sa.Column("requester_user_id", sa.Uuid()),
        sa.Column("source_order_grant_id", sa.Uuid()),
        sa.Column("authorization_security_version", sa.Integer()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.CheckConstraint(
            "(document_id IS NOT NULL) != (export_job_id IS NOT NULL)",
            name=op.f("ck_download_accesses_exactly_one_resource"),
        ),
        sa.ForeignKeyConstraint(
            ["document_id"], ["documents.id"], name=op.f("fk_download_accesses_document_id_documents")
        ),
        sa.ForeignKeyConstraint(
            ["export_job_id"], ["export_jobs.id"], name=op.f("fk_download_accesses_export_job_id_export_jobs")
        ),
        sa.ForeignKeyConstraint(
            ["requester_user_id"], ["users.id"], name=op.f("fk_download_accesses_requester_user_id_users")
        ),
        sa.ForeignKeyConstraint(
            ["source_order_grant_id"],
            ["order_access_grants.id"],
            name=op.f("fk_download_accesses_source_order_grant_id_order_access_grants"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_download_accesses")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_download_accesses_token_hash")),
    )
    op.create_index(
        op.f("ix_download_accesses_document_id"), "download_accesses", ["document_id"]
    )
    op.create_index(
        op.f("ix_download_accesses_export_job_id"), "download_accesses", ["export_job_id"]
    )
    op.create_index(
        op.f("ix_download_accesses_requester_user_id"),
        "download_accesses",
        ["requester_user_id"],
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_download_accesses_requester_user_id"), table_name="download_accesses")
    op.drop_index(op.f("ix_download_accesses_export_job_id"), table_name="download_accesses")
    op.drop_index(op.f("ix_download_accesses_document_id"), table_name="download_accesses")
    op.drop_table("download_accesses")

    op.drop_constraint(op.f("uq_export_jobs_business_key"), "export_jobs", type_="unique")
    op.drop_column("export_jobs", "output_format")
    op.drop_column("export_jobs", "business_key")

    op.drop_constraint(op.f("fk_documents_job_id_job_runs"), "documents", type_="foreignkey")
    op.drop_column("documents", "job_id")
    op.drop_column("documents", "locale")

    op.drop_constraint(
        op.f("ck_marketing_events_state_allowed"), "marketing_events", type_="check"
    )
    op.drop_constraint(
        op.f("fk_marketing_events_quote_id_checkout_quotes"),
        "marketing_events",
        type_="foreignkey",
    )
    op.execute("ALTER TABLE marketing_events DROP COLUMN IF EXISTS payload")
    for name in ("suppressed_reason", "accepted_at", "provider_reference", "quote_id"):
        op.drop_column("marketing_events", name)

    op.execute("DROP INDEX IF EXISTS uq_push_sub_active_endpoint")
    op.execute("ALTER TABLE push_subscriptions DROP COLUMN IF EXISTS endpoint_hash")
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_push_sub_active_endpoint "
        "ON push_subscriptions (encrypted_endpoint) WHERE state = 'ACTIVE'"
    )

    op.drop_constraint(
        op.f("ck_notification_intents_quota_class_allowed"),
        "notification_intents",
        type_="check",
    )
    for name in (
        "suppressed_reason",
        "expires_at",
        "consent_evidence_ref",
        "consent_purpose",
        "quota_class",
    ):
        op.drop_column("notification_intents", name)

    op.drop_constraint(
        op.f("fk_stock_subscriptions_notification_intent_id_notification_intents"),
        "stock_subscriptions",
        type_="foreignkey",
    )
    for name in (
        "last_failure_at",
        "provider_accepted_at",
        "notification_intent_id",
        "source_event_id",
    ):
        op.drop_column("stock_subscriptions", name)
    op.drop_constraint(
        op.f("ck_stock_subscriptions_state_allowed"), "stock_subscriptions", type_="check"
    )
