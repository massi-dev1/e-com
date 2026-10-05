# Algerian COD Backend

FastAPI backend for one Algerian COD merchant installation. PostgreSQL is the authority; RabbitMQ/Celery, Redis, and private S3-compatible storage support asynchronous work and acceleration.

## Current state

The Day 1-2 foundation includes application assembly, stable errors and OpenAPI security, CSRF/session controls, owner bootstrap and MFA, versioned configuration and policies, activation gates, catalog/media/pricing, inventory, finance calculations, idempotency, and transactional inbox/outbox delivery. PostgreSQL integration tests exercise migrations, concurrency, and database-enforced immutability.

## Local development without Docker

Requirements: Python 3.12+, the `fastapienv` virtual environment, and a local PostgreSQL service.

1. Copy `.env.example` to `.env` and set development-only credentials.
2. Keep `DATABASE_URL` pointed at `ecomdb`.
3. Optionally set `TEST_DATABASE_URL`; its database name must end in `_test`.
4. Activate `fastapienv` and install the project with `python -m pip install -e ".[dev]"` if needed.
5. Apply migrations with `.\scripts\migrate.ps1`.
6. Create the first owner once with `python .\scripts\bootstrap_owner.py`. The prompt keeps credentials out of shell history and creates the owner role, permission catalog, verified SMS MFA factor, and audit event.
7. Start the API with `.\scripts\dev.ps1`. This launcher selects the event loop required by async psycopg on Windows.
8. Open `/health/live`, `/health/ready`, `/metrics`, or `/docs` on `http://127.0.0.1:8000`.
9. Run the complete test suite with `.\scripts\test.ps1`.

Redis and RabbitMQ readiness checks are disabled by default. Enable them only when those services are required and running. Store activation requires published configuration, policies, operational prerequisites, and approved external-gate evidence. Live courier, messaging, storage, and Meta modes remain disabled until their applicable gates pass.
