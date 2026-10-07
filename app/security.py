"""Password, opaque-token, CSRF, and cookie security primitives."""

import base64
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


# otp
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


def seal_value(secret: str, plaintext: str, *, context: str) -> str:
    """Encrypt a small configuration secret and authenticate the ciphertext.

    This intentionally uses only the deployment secret and Python's standard
    library so courier credentials never need to be stored as plaintext.
    """
    nonce = secrets.token_bytes(16)
    raw = plaintext.encode("utf-8")
    key = hmac.new(secret.encode(), context.encode(), hashlib.sha256).digest()
    stream = bytearray()
    counter = 0
    while len(stream) < len(raw):
        stream.extend(hmac.new(key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest())
        counter += 1
    ciphertext = bytes(left ^ right for left, right in zip(raw, stream[: len(raw)], strict=True))
    tag = hmac.new(key, nonce + ciphertext, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(nonce + ciphertext + tag).decode("ascii")


def unseal_value(secret: str, value: str, *, context: str) -> str:
    try:
        packed = base64.urlsafe_b64decode(value.encode("ascii"))
    except (ValueError, UnicodeError) as exc:
        raise ValueError("invalid encrypted value") from exc
    if len(packed) < 48:
        raise ValueError("invalid encrypted value")
    nonce, ciphertext, tag = packed[:16], packed[16:-32], packed[-32:]
    key = hmac.new(secret.encode(), context.encode(), hashlib.sha256).digest()
    expected = hmac.new(key, nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise ValueError("invalid encrypted value")
    stream = bytearray()
    counter = 0
    while len(stream) < len(ciphertext):
        stream.extend(hmac.new(key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest())
        counter += 1
    return bytes(
        left ^ right for left, right in zip(ciphertext, stream[: len(ciphertext)], strict=True)
    ).decode("utf-8")


def seal_secret(secret: str, plaintext: str) -> str:
    """Backward-compatible courier credential encryption."""
    return seal_value(secret, plaintext, context="courier-credentials")


def unseal_secret(secret: str, value: str) -> str:
    """Backward-compatible courier credential decryption."""
    return unseal_value(secret, value, context="courier-credentials")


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
