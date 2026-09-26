# Algerian COD Backend

FastAPI backend for one Algerian COD merchant installation. PostgreSQL is the authority; RabbitMQ/Celery, Redis, and private S3-compatible storage support asynchronous work and acceleration.

## Current state

Day 0 is preserved at Alembic revision `47cdbbf91b02`. The Day 1 runtime foundation includes application assembly, safe configuration, health endpoints, errors/middleware, security and money primitives, idempotency, inbox/outbox foundations, initial catalog/inventory/finance service boundaries, and an isolated PostgreSQL test setup.

## Local development without Docker

Requirements: Python 3.12+, `uv`, and a local PostgreSQL service.

1. Copy `.env.example` to `.env` and set development-only credentials.
2. Keep `DATABASE_URL` pointed at `ecomdb`.
3. Optionally set `TEST_DATABASE_URL`; its database name must end in `_test`.
4. Install locked dependencies with `uv sync --extra dev`.
5. Apply migrations with `.\scripts\migrate.ps1`.
6. Start the API with `.\scripts\dev.ps1`. This launcher selects the event loop required by async psycopg on Windows.
7. Open `/health/live`, `/health/ready`, or `/docs` on `http://127.0.0.1:8000`.
8. Run the complete test suite with `.\scripts\test.ps1`.

Redis and RabbitMQ readiness checks are disabled by default. Enable them only when those services are required and running. Live courier, messaging, storage, and Meta modes remain disabled until their external gates pass.
