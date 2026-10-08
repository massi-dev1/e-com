import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse

from app.config import settings
from app.database import dispose_engine
from app.errors import ErrorResponse, register_exception_handlers
from app.middleware import RequestContextMiddleware
from app.observability import configure_logging, render_metrics
from app.rabbitmq import close_rabbitmq
from app.redis_client import close_redis
from app.routes import api_router
from app.routes.health import router as health_router

configure_logging(debug=settings.debug)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    yield
    await close_redis()
    await close_rabbitmq()
    await dispose_engine()


app = FastAPI(
    title=settings.app_name,
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None if settings.is_production else "/redoc",
    responses={
        400: {"model": ErrorResponse},
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        409: {"model": ErrorResponse},
        422: {"model": ErrorResponse},
        429: {"model": ErrorResponse},
        500: {"model": ErrorResponse},
        503: {"model": ErrorResponse},
    },
)

app.add_middleware(RequestContextMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=[
        "Accept",
        "Content-Type",
        "Idempotency-Key",
        "X-CSRF-Token",
        "X-Order-Access-Token",
        "X-Request-ID",
    ],
    expose_headers=["X-CSRF-Token", "X-Request-ID", "X-Process-Time-Ms"],
)

register_exception_handlers(app)
app.include_router(health_router)
app.include_router(api_router)


if not settings.is_production:
    @app.get("/docs", include_in_schema=False)
    async def swagger_ui() -> HTMLResponse:
        """Serve Swagger with automatic double-submit CSRF support."""
        base = get_swagger_ui_html(
            openapi_url=app.openapi_url,
            title=f"{app.title} - Swagger UI",
        )
        html = base.body.decode("utf-8")
        marker = f"url: '{app.openapi_url}',"
        cookie_name = json.dumps(settings.csrf_cookie_name)
        interceptor = f"""
        requestInterceptor: (request) => {{
            const cookieName = {cookie_name};
            const prefix = `${{cookieName}}=`;
            const cookie = document.cookie
                .split('; ')
                .find((item) => item.startsWith(prefix));
            if (cookie) {{
                request.headers['X-CSRF-Token'] = decodeURIComponent(
                    cookie.slice(prefix.length)
                );
            }}
            return request;
        }},
        """
        if marker not in html:
            raise RuntimeError("Swagger UI template changed; CSRF interceptor missing")
        return HTMLResponse(html.replace(marker, marker + interceptor, 1))


@app.get("/metrics", include_in_schema=False)
async def metrics() -> Response:
    return Response(render_metrics(), media_type="text/plain; version=0.0.4")
