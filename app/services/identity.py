"""Customer/staff identity, sessions, OTP, MFA, invitations, and recovery."""

from datetime import timedelta
from uuid import UUID, uuid4

import phonenumbers
from phonenumbers import NumberParseException
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.common import utcnow
from app.config import settings
from app.errors import AppError, ErrorCode
from app.integrations.messaging import TestMessageSender
from app.models.identity import (
    Customer,
    CustomerContact,
    MfaFactor,
    Session,
    User,
    VerificationChallenge,
    VerificationProof,
)
from app.schemas.auth import RegisterRequest
from app.security import (
    generate_otp,
    generate_token,
    hash_password,
    hash_token,
    password_needs_rehash,
    verification_digest,
    verify_challenge_secret,
    verify_password,
)


def normalize_email(email: str) -> str:
    return email.strip().casefold()


def normalize_phone(phone: str) -> str:
    try:
        parsed = phonenumbers.parse(phone, "DZ")
    except NumberParseException as exc:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "The phone number is invalid.",
            422,
            field_errors=[{"path": "phone", "code": "INVALID_PHONE"}],
        ) from exc

    if (
        not phonenumbers.is_valid_number(parsed)
        or phonenumbers.region_code_for_number(parsed) != "DZ"
    ):
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "The phone number is invalid.",
            422,
            field_errors=[{"path": "phone", "code": "INVALID_PHONE"}],
        )

    return phonenumbers.format_number(
        parsed,
        phonenumbers.PhoneNumberFormat.E164,
    )


def normalize_destination(channel: str, destination: str) -> str:
    if channel == "EMAIL":
        normalized = normalize_email(destination)
        if "@" not in normalized:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "The email address is invalid.",
                422,
            )
        return normalized

    return normalize_phone(destination)


def _validate_channel_purpose(channel: str, purpose: str) -> None:
    allowed = {
        "REGISTER_EMAIL": "EMAIL",
        "REGISTER_PHONE": "SMS",
        "CHECKOUT": "SMS",
        "STAFF_LOGIN_MFA": "SMS",
    }
    if allowed.get(purpose) != channel:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "The verification channel does not match its purpose.",
            422,
        )


async def request_otp(
    db: AsyncSession,
    *,
    purpose: str,
    channel: str,
    destination: str,
    sender: TestMessageSender,
    bound_session_id: UUID | None = None,
    bound_subject_type: str | None = None,
    bound_subject_id: UUID | None = None,
    bound_checkout_id: UUID | None = None,
    request_ip_hash: str | None = None,
) -> VerificationChallenge:
    _validate_channel_purpose(channel, purpose)
    destination = normalize_destination(channel, destination)
    now = utcnow()

    # Serialize every quota dimension before counting. Sorting the keys gives
    # concurrent requests a consistent lock order and prevents both quota
    # races (including cross-destination session/IP races) and deadlocks.
    quota_lock_keys = {f"otp:destination:{destination}"}
    if bound_session_id is not None:
        quota_lock_keys.add(f"otp:session:{bound_session_id}")
    if request_ip_hash is not None:
        quota_lock_keys.add(f"otp:ip:{request_ip_hash}")
    for quota_lock_key in sorted(quota_lock_keys):
        await db.execute(
            select(
                func.pg_advisory_xact_lock(
                    func.hashtextextended(quota_lock_key, 0)
                )
            )
        )

    hourly_count = await db.scalar(
        select(func.count(VerificationChallenge.id)).where(
            VerificationChallenge.phone == destination,
            VerificationChallenge.created_at >= now - timedelta(hours=1),
        )
    )
    daily_count = await db.scalar(
        select(func.count(VerificationChallenge.id)).where(
            VerificationChallenge.phone == destination,
            VerificationChallenge.created_at >= now - timedelta(hours=24),
        )
    )
    session_count = 0
    if bound_session_id is not None:
        session_count = await db.scalar(
            select(func.count(VerificationChallenge.id)).where(
                VerificationChallenge.bound_session_id == bound_session_id,
                VerificationChallenge.created_at >= now - timedelta(hours=1),
            )
        )
    ip_count = 0
    if request_ip_hash is not None:
        ip_count = await db.scalar(
            select(func.count(VerificationChallenge.id)).where(
                VerificationChallenge.request_ip_hash == request_ip_hash,
                VerificationChallenge.created_at >= now - timedelta(hours=1),
            )
        )

    if (hourly_count or 0) >= settings.otp_hourly_limit:
        raise AppError(
            ErrorCode.OTP_RATE_LIMITED,
            "Too many verification requests.",
            429,
            retryable=True,
            headers={"Retry-After": "3600"},
        )

    if (daily_count or 0) >= settings.otp_daily_limit:
        raise AppError(
            ErrorCode.OTP_RATE_LIMITED,
            "Verification is temporarily locked.",
            429,
            retryable=True,
            headers={"Retry-After": "86400"},
        )
    if (session_count or 0) >= settings.otp_session_hourly_limit or (
        ip_count or 0
    ) >= settings.otp_ip_hourly_limit:
        raise AppError(
            ErrorCode.OTP_RATE_LIMITED,
            "Too many verification requests.",
            429,
            retryable=True,
            headers={"Retry-After": "3600"},
        )

    await db.execute(
        update(VerificationChallenge)
        .where(
            VerificationChallenge.phone == destination,
            VerificationChallenge.purpose == purpose,
            VerificationChallenge.consumed_at.is_(None),
        )
        .values(consumed_at=now)
    )

    challenge_id = uuid4()
    code = generate_otp()
    challenge = VerificationChallenge(
        id=challenge_id,
        purpose=purpose,
        phone=destination,
        bound_subject_type=bound_subject_type
        or ("REGISTRATION" if purpose.startswith("REGISTER_") else None),
        bound_subject_id=bound_subject_id,
        bound_session_id=bound_session_id,
        bound_checkout_id=bound_checkout_id,
        request_ip_hash=request_ip_hash,
        verifier=verification_digest(
            settings.session_secret.get_secret_value(),
            challenge_id,
            purpose,
            code,
        ),
        attempts=0,
        request_count=1,
        expires_at=now + timedelta(minutes=settings.otp_expiry_minutes),
    )
    db.add(challenge)

    await db.commit()
    await db.refresh(challenge)
    try:
        await sender.send(
            destination=destination,
            template=purpose,
            secret=code,
            challenge_id=challenge_id,
        )
    except Exception:
        challenge.consumed_at = utcnow()
        await db.commit()
        raise
    return challenge


async def verify_otp(
    db: AsyncSession,
    *,
    challenge_id: UUID,
    code: str,
    bound_session_id: UUID | None = None,
) -> VerificationProof:
    challenge = await db.scalar(
        select(VerificationChallenge)
        .where(VerificationChallenge.id == challenge_id)
        .with_for_update()
    )

    now = utcnow()
    if (
        challenge is None
        or challenge.consumed_at is not None
        or (
            challenge.bound_session_id is not None
            and challenge.bound_session_id != bound_session_id
        )
    ):
        raise AppError(ErrorCode.OTP_INVALID, "The verification code is invalid.", 400)

    if challenge.expires_at <= now:
        challenge.consumed_at = now
        await db.commit()
        raise AppError(ErrorCode.OTP_EXPIRED, "The verification code has expired.", 400)

    if challenge.attempts >= settings.otp_max_attempts:
        raise AppError(ErrorCode.OTP_EXHAUSTED, "Verification attempts are exhausted.", 400)

    valid = verify_challenge_secret(
        secret=settings.session_secret.get_secret_value(),
        challenge_id=challenge.id,
        purpose=challenge.purpose,
        supplied_secret=code,
        expected_digest=challenge.verifier,
    )

    if not valid:
        challenge.attempts += 1
        exhausted = challenge.attempts >= settings.otp_max_attempts
        if exhausted:
            challenge.consumed_at = now
        await db.commit()
        raise AppError(
            ErrorCode.OTP_EXHAUSTED if exhausted else ErrorCode.OTP_INVALID,
            "The verification code is invalid.",
            400,
        )

    challenge.consumed_at = now
    proof = VerificationProof(
        challenge_id=challenge.id,
        purpose=challenge.purpose,
        bound_subject_type=challenge.bound_subject_type,
        bound_subject_id=challenge.bound_subject_id,
        bound_session_id=challenge.bound_session_id,
        bound_checkout_id=challenge.bound_checkout_id,
        expires_at=challenge.expires_at,
    )
    db.add(proof)
    await db.commit()
    await db.refresh(proof)
    return proof


async def _load_registration_proof(
    db: AsyncSession,
    *,
    proof_id: UUID,
    purpose: str,
    destination: str,
    bound_session_id: UUID | None = None,
) -> VerificationProof:
    row = (
        await db.execute(
            select(VerificationProof, VerificationChallenge)
            .join(
                VerificationChallenge,
                VerificationChallenge.id == VerificationProof.challenge_id,
            )
            .where(
                VerificationProof.id == proof_id,
                VerificationProof.purpose == purpose,
            )
            .with_for_update()
        )
    ).one_or_none()

    if row is None:
        raise AppError(ErrorCode.OTP_INVALID, "Verification proof is invalid.", 400)

    proof, challenge = row
    if (
        proof.expires_at <= utcnow()
        or proof.bound_subject_id is not None
        or challenge.phone != destination
        or (
            bound_session_id is not None
            and challenge.bound_session_id != bound_session_id
        )
    ):
        raise AppError(ErrorCode.OTP_INVALID, "Verification proof is invalid.", 400)

    return proof


async def register_customer(
    db: AsyncSession,
    data: RegisterRequest,
    *,
    bound_session_id: UUID | None = None,
) -> tuple[User, Customer]:
    email = normalize_email(str(data.email))
    phone = normalize_phone(data.phone)

    email_proof = await _load_registration_proof(
        db,
        proof_id=data.email_proof_id,
        purpose="REGISTER_EMAIL",
        destination=email,
        bound_session_id=bound_session_id,
    )
    phone_proof = await _load_registration_proof(
        db,
        proof_id=data.phone_proof_id,
        purpose="REGISTER_PHONE",
        destination=phone,
        bound_session_id=bound_session_id,
    )

    now = utcnow()
    user = User(
        email=email,
        password_hash=hash_password(data.password),
        account_type="CUSTOMER",
        state="ACTIVE",
        security_version=1,
    )
    db.add(user)
    await db.flush()

    customer = Customer(
        registered_user_id=user.id,
        preferred_locale=data.preferred_locale,
        state="ACTIVE",
    )
    db.add(customer)
    await db.flush()

    db.add_all(
        [
            CustomerContact(
                customer_id=customer.id,
                type="EMAIL",
                normalized_value=email,
                verified_at=now,
                binding_evidence_ref=str(email_proof.id),
            ),
            CustomerContact(
                customer_id=customer.id,
                type="PHONE",
                normalized_value=phone,
                verified_at=now,
                binding_evidence_ref=str(phone_proof.id),
            ),
        ]
    )

    email_proof.bound_subject_type = "USER"
    email_proof.bound_subject_id = user.id
    phone_proof.bound_subject_type = "USER"
    phone_proof.bound_subject_id = user.id

    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise AppError(
            ErrorCode.ACCOUNT_EXISTS,
            "The account cannot be created.",
            409,
        ) from exc

    await db.refresh(user)
    await db.refresh(customer)
    return user, customer


async def login(
    db: AsyncSession,
    *,
    email: str,
    password: str,
) -> tuple[User, Customer | None, str]:
    user = await db.scalar(
        select(User).where(User.email == normalize_email(email))
    )

    if (
        user is None
        or user.state != "ACTIVE"
        or user.password_hash is None
        or not verify_password(password, user.password_hash)
    ):
        raise AppError(
            ErrorCode.INVALID_CREDENTIALS,
            "The email or password is invalid.",
            401,
        )

    if user.account_type != "CUSTOMER":
        raise AppError(
            ErrorCode.MFA_REQUIRED,
            "Multi-factor authentication is required.",
            403,
        )

    if password_needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)

    now = utcnow()
    raw_token = generate_token()
    session = Session(
        user_id=user.id,
        token_hash=hash_token(raw_token),
        last_seen_at=now,
        absolute_expires_at=now + timedelta(hours=settings.session_ttl_hours),
        security_version=user.security_version,
    )
    user.last_login_at = now
    db.add(session)

    customer = await db.scalar(
        select(Customer).where(Customer.registered_user_id == user.id)
    )
    await db.commit()
    return user, customer, raw_token


async def request_staff_login_mfa(
    db: AsyncSession,
    *,
    email: str,
    password: str,
    sender: TestMessageSender,
    bound_session_id: UUID,
    request_ip_hash: str | None = None,
) -> VerificationChallenge:
    """Verify the password, then issue the owner's/staff member's MFA challenge."""
    user = await db.scalar(select(User).where(User.email == normalize_email(email)))
    if (
        user is None
        or user.account_type not in {"OWNER", "STAFF"}
        or user.state != "ACTIVE"
        or user.password_hash is None
        or not verify_password(password, user.password_hash)
    ):
        raise AppError(
            ErrorCode.INVALID_CREDENTIALS,
            "The email or password is invalid.",
            401,
        )
    factor = await db.scalar(
        select(MfaFactor).where(
            MfaFactor.user_id == user.id,
            MfaFactor.factor_type == "SMS",
            MfaFactor.provider_reference.is_not(None),
            MfaFactor.verified_at.is_not(None),
            MfaFactor.disabled_at.is_(None),
        )
    )
    if factor is None or factor.provider_reference is None:
        raise AppError(
            ErrorCode.MFA_REQUIRED,
            "A verified MFA factor is required.",
            403,
        )
    return await request_otp(
        db,
        purpose="STAFF_LOGIN_MFA",
        channel="SMS",
        destination=factor.provider_reference,
        sender=sender,
        bound_session_id=bound_session_id,
        bound_subject_type="USER",
        bound_subject_id=user.id,
        request_ip_hash=request_ip_hash,
    )


async def complete_staff_login_mfa(
    db: AsyncSession,
    *,
    challenge_id: UUID,
    code: str,
    bound_session_id: UUID,
) -> tuple[User, str]:
    proof = await verify_otp(
        db,
        challenge_id=challenge_id,
        code=code,
        bound_session_id=bound_session_id,
    )
    if proof.purpose != "STAFF_LOGIN_MFA" or proof.bound_subject_id is None:
        raise AppError(ErrorCode.OTP_INVALID, "The verification code is invalid.", 400)
    user = await db.scalar(
        select(User)
        .where(User.id == proof.bound_subject_id, User.state == "ACTIVE")
        .with_for_update()
    )
    if user is None or user.account_type not in {"OWNER", "STAFF"}:
        raise AppError(ErrorCode.OTP_INVALID, "The verification code is invalid.", 400)
    now = utcnow()
    raw_token = generate_token()
    db.add(
        Session(
            user_id=user.id,
            token_hash=hash_token(raw_token),
            last_seen_at=now,
            absolute_expires_at=now + timedelta(hours=settings.session_ttl_hours),
            security_version=user.security_version,
            elevation_until=now + timedelta(minutes=15),
        )
    )
    user.last_login_at = now
    await db.commit()
    return user, raw_token


async def logout(db: AsyncSession, raw_token: str | None) -> None:
    if raw_token:
        session = await db.scalar(
            select(Session)
            .where(Session.token_hash == hash_token(raw_token))
            .with_for_update()
        )
        if session is not None and session.revoked_at is None:
            session.revoked_at = utcnow()
            await db.commit()


async def request_password_reset(
    db: AsyncSession,
    *,
    email: str,
    sender: TestMessageSender,
) -> None:
    normalized = normalize_email(email)
    user = await db.scalar(
        select(User).where(
            User.email == normalized,
            User.state == "ACTIVE",
        )
    )

    # Always return the same API response.
    if user is None:
        return

    now = utcnow()
    await db.execute(
        update(VerificationChallenge)
        .where(
            VerificationChallenge.purpose == "PASSWORD_RESET",
            VerificationChallenge.bound_subject_id == user.id,
            VerificationChallenge.consumed_at.is_(None),
        )
        .values(consumed_at=now)
    )

    challenge_id = uuid4()
    token = generate_token()
    challenge = VerificationChallenge(
        id=challenge_id,
        purpose="PASSWORD_RESET",
        phone=normalized,
        bound_subject_type="USER",
        bound_subject_id=user.id,
        verifier=verification_digest(
            settings.session_secret.get_secret_value(),
            challenge_id,
            "PASSWORD_RESET",
            token,
        ),
        attempts=0,
        request_count=1,
        expires_at=now
        + timedelta(minutes=settings.password_reset_expiry_minutes),
    )
    db.add(challenge)
    await db.commit()
    try:
        await sender.send(
            destination=normalized,
            template="PASSWORD_RESET",
            secret=token,
            challenge_id=challenge_id,
        )
    except Exception:
        challenge.consumed_at = utcnow()
        await db.commit()
        raise


async def complete_password_reset(
    db: AsyncSession,
    *,
    challenge_id: UUID,
    token: str,
    new_password: str,
) -> None:
    challenge = await db.scalar(
        select(VerificationChallenge)
        .where(
            VerificationChallenge.id == challenge_id,
            VerificationChallenge.purpose == "PASSWORD_RESET",
        )
        .with_for_update()
    )

    now = utcnow()
    if (
        challenge is None
        or challenge.consumed_at is not None
        or challenge.expires_at <= now
        or challenge.bound_subject_id is None
    ):
        raise AppError(ErrorCode.OTP_INVALID, "The reset token is invalid.", 400)

    if not verify_challenge_secret(
        secret=settings.session_secret.get_secret_value(),
        challenge_id=challenge.id,
        purpose=challenge.purpose,
        supplied_secret=token,
        expected_digest=challenge.verifier,
    ):
        challenge.attempts += 1
        if challenge.attempts >= settings.otp_max_attempts:
            challenge.consumed_at = now
        await db.commit()
        raise AppError(ErrorCode.OTP_INVALID, "The reset token is invalid.", 400)

    user = await db.scalar(
        select(User)
        .where(User.id == challenge.bound_subject_id)
        .with_for_update()
    )
    if user is None:
        raise AppError(ErrorCode.OTP_INVALID, "The reset token is invalid.", 400)

    user.password_hash = hash_password(new_password)
    user.security_version += 1
    challenge.consumed_at = now

    await db.execute(
        update(Session)
        .where(
            Session.user_id == user.id,
            Session.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    await db.commit()
