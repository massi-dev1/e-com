"""Protect posted journals in PostgreSQL.

Revision ID: 8b1d2f3a4c5e
Revises: 47cdbbf91b02
"""

from alembic import op

revision = "8b1d2f3a4c5e"
down_revision = "47cdbbf91b02"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE FUNCTION enforce_journal_entry_integrity()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        DECLARE
            line_count bigint;
            debit_total bigint;
            credit_total bigint;
            currency_count bigint;
        BEGIN
            IF TG_OP = 'INSERT' THEN
                IF NEW.state <> 'DRAFT' THEN
                    RAISE EXCEPTION
                        'journal entries must be inserted as DRAFT'
                        USING ERRCODE = '23514';
                END IF;
                RETURN NEW;
            END IF;

            IF TG_OP = 'DELETE' THEN
                IF OLD.state IN ('POSTED', 'REVERSED') THEN
                    RAISE EXCEPTION
                        'posted journal entries are immutable'
                        USING ERRCODE = '55000';
                END IF;
                RETURN OLD;
            END IF;

            IF OLD.state IN ('POSTED', 'REVERSED') THEN
                RAISE EXCEPTION
                    'posted journal entries are immutable'
                    USING ERRCODE = '55000';
            END IF;

            IF NEW.state = 'POSTED' THEN
                SELECT
                    count(*),
                    COALESCE(sum(debit_minor), 0),
                    COALESCE(sum(credit_minor), 0),
                    count(DISTINCT currency)
                INTO
                    line_count,
                    debit_total,
                    credit_total,
                    currency_count
                FROM journal_lines
                WHERE journal_entry_id = NEW.id;

                IF line_count < 2
                   OR debit_total <> credit_total
                   OR debit_total <= 0
                   OR currency_count <> 1 THEN
                    RAISE EXCEPTION
                        'journal entry must contain balanced same-currency lines'
                        USING ERRCODE = '23514';
                END IF;

                IF NEW.posted_at IS NULL THEN
                    NEW.posted_at = now();
                END IF;

                RETURN NEW;
            END IF;

            IF NEW.state <> 'DRAFT' THEN
                RAISE EXCEPTION
                    'invalid journal state transition'
                    USING ERRCODE = '23514';
            END IF;

            RETURN NEW;
        END;
        $$;
        """
    )

    op.execute(
        """
        CREATE FUNCTION enforce_journal_line_immutability()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        DECLARE
            parent_state text;
        BEGIN
            IF TG_OP IN ('UPDATE', 'DELETE') THEN
                SELECT state
                INTO parent_state
                FROM journal_entries
                WHERE id = OLD.journal_entry_id;

                IF parent_state IN ('POSTED', 'REVERSED') THEN
                    RAISE EXCEPTION
                        'posted journal lines are immutable'
                        USING ERRCODE = '55000';
                END IF;
            END IF;

            IF TG_OP IN ('INSERT', 'UPDATE') THEN
                SELECT state
                INTO parent_state
                FROM journal_entries
                WHERE id = NEW.journal_entry_id;

                IF parent_state IN ('POSTED', 'REVERSED') THEN
                    RAISE EXCEPTION
                        'posted journal lines are immutable'
                        USING ERRCODE = '55000';
                END IF;
            END IF;

            IF TG_OP = 'DELETE' THEN
                RETURN OLD;
            END IF;

            RETURN NEW;
        END;
        $$;
        """
    )

    op.execute(
        """
        CREATE TRIGGER trg_journal_entry_integrity
        BEFORE INSERT OR UPDATE OR DELETE
        ON journal_entries
        FOR EACH ROW
        EXECUTE FUNCTION enforce_journal_entry_integrity();
        """
    )

    op.execute(
        """
        CREATE TRIGGER trg_journal_line_immutability
        BEFORE INSERT OR UPDATE OR DELETE
        ON journal_lines
        FOR EACH ROW
        EXECUTE FUNCTION enforce_journal_line_immutability();
        """
    )


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS trg_journal_line_immutability ON journal_lines"
    )
    op.execute(
        "DROP TRIGGER IF EXISTS trg_journal_entry_integrity ON journal_entries"
    )
    op.execute("DROP FUNCTION IF EXISTS enforce_journal_line_immutability()")
    op.execute("DROP FUNCTION IF EXISTS enforce_journal_entry_integrity()")