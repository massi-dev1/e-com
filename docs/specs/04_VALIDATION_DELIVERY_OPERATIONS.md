# Validation, Delivery and Operations

Version 1.0 · 16 September 2026

This file defines how to prove the backend meets [product rules](01_PRODUCT_SPECIFICATION.md), [technical contracts](02_TECHNICAL_DATA_API.md), and [money rules](03_MONEY_AND_CALCULATIONS.md). The cases below are specification acceptance criteria; they have not been run against an implemented product.

## 1. Proposed quality targets

The numbers below are selected planning targets, not measured capacity or a contractual promise. Resolve EXT-07 with the actual buyer and deployment hardware before committing service guarantees.

| ID | Requirement | Target / evidence |
|---|---|---|
| NFR-01 | Correctness | Zero oversold units, duplicate posted business events or out-of-balance entries in concurrency/replay suites |
| NFR-02 | API read latency | p95 <=500 ms for indexed first-page catalog/order reads, measured at agreed load and data size |
| NFR-03 | Checkout latency | p95 <=1.5 s for local commit excluding external OTP delivery and courier calls; external work asynchronous |
| NFR-04 | Initial load-test envelope | Provisional 100,000 variants, 1,000,000 historical orders, 100 concurrent active API clients and 10 accepted checkouts/second sustained for 15 minutes, plus burst/contention tests; validate against hardware |
| NFR-05 | Job latency | p95 <=60 s from committed event to initial critical job attempt under normal provider/broker conditions |
| NFR-06 | Inventory expiration | Effective expiry enforced at checkout immediately; background cleanup p95 <=60 s after expiry |
| NFR-07 | Availability | Preserve original 99.5% monthly service target; define measurement/exclusions with buyer. A one-host reference deployment does not guarantee it. |
| NFR-08 | Recovery | Proposed RPO <=15 minutes, RTO <=4 hours, validated through a full restore drill; includes recoverable objects and secrets, not just database |
| NFR-09 | Security verification | Threat-model review, authorization matrix tests, dependency/image scans, secret scans and high-risk issue resolution before release |
| NFR-10 | Privacy | Processing/recipient inventory, documented retention, verified export/deletion path, access logging, no sensitive content in ordinary logs |
| NFR-11 | Accessibility support | Stable errors/field paths, Unicode/localized content and accessible document templates. Later UI targets WCAG 2.2 AA; backend delivery cannot certify the absent UI. |
| NFR-12 | API compatibility | OpenAPI contract-diff tests; no unannounced breaking changes within `/v1`; deprecations documented with consumer migration plan |
| NFR-13 | Observability | Every order/refund/shipment command traceable through request ID, business operation ID and audit history |
| NFR-14 | Operability | Failed/uncertain work visible with next action, owner and age; no indefinite invisible PROCESSING state |

Test data volume and concurrency are deliberately independent of claimed real merchant traffic. If the test envelope is too expensive or insufficient, document the measured tradeoff and update requirements before selling a performance promise.

## 2. Acceptance scenarios

Each row follows Given/When/Then semantics. Implement it as automated tests where feasible, with explicit expected data, financial entries and notifications. Add feature-specific boundary cases; this is the minimum critical scenario set, not a finite claim that every possible bug is covered.

### Configuration, identity and permission cases

| Test | Given / when | Required outcome | Rules |
|---|---|---|---|
| AT-001 | Store lacks tax/return/provider setup; owner activates | Activation returns named missing settings; no silent defaults | CFG-01, EXT-03, EXT-09 |
| AT-002 | Owner changes delivery price after accepted order | New quotes use new version; original COD unchanged | CFG-05, CAT-04 |
| AT-003 | Merchant policy conflicts with protected remedy | Publish rejects conflict or case uses protected profile with explanation | CFG-07, RET-03 |
| AT-004 | Two configuration editors publish same revision | Exactly one wins; other receives version conflict | CFG-04, API-05 |
| AT-005 | Owner invites staff and invitation is accepted | Staff sets own password, verifies phone/MFA; gains exact permissions | IAM-04–06 |
| AT-006 | Invitation opened by email scanner, then user | GET does not consume; explicit acceptance succeeds once | IAM-06 |
| AT-007 | Invite expired, revoked or replayed | Activation fails safely; no duplicate user/role grants | IAM-06 |
| AT-008 | Staff management delegate grants owner or excess scope | Denied and audited; no privilege escalation | IAM-11 |
| AT-009 | Finance-only user calls catalog edit or reads raw phone | Denied/redacted even with known IDs | IAM-02, IAM-12 |
| AT-010 | Owner revokes active staff privileges | Existing session immediately loses access; queued privileged work revalidated | IAM-07 |
| AT-011 | Last active owner is removed | Operation rejected; recovery path remains | IAM-10 |
| AT-012 | Two guests verify same phone concurrently | One active contact identity, separate scoped order access; no duplicate binding | ACC-01 |
| AT-013 | OTP exhausted/expired/reused/wrong purpose | Verification fails, no order confirmation; counts atomic | ACC-05–06 |
| AT-014 | SMS provider says delivered but user has not verified | No verified proof created | ACC-07 |
| AT-015 | Registered user changes phone or loses it | Controlled verification/recovery; no historical-account takeover | ACC-09–10 |
| AT-016 | Customer modifies another customer's order/document ID | No private data returned; no mutation | ACC-13, SEC-02 |
| AT-017 | Password reset completes | Old sessions revoked; generic request response prevents discovery | ACC-08 |
| AT-018 | Account deletion requested with a legal hold | Unnecessary profile removed where permitted; held records retained with evidence | ACC-12, SEC-09 |

### Catalog, stock and checkout cases

| Test | Given / when | Required outcome | Rules |
|---|---|---|---|
| AT-019 | Two carts request the last unit concurrently | At most one live hold; no negative availability | INV-02–03 |
| AT-020 | Stock 10, hold 2; same cart checks out | Cart-held 0, allocated 2, on-hand 10, available 8 | INV-05 |
| AT-021 | Expired hold; another customer bought stock | Checkout STOCK_CHANGED; no orphan order/coupon/payment effect | INV-06 |
| AT-022 | Worker expiry job is delayed | Checkout performs protected expiry/revalidation; correctness unaffected | INV-12 |
| AT-023 | Repeated cart polling/renewal abuse | No indefinite stock lock; meaningful-activity/cap rules enforced | INV-04 |
| AT-024 | Product archived or quote changed during checkout | Clear conflict/new quote; no hidden substitution or price increase | CAT-02, CRT-03 |
| AT-025 | Concurrent checkout uses one single-use coupon | One accepted redemption; other fails without stock leak | REW-05 |
| AT-026 | Same checkout idempotency key sent twice | Same order/result, one stock conversion and one coupon consumption | ORD-01, API-06 |
| AT-027 | Same key with different cart/address payload | 409; original result unchanged | API-06 |
| AT-028 | Process crashes after DB commit before HTTP response | Retry retrieves original accepted order; outbox work still discoverable | DBI-07 |
| AT-029 | Exception before checkout commit | No partial order/allocation/coupon/proof consumption | ORD-01 |
| AT-030 | Offline cart synchronizes stale quantities | Conflict/requote; no offline promise of reserved inventory | CRT-04 |
| AT-031 | Pending review allocation expires then reviewer releases | Stock reacquired or STOCK_RECHECK_REQUIRED; no unavailable confirmation | INV-09, ORD-03 |
| AT-032 | Dispatch consumes an allocation | On-hand/allocation decrease once; in-transit increases; no premature COGS | INV-07 |

### Shipping, courier and order cases

| Test | Given / when | Required outcome | Rules |
|---|---|---|---|
| AT-033 | Unsupported commune/weight/COD cap | No unsupported booking; explain unavailable service | SHP-02–06 |
| AT-034 | Rate API fails with valid published fallback | Use identified fallback; retain quote source and expiry | SHP-06 |
| AT-035 | No rate or permitted fallback exists | Checkout blocked; no guessed delivery fee | SHP-06 |
| AT-036 | Courier creates parcel but response times out | UNCERTAIN; lookup/reconcile original reference before retry | ORD-05 |
| AT-037 | Bulk courier operation partially succeeds | Successful rows preserved; retry only unresolved identities | Adapter contract |
| AT-038 | Duplicate signed delivered webhook | One delivery, financial effect, reward earning and notification intent | TRK-03 |
| AT-039 | Late in-transit event arrives after delivery | History retained without regression | TRK-04 |
| AT-040 | Bad webhook signature or account mapping | Reject/quarantine; no business mutation; security signal | TRK-02 |
| AT-041 | Unknown provider status | Preserve raw event, queue mapping review, keep last valid status | TRK-05 |
| AT-042 | Courier is unavailable during tracking read | Return last known status and freshness without hanging | TRK-06 |
| AT-043 | Customer cancels while staff packs | Lock/version resolves race; one permitted outcome; stock consistent | ORD-04, ORD-10 |
| AT-044 | Local cancellation but provider label already exists | No local dispatch; cancellation task remains until resolved | ORD-10 |
| AT-045 | Refusal event received | No sellable restock, no invented customer payment/refund | ORD-08 |
| AT-046 | RTO parcel has missing/damaged units | Inspection partitions stock; loss/claim recorded once | ORD-09, INV-08 |
| AT-047 | Two parcels deliver only part of order | Correct line quantities, partial state, reward/tax/cost allocation | SCP-08, ORD-07 |
| AT-048 | Delivered status lacks collection evidence | Sales/delivery state updates; collection remains unconfirmed | ORD-07 |

### Money, returns and exchanges

| Test | Given / when | Required outcome | Rules |
|---|---|---|---|
| AT-049 | Run F-01 through F-10 | Exact values, balances, quantity effects and completeness in file 03 | Financial fixtures |
| AT-050 | Same refund obligation executed concurrently | Reserved capacity prevents overpayment; one operation per intent | DBI-04 |
| AT-051 | Refund transfer outcome unknown | No blind new transfer; payable reservation remains until reconciliation | RET-12 |
| AT-052 | Original order partly paid then credited | Credit offsets unpaid charge first; only actual credit balance refundable | EQ-29 |
| AT-053 | Two return cases request same remaining unit | Cannot approve overlapping quantity/value | RET-01, DBI-03 |
| AT-054 | Refund cash plus mandatory transport reimbursement exceeds original payment | Original sale cap respected; separate approved reimbursement payable succeeds | RET-11, F-08 |
| AT-055 | Cash refund completes after credit approval | Liability/cash change only; no second revenue reduction | Posting map |
| AT-056 | Customer agrees store credit, then redeems it | Credit liability created then consumed; no double refund/discount | EQ-30, posting map |
| AT-057 | Courier has not remitted when refund becomes due | Refund payable and overdue alert remain; do not withhold automatically | RET-13 |
| AT-058 | Full defective return recorded | Merchant cost rule; no customer risk strike; correct coupon handling | RET, REW, RSK |
| AT-059 | Voluntary window expired but defect claim raised | Manual/legal remedy review; no blanket automatic rejection | RET-03 |
| AT-060 | Inspection is delayed near legal repayment deadline | Deadline warning/escalation; process cannot reset legal receipt date | RET-04 |
| AT-061 | Exchange costs more/less or replacement unavailable | Correct credit allocation and difference; refund option when unavailable | EXC-02–05 |
| AT-062 | Free warranty replacement | No artificial second sale/reward; after-sales stock/cost accounted | EXC-04 |
| AT-063 | Courier fees separately paid and settlement imported | No second expense/netting of the same charge | EQ-39, posting map |
| AT-064 | Statement/remittance imported twice | No duplicate collection, fee or bank entry | DBI-01 |
| AT-065 | Settlement bank amount short by 500 | Discrepancy remains open until evidenced adjustment/payment | F-07 |
| AT-066 | Missing cost is later provided | Provisional report becomes versioned complete result; history preserved | FIN-07 |
| AT-067 | Attempt to update/delete posted entry | Database denies; reversal path works and preserves audit | DBI-05–06 |
| AT-068 | Return item unsellable after original COGS expense | No second writeoff of original cost | EQ-13 |
| AT-069 | Ad pool split across delivered/RTO/cancelled orders | Sum allocations plus unallocated equals actual pool, not duplicated expense | EQ-54 |
| AT-070 | Closed period gets late courier correction | New adjustment/report revision, no silent rewrite | ADM-07 |

### Rewards, risk, engagement and operational cases

| Test | Given / when | Required outcome | Rules |
|---|---|---|---|
| AT-071 | Checkout earns pending progress then cancels | Pending entry removed/reversed; no spendable coupon generated | REW-01 |
| AT-072 | Delivery crosses multiple reward thresholds | Exact carryover/coupon count; duplicate event has no effect | EQ-49–50 |
| AT-073 | Refund reverses earnings backing spent coupon | Reward debt, not cash charge; future earnings offset debt | REW-09 |
| AT-074 | Partial return from discounted order | Original unit credit; no full duplicate coupon restoration | REW-07 |
| AT-075 | Merchant-fault full return | Coupon restored/reissued once under expiry rule | REW-06, REW-10 |
| AT-076 | Shared IP but different verified customers | Soft signal only; no automatic hold/ban | RSK-04 |
| AT-077 | False refusal reclassified as courier fault | Risk count corrected and restriction reviewed; history retained | RSK-01, RSK-05 |
| AT-078 | Two validated refusals within default window | Future order held, no courier dispatch; review can clear | RSK-02, RSK-06 |
| AT-079 | Out-of-stock variant becomes available twice | One notification per active subscription; no duplicate subscription send | ENG-02 |
| AT-080 | Notification flood exhausts marketing budget | OTP/security delivery budget not consumed by marketing | NTF-03 |
| AT-081 | PDF/email job fails after order accepted | Order remains valid; job visible/retriable; web state available | DOC-07 |
| AT-082 | Forged/predictable tracking or QR identifier | No unauthorized PII/document access | DOC-05, ACC-13 |
| AT-083 | Browser/server checkout marketing events | Same event identity; one intended purchase, delivered uses distinct event name | MKT-02–03 |
| AT-084 | Consent withdrawn before queued Meta send | Suppress delivery and log reason; do not replay later without valid basis | MKT-04 |
| AT-085 | Provider reports event accepted | Mark accepted, not proven deduplicated/optimized | MKT-03 |
| AT-086 | Broker/worker stops after event commit | Outbox survives; restart processes once per business identity | DBI-07 |
| AT-087 | Redis unavailable | Critical integrity preserved; throttle fallback or safe failure visible | SEC-06 |
| AT-088 | Export contains malicious spreadsheet formula text | Safe escaped export and restricted download | ADM-06 |
| AT-089 | Restore DB plus objects into isolated environment | Reconciliation passes; external sends disabled until approved recovery step | SEC-09 |
| AT-090 | Restored backup predates privacy deletion | Tombstone/deletion procedure reapplied before access restored | SEC-09 |

## 3. Test strategy

| Layer | Required coverage |
|---|---|
| Unit | Pure pricing, discount allocation, eligibility, role checks, state guards, reward arithmetic and report definitions |
| Property-based | Money conservation, nonnegative quantities, refund caps, balanced postings, allocation sums, duplicate/reordered events |
| PostgreSQL integration | Unique constraints, lock races, checkout atomicity, concurrent refund/stock/coupon operations, migrations and finance protection |
| Provider contract | Recorded/synthetic provider payloads, signature tests, amount units, timeout/retry/lookup, partial success and capability gaps |
| API contract | OpenAPI examples, generated client types, auth/ownership, validation, pagination and stable errors |
| End-to-end backend | Catalog → cart → verification → order → shipment → collection → settlement; RTO/refund/exchange/repair variants |
| Security | Object ID manipulation, privilege escalation, invitation replay, OTP abuse, CSRF/CORS, SSRF, injection, upload access and secret leakage |
| Performance | Realistic dataset and contention, per-endpoint p95, queue lag, DB lock waits, provider outage backlog |
| Recovery | Crash at each critical commit boundary, broker outage, backup/WAL/object restore and unknown external operation reconciliation |
| Documents/localization | Arabic/French PDF rendering, RTL layout, digits/currency, fonts, wrapping, safe names/addresses and print readability |
| Frontend handoff | Contract examples and documented browser obligations; actual React accessibility and pixel tests run when that application exists |

Never replace PostgreSQL concurrency tests with SQLite. Never infer a successful money movement from a mocked provider response alone in live acceptance; test with permitted sandbox evidence or documented manual evidence and clearly distinguish it from real transfers.

## 4. Delivery work packages and dependencies

All feature areas remain in scope. Sequence limits integration risk; it is not an instruction to omit later packages.

| Package | Depends on | Deliverable | Exit evidence |
|---|---|---|---|
| WP-01 Decisions and foundation | None | Repo conventions, architecture decisions, settings schemas, migration framework, CI, secrets design | Constraints/gates registered; dev/test environment reproducible |
| WP-02 Identity and staff | WP-01 | Guest/account lifecycle, sessions, OTP interfaces, invitations, MFA, roles/audit | Authorization and recovery tests pass |
| WP-03 Catalog and inventory | WP-01, WP-02 | Products, pricing, media, locations, stock movements, cart reservations | Last-unit race and expiry tests pass |
| WP-04 Money foundation | WP-01 | Ledger accounts/postings, tax-profile interface, expenses, cost basis and idempotency | Balance/immutability/calculation fixtures pass |
| WP-05 Checkout and orders | WP-02–04 | Quote acceptance, atomic checkout, policy snapshots, review/cancellation/packing | Crash and duplicate checkout suite passes |
| WP-06 Courier framework | WP-05 | Adapter interface, test/manual adapter, operations/inbox, tracking, geography mapping | Uncertain-create and duplicate webhook tests pass |
| WP-07 First live courier | WP-06, EXT-01 | Selected current adapter, contract/capability/statement mapping | Provider acceptance evidence |
| WP-08 Collections and settlement | WP-04–07 | COD evidence, fees, import/reconciliation, payout tracking | F-01/F-02/F-07 and discrepancy tests pass |
| WP-09 Returns and after-sales | WP-03–08 | Policy evaluation, return logistics/inspection, refund execution, exchanges/repairs/claims | Partial/full/duplicate/unknown-outcome tests pass |
| WP-10 Rewards and risk | WP-02, WP-05, WP-09 | Reward ledger, coupons, debt, review banners and evidence-based restrictions | Reversal/restoration/no-false-strike tests pass |
| WP-11 Engagement and communication | WP-02, WP-03, WP-05 | Suggestions, likes, restock, in-app/push interfaces, SMS/email, documents | Delivery/consent/dedup and PDF verification |
| WP-12 Reporting and Meta | WP-04–11 | Financial queues/reports, ad spend/allocation, consent-gated events and exports | Ledger/report reconciliation and event contract checks |
| WP-13 Privacy and hardening | Starts WP-01; completes after WP-12 | Retention/rights, access logs, security review, integration failure drills | Security issues closed, privacy gates reviewed |
| WP-14 Deployment and handover | All applicable packages/gates | Images, manifests, migrations, runbooks, backup/restore, API examples | Staging acceptance and restore drill evidence |

Provider/hosting work can proceed alongside independent modules. No business release depends on an untested adapter pretending to support an endpoint. Track actual engineering estimates per package after team capacity and provider documentation are known; do not promise a calendar solely from the project price.

## 5. Deployment and release procedure

1. Build immutable versioned images from pinned dependencies; scan secrets, dependencies and images; record SBOM/build provenance.
2. Run unit, integration, security, API contract and migration tests in CI against disposable services.
3. Deploy to staging with synthetic or properly de-identified data, separate provider credentials and outbound-message restrictions.
4. Back up production database/configuration before migration; verify backup metadata and available recovery point.
5. Apply reviewed expand-first migrations through a separate migration role. Backfill in resumable bounded batches. Do not rename/drop fields still used by current clients/workers.
6. Deploy compatible API and workers; check readiness, queue consumption, key dashboards and an approved synthetic workflow.
7. Monitor error/latency/financial-integrity signals. Roll back application only when schema and job envelopes remain compatible; otherwise forward-fix. Never blindly reverse data migrations that already transformed financial records.
8. Remove obsolete schema only in a later validated contract step. Record release version, changes and recovery instructions.

Production networks keep PostgreSQL, RabbitMQ, Redis and storage management endpoints private. Containers run with restricted permissions; storage volumes are persistent; clocks are synchronized. Avoid opening a database port to the internet for convenience.

For standalone delivery, provide installation/upgrade commands, environment-variable inventory, secret provisioning instructions, system requirements, diagnostic bundle procedure and sample configuration without live credentials. Upgrades must preserve business configuration and history.

## 6. Monitoring and alert ownership

| Signal | Detection | Response owner |
|---|---|---|
| API error/latency/readiness | Error rate and p95 versus deployment baseline | Operator/engineer |
| DB health | Storage, connections, replication/WAL if used, slow queries, lock waits | Operator/engineer |
| Outbox/job backlog | Age, retry count, dead-letter count; critical job latency threshold | Operator + affected business team |
| Shipment uncertainty | Any stuck uncertain create; age and attempts | Logistics |
| No tracking progress | Provider/method-specific age against expected delivery window | Logistics |
| Refund due/overdue | Outstanding obligation and preserved legal/commercial due date | Owner/Finance |
| COD reconciliation | Unmatched collection, overdue payout, discrepancy by account | Finance |
| Missing cost | Delivered orders without product/fee/spend completeness | Owner/Finance |
| Stock integrity | Negative bucket, held+allocated>on-hand, orphan allocations | Critical engineer + inventory owner |
| Ledger integrity | Unbalanced posting, source duplication, projection mismatch | Critical engineer + Finance |
| Authentication abuse | OTP pressure, failed logins, reset/invite spikes, new privileged grants | Owner/security operator |
| Provider health | Error types, rate-limit pressure, stale credentials/webhooks | Logistics/marketing/communications owner |
| Backup health | Missing scheduled backup, archive lag, unverified restore age | Operator |
| Privacy deadline | Due requests, pending deletion/holds, processor change | Privacy owner |

Alerts contain safe IDs, severity, first/last occurrence, count, owning team and runbook link. Deduplicate repeated symptoms. An alert does not automatically retry a payment or issue a new courier booking.

## 7. Backup and incident runbooks

### Backup plan

Selected initial plan: daily base/incremental backup schedule supported by the chosen backup tool, continuous WAL archiving, encrypted off-host copy in an approved location, monitored archive lag, daily object backup/versioning and separately recoverable encryption keys. Exact retention is reviewed under EXT-03/05; recovery cannot rely on a key stored only on the failed server.

Run a full restore before handover and at least quarterly thereafter as a proposed operating schedule. Verify users/roles, order counts, source/ledger balances, inventory buckets, documents/checksums, configuration, migrations and ability to reconcile pending external operations.

### Recovery sequence

1. Record incident time, affected services and last known external actions; pause risky writes/outbound workers if necessary.
2. Restore database/WAL and matching object/configuration material into an isolated environment.
3. Keep SMS, email, Meta, courier creates and money execution disabled.
4. Reapply known deletion/revocation information and rotate compromised credentials if relevant.
5. Reconcile operations that may have succeeded externally after the restored database point. Reimport provider/bank evidence before redriving them.
6. Validate inventory and ledger invariants, document access and queue state.
7. Resume read access, then controlled writes/workers. Monitor backlog and duplicates.
8. Record actual data loss/recovery time, residual discrepancies and corrective actions.

### Required incident playbooks

| Incident | Required handling |
|---|---|
| Courier outage | Stop unsafe creates, retain existing order state, use configured fallback only when allowed, show age and operational queue |
| Possible duplicate refund | Freeze affected obligation/execution, inspect bank/provider evidence, reconcile original operation; no blind retry |
| Inventory discrepancy | Pause affected variant checkout, count physical stock, append approved adjustment, release/reallocate orders with audit |
| Personal-data incident | Contain, preserve evidence, inform assigned privacy lead, assess applicable notification duties; do not assume a foreign-law deadline |
| Credential compromise | Revoke sessions/tokens, rotate provider credentials, inspect privileged/financial activity, communicate through verified channels |
| Broken migration | Stop incompatible writers, use compatibility/forward-fix plan or verified restore, reconcile external side effects |
| Lost owner access | Documented identity/ownership recovery, controlled reset, audit and notifications; no support backdoor password |

## 8. Traceability to the original v4 scope

| Original area | New authority | Key acceptance coverage |
|---|---|---|
| Roles/admin/staff | IAM, permission vocabulary | AT-005–011 |
| Catalog/cart/stock | CAT, INV, CRT | AT-019–032 |
| Wilaya/commune/shipping | SHP + versioned geography | AT-033–035 |
| Order/OTP/receipt | ACC, ORD, DOC | AT-012–018, AT-026–029, AT-081–082 |
| Fraud/warning list | RSK + neutral versus risk banner | AT-076–078 |
| Tracking/API resilience | TRK + adapter contract | AT-036–042 |
| Returns/refusal/refunds | RET, EXC + financial postings | AT-045–070 |
| Rewards | REW + EQ-47–52 | AT-071–075 |
| Notifications/restock/suggestions/likes | ENG, NTF | AT-079–081 plus feature contract tests |
| Meta/ad tracking | MKT + attribution/spend rules | AT-083–085 |
| Dashboard/analytics | ADM + dashboard definitions | AT-049, AT-065–070 |
| Security/privacy/audit | SEC, DAT + account/permissions | AT-008–018, AT-040, AT-082, AT-088–090 |
| Languages/PWA/offline | SCP-05, CRT-04 + future-client contracts | AT-030 and Arabic/French document/contract checks |
| Operation/nonfunctional | NFR + runbooks | AT-086–090 and measured drills |

## 9. Readiness and handover checklist

| Gate | Required evidence | Current specification status |
|---|---|---|
| Product scope | All v4 areas accounted for and latest corrections applied | Defined |
| Staff/customer boundaries | Permission vocabulary, recovery and sensitive data rules | Defined |
| Stock/order integrity | States, transaction boundaries and concurrency cases | Defined |
| Financial correctness | Equations, postings, examples, allocation and refund caps | Defined; accountant mapping pending |
| Backend contracts | Endpoint catalog, critical schemas, errors, data model | Defined; generated OpenAPI/migrations remain implementation work |
| Courier integration | Verified current adapter and merchant contract | EXT-01 pending |
| Communication | Provider coverage/sender setup and delivery contracts | EXT-02 pending |
| Consumer/tax/privacy | Reviewed policy profiles, invoice rules and processing formalities | EXT-03–05 pending |
| Hosting/recovery | Approved deployment location, backup/key plan and restore evidence | EXT-06 pending; runbook defined |
| Performance | Buyer workload/hardware and actual benchmark report | EXT-07 pending; proposed targets defined |
| Meta | Current version/permissions/consent and transfer review | EXT-08 pending |
| Merchant settings | Published real prices, rates, reward terms and policies | EXT-09 pending |
| Tests/security | CI results, critical acceptance suite, risk resolution | Defined plan; not implemented/tested software |
| Frontend integration | React implementation against API, browser accessibility/pixel/consent checks | Separate later delivery; backend handoff contracts defined |

Ready for coding a module: its rule IDs, schema/API, invariants, errors and acceptance cases are agreed, with no blocking external assumption for that module. Ready for live business use: applicable verification gates pass and operational evidence exists. These are different milestones.
