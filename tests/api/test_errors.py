from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import settings
from app.errors import AppError, ErrorCode, register_exception_handlers
from app.integrations.messaging import DeliveredMessage, message_sender
from app.middleware import RequestContextMiddleware
from app.routes.auth import _development_message_code


def test_controlled_error_uses_documented_top_level_shape() -> None:
    test_app = FastAPI()
    test_app.add_middleware(RequestContextMiddleware)
    register_exception_handlers(test_app)

    @test_app.get("/conflict")
    async def conflict() -> None:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The record changed.",
            409,
            current_version=8,
        )

    response = TestClient(test_app).get("/conflict")

    assert response.status_code == 409
    assert response.json() == {
        "code": "VERSION_CONFLICT",
        "message": "The record changed.",
        "field_errors": [],
        "retryable": False,
        "request_id": response.headers["X-Request-ID"],
        "current_version": 8,
    }


def test_session_authenticated_mutation_requires_matching_csrf_and_origin() -> None:
    test_app = FastAPI()
    test_app.add_middleware(RequestContextMiddleware)

    @test_app.post("/mutation")
    async def mutation() -> dict[str, bool]:
        return {"ok": True}

    client = TestClient(test_app)
    client.cookies.set(settings.session_cookie_name, "session-token")
    rejected = client.post("/mutation")
    assert rejected.status_code == 403
    assert rejected.json()["code"] == ErrorCode.CSRF_INVALID

    csrf = "csrf-token"
    client.cookies.set(settings.csrf_cookie_name, csrf)
    accepted = client.post(
        "/mutation",
        headers={
            "X-CSRF-Token": csrf,
            "Origin": settings.cors_origins[0],
        },
    )
    assert accepted.status_code == 200
    assert accepted.json() == {"ok": True}

    same_origin = client.post(
        "/mutation",
        headers={
            "X-CSRF-Token": csrf,
            "Origin": "http://testserver",
        },
    )
    assert same_origin.status_code == 200


def test_app_error_can_return_retry_after_header() -> None:
    test_app = FastAPI()
    register_exception_handlers(test_app)

    @test_app.get("/limited")
    async def limited() -> None:
        raise AppError(
            ErrorCode.OTP_RATE_LIMITED,
            "Too many requests.",
            429,
            retryable=True,
            headers={"Retry-After": "60"},
        )

    response = TestClient(test_app).get("/limited")
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "60"


def test_message_code_is_exposed_only_for_local_development(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    challenge_id = uuid4()
    message_sender.messages.append(
        DeliveredMessage(
            destination="+213555000000",
            template="STAFF_LOGIN_MFA",
            secret="123456",
            challenge_id=challenge_id,
        )
    )
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "messaging_mode", "test")
    assert _development_message_code(challenge_id) == "123456"

    monkeypatch.setattr(settings, "environment", "staging")
    assert _development_message_code(challenge_id) is None
    message_sender.clear()
