"""Day 5 fulfillment outcomes, returns, refunds and settlement integrity.

Revision ID: e5f6a7b8c9d0
Revises: d4e5f6a7b8c9
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "e5f6a7b8c9d0"
down_revision = "d4e5f6a7b8c9"
branch_labels = None
depends_on = None


def _mutable_columns() -> list[sa.Column]:
    return [
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
    ]


def _timestamp_columns() -> list[sa.Column]:
    return [
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    ]


def _append_only_columns() -> list[sa.Column]:
    return [
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "recorded_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    ]


def upgrade() -> None:
    op.alter_column("orders", "accepted_quote_id", existing_type=sa.Uuid(), nullable=True)
    op.create_index(
        "uq_remittances_bank_ref",
        "remittances",
        ["courier_account_id", "bank_ref"],
        unique=True,
        postgresql_where=sa.text("bank_ref IS NOT NULL"),
    )
    op.drop_constraint(op.f("ck_orders_fulfillment_projection_allowed"), "orders", type_="check")
    op.create_check_constraint(
        op.f("ck_orders_fulfillment_projection_allowed"),
        "orders",
        "fulfillment_projection IN ('UNFULFILLED', 'PARTIALLY_PACKED', 'PACKED', "
        "'PARTIALLY_SHIPPED', 'SHIPPED', 'PARTIALLY_DELIVERED', 'DELIVERED', "
        "'REFUSED', 'FAILED', 'RESOLVED_MIXED')",
    )

    for name in ("delivered_qty", "refused_qty", "rto_received_qty", "lost_qty", "damaged_qty"):
        op.add_column(
            "shipment_items", sa.Column(name, sa.Integer(), nullable=False, server_default="0")
        )
    op.create_check_constraint(
        op.f("ck_shipment_items_outcome_quantities_nonnegative"),
        "shipment_items",
        "delivered_qty >= 0 AND refused_qty >= 0 AND rto_received_qty >= 0 AND lost_qty >= 0 AND damaged_qty >= 0",
    )
    op.create_check_constraint(
        op.f("ck_shipment_items_outcomes_within_quantity"),
        "shipment_items",
        "delivered_qty + rto_received_qty + lost_qty + damaged_qty <= quantity AND refused_qty <= quantity",
    )

    op.add_column("return_cases", sa.Column("authorization_snapshot", postgresql.JSONB()))
    op.add_column("return_cases", sa.Column("authorized_at", sa.DateTime(timezone=True)))
    op.add_column("return_cases", sa.Column("handover_evidence_ref", sa.String()))
    op.add_column("return_cases", sa.Column("handed_over_at", sa.DateTime(timezone=True)))
    op.add_column("return_cases", sa.Column("resolution_snapshot", postgresql.JSONB()))

    op.create_table(
        "refund_previews",
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("return_case_id", sa.Uuid()),
        sa.Column("calculation", postgresql.JSONB(), nullable=False),
        sa.Column("total_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("business_key", sa.String(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        *_timestamp_columns(),
        sa.CheckConstraint("total_minor >= 0", name=op.f("ck_refund_previews_total_nonnegative")),
        sa.CheckConstraint(
            "char_length(currency) = 3", name=op.f("ck_refund_previews_currency_iso_4217")
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"], ["customers.id"], name=op.f("fk_refund_previews_customer_id_customers")
        ),
        sa.ForeignKeyConstraint(
            ["order_id"], ["orders.id"], name=op.f("fk_refund_previews_order_id_orders")
        ),
        sa.ForeignKeyConstraint(
            ["return_case_id"],
            ["return_cases.id"],
            name=op.f("fk_refund_previews_return_case_id_return_cases"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_refund_previews")),
        sa.UniqueConstraint("business_key", name=op.f("uq_refund_previews_business_key")),
    )
    op.create_index(op.f("ix_refund_previews_customer_id"), "refund_previews", ["customer_id"])
    op.create_index(op.f("ix_refund_previews_order_id"), "refund_previews", ["order_id"])
    op.create_index(
        op.f("ix_refund_previews_return_case_id"), "refund_previews", ["return_case_id"]
    )
    op.add_column("refund_obligations", sa.Column("refund_preview_id", sa.Uuid()))
    op.create_foreign_key(
        op.f("fk_refund_obligations_refund_preview_id_refund_previews"),
        "refund_obligations",
        "refund_previews",
        ["refund_preview_id"],
        ["id"],
    )

    op.create_table(
        "settlement_matches",
        sa.Column("settlement_line_id", sa.Uuid(), nullable=False),
        sa.Column("target_type", sa.String(), nullable=False),
        sa.Column("target_id", sa.Uuid(), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("business_key", sa.String(), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=False),
        *_append_only_columns(),
        sa.CheckConstraint("amount_minor > 0", name=op.f("ck_settlement_matches_amount_positive")),
        sa.CheckConstraint(
            "char_length(currency) = 3", name=op.f("ck_settlement_matches_currency_iso_4217")
        ),
        sa.ForeignKeyConstraint(
            ["settlement_line_id"],
            ["settlement_lines.id"],
            name=op.f("fk_settlement_matches_settlement_line_id_settlement_lines"),
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"], ["users.id"], name=op.f("fk_settlement_matches_actor_user_id_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_settlement_matches")),
        sa.UniqueConstraint(
            "settlement_line_id", name=op.f("uq_settlement_matches_settlement_line_id")
        ),
        sa.UniqueConstraint(
            "target_type", "target_id", name=op.f("uq_settlement_matches_target_type_target_id")
        ),
        sa.UniqueConstraint("business_key", name=op.f("uq_settlement_matches_business_key")),
    )
    op.create_index(
        op.f("ix_settlement_matches_settlement_line_id"),
        "settlement_matches",
        ["settlement_line_id"],
    )

    op.create_table(
        "settlement_discrepancies",
        sa.Column("settlement_batch_id", sa.Uuid(), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("evidence_ref", sa.String()),
        sa.Column("state", sa.String(), nullable=False, server_default="OPEN"),
        sa.Column("business_key", sa.String(), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
        *_mutable_columns(),
        sa.CheckConstraint(
            "amount_minor <> 0", name=op.f("ck_settlement_discrepancies_amount_nonzero")
        ),
        sa.CheckConstraint(
            "state IN ('OPEN', 'RESOLVED')", name=op.f("ck_settlement_discrepancies_state_allowed")
        ),
        sa.CheckConstraint(
            "char_length(currency) = 3", name=op.f("ck_settlement_discrepancies_currency_iso_4217")
        ),
        sa.ForeignKeyConstraint(
            ["settlement_batch_id"],
            ["settlement_batches.id"],
            name=op.f("fk_settlement_discrepancies_settlement_batch_id_settlement_batches"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_settlement_discrepancies")),
        sa.UniqueConstraint("business_key", name=op.f("uq_settlement_discrepancies_business_key")),
    )
    op.create_index(
        op.f("ix_settlement_discrepancies_settlement_batch_id"),
        "settlement_discrepancies",
        ["settlement_batch_id"],
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_orders_fulfillment_projection_allowed"), "orders", type_="check")
    op.create_check_constraint(
        op.f("ck_orders_fulfillment_projection_allowed"),
        "orders",
        "fulfillment_projection IN ('UNFULFILLED', 'PARTIALLY_PACKED', 'PACKED', "
        "'PARTIALLY_SHIPPED', 'SHIPPED', 'PARTIALLY_DELIVERED', 'DELIVERED', "
        "'FAILED', 'RESOLVED_MIXED')",
    )
    op.execute("DROP INDEX IF EXISTS uq_remittances_bank_ref")
    op.drop_index(
        op.f("ix_settlement_discrepancies_settlement_batch_id"),
        table_name="settlement_discrepancies",
    )
    op.drop_table("settlement_discrepancies")
    op.drop_index(op.f("ix_settlement_matches_settlement_line_id"), table_name="settlement_matches")
    op.drop_table("settlement_matches")
    op.drop_constraint(
        op.f("fk_refund_obligations_refund_preview_id_refund_previews"),
        "refund_obligations",
        type_="foreignkey",
    )
    op.drop_column("refund_obligations", "refund_preview_id")
    op.drop_index(op.f("ix_refund_previews_return_case_id"), table_name="refund_previews")
    op.drop_index(op.f("ix_refund_previews_order_id"), table_name="refund_previews")
    op.drop_index(op.f("ix_refund_previews_customer_id"), table_name="refund_previews")
    op.drop_table("refund_previews")
    for name in (
        "resolution_snapshot",
        "handed_over_at",
        "handover_evidence_ref",
        "authorized_at",
        "authorization_snapshot",
    ):
        op.drop_column("return_cases", name)
    op.drop_constraint(
        op.f("ck_shipment_items_outcomes_within_quantity"), "shipment_items", type_="check"
    )
    op.drop_constraint(
        op.f("ck_shipment_items_outcome_quantities_nonnegative"), "shipment_items", type_="check"
    )
    for name in ("damaged_qty", "lost_qty", "rto_received_qty", "refused_qty", "delivered_qty"):
        op.drop_column("shipment_items", name)
    # Clean up an uncommitted development version of this migration if it was
    # applied locally. The final schema links exchanges through
    # ``exchanges.replacement_order_id`` and does not need a reverse FK.
    op.execute("ALTER TABLE orders DROP CONSTRAINT IF EXISTS uq_orders_exchange_id")
    op.execute("ALTER TABLE orders DROP CONSTRAINT IF EXISTS fk_orders_exchange_id_exchanges")
    op.execute("ALTER TABLE orders DROP COLUMN IF EXISTS exchange_id")
    op.alter_column("orders", "accepted_quote_id", existing_type=sa.Uuid(), nullable=False)
