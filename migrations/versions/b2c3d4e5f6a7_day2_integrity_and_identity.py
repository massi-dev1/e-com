"""Close Day 2 identity, publication, and append-only integrity gaps.

Revision ID: b2c3d4e5f6a7
Revises: a1b2c3d4e5f6
"""

from alembic import op
import sqlalchemy as sa


revision = "b2c3d4e5f6a7"
down_revision = "a1b2c3d4e5f6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "verification_challenges",
        sa.Column("request_ip_hash", sa.String(), nullable=True),
    )
    op.create_index(
        op.f("ix_verification_challenges_request_ip_hash"),
        "verification_challenges",
        ["request_ip_hash"],
        unique=False,
    )
    op.add_column(
        "verification_proofs",
        sa.Column("bound_session_id", sa.Uuid(), nullable=True),
    )
    op.add_column(
        "verification_proofs",
        sa.Column("bound_checkout_id", sa.Uuid(), nullable=True),
    )

    op.create_index(
        "uq_configuration_versions_published_family",
        "configuration_versions",
        ["family"],
        unique=True,
        postgresql_where=sa.text("status = 'PUBLISHED'"),
    )
    op.create_index(
        "uq_policy_versions_published_scope",
        "policy_versions",
        ["kind", "product_id", "category_id", "variant_id"],
        unique=True,
        postgresql_where=sa.text("status = 'PUBLISHED'"),
        postgresql_nulls_not_distinct=True,
    )

    op.execute(
        """
        CREATE FUNCTION deny_append_only_mutation()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            RAISE EXCEPTION '% is append-only', TG_TABLE_NAME
                USING ERRCODE = '55000';
        END;
        $$;
        """
    )
    for table_name in ("audit_events", "inventory_movements"):
        op.execute(
            f"""
            CREATE TRIGGER trg_{table_name}_append_only
            BEFORE UPDATE OR DELETE ON {table_name}
            FOR EACH ROW EXECUTE FUNCTION deny_append_only_mutation();
            """
        )


def downgrade() -> None:
    for table_name in ("inventory_movements", "audit_events"):
        op.execute(
            f"DROP TRIGGER IF EXISTS trg_{table_name}_append_only ON {table_name}"
        )
    op.execute("DROP FUNCTION IF EXISTS deny_append_only_mutation()")
    op.drop_index(
        "uq_policy_versions_published_scope",
        table_name="policy_versions",
        postgresql_where=sa.text("status = 'PUBLISHED'"),
    )
    op.drop_index(
        "uq_configuration_versions_published_family",
        table_name="configuration_versions",
        postgresql_where=sa.text("status = 'PUBLISHED'"),
    )
    op.drop_column("verification_proofs", "bound_checkout_id")
    op.drop_column("verification_proofs", "bound_session_id")
    op.drop_index(
        op.f("ix_verification_challenges_request_ip_hash"),
        table_name="verification_challenges",
    )
    op.drop_column("verification_challenges", "request_ip_hash")
