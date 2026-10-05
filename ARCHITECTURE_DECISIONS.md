# Architecture decisions

## ADR-001: asynchronous SQLAlchemy runtime

Status: implementation decision recorded during the Day 1-2 contract-hardening pass.

The planning structure describes a synchronous SQLAlchemy session, while the implemented runtime consistently uses SQLAlchemy's asynchronous engine/session API with psycopg. Rewriting the complete, tested transaction layer solely to change the calling convention would add migration and concurrency risk without changing the business contract.

The implementation therefore keeps the asynchronous runtime. PostgreSQL remains authoritative; route transactions remain explicit; row locks, advisory locks, savepoints, database triggers, idempotency records, and outbox records retain the same correctness requirements. No business rule or external-provider gate is weakened by this decision.

Any future conversion between synchronous and asynchronous database access must be treated as an architecture migration with equivalent PostgreSQL concurrency and rollback tests, not as a mechanical search-and-replace.
