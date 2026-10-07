"""Day 4 checkout, order access, packing, shipment and tracking records.

Revision ID: d4e5f6a7b8c9
Revises: c3d4e5f6a7b8
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "d4e5f6a7b8c9"
down_revision = "c3d4e5f6a7b8"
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


def upgrade() -> None:
    op.add_column("orders", sa.Column("risk_snapshot", postgresql.JSONB()))
    op.add_column("orders", sa.Column("confirmed_at", sa.DateTime(timezone=True)))
    op.add_column("orders", sa.Column("cancelled_at", sa.DateTime(timezone=True)))
    op.add_column("idempotency_records", sa.Column("response_ciphertext", sa.Text()))

    op.create_table(
        "order_access_grants",
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("guest_session_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.String(), nullable=False),
        sa.Column("scopes", postgresql.JSONB(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        *_mutable_columns(),
        sa.CheckConstraint(
            "jsonb_array_length(scopes) > 0",
            name=op.f("ck_order_access_grants_scopes_nonempty"),
        ),
        sa.ForeignKeyConstraint(
            ["order_id"], ["orders.id"], name=op.f("fk_order_access_grants_order_id_orders")
        ),
        sa.ForeignKeyConstraint(
            ["guest_session_id"],
            ["guest_sessions.id"],
            name=op.f("fk_order_access_grants_guest_session_id_guest_sessions"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_order_access_grants")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_order_access_grants_token_hash")),
    )
    op.create_index(
        op.f("ix_order_access_grants_order_id"), "order_access_grants", ["order_id"]
    )
    op.create_index(
        op.f("ix_order_access_grants_guest_session_id"),
        "order_access_grants",
        ["guest_session_id"],
    )

    op.create_table(
        "tracking_accesses",
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("source_grant_id", sa.Uuid()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        *_mutable_columns(),
        sa.ForeignKeyConstraint(
            ["order_id"], ["orders.id"], name=op.f("fk_tracking_accesses_order_id_orders")
        ),
        sa.ForeignKeyConstraint(
            ["source_grant_id"],
            ["order_access_grants.id"],
            name=op.f("fk_tracking_accesses_source_grant_id_order_access_grants"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tracking_accesses")),
    )
    op.create_index(op.f("ix_tracking_accesses_order_id"), "tracking_accesses", ["order_id"])

    op.create_table(
        "order_cancellation_requests",
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("requester_user_id", sa.Uuid()),
        sa.Column("access_grant_id", sa.Uuid()),
        sa.Column("requested_lines", postgresql.JSONB(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("state", sa.String(), nullable=False, server_default="PENDING"),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("actor_user_id", sa.Uuid()),
        *_mutable_columns(),
        sa.CheckConstraint(
            "state IN ('PENDING', 'APPROVED', 'REJECTED', 'COMPLETED', 'EXCEPTION')",
            name=op.f("ck_order_cancellation_requests_state_allowed"),
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name=op.f("fk_order_cancellation_requests_order_id_orders"),
        ),
        sa.ForeignKeyConstraint(
            ["requester_user_id"],
            ["users.id"],
            name=op.f("fk_order_cancellation_requests_requester_user_id_users"),
        ),
        sa.ForeignKeyConstraint(
            ["access_grant_id"],
            ["order_access_grants.id"],
            name=op.f(
                "fk_order_cancellation_requests_access_grant_id_order_access_grants"
            ),
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"],
            ["users.id"],
            name=op.f("fk_order_cancellation_requests_actor_user_id_users"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_order_cancellation_requests")),
    )
    op.create_index(
        op.f("ix_order_cancellation_requests_order_id"),
        "order_cancellation_requests",
        ["order_id"],
    )

    op.create_table(
        "packing_records",
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("location_id", sa.Uuid(), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=False),
        sa.Column("evidence_ref", sa.String()),
        sa.Column("packed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("state", sa.String(), nullable=False, server_default="ACTIVE"),
        *_mutable_columns(),
        sa.CheckConstraint(
            "state IN ('ACTIVE', 'VOIDED')", name=op.f("ck_packing_records_state_allowed")
        ),
        sa.ForeignKeyConstraint(
            ["order_id"], ["orders.id"], name=op.f("fk_packing_records_order_id_orders")
        ),
        sa.ForeignKeyConstraint(
            ["location_id"],
            ["stock_locations.id"],
            name=op.f("fk_packing_records_location_id_stock_locations"),
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"],
            ["users.id"],
            name=op.f("fk_packing_records_actor_user_id_users"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_packing_records")),
    )
    op.create_index(op.f("ix_packing_records_order_id"), "packing_records", ["order_id"])

    op.create_table(
        "packing_items",
        sa.Column("packing_record_id", sa.Uuid(), nullable=False),
        sa.Column("order_line_id", sa.Uuid(), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        *_timestamp_columns(),
        sa.CheckConstraint(
            "quantity > 0", name=op.f("ck_packing_items_quantity_positive")
        ),
        sa.ForeignKeyConstraint(
            ["packing_record_id"],
            ["packing_records.id"],
            name=op.f("fk_packing_items_packing_record_id_packing_records"),
        ),
        sa.ForeignKeyConstraint(
            ["order_line_id"],
            ["order_lines.id"],
            name=op.f("fk_packing_items_order_line_id_order_lines"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_packing_items")),
        sa.UniqueConstraint(
            "packing_record_id",
            "order_line_id",
            name=op.f("uq_packing_items_packing_record_id_order_line_id"),
        ),
    )
    op.create_index(
        op.f("ix_packing_items_packing_record_id"),
        "packing_items",
        ["packing_record_id"],
    )
    op.create_index(
        op.f("ix_packing_items_order_line_id"), "packing_items", ["order_line_id"]
    )

    op.add_column("shipments", sa.Column("delivery_method", sa.String()))
    op.add_column("shipments", sa.Column("request_snapshot", postgresql.JSONB()))
    op.add_column("shipments", sa.Column("last_tracking_at", sa.DateTime(timezone=True)))

    op.add_column("courier_operations", sa.Column("courier_account_id", sa.Uuid()))
    op.add_column("courier_operations", sa.Column("shipment_id", sa.Uuid()))
    op.add_column("courier_operations", sa.Column("request_snapshot", postgresql.JSONB()))
    op.add_column("courier_operations", sa.Column("last_error", sa.Text()))
    op.create_foreign_key(
        op.f("fk_courier_operations_courier_account_id_courier_accounts"),
        "courier_operations",
        "courier_accounts",
        ["courier_account_id"],
        ["id"],
    )
    op.create_foreign_key(
        op.f("fk_courier_operations_shipment_id_shipments"),
        "courier_operations",
        "shipments",
        ["shipment_id"],
        ["id"],
    )
    op.create_index(
        op.f("ix_courier_operations_courier_account_id"),
        "courier_operations",
        ["courier_account_id"],
    )
    op.create_index(
        op.f("ix_courier_operations_shipment_id"), "courier_operations", ["shipment_id"]
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_courier_operations_shipment_id"), table_name="courier_operations")
    op.drop_index(
        op.f("ix_courier_operations_courier_account_id"), table_name="courier_operations"
    )
    op.drop_constraint(
        op.f("fk_courier_operations_shipment_id_shipments"),
        "courier_operations",
        type_="foreignkey",
    )
    op.drop_constraint(
        op.f("fk_courier_operations_courier_account_id_courier_accounts"),
        "courier_operations",
        type_="foreignkey",
    )
    for column in ("last_error", "request_snapshot", "shipment_id", "courier_account_id"):
        op.drop_column("courier_operations", column)
    for column in ("last_tracking_at", "request_snapshot", "delivery_method"):
        op.drop_column("shipments", column)
    op.drop_index(op.f("ix_packing_items_order_line_id"), table_name="packing_items")
    op.drop_index(op.f("ix_packing_items_packing_record_id"), table_name="packing_items")
    op.drop_table("packing_items")
    op.drop_index(op.f("ix_packing_records_order_id"), table_name="packing_records")
    op.drop_table("packing_records")
    op.drop_index(
        op.f("ix_order_cancellation_requests_order_id"),
        table_name="order_cancellation_requests",
    )
    op.drop_table("order_cancellation_requests")
    op.drop_index(op.f("ix_tracking_accesses_order_id"), table_name="tracking_accesses")
    op.drop_table("tracking_accesses")
    op.drop_index(
        op.f("ix_order_access_grants_guest_session_id"), table_name="order_access_grants"
    )
    op.drop_index(op.f("ix_order_access_grants_order_id"), table_name="order_access_grants")
    op.drop_table("order_access_grants")
    op.drop_column("idempotency_records", "response_ciphertext")
    op.drop_column("orders", "cancelled_at")
    op.drop_column("orders", "confirmed_at")
    op.drop_column("orders", "risk_snapshot")
