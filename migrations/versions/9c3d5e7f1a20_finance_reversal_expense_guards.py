"""Enforce reversal uniqueness and basic expense invariants.

Revision ID: 9c3d5e7f1a20
Revises: 8b1d2f3a4c5e
"""

from alembic import op

revision = "9c3d5e7f1a20"
down_revision = "8b1d2f3a4c5e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_check_constraint(
        "ck_journal_entries_not_self_reversal",
        "journal_entries",
        "reversal_of_entry_id IS NULL OR reversal_of_entry_id <> id",
    )
    op.create_index(
        "uq_journal_entries_single_reversal",
        "journal_entries",
        ["reversal_of_entry_id"],
        unique=True,
        postgresql_where="reversal_of_entry_id IS NOT NULL",
    )

    op.create_check_constraint(
        "ck_expenses_amount_nonnegative",
        "expenses",
        "amount_minor >= 0",
    )
    op.create_check_constraint(
        "ck_expenses_tax_nonnegative",
        "expenses",
        "tax_minor >= 0",
    )
    op.create_check_constraint(
        "ck_expenses_actual_state_allowed",
        "expenses",
        "actual_state IN ('ACTUAL', 'ESTIMATED')",
    )
    op.create_check_constraint(
        "ck_expenses_period_ordered",
        "expenses",
        "period_start IS NULL OR period_end IS NULL OR period_end > period_start",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_expenses_period_ordered",
        "expenses",
        type_="check",
    )
    op.drop_constraint(
        "ck_expenses_actual_state_allowed",
        "expenses",
        type_="check",
    )
    op.drop_constraint(
        "ck_expenses_tax_nonnegative",
        "expenses",
        type_="check",
    )
    op.drop_constraint(
        "ck_expenses_amount_nonnegative",
        "expenses",
        type_="check",
    )
    op.drop_index(
        "uq_journal_entries_single_reversal",
        table_name="journal_entries",
    )
    op.drop_constraint(
        "ck_journal_entries_not_self_reversal",
        "journal_entries",
        type_="check",
    )
