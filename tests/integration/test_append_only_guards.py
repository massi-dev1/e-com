"""Database-level append-only enforcement for audit and inventory evidence."""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.events import record_audit_event


@pytest.mark.asyncio
async def test_append_only_triggers_are_installed_and_block_audit_update(db_session) -> None:
    trigger_count = await db_session.scalar(
        text(
            """
            SELECT count(*)
            FROM pg_trigger
            WHERE NOT tgisinternal
              AND tgname IN (
                'trg_audit_events_append_only',
                'trg_inventory_movements_append_only'
              )
            """
        )
    )
    assert trigger_count == 2

    event = record_audit_event(
        db_session,
        actor_type="SYSTEM",
        actor_user_id=None,
        action="test.append_only",
        object_type="test",
        object_id=None,
    )
    await db_session.flush()

    with pytest.raises(DBAPIError):
        async with db_session.begin_nested():
            await db_session.execute(
                text("UPDATE audit_events SET action = 'tampered' WHERE id = :id"),
                {"id": event.id},
            )
