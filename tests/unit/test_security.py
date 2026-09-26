import pytest

from app.security import (
    generate_csrf_token,
    generate_token,
    hash_password,
    hash_token,
    session_cookie_options,
    verify_csrf_token,
    verify_password,
)


def test_password_hashing_and_verification() -> None:
    password = "correct horse battery staple"
    password_hash = hash_password(password)

    assert password not in password_hash
    assert verify_password(password, password_hash)
    assert not verify_password("wrong", password_hash)


def test_opaque_tokens_are_random_and_stored_as_hashes() -> None:
    first = generate_token()
    second = generate_token()

    assert first != second
    assert hash_token(first) != first
    assert hash_token(first) == hash_token(first)


def test_short_security_tokens_are_rejected() -> None:
    with pytest.raises(ValueError):
        generate_token(8)


def test_csrf_and_cookie_defaults() -> None:
    token = generate_csrf_token()
    assert verify_csrf_token(token, token)
    assert not verify_csrf_token(token, generate_csrf_token())
    assert session_cookie_options(secure=True) == {
        "httponly": True,
        "secure": True,
        "samesite": "lax",
        "path": "/",
    }
