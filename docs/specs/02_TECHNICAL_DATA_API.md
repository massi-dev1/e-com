# Technical, Data and API Specification

Version 1.0 · 16 September 2026

This is an implementation design, not application code. Behavior is defined in [product requirements](01_PRODUCT_SPECIFICATION.md); finance in [money specification](03_MONEY_AND_CALCULATIONS.md). Each installation serves one business and has independent infrastructure credentials and data.

## 1. Architecture decisions

| ID | Choice | Reason and limit |
|---|---|---|
| ARC-01 | Modular monolith | Orders, inventory and money need strong transaction boundaries; one codebase is easier to operate and test than independently deployed business services at this stage. |
| ARC-02 | FastAPI + Pydantic v2 + Uvicorn | Typed validation, OpenAPI and a React-compatible HTTP interface. Select compatible supported releases and pin them in a lockfile at implementation kickoff. |
| ARC-03 | PostgreSQL + SQLAlchemy 2 + psycopg 3 + Alembic | Relational integrity, transactions, explicit locking and reviewed migrations. Use a supported PostgreSQL major verified against hosting/extensions; no unverified “latest” dependency. |
| ARC-04 | Synchronous database sessions and ordinary `def` database routes initially | One session per request/task, no shared session between workers. Keep blocking work out of async handlers. Optimize only after measured workload evidence. |
| ARC-05 | Celery workers + RabbitMQ durable broker + PostgreSQL outbox/inbox | Durable asynchronous operations with replay/recovery. Broker acknowledgements are not proof of business completion. |
| ARC-06 | Redis for rate limits and disposable cache | Not authoritative for money, stock, coupon consumption, sessions or task completion. Database remains the source for critical decisions. |
| ARC-07 | PostgreSQL-backed opaque sessions | Immediate revocation and permission changes. Secure cookies for browser clients; no long-lived browser token in local storage as the reference integration. |
| ARC-08 | Private S3-compatible object storage | Documents, media and evidence with separate access policies. Provider/location must satisfy the deployment and privacy review. |
| ARC-09 | WeasyPrint PDF worker with constrained templates | HTML-to-PDF invoices/receipts, Arabic/French fonts and print support. Worker cannot fetch arbitrary network/file resources from customer content. |
| ARC-10 | PostgreSQL search first | Indexed product text/filters; measure Arabic/French behavior. Add a separate search engine only if tested requirements justify its cost and data duplication. |
| ARC-11 | Docker images; Compose reference deployment; Nginx TLS reverse proxy | Portable single-business deployment. A single host is not high availability; stronger availability requires an explicitly designed topology. |
| ARC-12 | pytest + property-based tests + real PostgreSQL integration tests | Financial invariants and concurrency must be tested against the actual database, not only mocks or SQLite. |
| ARC-13 | OpenTelemetry, structured logs, Prometheus metrics and Grafana dashboards | Correlate API, outbox and provider work without exposing secrets or customer content. |
| ARC-14 | pgBackRest-compatible backup design with WAL archiving | Restore to a tested point in time; separately back up objects, configuration and keys. |

Sources for selected implementation mechanisms: [FastAPI](https://fastapi.tiangolo.com/deployment/docker/), [SQLAlchemy sessions](https://docs.sqlalchemy.org/en/20/orm/session_basics.html), [Pydantic](https://pydantic.dev/docs/validation/latest/concepts/strict_mode/), [Alembic](https://alembic.sqlalchemy.org/en/latest/autogenerate.html), [Celery](https://docs.celeryq.dev/en/latest/userguide/tasks.html?highlight=request), [RabbitMQ acknowledgements](https://www.rabbitmq.com/docs/confirms), [WeasyPrint](https://doc.courtbouillon.org/weasyprint/stable/first_steps.html), [OpenTelemetry Python](https://opentelemetry.io/docs/languages/python/), [pgBackRest](https://pgbackrest.org/user-guide.html). The combination and sizing are our engineering choices, not a claim these sources endorse this entire product.

### Deployment/data flow

```text
Future React storefront/admin or another authorized API client
                          |
                    HTTPS reverse proxy
                          |
                    FastAPI application
                     /             \
              PostgreSQL        private objects
                   |
             transaction outbox
                   |
             outbox dispatcher --> RabbitMQ --> Celery workers
                   ^                              |
                   |                       courier / SMS / email / Meta
                   |                              |
             durable webhook inbox <------- authenticated callbacks

Redis: disposable cache/rate-limit acceleration
Monitoring: API + DB + jobs + integrations + business invariants
Backups: PostgreSQL/WAL + objects + configuration + separately protected keys
```

### Module ownership

`identity`, `staff`, `catalog`, `inventory`, `cart`, `checkout`, `orders`, `shipping`, `returns`, `finance`, `rewards`, `risk`, `notifications`, `engagement`, `marketing`, `documents`, `reporting`, `configuration`, `privacy`, `audit`.

Modules own writes to their entities. Application services coordinate cross-module transactions; route handlers validate/authorize and call services. Reporting reads stable projections and never mutates operational state. Provider adapters cannot directly write order totals or financial balances.

Suggested repository boundaries: `api/`, `schemas/`, `application/`, `domain/`, `persistence/`, `integrations/`, `workers/`, `migrations/`, `tests/`, `operations/`. These are code organization choices, not separately deployed services.

## 2. Data conventions

| ID | Convention |
|---|---|
| DAT-01 | UUID primary keys. Every mutable aggregate has integer `version`, `created_at`, `updated_at`. Event/ledger records are append-only and have occurrence/recording timestamps. |
| DAT-02 | `timestamptz` in UTC for instants; business display/report boundaries use Africa/Algiers. Store dates and calendar rules explicitly for legal working-day deadlines. |
| DAT-03 | Monetary postings/charges use signed `bigint` centimes plus ISO currency. API uses `{amount_minor: integer, currency: "DZD"}`. Use Decimal for rates/intermediates; never binary floats. |
| DAT-04 | Quantity is integer units. Rates use bounded `numeric`/basis points. Reject boolean-as-integer and unexpected coercion for sensitive fields. |
| DAT-05 | Normalized fields for relationships, money and state. JSONB only for validated settings, immutable snapshots, redacted/raw provider payload references and sparse integration metadata. |
| DAT-06 | Soft archive sale entities; never cascade-delete orders, ledger, audit or issued documents when a customer/product is removed. Privacy erasure follows data-class rules. |
| DAT-07 | Encrypt provider tokens, sensitive refund destinations and sensitive evidence at rest with separately controlled keys. Use token hashes for sessions/invitations; HMAC-backed OTP verifiers resist offline guessing of six-digit codes. |
| DAT-08 | Foreign keys enforce relationship validity. Aggregate service locks enforce quantity/value constraints spanning several rows; database posting functions/triggers protect finance independently. |
| DAT-09 | Read models are reconstructible from canonical records and event versions. Store freshness and rebuild checkpoints. Do not treat cached dashboard totals as authoritative. |
| DAT-10 | Add source/actor/correlation IDs to mutations. Retain original actor IDs after deactivation; public responses expose only authorized fields. |

### Core relationship map

```text
Customer -> ContactBindings, Accounts, Sessions, Orders, RewardAccount, CreditAccount
Product -> Variants -> StockBalances, InventoryMovements, Prices
Cart -> CartLines -> Reservations
Order -> OrderLines -> Allocations / ShipmentItems / ReturnItems / CreditLines
Shipment -> Events / CourierOperation / CourierCharges / CODCollections
ReturnCase -> Inspection / CreditNote / Refund / Exchange / RepairCase
Exchange -> OriginalReturnCase + ReplacementOrder
CourierAccount -> Shipments / Statements / Remittances / Claims
JournalEntry -> JournalLines -> Account + source order/line/shipment/case
PublishedPolicy -> OrderSnapshot -> ReturnDecision
DomainEvent -> Outbox -> HandlerExecution / ExternalOperation
```

## 3. Physical schema blueprint

Columns below are the minimum business fields beyond base IDs/timestamps. Required fields are non-null unless marked optional. Child relations use indexed foreign keys. Implementation migrations must materialize these invariants; table names may change through an architecture decision without changing behavior.

### Business settings, identity and access

| Table | Key fields | Constraints / ownership |
|---|---|---|
| `business_profile` | legal/display identity, registration identifiers, currency, timezone, lifecycle, support/privacy contacts | One active profile; currency fixed after financial activity |
| `verified_domains` | hostname, purpose, verification state/time | Unique normalized hostname; link generation only from verified allowlist |
| `configuration_versions` | family, version, schema_version, payload, status, effective_at, author | Unique family/version; publishing validates against schema and protected policy |
| `policy_versions` | kind, product/category scope optional, terms, effective_at, status | Deterministic precedence; immutable once referenced by order |
| `users` | email, password_hash, account_type, state, security_version, last_login | Unique normalized login email among non-erased users; owner/staff/customer authorization separate |
| `customers` | stable identity, preferred_locale, state, registered_user_id optional | User link unique; internal identity never reused |
| `customer_contacts` | customer_id, type, normalized_value, verified_at, valid_from/to, binding_evidence | Partial uniqueness of active phone; controlled reassignment/merge |
| `guest_sessions` | token_hash, customer_id optional, expires_at, last_seen | Token unique, revocable; no history access solely through customer_id |
| `sessions` | user_id, token_hash, created_at, last_seen, absolute_expires_at, revoked_at, security_version, elevation_until | Reject stale security versions; hash unique |
| `mfa_factors` | user_id, type, encrypted_secret/reference, verified_at, disabled_at | Enrollment/replacement requires recovery controls |
| `recovery_codes` | user_id, code_hash, used_at | One use under lock |
| `roles`, `permissions`, `role_permissions`, `user_roles` | names, permission keys, record scopes, grantable sets | Permission keys unique; M:N join uniqueness; ownership separate protected authority |
| `staff_invitations` | recipient_email, roles snapshot, token_hash, expires_at, inviter, status, accepted_user_id optional | Token unique; acceptance checks current inviter authority and current role validity |
| `verification_challenges` | purpose, phone, subject/session/checkout, verifier, attempts, expires_at, consumed_at | Max attempts enforced atomically; no raw OTP |
| `verification_proofs` | challenge_id, purpose, bound_subject, expires_at, consumed_order_id optional | One successful challenge/proof; consumption in checkout transaction |
| `recovery_requests` | subject, purpose, evidence references, reviewer, state, expiry | No automatic account reassignment from unverified evidence |
| `consent_records` | subject/session, purpose, document_version, granted/revoked_at, evidence | Append events; current state derived; minimize IP evidence |

### Catalog and inventory

| Table | Key fields | Constraints / ownership |
|---|---|---|
| `categories` | parent_id optional, status, localized labels | Prevent cycles; archived category cannot erase linked history |
| `products`, `product_translations` | category_id, status; locale, title, description | Unique product/locale; escaped text on rendering |
| `variants` | product_id, SKU, option_values, weight/dimensions, status | Unique SKU; unique option combination per product |
| `media_assets` | object_key, MIME, size, checksum, scan_state, owner/purpose | Publication only after checks; never expose storage credentials |
| `price_versions` | variant_id, customer_amount_minor, tax_profile_id, valid_from/to | Positive/nonnegative policy; no overlapping active interval for same price context |
| `stock_locations` | code, address, state | One default; unique code |
| `stock_balances` | variant_id, location_id, sellable_on_hand, quarantine, cart_held, order_allocated, in_transit, sellable_value_minor, quarantine_value_minor, transit_value_minor, valuation_state | Unique variant/location; all quantity buckets >= 0; row locking required; held/allocated quantities are subsets of sellable on-hand, not additional owned stock |
| `inventory_movements` | variant/location, from_bucket, to_bucket, quantity, cost_minor, source_type/id, actor, reason | Immutable; unique movement business key; adjustments balance quantity effect |
| `inventory_receipts` | variant/location, received_qty, unit_cost_decimal, allocated_value_minor, reference, received_at | Cost origin for weighted-average valuation; missing cost explicit |
| `reservations` | cart_line_id, variant/location, qty, state, expires_at | ACTIVE/CONVERTED/RELEASED/EXPIRED; one live reservation per cart line/location |
| `order_allocations` | order_line_id, variant/location, qty, state, deadline | One allocation per active line/location; total <= order unfulfilled qty |
| `carts`, `cart_lines` | owner/session, version, state; variant_id, quantity, reservation_id | Unique variant per cart; quantity > 0 |
| `checkout_quotes` | cart/version, totals snapshot, rate/policy versions, expires_at, signature/hash | Immutable; bound to cart owner and checked against server state |

Selected inventory valuation is moving weighted average for sellable inventory by variant/location, with actual issue cost captured at dispatch. `average_unit_cost = sellable_value / sellable_on_hand`; a known-cost receipt adds its quantity and value before calculating the new average. Transfers to transit freeze issued value rather than recomputing it from later purchase prices. Store sufficient precision for unit averages and exact centime totals; the final unit of an issue/return absorbs deterministic residual rounding. Delivery recognizes the captured issue value. Returned goods recover no more than their original issued value. Received consumer-return quantities awaiting valuation remain explicitly provisional; zero must not imply a known zero purchase cost. Merchant/accountant can approve a different valuation method before launch; switching after activity requires controlled migration, not a settings flip.

### Orders, shipping and after-sales

| Table | Key fields | Constraints / ownership |
|---|---|---|
| `orders` | order_number, customer_id, customer_contact/address snapshots, decision_state, fulfillment_projection, currency, accepted_quote_id, placed_at, total_minor, policy_snapshot, version | Unique order_number/accepted_quote_id; amounts cannot be overwritten after posting |
| `order_lines` | order_id, variant_id optional, SKU/title/options snapshot, qty, unit_price, allocated_discount, tax, net/gross line amounts, estimated_cost | Positive qty; original quantity immutable after acceptance except documented amendment model |
| `order_amendments` | order_id, previous/new version, changes, customer_acceptance, actor, reason | Immutable history; no dispatched-line price rewrite |
| `order_events` | order_id, type, occurrence/recording times, actor, payload version | Append-only; event-specific uniqueness |
| `order_notes` | order_id, author, visibility, body, edits reference | Internal by default; no public leakage |
| `geography_versions`, `wilayas`, `communes` | source/version, official codes/names, validity, parent relationships | Stable IDs across corrected labels; historical snapshots preserved |
| `courier_accounts` | adapter_type/version, encrypted_credentials, capability_set, contract_ref, enabled, verified_at | No enabled unverified account |
| `courier_location_mappings` | account, local area/version, external codes, valid interval | Explicit mismatch/error handling; no name-only guessing |
| `delivery_rates` | kind=CUSTOMER/COURIER_ESTIMATE, account optional, origin/destination/method/weight, components, effective interval | Deterministic selection; customer and cost rates never share an untyped amount |
| `pickup_points` | account, external_code, area, label/address, enabled, last_synced | Unique account/external_code |
| `shipments` | order_id, direction, purpose, account, external_ref, provider_id/tracking optional, booking_state, physical_state, COD_request, issued_cost, timestamps | Stable external_ref unique per account; tracking uniqueness where provider guarantees it |
| `shipment_items` | shipment_id, order_line_id, qty, issue_cost_minor | Aggregate dispatched quantity cannot exceed eligible allocation |
| `shipment_events` | shipment_id, provider_event_key, raw_ref, normalized status, mapping_version, occurred_at, received_at, processing_state | Unique account/event key; no financial effect from rejected event |
| `courier_operations` | operation_type, local_ref, provider_key, payload_hash, state, attempts, next_attempt, response_ref | Unique operation identity; UNCERTAIN state prevents blind retry |
| `return_cases`, `return_items` | order/customer, reason, remedy, status, policy/decision evidence, deadlines; line, requested/approved/received quantities | Line quantity cap under order/line lock |
| `return_inspections` | case/item, condition, disposition, qty, recoverable_cost, inspector, evidence | Partition received quantities without overlap |
| `exchanges` | return_case, replacement_order, credit_applied, difference_due, quote_expiry, status | Original credit allocated once across cash/credit/exchange resolution |
| `repair_cases` | return_case, provider/ref, status, promised_at, costs, resolution | Does not silently expire refund/complaint obligation |
| `courier_claims` | shipment, reason, evidence, submitted_at, deadline, claimed/approved/paid amounts, status | Customer remedy independent of claim success |

### Money, rewards, engagement and governance

| Table | Key fields | Constraints / ownership |
|---|---|---|
| `accounts` | code, type, normal_balance, currency, counterparty_ref optional | Chart controlled by finance module; unique code/counterparty |
| `journal_entries`, `journal_lines` | business_event_key, effective/posted_at, state, reversal_of; account, debit/credit_minor, currency, source dimensions | Posted entry balances; immutable; unique business event; reversal linked |
| `customer_payments` | customer/order, method, amount, received_at, external_ref, evidence, state | Only CONFIRMED affects balances; external reference unique in provider/account scope |
| `payment_allocations` | payment_id, order/charge_id, amount | Sum allocations <= confirmed payment; no double consideration |
| `cod_collections` | shipment, amount, currency, collected_at, evidence, provider_ref | Does not derive amount blindly from delivery status; unique provider evidence |
| `courier_charges` | account, shipment optional, fee_type, amount/tax, estimate_or_actual, source_ref, effective_at | Quote estimates do not post as actual expenses; actual source unique |
| `settlement_batches`, `settlement_lines` | account, statement_ref/hash, dates, state; collection/fee/adjustment reference, signed amount | Import hash unique; lines cannot allocate the same component twice |
| `remittances`, `remittance_allocations` | account, amount, bank/cash reference, received_at; batch/component, amount | Confirmed incoming cash; partial batch allocations allowed |
| `credit_notes`, `credit_lines` | order/case, approved amounts, legal/tax basis, approver; line/charge reference, quantity, amounts | Credits <= remaining original charge; reimbursements use separate obligation type |
| `refund_obligations`, `refund_payments` | customer/case, source credit/reimbursement, due_at, approved_minor; method, destination_ref, amount, provider_ref, state | Payment <= outstanding approved obligation; source cannot also be fully used for exchange/store credit |
| `store_credit_entries` | customer, source, signed amount, expiry if permitted | Append-only; locked redemption; not a coupon |
| `expenses`, `ad_spend`, `cost_allocations` | category, source, amount, period/campaign; expense/spend to order/line, method/version | Allocation totals <= source; no double allocation of real spend |
| `reward_accounts`, `reward_entries` | customer, progress/debt projection; order/line/case, type, qualifying_spend, policy_version, state | Event-line uniqueness; never infer debt as cash receivable |
| `coupons`, `coupon_redemptions` | customer optional, rule/version, expiry, state; coupon/order, discount allocations, restoration_ref | Unique live redemption for single-use coupon; restoration linked and idempotent |
| `risk_cases`, `risk_events` | customer, evidence/reason, severity/state, review/expiry; source order/shipment, actor | One countable event per distinct incident; flags are not global phone truth |
| `wishlist_items`, `stock_subscriptions` | customer, product/variant, state | Unique active pair |
| `product_suggestions` | subject, text/media, status, response, linked_product optional | Bounded inputs; moderated attachments |
| `notification_intents`, `notification_attempts`, `in_app_notifications`, `push_subscriptions` | recipient, purpose, source event, locale/template; provider attempts/evidence | Intent uniqueness; provider delivery status distinct from enqueue |
| `marketing_events`, `attribution_records`, `visit_events` | event_id/name, subject/order, consent reference, source, state; campaign/session data | Stable dedup identity; purpose/retention limits |
| `documents`, `document_sequences` | type/number, order/case, template/snapshot, object/checksum, status | Issued immutable; sequence safely allocated and void recorded |
| `privacy_requests`, `legal_holds`, `processing_register`, `processing_access_log` | type/subject, due date, verification, action evidence; scope/reason; purposes/recipients | Access logs avoid copying actual PII; retention controlled |
| `audit_events` | actor/action/object, before/after safe diff, reason, correlation, time | Append-only by application roles; no passwords/tokens/raw OTP |
| `idempotency_records`, `outbox_events`, `inbox_events`, `handler_executions`, `job_runs` | operation identity/hash/state/result; event envelopes; consumer result | Uniqueness protects business effect; failures remain queryable |
| `report_snapshots`, `financial_periods`, `export_jobs` | date basis, version, completeness, object ref, closing actor | Closed outputs versioned; export authorization rechecked at download |

## 4. Database invariants and indexes

| ID | Enforcement |
|---|---|
| DBI-01 | Unique live phone binding, login email, SKU, accepted checkout quote, order number, business event key and external financial evidence keys. |
| DBI-02 | Positive ordered/returned quantities; nonnegative stock buckets; allocated plus held <= sellable on-hand; precise money bounds and currency agreement. |
| DBI-03 | Lock original order lines before approving return quantities, credits or exchange applications. Sum across approved and pending-reserved operations must not exceed eligible quantity/value. |
| DBI-04 | Lock refund obligation before creating payment reservations. PROCESSING and UNKNOWN_OUTCOME amounts reserve capacity, preventing parallel overpayment. |
| DBI-05 | Finance posting function/transaction validates >=2 lines, single currency, no both-positive debit/credit on a line and total debits=credits. Deferred constraint trigger or tightly permissioned posting function enforces at commit. |
| DBI-06 | Application role cannot UPDATE/DELETE posted entries or audit events. Reversal creates new entry; DBA access is separately controlled and monitored. |
| DBI-07 | Idempotency and outbox rows commit in the same transaction as business changes. Recovery after crash can discover committed work even if the HTTP response never arrived. |
| DBI-08 | Customer/product deletion cannot cascade into financial evidence. Token/session deletion follows expiry; privacy erasure preserves required lawful references using pseudonymous IDs. |

Initial indexes: orders `(placed_at,id)`, `(customer_id,placed_at)`, queue states with dates; stock `(variant_id,location_id)` unique; active reservations `(expires_at)` partial; allocations `(order_line_id,state)`; shipment account/external references; pending courier operations `(next_attempt_at)`; return queue `(status,deadline)`; journal source/date/account; obligations `(state,due_at)`; unpublished outbox `(available_at,id)` partial; notification state/time; audit object/time and actor/time. Add only indexes supported by actual queries; use EXPLAIN and measured data in validation.

## 5. Transaction and concurrency contracts

### Checkout transaction

1. Authenticate customer/guest access; resolve idempotency key before repeating any effect.
2. Lock checkout/cart version, relevant stock rows in sorted ID order, current proof and coupon.
3. Release expired holds under lock. Validate quote expiry, stock, input, serviceability and policy versions. Reprice on the server; if changed, return quote conflict.
4. Validate that OTP proof belongs to this checkout and is not consumed. Existing authenticated verified-customer path still checks security/risk state.
5. Create order/line/address/policy snapshots and convert holds to order allocations.
6. Consume coupon, consume proof, create pending reward entries and risk decision.
7. Persist audit, domain outbox events and final idempotency response.
8. Commit. Courier calls, SMS, email, PDF and Meta calls occur after commit in workers.

No network request is performed while stock/finance locks are held. Use bounded transaction/lock timeouts; map contention into retriable application errors. Retry serialization/deadlock failures with limits; do not retry arbitrary validation errors.

### External operation contract

Persist operation intent with stable business key → submit with provider idempotency/reference → record success/failure/evidence. If the connection fails after submission, set UNCERTAIN/UNKNOWN_OUTCOME and look up the same reference. If lookup cannot establish outcome, require reconciliation; do not create a new operation identity to bypass ambiguity.

### Inbox/outbox contract

Workers claim rows with leases and bounded batches; `FOR UPDATE SKIP LOCKED` is suitable for independent queue rows. Publisher confirms and consumer acknowledgements improve transport reliability but do not guarantee exactly-once business effects. A consumer records `handler_executions(event_id, handler_name)` with its transaction. Duplicate deliveries become no-ops. Stale leases are reclaimed; poison messages enter a durable dead-letter record with alert/replay controls. Outbox sweeper finds abandoned or unsent events after broker failure.

### Financial/stock correction contract

Provider corrections, manual adjustments and return inspections use dedicated commands. Validate source revision; append correcting/reversing events; recompute affected projections; invalidate stale report versions; notify the responsible queue. Never directly “set balance” to the desired display number.

## 6. HTTP and React contract

| ID | Contract |
|---|---|
| API-01 | Base `/api/v1`; JSON UTF-8; ISO 8601 UTC instants; explicit currency/centimes; opaque IDs as strings. |
| API-02 | Authentication by secure HttpOnly session cookie. Same-site frontend deployment preferred. Credentialed cross-origin deployments use explicit origins, CSRF tokens, trusted-origin checks and appropriate cookie settings; no wildcard credentialed CORS. |
| API-03 | Customer reads enforce ownership. Guest token grants only specific order capabilities; staff scopes checked server-side. Public endpoints return no private costs, flags or contact history. |
| API-04 | Cursor pagination using stable `(sort_value,id)`; default 25, max 100. Validated filter/sort allowlists; no arbitrary SQL field names. |
| API-05 | Mutations of mutable aggregates require `If-Match` or `expected_version`. Stale version returns 409 with safe current revision. |
| API-06 | `Idempotency-Key` required for checkout, shipment creation/retry, financial commands, staff invitations and bulk imports. Scope by authenticated principal or guest session + route + key, with normalized request hash. Different payload same key returns 409. |
| API-07 | Store short-lived HTTP replay responses for a selected minimum of 72 hours, but durable source/business uniqueness remains beyond that period. Sensitive cached responses follow access/retention rules. |
| API-08 | 201 for synchronous creation; 202 with operation URL for async work; 400/422 validation; 401 unauthenticated; 403 forbidden; 404 absent or private inaccessible object; 409 conflict; 429 limited with Retry-After; 503 unavailable dependency. |
| API-09 | Responses include request ID. Errors use stable `code`, human message, safe field errors, retryable flag and correlation ID. Translate display messages; clients branch on codes, not English text. |
| API-10 | OpenAPI describes every request/response, enum, auth scheme, pagination, errors and examples. Generate TypeScript client types as a build artifact, without writing a React application. Contract diff checks protect clients. |
| API-11 | Expose capabilities/settings necessary for storefront rendering: available delivery modes, effective policy summary, allowed order actions, currency/locales. Never expose provider secrets or private rule internals. |
| API-12 | Long exports/documents return operation IDs; authorized polling provides progress, partial errors and download readiness. No need for WebSockets in initial contract. |

Error example:

```json
{
  "code": "STOCK_CHANGED",
  "message": "Some held items are no longer available.",
  "field_errors": [{"path": "lines[0].quantity", "code": "INSUFFICIENT_STOCK"}],
  "retryable": false,
  "request_id": "request-uuid",
  "current_version": 8
}
```

### Public/customer endpoint catalog

All references such as `id` and `order_id` mean UUID. Command body schemas are specified below. List endpoints accept the standard cursor/limit contract and documented domain filters.

| Method and path | Input / output / authorization |
|---|---|
| `GET /store` | Public merchant identity, supported locales, policies and capabilities |
| `GET /catalog/categories`, `/catalog/products`, `/catalog/products/{id}` | Public active translated catalog, availability, price and media; filters category/query/options |
| `GET /locations/wilayas`, `/locations/communes`, `/shipping/pickup-points` | Versioned serviceable geography; commune requires wilaya; pickup points require courier/method context |
| `POST /guest-sessions` | Establish bounded anonymous session and cart ownership |
| `POST /auth/register`, `/auth/login`, `/auth/logout` | Registration/auth command; login may return MFA_REQUIRED challenge |
| `POST /auth/otp/request`, `/auth/otp/verify` | Purpose/bound subject/phone; challenge/code; success returns scoped proof |
| `POST /auth/mfa/verify`, `/auth/password-reset/request`, `/auth/password-reset/complete` | Secure challenge/token workflows, generic discovery-safe responses |
| `GET /me`, `PATCH /me` | Authenticated profile and supported locale; contact changes use separate verification command |
| `POST /me/contact-changes`, `/me/recovery-requests`, `/me/deletion-requests` | Evidence-based lifecycle commands; asynchronous review where needed |
| `GET /me/orders`, `/me/orders/{id}` | Owner-scoped order summary/detail |
| `POST /carts`, `GET /carts/{id}` | Create/read owned cart, version and holds |
| `PUT /carts/{id}/lines/{variant_id}`, `DELETE /carts/{id}/lines/{variant_id}` | Quantity + expected_version; reserve/release atomically |
| `POST /carts/{id}/merge`, `/carts/{id}/quote` | Verified merge / server quote with delivery choice and coupon |
| `POST /checkouts` | Checkout command; returns accepted order, independent statuses and pending operations |
| `POST /orders/{id}/cancel-requests` | Authenticated owner or verified guest; requested lines/reason/version |
| `POST /tracking/access`, `GET /tracking/{access_id}` | Exchange high-entropy capability for scoped session/access; minimum public data |
| `POST /orders/{id}/return-requests` | Requested quantities/reason/remedy/evidence; verified customer/guest access |
| `GET /returns/{id}`, `POST /returns/{id}/handover-evidence` | Own case state, instructions and dispatch proof |
| `GET /me/rewards`, `/me/coupons`, `/me/store-credit` | Separate pending/earned/debt and money-credit balances |
| `PUT /me/wishlist/{product_id}`, `DELETE /me/wishlist/{product_id}` | Idempotent registered preference |
| `PUT /me/restock-subscriptions/{variant_id}`, `DELETE /me/restock-subscriptions/{variant_id}` | Registered per-variant subscription |
| `POST /suggestions`, `GET /me/suggestions` | Bounded guest/registered submissions; requester access only |
| `GET /me/notifications`, `POST /me/notifications/{id}/read` | Authenticated in-app read state |
| `POST /me/push-subscriptions`, `DELETE /me/push-subscriptions/{id}` | Authenticated future-browser push registration/revocation |
| `POST /consents`, `GET /me/consents` | Purpose/document-version choice and accessible history |
| `POST /marketing/browser-events` | Purpose-gated validated event contract; rate limited; cannot create authoritative orders/revenue |
| `GET /documents/{id}`, `POST /documents/{id}/download-links` | Owner/staff/capability access checked at request and download |

### Staff/admin endpoint catalog

All `/admin` routes require an active staff/owner session plus the indicated product permission. A GET is not automatically allowed merely because a related write is allowed.

| Resource / command | Contract and permission family |
|---|---|
| `GET/PATCH /admin/business` | Business profile read / `settings.write`; verified revisions |
| `GET/POST /admin/configurations`, `POST /admin/configurations/{id}/validate`, `/publish` | Draft/validate/publish; protected constraints; `settings.write`, `policies.publish` |
| `GET/POST/PATCH /admin/roles`, `GET /admin/permissions` | Role management and permission catalog; `roles.manage` |
| `POST /admin/staff/invitations`, `POST /admin/staff/invitations/{id}/revoke`, `/resend` | Invitation state machine; `staff.invite` |
| `POST /auth/invitations/accept` | Public one-use invitation command; no admin session required |
| `GET /admin/staff`, `PATCH /admin/staff/{id}`, `POST /admin/ownership-transfers` | Staff scope/state management; protected ownership command |
| `GET/POST/PATCH /admin/catalog/products`, `/variants`, `/categories` | Catalog CRUD/archive; `catalog.write`; prices require separate `prices.write` |
| `POST /admin/prices`, `/admin/inventory/receipts`, `/admin/inventory/adjustments`, `/admin/inventory/transfers` | Typed source documents and stock movements; never direct balance overwrite |
| `GET /admin/inventory`, `/admin/inventory/movements`, `/admin/reservations` | Stock/history and held/committed breakdown |
| `GET /admin/orders`, `/admin/orders/{id}` | Filtered projections and permission-filtered detail |
| `POST /admin/orders/{id}/confirm`, `/hold`, `/release`, `/pack`, `/cancel`, `/amendments` | Dedicated commands; version/preconditions/audit; appropriate orders permission |
| `POST /admin/orders/{id}/shipments`, `POST /admin/shipments/{id}/handover`, `/cancel`, `/reconcile-operation` | Shipping commands and uncertain-outcome resolution |
| `GET/POST/PATCH /admin/courier-accounts`, `POST /admin/courier-accounts/{id}/test` | Credential/capability configuration; `couriers.configure` |
| `GET/POST/PATCH /admin/shipping-rates`, `/admin/serviceability`, `/admin/location-mappings` | Merchant/estimate pricing and courier mapping, explicitly typed |
| `GET /admin/returns`, `POST /admin/returns/{id}/review`, `/receive`, `/inspect`, `/resolve` | Line quantities/evidence/decision; separate review/inspection scopes |
| `POST /admin/returns/{id}/exchange-quotes`, `/exchanges`, `/repairs` | Linked resolution commands, validated stock and differences |
| `POST /admin/refund-previews`, `/admin/refund-obligations`, `/admin/refunds/{id}/approve`, `/execute`, `/record-outcome` | Freeze calculation, approve, reserve amount and execute/reconcile |
| `POST /admin/payments/manual`, `/admin/cod-collections`, `/admin/courier-charges` | Evidence-based financial source records; permission + duplicate controls |
| `POST /admin/settlement-imports`, `GET /admin/settlement-imports/{id}`, `POST /admin/settlements/{id}/reconcile` | Preview mappings/errors, confirm import, reconcile components |
| `POST /admin/remittances`, `/admin/finance/adjustments`, `/admin/finance/periods/{id}/close` | Actual money evidence, balancing adjustments and report closure |
| `GET /admin/customers`, `/admin/customers/{id}`, `POST /admin/risk-cases/{id}/decisions` | PII masked without independent grant; reasoned restrictions/clearance |
| `GET/POST /admin/expenses`, `/admin/ad-spend`, `POST /admin/cost-allocations` | Real expenses and auditable allocation policy/version |
| `GET /admin/reports/{report_type}`, `/admin/work-queues/{queue_type}` | Date basis/currency/completeness; no arbitrary report SQL |
| `GET/PATCH /admin/suggestions/{id}`, `POST /admin/announcements` | Moderation/consent-limited messaging; background job |
| `GET /admin/integration-events`, `POST /admin/integration-events/{id}/retry` | Review/redrive after correction; no new financial identity |
| `GET /admin/audit`, `/admin/privacy/requests`, `POST /admin/privacy/requests/{id}/resolve` | Restricted governance, export/erase evidence and legal holds |
| `POST /admin/exports`, `GET /admin/jobs/{id}` | Async validated export and job progress; download remains authorized |
| `POST /integrations/{provider}/{account_id}/webhooks` | Provider-authenticated raw intake, not an ordinary admin login |
| `GET /health/live`, `/health/ready` | Minimal unauthenticated liveness; readiness dependency state restricted or coarse |

### Critical command schemas

| Command | Required input | Output / special validation |
|---|---|---|
| Checkout | `cart_id`, `expected_cart_version`, `quote_id`, `verification_proof_id` when required, address or pickup point, `accepted_terms_version`, consent choices | `order_id`, `order_number`, money breakdown, independent statuses, scoped tracking access, document/operation IDs; forbid client unit prices |
| Invite | recipient email, role IDs, record scopes, expected role versions | invitation ID, expiry, delivery status; no token in ordinary admin lists |
| Accept invite | token, new password, verified staff phone/MFA enrollment proof | account status/session; check current grantability and invitation validity |
| Pack | order version, line IDs/quantities, location, packing evidence optional | packing record/remaining allocation; quantity and cancellation locks |
| Create shipment | order/version, line quantities/location, courier account, method, pickup/destination, weight/dimensions, external reference generated server-side | 202 operation; validates COD sum across parcels <= remaining collection obligation |
| Receive return | case/version, parcel reference, quantities actually received, timestamp, evidence | receipt/quarantine movements; cannot imply inspection |
| Inspect return | case/version, each item's condition/disposition/quantity/recoverable value, evidence | inspection and eligible resolution quantities; partition checks |
| Refund preview | order/case, credited lines/quantities, reason, desired method, allowed reimbursements | immutable expiring preview ID, components, policy basis, totals, required approvals |
| Approve refund | preview ID, expected version, approval reason | obligation ID, frozen component amounts/due time; reject stale preview |
| Execute refund | obligation ID/version, method, verified destination reference, execution amount, step-up proof | 202 operation or manual-payment task; amount reserved atomically |
| Record manual refund | obligation/operation, verified external reference, paid amount/time, proof attachment, executor | confirmed payment and outstanding amount; screenshot alone not an automatic bank confirmation |
| Settlement import | account, statement object/hash, format/version, period | validation job and unmatched lines; no postings until confirmed |
| Reconcile settlement | batch/version, component matches, fee corrections, remittance matches, discrepancy decisions | matched/unmatched amounts and posting IDs; zero tolerance by default |
| Policy publish | draft ID/version, effective_at, change_reason | published version or field-level conflicts; no retroactive mutation |

Every endpoint needs generated examples for success and applicable errors. This catalog establishes scope and behavior; complete OpenAPI is an implementation deliverable validated against it, not an invented claim that a machine-readable contract already exists.

## 7. Provider adapter contract

| Method | Required semantics |
|---|---|
| `capabilities()` | Actual supported features for adapter version/account; no optimistic defaults |
| `validate_credentials()` | Read-only connection check and account identification |
| `list_locations()` / `quote()` | Versioned external codes, method/weight constraints, quote expiry and components |
| `create_shipment(command, operation_key)` | Stable external reference, normalized result and raw evidence; detect partial bulk success |
| `find_shipment(external_ref)` | Resolve uncertain creates if supported |
| `get_label()` / `cancel_shipment()` | Capability/error-aware; cancellation request != physical stop |
| `get_tracking()` / `parse_webhook()` | Normalized events with original time, identity and mapping version |
| `request_return()` / `request_exchange()` | Only if verified; distinguish reverse parcel from undelivered RTO |
| `get_collections()` / `get_settlements()` | Separate collection, fee and remittance evidence with amount units |
| `submit_claim()` | Optional capability; retain merchant manual claim path |

Adapter test kit must cover authentication, payload/amount units, phone/address normalization, duplicate create, timeout-after-success, unsupported service, unknown/reordered events, partial batches, rate limits, reconciliation and PII redaction. Do not assume all couriers sign webhooks or expose settlement APIs. Manual tracking/statement import must preserve actor and evidence.

## 8. Security, data lifecycle and operational interfaces

Selected security reference: least privilege, deny by default, object ownership checks, secure token recovery and modern password hashing following [OWASP Authorization](https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html), [Forgot Password](https://cheatsheetseries.owasp.org/cheatsheets/Forgot_Password_Cheat_Sheet.html) and [Password Storage](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html). Use Argon2id with parameters measured and pinned for deployment resources. Never log raw passwords, tokens or OTPs.

| ID | Requirement |
|---|---|
| SEC-01 | HTTPS, trusted proxy configuration, cookie security, CSRF/origin protection, constrained CORS, security headers and explicit upload/download authorization. |
| SEC-02 | Verify ownership on nested IDs and cross-resource relations. Prevent changing foreign-key IDs to access another customer's document, coupon or refund. |
| SEC-03 | Parameterized queries, schema-validated payloads, size/time limits, escaped output and controlled templates. Prevent SSRF through adapter endpoints, PDF/image fetch and webhook configuration. |
| SEC-04 | Critical secrets delivered through deployment secret mounts or reviewed secret manager, excluded from Docker images, logs, backups accessible to ordinary staff and configuration exports. |
| SEC-05 | Application DB user cannot run migrations, create roles or alter audit/ledger protections. Separate migration, runtime, reporting and backup credentials. |
| SEC-06 | Quotas on expensive search/export/PDF/OTP and cart reservation endpoints. Redis outage uses bounded DB fallback for critical limits or rejects the risky action; never silently disables protection. |
| SEC-07 | Record privileged commands, PII views/exports, permission changes, failed security actions and policy decisions. Avoid storing full PII again in audit diffs. |
| SEC-08 | Account compromise response revokes sessions, rotates credentials, freezes unauthorized money operations, preserves evidence and queues affected orders for review. |
| SEC-09 | Restore procedure reapplies deletion/tombstone/legal-hold state so restored backups do not silently reactivate erased accounts. External side effects are disabled during recovery until reconciled. |

| Data class | Lifecycle rule |
|---|---|
| Orders, invoices, financial journal | Retain under approved fiscal/legal schedule; preserve integrity; restrict unnecessary PII |
| Account profile | Correctable; erase/anonymize after verified request subject to lawful retention/holds |
| OTP secrets and invitation tokens | Expire promptly; store only protected verifier; retain minimized security event evidence according to schedule |
| Courier raw payloads | Shortest operationally useful reviewed retention; preserve normalized evidence where needed |
| Marketing/visits | Purpose-limited retention and consent handling; no default two-year raw-PII store |
| Risk history/IP | Review/expiry schedule, access restriction, correction and appeal; no indefinite retention merely because v4 said persistent |
| Audit/processing logs | Purpose and access controls separate from marketing; retention legally reviewed |
| Backups | Encrypted, access logged, age-limited by approved schedule; object data and encryption-key recovery separately planned |

Privacy rights export/erasure is a background workflow with identity verification, case history, legal-hold evaluation, per-system completion and final evidence. A privacy request cannot invoke unrestricted database deletion.

## 9. Remaining implementation design work

The specified foundation can be implemented now. Before a module is coded, its migration and generated OpenAPI schema must express the fields and guards above; its acceptance scenarios must be selected from file 04. Before a provider goes live, the provider-specific contract tests and named external gates must pass. No external service capability, legal deadline configuration, throughput guarantee or tax profile is considered verified merely because an interface exists.
