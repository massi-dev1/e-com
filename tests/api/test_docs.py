from fastapi.testclient import TestClient

from app.config import settings
from app.main import app


def test_swagger_injects_csrf_cookie_into_request_header() -> None:
    response = TestClient(app).get("/docs")

    assert response.status_code == 200
    assert "requestInterceptor" in response.text
    assert settings.csrf_cookie_name in response.text
    assert "X-CSRF-Token" in response.text
