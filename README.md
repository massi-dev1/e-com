# Algerian COD Backend

[![backend-ci](https://github.com/massi-dev1/e-com/actions/workflows/ci.yml/badge.svg)](https://github.com/massi-dev1/e-com/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.12%2B-blue)
![FastAPI](https://img.shields.io/badge/API-FastAPI-009688)
![PostgreSQL](https://img.shields.io/badge/database-PostgreSQL-336791)

A backend for **one Algerian cash-on-delivery (COD) merchant**: catalog, stock, checkout, delivery, returns and money tracking behind a REST API. Each business runs its own installation. No frontend is included.

## Features

| Area | What it covers |
|---|---|
| **Catalog** | Products, variants, media, pricing |
| **Inventory** | Receipts, transfers, adjustments, cart holds, order allocations |
| **Checkout** | Signed quotes, phone verification, risk review, idempotent orders |
| **Delivery** | Wilayas and communes, shipping rates, shipments, tracking |
| **After sales** | Returns, exchanges, refunds |
| **Finance** | Append-only double-entry ledger, settlements, expenses |
| **Engagement** | Rewards, notifications, documents, reports |
| **Security** | Owner MFA, staff permissions, CSRF protection, audit log |

## Architecture

A modular monolith with separate worker processes. PostgreSQL is the single source of truth.

```mermaid
flowchart LR
    client["Storefront and admin apps<br/>(not included)"] -->|"REST /api/v1"| api["FastAPI"]
    api --> db[("PostgreSQL")]
    api -.->|"optional readiness check"| redis[("Redis")]
    dispatcher["Outbox dispatcher"] -->|"polls outbox rows"| db
    dispatcher -->|"publishes events"| mq["RabbitMQ<br/>commerce.events"]
    mq -.->|"consumer not wired yet"| worker["Celery worker"]
```

### Reliable events (transactional outbox)

A business change and its event are saved in the **same transaction**, so a committed change never loses its event.

```mermaid
sequenceDiagram
    participant A as API
    participant P as PostgreSQL
    participant D as Dispatcher
    participant Q as RabbitMQ

    A->>P: Save change + outbox row (one transaction)
    D->>P: Claim pending rows (SKIP LOCKED)
    D->>Q: Publish persistent message
    alt success
        D->>P: Mark PUBLISHED
    else failure
        D->>P: Retry with backoff, dead-letter after 8 attempts
    end
```

Delivery is at-least-once, so consumers must tolerate duplicates.

## Order lifecycle

### Order decision

```mermaid
stateDiagram-v2
    direction LR
    state "Checkout" as checkout
    checkout --> CONFIRMED: low risk
    checkout --> PENDING_REVIEW: flagged
    PENDING_REVIEW --> CONFIRMED: staff confirms
    CONFIRMED --> PENDING_REVIEW: staff holds
    PENDING_REVIEW --> STOCK_RECHECK_REQUIRED: stock no longer available
    STOCK_RECHECK_REQUIRED --> CONFIRMED: confirmed again
    CONFIRMED --> CANCELLED: full cancellation
    PENDING_REVIEW --> CANCELLED: full cancellation
```

### Parcel journey

The usual path of a shipment. Payment, settlement and refunds are tracked separately from delivery.

```mermaid
flowchart LR
    READY --> HANDED_OVER --> IN_TRANSIT
    IN_TRANSIT --> OUT_FOR_DELIVERY
    IN_TRANSIT --> STOPDESK["AVAILABLE_AT_STOPDESK"]
    OUT_FOR_DELIVERY --> DELIVERED
    STOPDESK --> DELIVERED
    OUT_FOR_DELIVERY --> FAILED["REFUSED or DELIVERY_FAILED"]
    STOPDESK --> FAILED
    FAILED --> RTO_IN_TRANSIT --> RTO_RECEIVED
    IN_TRANSIT --> INCIDENT["LOST or DAMAGED"]
```

## Quick start (Docker)

```bash
git clone https://github.com/massi-dev1/e-com.git
cd e-com
cp .env.example .env        # then change the passwords and SESSION_SECRET

docker compose up -d --build
docker compose exec api alembic upgrade head
docker compose exec api python scripts/bootstrap_owner.py
```

| Service | URL |
|---|---|
| API docs (Swagger) | http://localhost:8000/docs |
| Health | http://localhost:8000/health/ready |
| RabbitMQ console | http://localhost:15672 |
| MinIO console | http://localhost:9001 |

> The Compose file is for development only. It uses default passwords and exposes database ports.

<details>
<summary><b>Run without Docker (Windows, PowerShell)</b></summary>

You need Python 3.12+ and a local PostgreSQL.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
Copy-Item .env.example .env       # set DATABASE_URL

.\scripts\migrate.ps1
python .\scripts\bootstrap_owner.py
.\scripts\dev.ps1
```

</details>

## Tests

Tests run against a real PostgreSQL database whose name ends in `_test`.

```bash
ruff check .
pytest
```

## Project layout

```text
app/
├── routes/         HTTP endpoints (thin)
├── services/       business rules and transactions
├── models/         SQLAlchemy tables
├── schemas/        request and response models
└── integrations/   courier, messaging, storage, Meta adapters
migrations/         Alembic revisions
tests/              unit, API and integration tests
docs/specs/         product and technical specifications
operations/         backup, monitoring, runbooks
```

## Project status

Under development, **not production ready**.

- Live courier, messaging, storage and Meta providers are disabled.
- Celery tasks exist, but nothing queues them yet.
- No scheduled job expires stock reservations yet.
- The reverse proxy (TLS) configuration is still to be written.

## Documentation

- [Specifications: read this first](docs/specs/00_READ_FIRST.md)
- [API conventions](docs/api.md)
- [Database](docs/database.md)
- [Design decisions](docs/decisions.md)
- [ERD (PDF)](erd.pdf)
