"""Stable application errors and safe FastAPI error translation."""

from __future__ import annotations

import logging
import uuid
from enum import StrEnum
from typing import Any

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

logger = logging.getLogger("app.errors")


class ErrorCode(StrEnum):
    """Foundation codes; domain modules add their documented codes later."""

    VALIDATION_ERROR = "VALIDATION_ERROR"
    VERSION_CONFLICT = "VERSION_CONFLICT"
    IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"
    DEPENDENCY_UNAVAILABLE = "DEPENDENCY_UNAVAILABLE"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    AUTH_REQUIRED = "AUTH_REQUIRED"
    INVALID_CREDENTIALS = "INVALID_CREDENTIALS"
    ACCOUNT_EXISTS = "ACCOUNT_EXISTS"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    RESOURCE_NOT_FOUND = "RESOURCE_NOT_FOUND"
    OTP_INVALID = "OTP_INVALID"
    OTP_EXPIRED = "OTP_EXPIRED"
    OTP_EXHAUSTED = "OTP_EXHAUSTED"
    OTP_RATE_LIMITED = "OTP_RATE_LIMITED"
    SETTINGS_INCOMPLETE = "SETTINGS_INCOMPLETE"
    POLICY_CONFLICT = "POLICY_CONFLICT"
    INSUFFICIENT_STOCK = "INSUFFICIENT_STOCK"
    RESERVATION_EXISTS = "RESERVATION_EXISTS"
    CSRF_INVALID = "CSRF_INVALID"
    REQUEST_IN_PROGRESS = "REQUEST_IN_PROGRESS"
    MFA_REQUIRED = "MFA_REQUIRED"


class ErrorResponse(BaseModel):
    code: str
    message: str
    field_errors: list[dict[str, Any]] = Field(default_factory=list)
    retryable: bool = False
    request_id: str
    current_version: int | None = None


class AppError(Exception):
    """Controlled application failure safe to return to an API client."""

    def __init__(
        self,
        code: str | ErrorCode,
        message: str,
        http_status: int = status.HTTP_400_BAD_REQUEST,
        *,
        field_errors: list[dict[str, Any]] | None = None,
        retryable: bool = False,
        current_version: int | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.code = str(code)
        self.message = message
        self.http_status = http_status
        self.field_errors = field_errors or []
        self.retryable = retryable
        self.current_version = current_version
        self.headers = headers or {}
        super().__init__(message)


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", str(uuid.uuid4()))


def error_body(
    *,
    code: str,
    message: str,
    field_errors: list[dict[str, Any]],
    retryable: bool,
    request_id: str,
    current_version: int | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "code": code,
        "message": message,
        "field_errors": field_errors,
        "retryable": retryable,
        "request_id": request_id,
    }
    if current_version is not None:
        body["current_version"] = current_version
    return body


def register_exception_handlers(app: FastAPI) -> None:
    """Install the one documented error format for every API failure."""

    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.http_status,
            headers=exc.headers,
            content=error_body(
                code=exc.code,
                message=exc.message,
                field_errors=exc.field_errors,
                retryable=exc.retryable,
                request_id=_request_id(request),
                current_version=exc.current_version,
            ),
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        field_errors = [
            {
                "path": ".".join(str(part) for part in error.get("loc", [])),
                "code": error.get("type", "INVALID"),
            }
            for error in exc.errors()
        ]
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content=error_body(
                code=ErrorCode.VALIDATION_ERROR,
                message="The request is invalid.",
                field_errors=field_errors,
                retryable=False,
                request_id=_request_id(request),
            ),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled request error", extra={"request_id": _request_id(request)})
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=error_body(
                code=ErrorCode.INTERNAL_ERROR,
                message="An unexpected error occurred.",
                field_errors=[],
                retryable=False,
                request_id=_request_id(request),
            ),
        )

    @app.exception_handler(HTTPException)
    async def handle_http_error(request: Request, exc: HTTPException) -> JSONResponse:
        code = {
            401: ErrorCode.AUTH_REQUIRED,
            403: ErrorCode.PERMISSION_DENIED,
            404: ErrorCode.RESOURCE_NOT_FOUND,
            405: "METHOD_NOT_ALLOWED",
        }.get(exc.status_code, "HTTP_ERROR")
        return JSONResponse(
            status_code=exc.status_code,
            headers=exc.headers,
            content=error_body(
                code=str(code),
                message=str(exc.detail) if isinstance(exc.detail, str) else "The request failed.",
                field_errors=[],
                retryable=False,
                request_id=_request_id(request),
            ),
        )
