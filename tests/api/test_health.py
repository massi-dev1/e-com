import json

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.routes import health


def test_health_live() -> None:
    response = TestClient(app).get("/health/live")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_health_live_has_request_and_security_headers() -> None:
    response = TestClient(app).get("/health/live", headers={"X-Request-ID": "not-safe"})

    assert response.status_code == 200
    assert response.headers["X-Request-ID"] != "not-safe"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Content-Security-Policy"] == (
        "default-src 'none'; frame-ancestors 'none'"
    )


def test_swagger_docs_allow_required_assets_and_openapi_schema() -> None:
    client = TestClient(app)

    docs_response = client.get("/docs")
    assert docs_response.status_code == 200
    assert "https://cdn.jsdelivr.net" in docs_response.headers["Content-Security-Policy"]
    assert "'unsafe-inline'" in docs_response.headers["Content-Security-Policy"]
    assert "url: '/openapi.json'" in docs_response.text

    schema_response = client.get("/openapi.json")
    assert schema_response.status_code == 200
    assert schema_response.json()["openapi"]
    assert schema_response.headers["Content-Security-Policy"] == (
        "default-src 'none'; frame-ancestors 'none'"
    )


def test_health_live_does_not_touch_database(monkeypatch) -> None:
    def fail_if_called():
        raise AssertionError("liveness must not create a database session")

    monkeypatch.setattr(health, "SessionLocal", fail_if_called)
    response = TestClient(app).get("/health/live")

    assert response.status_code == 200


@pytest.mark.asyncio
async def test_health_ready_uses_postgresql(migrated_test_database: None) -> None:
    response = await health.ready()

    assert response.status_code == 200
    assert json.loads(response.body) == {"status": "ready"}


def test_health_ready_returns_coarse_503(monkeypatch) -> None:
    class BrokenSession:
        async def __aenter__(self):
            raise ConnectionError("private database detail")

        async def __aexit__(self, *_):
            return None

    monkeypatch.setattr(health, "SessionLocal", BrokenSession)
    response = TestClient(app).get("/health/ready")

    assert response.status_code == 503
    assert response.json()["code"] == "DEPENDENCY_UNAVAILABLE"
    assert response.json()["retryable"] is True
    assert "private database detail" not in response.text
