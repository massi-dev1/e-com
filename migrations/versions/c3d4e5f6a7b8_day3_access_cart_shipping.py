"""Day 3 access, cart quote, shipping and worker foundations.

Revision ID: c3d4e5f6a7b8
Revises: b2c3d4e5f6a7
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "c3d4e5f6a7b8"
down_revision = "b2c3d4e5f6a7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "cart_lines",
        sa.Column("state", sa.String(), nullable=False, server_default="ACTIVE"),
    )
    op.create_check_constraint(
        op.f("ck_cart_lines_state_allowed"),
        "cart_lines",
        "state IN ('ACTIVE', 'REMOVED')",
    )
    op.add_column("verification_proofs", sa.Column("consumed_at", sa.DateTime(timezone=True)))
    op.add_column("verification_proofs", sa.Column("consumed_purpose", sa.String()))
    op.add_column(
        "checkout_quotes",
        sa.Column("line_snapshot", postgresql.JSONB(), nullable=False, server_default="{}"),
    )
    op.add_column(
        "checkout_quotes",
        sa.Column("delivery_snapshot", postgresql.JSONB(), nullable=False, server_default="{}"),
    )
    op.add_column(
        "checkout_quotes",
        sa.Column("request_snapshot", postgresql.JSONB(), nullable=False, server_default="{}"),
    )
    op.add_column("checkout_quotes", sa.Column("courier_estimate_minor", sa.BigInteger()))
    op.add_column(
        "checkout_quotes", sa.Column("signature", sa.String(), nullable=False, server_default="")
    )

    op.add_column(
        "delivery_rates", sa.Column("state", sa.String(), nullable=False, server_default="DRAFT")
    )
    op.add_column(
        "delivery_rates",
        sa.Column("cod_amount_minor", sa.BigInteger(), nullable=False, server_default="0"),
    )
    op.add_column(
        "delivery_rates",
        sa.Column("insurance_amount_minor", sa.BigInteger(), nullable=False, server_default="0"),
    )
    op.add_column(
        "delivery_rates",
        sa.Column("is_fallback", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("delivery_rates", sa.Column("promise_min_days", sa.Integer()))
    op.add_column("delivery_rates", sa.Column("promise_max_days", sa.Integer()))
    op.create_check_constraint(
        op.f("ck_delivery_rates_state_allowed"),
        "delivery_rates",
        "state IN ('DRAFT', 'PUBLISHED', 'DISABLED')",
    )
    op.create_check_constraint(
        op.f("ck_delivery_rates_components_nonnegative"),
        "delivery_rates",
        "cod_amount_minor >= 0 AND insurance_amount_minor >= 0",
    )

    op.create_table(
        "serviceability_rules",
        sa.Column("courier_account_id", sa.Uuid()),
        sa.Column("origin_area_id", sa.Uuid()),
        sa.Column("destination_area_id", sa.Uuid(), nullable=False),
        sa.Column("delivery_method", sa.String(), nullable=False),
        sa.Column("weight_min_grams", sa.Integer()),
        sa.Column("weight_max_grams", sa.Integer()),
        sa.Column("cod_supported", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("state", sa.String(), nullable=False, server_default="DRAFT"),
        sa.Column("effective_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("effective_to", sa.DateTime(timezone=True)),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.CheckConstraint(
            "state IN ('DRAFT', 'PUBLISHED', 'DISABLED')",
            name=op.f("ck_serviceability_rules_state_allowed"),
        ),
        sa.CheckConstraint(
            "weight_min_grams IS NULL OR weight_min_grams >= 0",
            name=op.f("ck_serviceability_rules_weight_min"),
        ),
        sa.CheckConstraint(
            "weight_max_grams IS NULL OR weight_max_grams > 0",
            name=op.f("ck_serviceability_rules_weight_max"),
        ),
        sa.CheckConstraint(
            "weight_min_grams IS NULL OR weight_max_grams IS NULL OR weight_max_grams > weight_min_grams",
            name=op.f("ck_serviceability_rules_weight_ordered"),
        ),
        sa.ForeignKeyConstraint(
            ["courier_account_id"],
            ["courier_accounts.id"],
            name=op.f("fk_serviceability_rules_courier_account_id_courier_accounts"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_serviceability_rules")),
    )
    op.create_index(
        "ix_serviceability_rules_courier_account_id", "serviceability_rules", ["courier_account_id"]
    )
    op.create_index(
        "ix_serviceability_rules_destination_area_id",
        "serviceability_rules",
        ["destination_area_id"],
    )

    op.add_column("job_runs", sa.Column("authorization_user_id", sa.Uuid()))
    op.add_column("job_runs", sa.Column("authorization_security_version", sa.Integer()))
    op.create_foreign_key(
        "fk_job_runs_authorization_user_id_users",
        "job_runs",
        "users",
        ["authorization_user_id"],
        ["id"],
    )
    op.create_index("ix_job_runs_authorization_user_id", "job_runs", ["authorization_user_id"])


def downgrade() -> None:
    op.drop_index("ix_job_runs_authorization_user_id", table_name="job_runs")
    op.drop_constraint("fk_job_runs_authorization_user_id_users", "job_runs", type_="foreignkey")
    op.drop_column("job_runs", "authorization_security_version")
    op.drop_column("job_runs", "authorization_user_id")
    op.drop_index("ix_serviceability_rules_destination_area_id", table_name="serviceability_rules")
    op.drop_index("ix_serviceability_rules_courier_account_id", table_name="serviceability_rules")
    op.drop_table("serviceability_rules")
    op.execute(
        "ALTER TABLE delivery_rates DROP CONSTRAINT IF EXISTS "
        "ck_delivery_rates_components_nonnegative"
    )
    op.execute(
        "ALTER TABLE delivery_rates DROP CONSTRAINT IF EXISTS "
        "ck_delivery_rates_ck_delivery_rates_components_nonnegative"
    )
    op.execute(
        "ALTER TABLE delivery_rates DROP CONSTRAINT IF EXISTS ck_delivery_rates_state_allowed"
    )
    op.execute(
        "ALTER TABLE delivery_rates DROP CONSTRAINT IF EXISTS "
        "ck_delivery_rates_ck_delivery_rates_state_allowed"
    )
    for column in (
        "promise_max_days",
        "promise_min_days",
        "is_fallback",
        "insurance_amount_minor",
        "cod_amount_minor",
        "state",
    ):
        op.drop_column("delivery_rates", column)
    for column in (
        "signature",
        "courier_estimate_minor",
        "request_snapshot",
        "delivery_snapshot",
        "line_snapshot",
    ):
        op.drop_column("checkout_quotes", column)
    op.drop_column("verification_proofs", "consumed_purpose")
    op.drop_column("verification_proofs", "consumed_at")
    op.execute("ALTER TABLE cart_lines DROP CONSTRAINT IF EXISTS ck_cart_lines_state_allowed")
    op.execute("ALTER TABLE cart_lines DROP COLUMN IF EXISTS state")
