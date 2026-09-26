# Foundation Decisions

1. Keep a modular FastAPI monolith and one PostgreSQL database.
2. PostgreSQL is authoritative for money, stock, sessions, idempotency, coupons, inbox/outbox, and durable job state.
3. Redis is disposable support only; RabbitMQ receives work after an outbox transaction commits.
4. Use asynchronous SQLAlchemy with psycopg.
5. Use UUID identifiers, UTC instants, integer centimes, ISO currency, cursor pagination, and explicit optimistic versions.
6. Use Argon2id for passwords and SHA-256 only for high-entropy opaque tokens.
7. Keep live external providers disabled until their specification EXT gates pass.
8. Keep health routes outside `/api/v1`; liveness never depends on external services.
9. Keep routes thin and let services own transaction boundaries.
10. Do not alter the accepted baseline migration; use incremental revisions.
