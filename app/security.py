"""Password, opaque-token, CSRF, and cookie security primitives."""

import hashlib
import hmac
import secrets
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
