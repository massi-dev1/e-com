"""Record expense recoverable tax only when known.

Revision ID: a1b2c3d4e5f6
Revises: 9c3d5e7f1a20
"""

import sqlalchemy as sa
from alembic import op

revision = "a1b2c3d4e5f6"
down_revision = "9c3d5e7f1a20"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "expenses",
        sa.Column("tax_recoverable_minor", sa.BigInteger(), nullable=True),
    )
    op.create_check_constraint(
        "ck_expenses_tax_recoverable_within_tax",
        "expenses",
        "tax_recoverable_minor IS NULL OR "
        "(tax_recoverable_minor >= 0 AND tax_recoverable_minor <= tax_minor)",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_expenses_tax_recoverable_within_tax",
        "expenses",
        type_="check",
    )
    op.drop_column("expenses", "tax_recoverable_minor")
