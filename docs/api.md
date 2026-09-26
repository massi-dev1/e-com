# API Foundation

- Business API base: `/api/v1`.
- Health endpoints: `/health/live` and `/health/ready`.
- `/health/live` checks only the API process.
- `/health/ready` always checks PostgreSQL and can be configured to check Redis/RabbitMQ; its response remains coarse.
- Responses include `X-Request-ID`.
- Errors use the specification's top-level `code`, `message`, `field_errors`, `retryable`, `request_id`, and optional `current_version` fields.
- Pagination uses a stable cursor with default limit 25 and maximum 100.
- API money uses `{amount_minor: integer, currency: "DZD"}`.
- Critical commands use principal/guest scope + route + idempotency key + normalized request hash.

OpenAPI is available at `/docs` outside production. Domain endpoints and examples are added with their service slices.
