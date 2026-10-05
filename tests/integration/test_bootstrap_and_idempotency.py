"""Day 2 owner bootstrap and durable request replay checks."""

from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.config import settings
from app.errors import AppError, ErrorCode
from app.idempotency import (
    ClaimDisposition,
    claim_idempotency,
    complete_idempotency,
)
from app.integrations.messaging import message_sender
from app.models.governance import AuditEvent
from app.models.identity import MfaFactor, Permission, RolePermission, UserRole
from app.permissions import Permission as PermissionKey
from app.services.bootstrap import bootstrap_initial_owner
from app.services.identity import complete_staff_login_mfa, request_staff_login_mfa


@pytest.mark.asyncio
async def test_initial_owner_bootstrap_seeds_permissions_mfa_and_audit(
    db_session,
    monkeypatch,
) -> None:
    email = f"owner.{uuid4()}@example.test"
    owner_id = await bootstrap_initial_owner(
        db_session,
        email=email,
        password="Correct-Horse-42",
        phone="+213555123456",
    )
    factor = await db_session.scalar(select(MfaFactor).where(MfaFactor.user_id == owner_id))
    assignment = await db_session.scalar(
        select(UserRole).where(UserRole.user_id == owner_id, UserRole.revoked_at.is_(None))
    )
    permission_count = await db_session.scalar(select(func.count(Permission.id)))
    grant_count = await db_session.scalar(select(func.count(RolePermission.id)))
    audit = await db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.object_id == owner_id,
            AuditEvent.action == "owner.bootstrap",
        )
    )

    assert factor is not None and factor.verified_at is not None
    assert assignment is not None and assignment.record_scope == {"all": True}
    assert permission_count == len(PermissionKey)
    assert grant_count == len(PermissionKey)
    assert audit is not None

    monkeypatch.setattr(settings, "messaging_mode", "test")
    message_sender.clear()
    verification_session = uuid4()
    challenge = await request_staff_login_mfa(
        db_session,
        email=email,
        password="Correct-Horse-42",
        sender=message_sender,
        bound_session_id=verification_session,
    )
    user, raw_session = await complete_staff_login_mfa(
        db_session,
        challenge_id=challenge.id,
        code=message_sender.messages[-1].secret,
        bound_session_id=verification_session,
    )
    assert user.id == owner_id
    assert len(raw_session) >= 32

    with pytest.raises(RuntimeError, match="permanently closed"):
        await bootstrap_initial_owner(
            db_session,
            email=f"second.{uuid4()}@example.test",
            password="Correct-Horse-43",
            phone="+213555123457",
        )


@pytest.mark.asyncio
async def test_idempotency_replays_same_payload_and_rejects_key_reuse(db_session) -> None:
    arguments = {
        "scope": "test-scope",
        "route": "POST /test",
        "key": f"key-{uuid4()}",
        "fingerprint": "fingerprint-a",
    }
    first = await claim_idempotency(db_session, **arguments)
    assert first.disposition == ClaimDisposition.ACQUIRED
    result_id = uuid4()
    complete_idempotency(
        first.record,
        response_status=201,
        response_body_ref='{"id":"result"}',
        business_result_type="test",
        business_result_id=result_id,
    )
    await db_session.flush()

    replay = await claim_idempotency(db_session, **arguments)
    assert replay.disposition == ClaimDisposition.REPLAY
    assert replay.record.business_result_id == result_id

    with pytest.raises(AppError) as conflict:
        await claim_idempotency(db_session, **{**arguments, "fingerprint": "fingerprint-b"})
    assert conflict.value.code == ErrorCode.IDEMPOTENCY_CONFLICT
