\# Final Simple Structure for the Algerian COD Backend



The proposed structure is suitable for a solo developer. The version below keeps it shallow and adds only the missing pieces required by the specification.



\## Important corrections



1\. The real filename is `\_\_init\_\_.py`, not `\*\*init\*\*.py`.

2\. Use normal underscores in filenames: `catalog\_inventory.py`, not `catalog\\\_inventory.py`.

3\. `app/models/\_\_init\_\_.py` must import every model module so Alembic can see all table metadata.

4\. Alembic `env.py` must import `app.models`, not only `Base`, before reading `Base.metadata`.

5\. A configuration service is required for business profile, settings versions, policies, publication, and store activation.

6\. Idempotency needs a dedicated helper because checkout, invitations, shipments, refunds, and imports require it.

7\. Request IDs, safe logging, CORS/origin protection, and security headers need one middleware file.

8\. Structured logs, metrics, and tracing need a small observability file.

9\. The transactional outbox needs a dispatcher process, not only helper functions.

10\. The dependency lockfile, `.dockerignore`, Arabic/French template folders, and real health test are missing.



\## Recommended structure



```text

algerian-cod-backend/

├── app/

│   ├── \_\_init\_\_.py

│   ├── main.py

│   │   # Create FastAPI, install middleware/error handlers, include routers, and expose the app.

│   ├── config.py

│   │   # Pydantic Settings; read environment variables and secret references.

│   ├── database.py

│   │   # Synchronous SQLAlchemy engine, session factory, get\_db, and transaction helpers.

│   ├── dependencies.py

│   │   # Current customer/staff, database session, permissions, and request context.

│   ├── middleware.py

│   │   # Request IDs, safe request logging, CORS/origin/CSRF support, security headers, timing.

│   ├── observability.py

│   │   # Structured logging, OpenTelemetry, and Prometheus setup.

│   ├── security.py

│   │   # Passwords, session/token hashes, OTP verifiers, MFA, cookies, and CSRF helpers.

│   ├── errors.py

│   │   # Stable error codes and conversion to the required API error response.

│   ├── permissions.py

│   │   # Deny-by-default permissions, scopes, ownership, and protected owner operations.

│   ├── idempotency.py

│   │   # Idempotency key, request hash, replay, conflict, and same-transaction record handling.

│   ├── common.py

│   │   # Money, UUID, UTC time, pagination, optimistic version, and other small shared types.

│   │

│   ├── models/

│   │   ├── \_\_init\_\_.py

│   │   │   # Import every model file below so Alembic discovers every table.

│   │   ├── base.py

│   │   │   # Your own Base and approved ID/version/timestamp mixins.

│   │   ├── configuration.py

│   │   │   # business\_profile, verified\_domains, configuration\_versions, policy\_versions.

│   │   ├── identity.py

│   │   │   # Users, customers, contacts, sessions, MFA, recovery, roles, permissions,

│   │   │   # invitations, verification challenges/proofs, and consent records.

│   │   ├── catalog\_inventory.py

│   │   │   # Catalog, prices, stock, inventory movements/receipts, carts, reservations,

│   │   │   # order allocations, and checkout quotes.

│   │   ├── orders\_shipping.py

│   │   │   # Orders/lines/events/amendments/notes, geography, courier configuration,

│   │   │   # rates, pickup points, shipments/items/events/operations, and claims.

│   │   ├── returns.py

│   │   │   # Return cases/items, inspections, exchanges, and repair cases.

│   │   ├── finance.py

│   │   │   # Accounts/journal, payments, COD, courier charges, settlements, remittances,

│   │   │   # credits, refunds, store credit, expenses, ad spend, allocations, periods.

│   │   ├── engagement.py

│   │   │   # Rewards/coupons, risk, wishlist, restock subscriptions, suggestions,

│   │   │   # notifications, marketing events, attribution/visits, and documents.

│   │   └── governance.py

│   │       # Privacy, legal holds, processing records/access logs, audit, idempotency,

│   │       # outbox/inbox, handler executions, jobs, report snapshots, and exports.

│   │

│   ├── schemas/

│   │   ├── \_\_init\_\_.py

│   │   ├── auth.py

│   │   ├── catalog.py

│   │   ├── cart\_checkout.py

│   │   ├── orders\_shipping.py

│   │   ├── returns\_finance.py

│   │   ├── engagement.py

│   │   │   # Reward, coupon, risk, wishlist, restock, suggestion, notification,

│   │   │   # consent, marketing, and document API payloads.

│   │   ├── admin.py

│   │   │   # Configuration, staff, inventory, work queue, privacy, audit, and export payloads.

│   │   └── common.py

│   │       # Money, pagination, errors, versions, IDs, and async-operation responses.

│   │

│   ├── routes/

│   │   ├── \_\_init\_\_.py

│   │   │   # Build and export the combined /api/v1 router.

│   │   ├── auth.py

│   │   ├── store.py

│   │   ├── catalog.py

│   │   ├── customer.py

│   │   ├── cart\_checkout.py

│   │   ├── orders.py

│   │   ├── admin.py

│   │   │   # Keep one file initially; split by admin domain only when it becomes difficult.

│   │   ├── webhooks.py

│   │   │   # Provider-authenticated inbox only, not ordinary admin authentication.

│   │   └── health.py

│   │       # GET /health/live and GET /health/ready with minimal/coarse output.

│   │

│   ├── services/

│   │   ├── \_\_init\_\_.py

│   │   ├── configuration.py

│   │   │   # Business onboarding, settings validation/publication, policy resolution,

│   │   │   # activation gates, and immutable order-facing snapshots.

│   │   ├── identity.py

│   │   │   # Customer/staff identity, sessions, OTP/MFA, invitations, roles, and recovery.

│   │   ├── catalog.py

│   │   ├── inventory.py

│   │   ├── checkout.py

│   │   │   # Own the atomic checkout workflow across modules.

│   │   ├── orders.py

│   │   ├── shipping.py

│   │   ├── returns.py

│   │   ├── finance.py

│   │   ├── rewards\_risk.py

│   │   ├── engagement.py

│   │   │   # Wishlist, restock, suggestions, notification intents, marketing consent/events,

│   │   │   # and document-generation requests.

│   │   ├── reporting.py

│   │   │   # Read-only reports, work queues, completeness, freshness, snapshots, exports.

│   │   └── privacy\_audit.py

│   │       # Audit, privacy requests, legal holds, retention, access records, export/erasure.

│   │

│   ├── integrations/

│   │   ├── \_\_init\_\_.py

│   │   ├── couriers.py

│   │   │   # Courier interface plus manual/test adapter; no guessed live provider.

│   │   ├── messaging.py

│   │   │   # Email/SMS/optional voice interfaces; live implementations wait for EXT-02.

│   │   ├── storage.py

│   │   │   # Private S3-compatible objects, checksum, authorized links, deletion.

│   │   ├── pdf.py

│   │   │   # Constrained WeasyPrint rendering with Arabic/French support.

│   │   └── meta.py

│   │       # Disabled until the privacy and current Meta gates pass.

│   │

│   ├── events.py

│   │   # Versioned event envelopes plus outbox/inbox and handler-execution helpers.

│   ├── outbox\_dispatcher.py

│   │   # Continuously claim committed outbox events and publish them to RabbitMQ safely.

│   ├── tasks.py

│   │   # Thin Celery task wrappers that call the same services used by the API.

│   └── worker.py

│       # Celery app and RabbitMQ configuration from config.py.

│

├── migrations/

│   ├── env.py

│   │   # Import app.models, then use Base.metadata and the configured migration DB URL.

│   ├── script.py.mako

│   └── versions/

│       └── .gitkeep

│

├── tests/

│   ├── conftest.py

│   │   # Test settings, FastAPI client, real PostgreSQL database/session, cleanup helpers.

│   ├── unit/

│   │   └── .gitkeep

│   ├── integration/

│   │   └── .gitkeep

│   │       # Real PostgreSQL only; later add migration, concurrency, ledger, and outbox tests.

│   ├── api/

│   │   ├── \_\_init\_\_.py

│   │   └── test\_health.py

│   │       # Verify GET /health/live and the documented readiness behavior.

│   ├── e2e/

│   │   └── .gitkeep

│   └── fixtures/

│       ├── finance/

│       │   └── .gitkeep

│       │       # F-01 through F-10 when implemented.

│       ├── providers/

│       │   └── .gitkeep

│       ├── geography/

│       │   └── .gitkeep

│       └── documents/

│           └── .gitkeep

│

├── templates/

│   ├── documents/

│   │   ├── ar/

│   │   │   └── .gitkeep

│   │   └── fr/

│   │       └── .gitkeep

│   └── notifications/

│       ├── ar/

│       │   └── .gitkeep

│       └── fr/

│           └── .gitkeep

│

├── docs/

│   ├── specs/

│   │   └── .gitkeep

│   │       # Replace with the five unchanged specification files.

│   ├── decisions.md

│   ├── database.md

│   └── api.md

│

├── scripts/

│   ├── dev.ps1

│   ├── test.ps1

│   ├── migrate.ps1

│   │   # Alembic status/upgrade command using the migration role.

│   └── generate\_openapi.py

│

├── operations/

│   ├── runbooks.md

│   ├── backup\_restore.md

│   └── monitoring.md

│       # Required signals, alert owner, safe identifiers, and future dashboard setup.

│

├── nginx/

│   └── nginx.conf

│       # TLS reverse-proxy reference configuration; needed before production deployment.

│

├── .dockerignore

├── .env.example

├── .gitignore

├── alembic.ini

├── Dockerfile

│   # One image; choose API, worker, or outbox-dispatcher with the container command.

├── compose.yml

│   # api, worker, outbox, postgres, rabbitmq, redis, minio; nginx may be a production profile.

├── pyproject.toml

├── uv.lock

│   # Required pinned dependency graph.

└── README.md

```



\## What you do not need to add



Do not add these at the beginning:



\- A repository class for every model.

\- `domain/`, `application/`, and `infrastructure/` inside every feature.

\- Microservices or separate databases.

\- A React frontend in this repository.

\- A separate file for every table.

\- A live courier implementation before EXT-01 is resolved.

\- Live email/SMS/Meta implementations before their external gates pass.

\- Kubernetes or cloud-specific deployment files.



\## Small changes to your original grouping



\- Splitting `returns.py` and `finance.py` in `models/` is a good decision. They are both large and have different integrity rules.

\- Keep engagement-related tables together initially, even though that file will contain rewards, risk, notifications, marketing, and documents. Split it later only if it becomes difficult to maintain.

\- Keep all admin routes in `routes/admin.py` initially. The first sensible future split is `admin\_catalog.py`, `admin\_orders.py`, `admin\_finance.py`, and `admin\_settings.py`.

\- Services may use the SQLAlchemy session directly. The important requirement is that route handlers remain thin and transactions remain explicit.



\## Compose process roles



All processes use the same Docker image and code version:



| Service | Command responsibility |

|---|---|

| `api` | Run the FastAPI application. |

| `worker` | Run Celery tasks for couriers, notifications, PDFs, exports, privacy, and projections. |

| `outbox` | Run the transactional outbox dispatcher. |

| `postgres` | Authoritative business database. |

| `rabbitmq` | Durable task/event broker. |

| `redis` | Disposable cache and rate-limit acceleration only. |

| `minio` | Local S3-compatible private object storage. |

| `nginx` | TLS reverse proxy in the production/reference profile. |



Do not use Redis as the authority for stock, money, sessions, coupon use, idempotency, or completed jobs.





