from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.errors import AppError, ErrorCode, register_exception_handlers
from app.middleware import RequestContextMiddleware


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
