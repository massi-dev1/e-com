"""Password, opaque-token, CSRF, and cookie security primitives."""

import hashlib
import hmac
import secrets
import uuid
from typing import Any

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    if not password:
        raise ValueError("password must not be empty")
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def password_needs_rehash(password_hash: str) -> bool:
    try:
        return _hasher.check_needs_rehash(password_hash)
    except InvalidHashError:
        return True


def generate_token(nbytes: int = 32) -> str:
    if nbytes < 16:
        raise ValueError("security tokens must contain at least 16 random bytes")
    return secrets.token_urlsafe(nbytes)


def hash_token(token: str) -> str:
    """Hash a high-entropy opaque token before database storage."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def constant_time_equals(left: str, right: str) -> bool:
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def generate_csrf_token() -> str:
    return generate_token(32)


def verify_csrf_token(cookie_token: str, header_token: str) -> bool:
    return constant_time_equals(cookie_token, header_token)


def session_cookie_options(*, secure: bool) -> dict[str, Any]:
    """Central cookie policy used by the identity routes on Day 2."""
    return {
        "httponly": True,
        "secure": secure,
        "samesite": "lax",
        "path": "/",
    }


#otp
def generate_otp() -> str:
    """Generate the specification-required six-digit OTP."""
    return f"{secrets.randbelow(1_000_000):06d}"


def verification_digest(
    secret: str,
    challenge_id: uuid.UUID,
    purpose: str,
    supplied_secret: str,
) -> str:
    """HMAC prevents offline brute-force attacks against six-digit OTPs."""
    message = f"{challenge_id}:{purpose}:{supplied_secret}".encode()
    return hmac.new(
        secret.encode(),
        message,
        hashlib.sha256,
    ).hexdigest()


def protected_context_hash(secret: str, namespace: str, value: str) -> str:
    """Create a non-reversible stable key for abuse limits and correlations."""
    return hmac.new(
        secret.encode(),
        f"{namespace}:{value}".encode(),
        hashlib.sha256,
    ).hexdigest()


def verify_challenge_secret(
    *,
    secret: str,
    challenge_id: uuid.UUID,
    purpose: str,
    supplied_secret: str,
    expected_digest: str,
) -> bool:
    calculated = verification_digest(
        secret,
        challenge_id,
        purpose,
        supplied_secret,
    )
    return hmac.compare_digest(calculated, expected_digest)
