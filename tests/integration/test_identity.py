"""Integration tests for customer registration and database-backed sessions.

These tests call the identity service directly with the real PostgreSQL
``db_session`` fixture. They avoid HTTP concerns so failures point to identity
rules or persistence rather than routing or response serialization.
"""

import secrets
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common import utcnow
from app.config import settings
from app.dependencies import get_current_user
from app.errors import AppError, ErrorCode
from app.integrations.messaging import message_sender
from app.models.identity import CustomerContact, Session, User
from app.schemas.auth import RegisterRequest
from app.security import hash_password, hash_token, verify_password
from app.services import identity


def _unique_test_phone() -> str:
    """Make a valid Algerian mobile number unlikely to collide in tests."""
    # The 055 prefix is accepted by the configured DZ phone-number rules.
    # Random digits keep the active-contact uniqueness constraint isolated.
    return f"+213555{secrets.randbelow(1_000_000):06d}"


async def _request_and_verify(
    db_session: AsyncSession,
    *,
    purpose: str,
    channel: str,
    destination: str,
):
    """Create a challenge and consume the test adapter's delivered secret.

    The adapter records the OTP only in test/manual mode. Reading it here tests
    the real challenge verifier without sending email or SMS to a provider.
    """
    message_sender.clear()
    challenge = await identity.request_otp(
        db_session,
        purpose=purpose,
        channel=channel,
        destination=destination,
        sender=message_sender,
    )

    # The raw code exists only in this test adapter; the database stores its
    # keyed verifier.
    delivered_secret = message_sender.messages[-1].secret
    return await identity.verify_otp(
        db_session,
        challenge_id=challenge.id,
        code=delivered_secret,
    )


@pytest.mark.asyncio
async def test_registration_normalizes_and_persists_verified_customer(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Registration requires both contact proofs and stores normalized values."""
    # The adapter is disabled by default. Enable only its in-memory test mode;
    # this does not contact a live messaging provider.
    monkeypatch.setattr(settings, "messaging_mode", "test")
    message_sender.clear()

    email = f"Day2.{uuid4()}@Example.COM"
    phone = _unique_test_phone()
    email_proof = await _request_and_verify(
        db_session,
        purpose="REGISTER_EMAIL",
        channel="EMAIL",
        destination=email,
    )
    phone_proof = await _request_and_verify(
        db_session,
        purpose="REGISTER_PHONE",
        channel="SMS",
        destination=phone,
    )

    # The service should canonicalize identities, hash the password, and link
    # the registered user to a separate customer record.
    registration = RegisterRequest(
        email=email,
        phone=phone,
        password="Correct-Horse-42",
        email_proof_id=email_proof.id,
        phone_proof_id=phone_proof.id,
        preferred_locale="fr",
    )
    user, customer = await identity.register_customer(db_session, registration)

    assert user.email == email.casefold()
    assert user.password_hash is not None
    assert user.password_hash != registration.password
    assert verify_password(registration.password, user.password_hash)
    assert user.state == "ACTIVE"
    assert customer.registered_user_id == user.id
    assert customer.preferred_locale == "fr"

    # Proofs are now bound to the new user. Contact history keeps normalized,
    # verified values rather than the original email casing.
    assert email_proof.bound_subject_id == user.id
    assert phone_proof.bound_subject_id == user.id
    contacts = list(
        (
            await db_session.scalars(
                select(CustomerContact).where(CustomerContact.customer_id == customer.id)
            )
        ).all()
    )
    assert {
        (contact.type, contact.normalized_value, contact.verified_at is not None)
        for contact in contacts
    } == {
        ("EMAIL", email.casefold(), True),
        ("PHONE", phone, True),
    }


@pytest.mark.asyncio
async def test_login_stores_only_session_token_hash_and_logout_revokes_it(
    db_session: AsyncSession,
) -> None:
    """Login creates an opaque DB-backed session and logout revokes that row."""
    email = f"login.{uuid4()}@example.test"
    password = "Correct-Horse-42"
    user = User(
        email=email,
        password_hash=hash_password(password),
        account_type="CUSTOMER",
        state="ACTIVE",
        security_version=1,
    )
    db_session.add(user)
    await db_session.flush()

    # Login returns a raw token for the caller's cookie. PostgreSQL should only
    # receive its hash, never the token itself.
    logged_in_user, customer, raw_token = await identity.login(
        db_session,
        email=email.upper(),
        password=password,
    )
    assert logged_in_user.id == user.id
    assert customer is None

    stored_session = await db_session.scalar(select(Session).where(Session.user_id == user.id))
    assert stored_session is not None
    assert stored_session.token_hash == hash_token(raw_token)
    assert stored_session.token_hash != raw_token
    assert stored_session.revoked_at is None
    assert stored_session.security_version == user.security_version

    # Logout hashes the cookie token, finds its row, and marks it revoked.
    await identity.logout(db_session, raw_token)
    await db_session.refresh(stored_session)
    assert stored_session.revoked_at is not None


@pytest.mark.asyncio
async def test_session_idle_timeout_is_enforced(db_session: AsyncSession) -> None:
    user = User(
        email=f"idle.{uuid4()}@example.test",
        password_hash=hash_password("Correct-Horse-42"),
        account_type="CUSTOMER",
        state="ACTIVE",
        security_version=1,
    )
    db_session.add(user)
    await db_session.flush()
    raw_token = "idle-session-token-1234567890"
    now = utcnow()
    db_session.add(
        Session(
            user_id=user.id,
            token_hash=hash_token(raw_token),
            last_seen_at=now - timedelta(hours=settings.session_idle_hours, seconds=1),
            absolute_expires_at=now + timedelta(hours=1),
            security_version=user.security_version,
        )
    )
    await db_session.flush()

    with pytest.raises(AppError) as expired:
        await get_current_user(None, db_session, raw_token)
    assert expired.value.code == ErrorCode.AUTH_REQUIRED


@pytest.mark.asyncio
async def test_login_uses_same_generic_error_for_unknown_email_and_bad_password(
    db_session: AsyncSession,
) -> None:
    """Login must not reveal whether an email address has an account."""
    email = f"known.{uuid4()}@example.test"
    db_session.add(
        User(
            email=email,
            password_hash=hash_password("Correct-Horse-42"),
            account_type="CUSTOMER",
            state="ACTIVE",
            security_version=1,
        )
    )
    await db_session.flush()

    # Capture the error for an existing account with the wrong password.
    with pytest.raises(AppError) as wrong_password:
        await identity.login(db_session, email=email, password="not-the-password")

    # Unknown email receives the same code and message, preventing account
    # enumeration through the login response.
    with pytest.raises(AppError) as unknown_email:
        await identity.login(
            db_session,
            email=f"unknown.{uuid4()}@example.test",
            password="not-the-password",
        )

    assert wrong_password.value.code == ErrorCode.INVALID_CREDENTIALS
    assert unknown_email.value.code == ErrorCode.INVALID_CREDENTIALS
    assert wrong_password.value.message == unknown_email.value.message


@pytest.mark.asyncio
async def test_password_reset_revokes_existing_sessions(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "messaging_mode", "test")
    message_sender.clear()
    email = f"reset.{uuid4()}@example.test"
    user = User(
        email=email,
        password_hash=hash_password("Old-Password-42"),
        account_type="CUSTOMER",
        state="ACTIVE",
        security_version=1,
    )
    db_session.add(user)
    await db_session.flush()

    now = utcnow()
    raw_token = "existing-session-token-1234567890"
    session = Session(
        user_id=user.id,
        token_hash=hash_token(raw_token),
        last_seen_at=now,
        absolute_expires_at=now + timedelta(hours=settings.session_ttl_hours),
        security_version=user.security_version,
    )
    db_session.add(session)
    await db_session.flush()

    await identity.request_password_reset(
        db_session,
        email=email,
        sender=message_sender,
    )
    reset_message = message_sender.messages[-1]
    await identity.complete_password_reset(
        db_session,
        challenge_id=reset_message.challenge_id,
        token=reset_message.secret,
        new_password="New-Password-43",
    )

    await db_session.refresh(user)
    await db_session.refresh(session)
    assert user.security_version == 2
    assert session.revoked_at is not None
    assert verify_password("New-Password-43", user.password_hash)
