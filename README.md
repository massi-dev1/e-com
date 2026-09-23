# Algerian COD Backend

FastAPI backend for one merchant installation, using PostgreSQL, RabbitMQ/Celery, Redis, and private S3-compatible object storage.

## Current state

The solo-developer project structure is in place. Existing `main.py`, configuration, and asynchronous SQLAlchemy code were preserved and moved from `src/commerce` into `app`.

## Development

1. Copy `.env.example` to `.env` and provide development-only values.
2. Install the project and development dependencies.
3. Start supporting services with `docker compose up postgres rabbitmq redis minio`.
4. Run the API with `uvicorn app.main:app --reload`.
5. Run tests with `pytest`.

Copy the five approved specification files into `docs/specs/` before implementing business modules.
