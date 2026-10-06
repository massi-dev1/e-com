"""Request IDs, safe logging, timing, and baseline security headers."""

import json
import logging
import time
import uuid
from urllib.parse import urlsplit

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

from app.config import settings
from app.errors import ErrorCode, error_body
from app.observability import observe_request
from app.security import verify_csrf_token

logger = logging.getLogger("app.request")

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
}
API_DOCS_CONTENT_SECURITY_POLICY = (
    "default-src 'none'; "
    "base-uri 'none'; "
    "frame-ancestors 'none'; "
    "connect-src 'self'; "
    "font-src 'self' data: https://fonts.gstatic.com; "
    "img-src 'self' data: https://fastapi.tiangolo.com; "
    "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com"
)
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _origin_allowed(origin: str | None, *, request_origin: str) -> bool:
    if origin is None:
        return True
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return False
    normalized = f"{parsed.scheme}://{parsed.netloc}"
    return normalized == request_origin or normalized in settings.cors_origins


def _safe_request_id(candidate: str | None) -> str:
    """Accept only UUID request IDs so untrusted text cannot enter logs."""
    if candidate:
        try:
            return str(uuid.UUID(candidate))
        except (ValueError, AttributeError):
            pass
    return str(uuid.uuid4())


class RequestContextMiddleware(BaseHTTPMiddleware):
    @staticmethod
    def _security_headers_for_path(path: str) -> dict[str, str]:
        headers = SECURITY_HEADERS.copy()
        if path in {"/docs", "/docs/oauth2-redirect", "/redoc"}:
            headers["Content-Security-Policy"] = API_DOCS_CONTENT_SECURITY_POLICY
        return headers

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        request_id = _safe_request_id(request.headers.get("X-Request-ID"))
        request.state.request_id = request_id
        started_at = time.perf_counter()

        hostname = request.url.hostname or ""
        if "*" not in settings.trusted_hosts and hostname not in settings.trusted_hosts:
            response = Response(
                status_code=400,
                media_type="application/json",
                content=json.dumps(
                    error_body(
                        code="INVALID_HOST",
                        message="The request host is not allowed.",
                        field_errors=[],
                        retryable=False,
                        request_id=request_id,
                    )
                ),
            )
            response.headers["X-Request-ID"] = request_id
            for name, value in self._security_headers_for_path(request.url.path).items():
                response.headers.setdefault(name, value)
            return response

        if request.method in UNSAFE_METHODS and (
            request.cookies.get(settings.session_cookie_name)
            or request.cookies.get(settings.guest_session_cookie_name)
        ):
            cookie_token = request.cookies.get(settings.csrf_cookie_name)
            header_token = request.headers.get("X-CSRF-Token")
            origin = request.headers.get("Origin")
            request_origin = f"{request.url.scheme}://{request.url.netloc}"
            if (
                not cookie_token
                or not header_token
                or not verify_csrf_token(cookie_token, header_token)
                or not _origin_allowed(origin, request_origin=request_origin)
            ):
                response = Response(
                    status_code=403,
                    media_type="application/json",
                    content=json.dumps(
                        error_body(
                            code=str(ErrorCode.CSRF_INVALID),
                            message="The request could not be verified.",
                            field_errors=[],
                            retryable=False,
                            request_id=request_id,
                        )
                    ),
                )
                response.headers["X-Request-ID"] = request_id
                for name, value in self._security_headers_for_path(request.url.path).items():
                    response.headers.setdefault(name, value)
                return response

        response = await call_next(request)
        duration_ms = (time.perf_counter() - started_at) * 1000
        observe_request(request.method, request.url.path, response.status_code, duration_ms)

        logger.info(
            "request_complete",
            extra={
                "http_method": request.method,
                "http_path": request.url.path,
                "http_status": response.status_code,
                "duration_ms": round(duration_ms, 1),
                "request_id": request_id,
            },
        )

        response.headers["X-Request-ID"] = request_id
        response.headers["X-Process-Time-Ms"] = f"{duration_ms:.1f}"
        for name, value in self._security_headers_for_path(request.url.path).items():
            response.headers.setdefault(name, value)
        if settings.cookie_secure:
            response.headers.setdefault(
                "Strict-Transport-Security",
                "max-age=31536000; includeSubDomains",
            )
        return response
