# Product Specification — Standalone Algerian COD Backend

Version 1.0 · 16 September 2026

Authority: this file defines behavior. [Money definitions](03_MONEY_AND_CALCULATIONS.md) are authoritative for amounts; [technical contracts](02_TECHNICAL_DATA_API.md) define implementation interfaces; [validation](04_VALIDATION_DELIVERY_OPERATIONS.md) defines evidence of completion. Legal findings and unresolved external facts are in [READ FIRST](00_READ_FIRST.md).

## 1. Product purpose, scope and boundaries

Provide a business owner with a configurable backend to sell physical products, confirm customer identity, manage inventory, deliver COD orders, handle returns/exchanges, track money, delegate staff work and measure results.

| ID | Requirement |
|---|---|
| SCP-01 | One business operates each installation, with its own database, secrets, documents and backups. No shared customer, stock, money or warning records between installations. |
| SCP-02 | Expose versioned HTTP JSON APIs and generated OpenAPI contracts for a later React storefront and administration application. No frontend, mobile application or UI implementation is delivered in this scope. |
| SCP-03 | Include all original feature areas: guests/accounts, catalog/search, cart holds, locations, shipping, orders, OTP, tracking, receipts, returns, rewards, notifications, suggestions, likes, restock alerts, staff, audit, fraud review, analytics and Meta integration. |
| SCP-04 | Enable COD and evidenced manual prepayment/refund recording. An electronic payment provider requires its own approved adapter; uploading a transfer image does not confirm payment. |
| SCP-05 | DZD is the installation transaction currency. Arabic and French business content/customer messages; English admin/API documentation. Store translations as data; preserve original Arabic characters. |
| SCP-06 | Build owner configuration rather than merchant-specific changes to core rules. New courier protocols may require adapter code; new rates or commercial policies must not. |
| SCP-07 | Exclude a public multi-seller marketplace, platform collection of merchants' funds, payroll, purchasing ERP, fiscal filing engine and frontend implementation. These were not requirements in v4. |
| SCP-08 | Maintain line/parcel-level quantities so partial fulfillment, returns and refunds can be represented. Split shipping is disabled until a configured courier/manual workflow supports it; do not silently split a customer's charge. |

Success measures: no overselling under the agreed concurrency test; no duplicate financial postings or courier operations under replay; every financial dashboard total traceable to source entries; permitted staff can complete their assigned work; all failures reach an actionable queue.

## 2. Definitions and authority

| Term | Meaning |
|---|---|
| Owner | Merchant administrator with all business permissions and protected ownership-management rights |
| Staff member | Invited account with one or more configurable permission sets |
| Customer | Stable internal identity; may use guest checkout or registered access |
| Verified phone | Evidence of control of a normalized phone at a recorded time; not permanent proof of personal identity |
| Cart hold | Short-lived reservation that prevents competing checkout while it is valid |
| Order allocation | Stock committed to an accepted order; distinct from a temporary cart hold |
| Shipment | One physical parcel/consignment, with direction and item quantities |
| RTO | An undelivered outward shipment returning to the sender; not a post-delivery consumer refund |
| Return case | A customer/merchant after-sales request with reasons, quantities, evidence and a resolution |
| Refund credit | Approved reduction of customer charges that creates a repayment/credit obligation |
| Refund payment | Actual money transfer to settle that obligation |
| Settlement | Courier's accounting for collected COD, fees, adjustments and money remitted |
| Return eligibility | Rules and deadlines under which a request can be considered; not a payment status |
| Commercial warranty | A distinct after-sales commitment; it does not hold courier money until expiry |
| Estimated profit | Projection using estimates; not cash earned or guaranteed |
| Order contribution | Operational revenue less attributable costs, before unallocated overhead and income tax |

Authority by fact: merchant owns prices and policy; inventory movements establish stock; courier evidence establishes external parcel events; confirmed transactions establish collection/payout; the internal ledger establishes financial balances; inspection establishes recoverable stock. Conflicts create a case rather than silently overwriting evidence.

## 3. Merchant onboarding and configuration

| ID | Requirement |
|---|---|
| CFG-01 | Installation begins in SETUP. Activation requires owner account and MFA, legal profile, location/serviceability setup, price/tax profile, published terms, privacy profile, delivery/return rules, stock and at least one verified fulfillment method. |
| CFG-02 | Store states: SETUP, ACTIVE, CHECKOUT_PAUSED, ARCHIVED. Pausing checkout keeps existing tracking, claims, refunds, documents and staff operations available. |
| CFG-03 | Merchant profile stores display/legal names, legal form, registration/tax identifiers as applicable, contact details, address, verified domains, document identity, customer-support contacts and privacy contact. |
| CFG-04 | Settings follow DRAFT → VALIDATED → PUBLISHED → SUPERSEDED. Store schema version, revision, effective time, author and reason. Show validation errors and affected behavior before publish. |
| CFG-05 | Snapshot applicable prices, discount allocations, taxes, policy versions and promised delivery terms at checkout. Later changes do not rewrite accepted orders. Legally required remedies remain a separate applicable-law decision. |
| CFG-06 | Resolve commercial policy by variant override, then category, then store default. Reject ambiguous equally ranked matches. Present the resolved policy and its source. |
| CFG-07 | Mandatory legal profiles outrank owner commercial settings. A user cannot disable audit, balanced postings, ownership checks, refund caps or stock integrity by changing configuration. |
| CFG-08 | Financial/policy configuration changes require explicit scopes and audit. Secrets are write-only after creation; show only provider/account labels, verification result and last rotation. |
| CFG-09 | Export/import configuration as a versioned manifest excluding secrets and personal data. Import supports validation-only mode and never silently replaces live settings. |

### Required settings catalog

| Group | Fields and validation |
|---|---|
| Store | Locale defaults, Africa/Algiers reporting timezone, contacts, verified frontend URL, legal-document versions |
| Catalog | Required locales, SKU rules, low-stock thresholds, allowed media, manual stock adjustment reasons |
| Cart | Hold TTL default 20 minutes, allowed range 15–30 minutes; quantity/active-cart caps; no unlimited renewal by polling |
| Prices | Owner sale prices, explicit tax profile, delivery charge rules, discount rules and effective dates |
| Delivery | Home/stopdesk options, serviceable areas, courier priorities, courier accounts, contractual weight/COD caps, rate freshness and fallback tables |
| Returns | Reason/category eligibility, voluntary window, accepted conditions, evidence, inspection process, transport bearer, refund method, deadlines, fees where permitted |
| Exchanges | Allowed replacement products, inspect-before-replace default, replacement hold period, price basis, customer fees, difference payment method |
| Rewards | Enabled, eligible spend, target amount, fixed/percentage coupon, cap, minimum basket, expiry, restoration rules, inactivity policy |
| Risk | Countable reasons, rolling window, review threshold, manual ban controls, zone COD caps, prepayment requirements where supported |
| Staff | Permission sets, MFA options, approval thresholds, allowed refund operators, session settings within security limits |
| Notifications | Templates/translations, provider choice, authentication/transactional/marketing limits, retry policy |
| Reporting | Ad attribution method, cost allocation method, financial period close permissions and missing-cost treatment |
| Privacy | Purposes, lawful-basis review, processors, retention schedule, consent versions, legal holds, permitted export destinations |

No live return window, tax rate, courier fee or reward spend target is invented. The owner must configure required commercial values. Safe transport/customer deductions start at zero until a permitted policy is explicitly published.

## 4. Permissions and staff lifecycle

| ID | Requirement |
|---|---|
| IAM-01 | Owner may create custom roles and grant any business permission. Role templates are starting points, not fixed restrictions. |
| IAM-02 | Deny by default. Evaluate permissions, record ownership/scope, account status and transition conditions on every request, export and worker command. |
| IAM-03 | Permissions do not override invariants. Even the owner cannot delete audit history or edit a posted ledger amount; corrections use linked reversals. |
| IAM-04 | Staff creation uses an email invitation with recipient, roles, scopes, inviter, expiry and one-use token. No password is sent by email. Default invitation expiry: 48 hours. |
| IAM-05 | Acceptance verifies token and intended email, sets password, verifies staff phone, enrolls mandatory MFA and activates the account atomically. Already active email requires authenticated linking/role update, not a second identity. |
| IAM-06 | Invitation resend revokes the earlier token. Expired/revoked/used invitations do not activate accounts. Email scanners opening a link cannot consume it; acceptance requires POST. |
| IAM-07 | Staff states: INVITED, ACTIVE, SUSPENDED, DEACTIVATED. Disable/revoke permissions immediately invalidates active sessions and pending privileged authorization. |
| IAM-08 | Preserve the original 8-hour inactivity expiry; selected absolute staff session lifetime is 24 hours. Require fresh MFA for credential changes, owner transfer and refund execution after session elevation expires. |
| IAM-09 | Every staff/owner login requires password plus MFA. SMS OTP remains supported; authenticator MFA and offline recovery codes are recommended alternatives. Recovery is audited and cannot be completed merely by editing a phone field. |
| IAM-10 | Only ownership authority can appoint/remove owners. Prevent removing, suspending or revoking the last active owner. Owner transfer requires recipient activation and fresh authentication. Recommend two owners; do not require fictitious accounts. |
| IAM-11 | Staff administration can be delegated explicitly. Delegates cannot grant permissions outside their grantable set, self-elevate or assign ownership. Custom role changes are checked like direct grants. |
| IAM-12 | Permission edits use revision checks; list and export responses redact fields independently of action permissions. Preserve historical actor identity after deactivation. |

### Permission vocabulary

| Area | Independent permissions |
|---|---|
| People | `staff.read`, `staff.invite`, `staff.manage`, `roles.manage`, `customers.read`, `customers.manage`, `pii.phone.read`, `pii.ip.read`, `customers.export` |
| Catalog | `catalog.read`, `catalog.write`, `prices.write`, `inventory.read`, `inventory.adjust`, `inventory.reserve.manage` |
| Orders | `orders.read`, `orders.confirm`, `orders.hold`, `orders.pack`, `orders.cancel`, `orders.correct`, `orders.export` |
| Logistics | `shipments.create`, `shipments.retry`, `shipments.events.correct`, `couriers.configure`, `shipping_rates.write` |
| Returns | `returns.read`, `returns.review`, `returns.inspect`, `exchanges.manage` |
| Money | `finance.read`, `costs.write`, `refunds.request`, `refunds.approve`, `refunds.execute`, `settlements.import`, `settlements.reconcile`, `finance.adjust`, `finance.export` |
| Risk | `risk.read`, `risk.review`, `risk.restrict`, `risk.clear` |
| Engagement | `suggestions.manage`, `notifications.send`, `rewards.configure`, `rewards.adjust`, `marketing.read`, `marketing.configure` |
| Governance | `settings.write`, `policies.publish`, `audit.read`, `privacy.manage`, `documents.configure` |

Default templates preserve v4: Order Manager; Catalog Manager; Logistics Coordinator; Support Agent; Warning Reviewer; Marketing Manager. Add Finance Operator for delegated refunds/reconciliation. Owner can compose or replace these. Marketing reports do not imply raw phone/IP access. Refund approval and execution are distinct even when the owner performs both; merchant can require different people above a threshold.

## 5. Customer identity and account lifecycle

| ID | Requirement |
|---|---|
| ACC-01 | One active normalized phone binding per customer identity within the installation. Store stable UUID separately from phone. Validate Algerian numbers with a maintained numbering library/dataset, not a single handwritten pattern. |
| ACC-02 | Guest browsing needs no identity. Guest checkout requires a phone verification challenge bound to that checkout. Guest email is optional, not a fraud key, and receives no receipt email under the original delivery policy. |
| ACC-03 | Registered account requires verified phone, verified email and password. Existing guest history can attach only after ownership verification; email coincidence is insufficient. |
| ACC-04 | Registered checkout requires an authenticated session and verified phone; first order and risk-triggered or changed-phone orders require fresh OTP. Guests require fresh verification for every checkout. |
| ACC-05 | OTP: six digits, five-minute expiry, at most three verification attempts, five requests/hour and ten/day per phone, plus IP/session abuse limits. Daily cap creates a 24-hour challenge lock, not a permanent customer ban. |
| ACC-06 | Store challenge verifier securely, never log codes. Resend invalidates superseded codes. Successful proof has purpose, phone, session and expiry, is consumable once, and cannot authorize a different checkout. |
| ACC-07 | After two delivery failures allow configured voice fallback or supervised review. A provider delivery receipt is not successful customer verification. Manual verification must create explicit evidence with responsible staff; it is not an undocumented OTP bypass. |
| ACC-08 | Login/recovery endpoints return generic responses to avoid account discovery. Password reset uses short-lived one-use tokens; completion invalidates existing sessions. |
| ACC-09 | Lost-phone recovery requires verified email plus controlled recovery evidence and audit. Do not hand historical PII or store credit to someone solely because they now control a recycled number. Ambiguous ownership goes to review. |
| ACC-10 | Phone/email changes require step-up verification, conflict checks, notification to previous channel where available and session revocation. Record binding history; do not automatically transfer warning history to another person. |
| ACC-11 | Customer states: GUEST, REGISTRATION_PENDING, ACTIVE, RESTRICTED, SUSPENDED, DELETION_REQUESTED, ANONYMIZED. Restriction does not block access to existing return rights, documents or complaints. |
| ACC-12 | Account deletion removes unnecessary profile data and login access while retaining legally required business records under reviewed retention rules. Legal holds stop affected deletion jobs. |
| ACC-13 | Guest order access uses a high-entropy scoped token; detailed PII, refunds and account linkage require additional verification. A sequential order number or courier tracking code alone is not authorization. |
| ACC-14 | Merge customer accounts only through a reviewed operation that resolves phone, email, rewards, credit, restrictions and history; never merge solely by shared IP. |

## 6. Catalog, inventory, holds and cart

| ID | Requirement |
|---|---|
| CAT-01 | Products contain category, translated name/description, media, status and one or more variants. Variant contains unique SKU, option values, price reference, weight/dimensions where required and stock rules. |
| CAT-02 | Product states DRAFT, ACTIVE, ARCHIVED. Only active saleable variants appear in checkout. Archiving does not remove historical order descriptions, media/document references or refund ability. |
| CAT-03 | Categories and variants support search/filter, explicit availability and low-stock thresholds. Search treats Arabic/French names as first-class content; original text is preserved. |
| CAT-04 | Price changes are versioned. Current catalog price updates do not change accepted orders. Owner cannot silently increase an accepted COD amount without an explicit customer-approved amendment. |
| CAT-05 | Purchase cost is not sale price. Missing cost is UNKNOWN, not zero. Sales can proceed if allowed, but final contribution is marked incomplete until required cost data exists. |
| CAT-06 | Media uploads require permission, size/type validation, malware handling for attachments and safe serving. No arbitrary server filesystem path or remote URL fetch from user input. |
| INV-01 | Maintain sellable on-hand, quarantine, cart-held, order-allocated and in-transit quantities separately. Inventory movements are append-only; adjustments require reason and actor. |
| INV-02 | `available_to_sell = sellable_on_hand − active_cart_holds − active_order_allocations`. All quantities are nonnegative integers; weighted goods require a separate later unit model. |
| INV-03 | Add to cart attempts a database reservation. If quantity is unavailable, fail that change explicitly; do not show a guaranteed hold. Public API returns held quantity and server expiry. |
| INV-04 | Hold expiry defaults to 20 minutes. Removing items, cancelling cart or expiry releases them. Bounded renewal requires meaningful cart activity and abuse controls; background polling cannot extend indefinitely. |
| INV-05 | Checkout atomically converts the customer's live cart holds to order allocations. Physical on-hand stays unchanged and available stock does not decrease twice. |
| INV-06 | For an expired hold, checkout must reacquire stock atomically or return STOCK_CHANGED. The UI can retain the cart, but cannot promise the expired units. |
| INV-07 | At dispatch, decrease physical sellable on-hand and order allocation, increase outbound in-transit. At delivery, end in-transit and recognize product cost. |
| INV-08 | RTO/consumer returns first enter received quarantine. Inspection partitions quantity into sellable, damaged/rework, missing or disputed. Only accepted sellable units increase available stock. |
| INV-09 | Confirmation/review holds have a separate owner-configured allocation deadline. Expiry produces STOCK_RECHECK_REQUIRED and releases allocation; later approval rechecks stock before confirmation. Never dispatch a released allocation. |
| INV-10 | Multiple locations may be represented by stock-location IDs; start with one default location. An enabled transfer requires source dispatch and destination receipt. No negative-location adjustment to fake availability. |
| INV-11 | Low-stock event occurs on threshold crossing. Restock notifications occur when available stock crosses from zero to positive; require a fresh availability check before sending. |
| INV-12 | Stock counts, return inspection, checkout and dispatch lock affected stock rows in stable order. Expired holds are released under the same locking discipline before availability decisions. |

Example: on-hand 10, cart holds 2, allocation 0 → available 8. Checkout moves holds 2 to allocation 2 → available remains 8. Dispatch gives on-hand 8, allocation 0, in-transit 2 → available remains 8. This satisfies “held, then stock updated at checkout” without pretending the item physically left at checkout.

| ID | Cart requirement |
|---|---|
| CRT-01 | Cart identity is scoped to a guest session or account. Persist version, lines, reservation IDs, selected delivery, coupon selection and price-preview revision. |
| CRT-02 | Server recalculates price, serviceability, taxes and discounts at checkout; client totals are never authoritative. |
| CRT-03 | Changed price/policy after preview requires a new quote and explicit confirmation, not silently accepting a larger total. |
| CRT-04 | Offline cart synchronization is supported through versioned line updates and conflicts. Offline clients cannot reserve stock or confirm orders. |
| CRT-05 | Guest/account cart merge consolidates quantities only within valid stock/limits; report conflicts instead of blindly summing holds. |

## 7. Geography, customer delivery pricing and courier setup

| ID | Requirement |
|---|---|
| SHP-01 | Store versioned wilaya/commune records with Arabic/French names, validity dates and predecessor references. No hardcoded count. Courier geography codes are separate mappings. |
| SHP-02 | Address validation checks commune/wilaya membership in the selected dataset and serviceability for the chosen method. Home delivery requires address details; stopdesk requires a valid selected pickup point. |
| SHP-03 | Merchant sets customer delivery prices per zone/method, with optional explicit rule to pass through a courier quote. Courier billed cost is always a separate amount. |
| SHP-04 | Rate records support origin, destination, method, weight band, COD/insurance components, effective dates and contract reference. Conflicting matches fail validation. |
| SHP-05 | Quote response includes customer charge, estimated courier cost visible only to permitted staff, valid-until, source, currency, promise window and supported services. |
| SHP-06 | If courier rate API fails, use a published permitted fallback. Without a valid price/serviceability decision, stop checkout with an actionable error; never invent a price or assume serviceability. |
| SHP-07 | Merchant chooses courier strategy: manual assignment or ordered configured providers. Automatic selection must satisfy address, weight, COD and service constraints. Customer sees the merchant's published delivery offer. |
| SHP-08 | Switching courier after checkout preserves agreed customer price unless the customer accepts an amendment. Increased merchant cost changes estimated contribution. |
| SHP-09 | Provider account stores adapter version, encrypted credentials, callback identity, capabilities, contact/claim terms and quote freshness. Activate only after successful credentials and contract tests. |
| SHP-10 | Courier capability flags: rates, create, lookup by external reference, label, cancel, tracking poll, webhook, return pickup, exchange, collection report, settlement report, claims. Unsupported means unavailable or manual; never pretend support. |
| SHP-11 | New provider code implements the adapter contract; configurable mappings handle known status/code variations. Owner cannot execute Python code, arbitrary templates or untrusted network requests through settings. |

## 8. Checkout, order management and lifecycle

### Independent state dimensions

| Dimension | States / meaning |
|---|---|
| Order decision | PLACED, PENDING_REVIEW, STOCK_RECHECK_REQUIRED, CONFIRMED, CANCELLED, CLOSED |
| Fulfillment summary | UNFULFILLED, PARTIALLY_PACKED, PACKED, PARTIALLY_SHIPPED, SHIPPED, PARTIALLY_DELIVERED, DELIVERED, FAILED, RESOLVED_MIXED |
| Shipment booking | NOT_REQUESTED, QUEUED, SUBMITTING, BOOKED, UNCERTAIN, FAILED, CANCEL_REQUESTED, CANCELLED |
| Physical parcel | READY, HANDED_OVER, IN_TRANSIT, OUT_FOR_DELIVERY, AVAILABLE_AT_STOPDESK, DELIVERED, REFUSED, DELIVERY_FAILED, RTO_IN_TRANSIT, RTO_RECEIVED, LOST, DAMAGED |
| Customer collection | UNPAID, PARTIALLY_PAID, PAID, OVERPAID, DISPUTED; refund totals shown independently |
| Courier reconciliation | NOT_DUE, OPEN, PARTIALLY_RECONCILED, RECONCILED, DISPUTED |
| Return case | REQUESTED, UNDER_REVIEW, APPROVED, REJECTED, AWAITING_HANDOVER, IN_TRANSIT, RECEIVED, INSPECTED, RESOLUTION_PENDING, RESOLVED, WITHDRAWN |
| Refund execution | NOT_STARTED, APPROVAL_REQUIRED, APPROVED, PROCESSING, UNKNOWN_OUTCOME, SUCCEEDED, FAILED, CANCELLED |
| Eligibility | Per line/reason deadlines and conditions; derived OPEN/EXPIRED is not an order/payment state |

These separate dimensions follow the established commerce pattern cited in READ FIRST. The exact names above are this product's design. Order summaries are projections of line/parcel records, not a freely editable dropdown.

### Core transitions

| ID | Trigger and prerequisites | Result and side effects | Failure/recovery |
|---|---|---|---|
| ORD-01 | Submit checkout with valid quote, verified identity, stock and coupon | Atomic order/lines/snapshots, allocations, coupon consumption, pending reward record, audit and outbox event | Roll back all business changes on validation failure; replay returns original result |
| ORD-02 | Risk checks on accepted checkout | PLACED or PENDING_REVIEW; order confirmation document available | No courier booking while review/prepayment/stock gate is open |
| ORD-03 | Auto-confirm unflagged order or authorized reviewer approves | CONFIRMED after all required payment/stock checks; enqueue shipment preparation | If stock released, move to STOCK_RECHECK_REQUIRED instead |
| ORD-04 | Permitted staff packs allocated quantities | Fulfillment packing record; quantities cannot exceed remaining allocation | Concurrent pack/cancel conflict returns 409 |
| ORD-05 | Confirmed order needs courier booking | Persist operation with stable external reference; worker submits; attach label/tracking | Timeout is UNCERTAIN; lookup before repeat creation |
| ORD-06 | Authorized warehouse handover with booked parcel or evidenced manual dispatch | Physical shipment HANDED_OVER; inventory moves to transit once | Booking alone is not proof of physical handover |
| ORD-07 | Verified courier delivery event | Mark affected items delivered; set delivered time, sales/cost postings, earned rewards and notification | Missing collected amount leaves collection evidence incomplete; do not fabricate payment |
| ORD-08 | Refusal/failed delivery event | Record reason and attempt; begin RTO if confirmed | No stock restock, consumer refund or final fault attribution merely from REFUSED |
| ORD-09 | Warehouse receives RTO | Receive quarantine, inspect, post inventory recovery/writeoff, close parcel outcome | Missing/damaged quantities remain explicit claim items |
| ORD-10 | Customer requests cancellation before any packed quantity | Cancel remaining unfulfilled quantities; release stock; restore coupon per rule; reverse pending earnings | Existing courier booking requires provider cancellation or task; no dispatch after local cancellation |
| ORD-11 | Cancellation requested after packing | Create exception request for staff; provider/warehouse must confirm stop or recall | Customer cannot directly force CANCELLED while parcel remains in transit |
| ORD-12 | Correct accepted order | Before packing: documented amendment, repricing and stock/coupon revalidation; notify/reconfirm changed customer obligations | After dispatch: return/credit/supplement workflow, not historical mutation |
| ORD-13 | All physical work, financial balances, due obligations and cases resolved | Mark CLOSED with closure version/time; preserve history | Later legitimate adjustment creates reopening event; no destructive unlock/edit |

Additional rules: a order confirmation and payment evidence are separate documents; courier tracking may be pending at order creation; customer gets internal tracking access immediately and courier code when available. Merchant notes are never exposed publicly. Bulk actions return per-record results and respect the same permissions and state guards as single actions.

Automatic courier retries use bounded backoff with jitter; alert after three failed attempts as in v4. The original fixed 15-minute interval becomes a configurable upper cadence, not a requirement to repeat an uncertain create operation.

## 9. Tracking and courier events

| ID | Requirement |
|---|---|
| TRK-01 | Maintain immutable raw-event references and normalized history with provider occurrence time, received time, evidence and mapping version. Redact secrets/PII in ordinary logs. |
| TRK-02 | Authenticate inbound events using the provider's documented mechanism. Reject invalid signatures/authentication. No signature capability requires reviewed compensating controls and authoritative polling where available. |
| TRK-03 | Deduplicate provider event IDs; use an adapter-defined deterministic key when IDs do not exist. Distinct occurrences of the same status must remain distinguishable. |
| TRK-04 | Do not regress a delivered parcel because an older in-transit event arrives later. A genuine provider correction requires a correction path with financial impact review. |
| TRK-05 | Unknown status is stored and queued for mapping review; retain last trustworthy state and show data freshness. |
| TRK-06 | Customer tracking reads local projection with last-refreshed timestamp. Poll asynchronously by configured rate limits when webhooks are absent or stale. |
| TRK-07 | Tracking output exposes status/timeline/next step and necessary delivery details, not internal margin, warning reasons, staff notes or unrestricted PII. |

## 10. Returns, refunds and exchanges

### Decision precedence and selected defaults

Apply the legally applicable remedy profile first, then the accepted merchant policy, then approved discretionary goodwill. A voluntary return deadline cannot automatically reject a defect/warranty or protected claim. Store the decision basis, not just an APPROVED flag.

| Reason | Default handling | Customer charges | Risk/rewards |
|---|---|---|---|
| Wrong/nonconforming item or verified merchant error | Prioritize correction/replacement/refund under applicable remedy | No arbitrary handling deduction; merchant transport cost | Neutral history; restore appropriate redeemed coupon; reverse earnings on credited goods |
| Defective/damaged goods | Review evidence and applicable remedy/warranty; courier claim handled separately | Protected costs borne as required; do not make refund depend on winning courier claim | Neutral history, not a customer refusal strike |
| Late delivery | Evaluate protected remedy and accepted promise | Follow legal profile and eligible reimbursement | Do not assign customer fault merely because parcel refused |
| Customer-choice return | Owner-configured eligibility/window/condition | Disclosed permitted transport contribution possible; default handling fee zero | Neutral history; coupon restoration configurable |
| Size/color exchange by preference | Return and inspect, then replace if available | Owner-configured permitted transport charge | No extra earnings on unchanged exchanged value |
| Customer-caused undelivered refusal/uncollected parcel | RTO workflow; capture evidence and allow correction | Record merchant's actual courier loss; no automatic customer debt | Review banner if validated; no pending reward earning |

| ID | Requirement |
|---|---|
| RET-01 | Create case from delivered line quantities, or from a separate RTO/defect complaint type. Multiple cases may exist, but quantities/credits cannot overlap beyond remaining eligibility. |
| RET-02 | Capture reason, requested remedy, quantities, evidence, customer description, requested-at, original delivery time and policy/legal profile versions. |
| RET-03 | Eligibility engine returns ALLOW, DENY_COMMERCIAL_POLICY or MANUAL_REVIEW with reasons and deadlines. Protected/ambiguous claims cannot be finally denied by an expired voluntary window alone. |
| RET-04 | Record return dispatch/proof, merchant receipt and inspection dates separately. Legal timer triggers can differ from commercial request deadlines; a queue must show overdue obligations. |
| RET-05 | Approval creates authorization and logistics instructions; physical return is not assumed. Customer may withdraw a request until irreversible processing begins. |
| RET-06 | Inspection records quantities, condition, photos/evidence, inspector and disposition. Discrepancies create a review case, not silent rejection or disposal. |
| RET-07 | Returned goods default to quarantine. Restore inventory at recoverable cost; damaged original delivered goods must not be expensed twice. |
| RET-08 | Resolve with refund, repair, replacement, exchange, partial goodwill credit or rejection where justified. Repair records supplier/work order, status, costs, promised date and customer communications. |
| RET-09 | Bank transfer and cash pickup refunds require verified destination/recipient, approval, external reference/evidence, executor and timestamp. Store credit requires customer's applicable agreement and is not forced instead of a required money refund. |
| RET-10 | Refund preview itemizes original paid item values, taxes, refundable delivery, permitted deductions, reimbursement of customer-paid return transport and previously credited amounts. Approval freezes that calculation. |
| RET-11 | Cap sale credits by remaining eligible charges and refund payments by approved liability. Additional transport reimbursement/goodwill is a separately approved obligation; total cash out can validly exceed original sale payment. |
| RET-12 | Refund execution idempotent. Unknown external outcome freezes retry until lookup/reconciliation; it must not create a second transfer. |
| RET-13 | Customer refund does not wait for courier remittance if due. Cash shortfall generates an owner alert and payable obligation, not a false PAID/REFUNDED status. |
| RET-14 | Case closes only when all authorized physical dispositions and financial/replacement obligations are resolved. An expired commercial window does not close an existing claim. |
| EXC-01 | Exchange is one case linked to original credited lines and replacement order lines. Default: inspect first, then confirm replacement allocation and shipment. |
| EXC-02 | Quote replacement at owner's current published price unless an accepted same-item warranty policy provides a free replacement. Snapshot the quote and expiry. |
| EXC-03 | Apply original eligible item credit as consideration to replacement. Collect positive difference; refund/credit negative difference by agreed method. No duplicate original credit payment and exchange application. |
| EXC-04 | A free warranty replacement earns no new reward on its nominal catalog price. Record replacement cost and logistics as after-sales cost under the original order/case. |
| EXC-05 | If replacement is unavailable or quote expires, offer revised quote or eligible refund; do not indefinitely retain returned goods or money without a tracked obligation. |
| EXC-06 | Courier doorstep swaps are optional capability, disabled by default. Enabling requires package matching, inspection-risk policy, collection-difference support and failure reconciliation. |

## 11. Rewards, coupons and customer warning banners

| ID | Requirement |
|---|---|
| REW-01 | Registered, eligible customers receive a pending reward entry at accepted checkout. Pending rewards cannot generate a usable coupon or be spent. |
| REW-02 | Activate earnings only for verified delivered quantities. Base is discounted item value excluding shipping, tax and non-sale warranty replacements. Store owner target and policy version. |
| REW-03 | Each coupon requires the owner's explicit eligible-spend target. First bar begins at 0%; after a coupon, reset display to 10% and scale the next cycle's progress across the remaining 90%. The floor is visual, not extra spend credit. Carry excess qualifying spend forward; exact arithmetic is in file 03. |
| REW-04 | Owner chooses fixed/percentage coupon, maximum discount, eligible items, minimum spend, expiry, exclusions and whether stacking is allowed. Default: one coupon per order, no stacking. |
| REW-05 | Consume coupon atomically on order creation, as v4. An idempotent retry does not consume it again. |
| REW-06 | Restore a consumed coupon on valid pre-dispatch cancellation. After a fully credited merchant/courier-fault return, restore/reissue an equivalent coupon once. Original nominal value never becomes cash. |
| REW-07 | Customer-choice return restoration is owner-configurable. Default no automatic restoration until all discounted eligible items in the order are returned; partial return does not recreate the full coupon. |
| REW-08 | Customer-caused RTO: cancel pending earnings and do not automatically restore consumed coupon. Staff can apply an audited goodwill override. |
| REW-09 | Refund reverses earnings on credited item value, even if customer paid a return fee. Recompute backed milestone entitlements from net eligible-spend ledger: suspend affected unspent coupons and record deficits for spent entitlements. Future earnings restore backing before creating further coupons; never create cash debt or reduce a statutory refund. |
| REW-10 | Restored coupons retain original expiry; if expired, selected goodwill replacement validity is owner-configured. No infinite expiry extension through repeated returns. |
| REW-11 | Inactivity expiry is configurable, disabled until owner publishes it. If enabled, notify 14 days before the configured deadline where time permits. Expiry resets progress to the existing 10% floor after first threshold; unused coupons follow their own expiry rules. |
| REW-12 | Suspension prevents new reward redemption/earning under the policy; it does not erase paid balances or prevent required refunds. Every reward adjustment has event/line/case provenance. |
| REW-13 | Admin customer profile has a neutral return-history banner and a separate risk warning banner. Customer-facing notices explain actual restrictions and contact route; do not disclose internal fraud notes. |

## 12. Risk review and customer restrictions

| ID | Requirement |
|---|---|
| RSK-01 | Count only distinct validated customer-caused failures. Do not count merchant cancellation, defect, courier error, protected return, duplicate shipment event or unreviewed suspicion. |
| RSK-02 | Selected starting rule: first validated refusal shows an internal warning; two within a rolling 180 days place future orders in review. These are product defaults to tune, not Algerian market statistics. |
| RSK-03 | Permanent automatic banning disabled by default. Reviewer can clear, warn, require call confirmation, require an available verified prepayment method or impose a reasoned restriction. |
| RSK-04 | IP-only matches show a soft signal and never automatically hold/ban. IP capture has purpose/retention/access controls. No shared blacklist with other businesses. |
| RSK-05 | Review records evidence, count, reason, actor, dates, expiry and customer dispute/appeal outcome. Clear false positives without deleting historical audit. |
| RSK-06 | Risk holds stop courier submission. Approved release still checks identity, stock, payment requirements and policy validity. |
| RSK-07 | Banned customers can still access existing support, return/refund obligations and legally available data/document requests through a controlled route. |

## 13. Receipts, invoices and documents

| ID | Requirement |
|---|---|
| DOC-01 | At order creation generate immutable order confirmation/contract snapshot. Label it not paid. If courier code is not available, state pending rather than blocking order creation. |
| DOC-02 | Generate a distinct collection confirmation only on payment evidence. Generate invoices/credit notes according to the approved merchant fiscal profile. Delivery alone is not payment proof. |
| DOC-03 | Snapshot merchant identity, items, quantity, agreed price/discount/tax, delivery charge/address, method, terms, dates, original currency and document template version. |
| DOC-04 | Guest: protected web/PDF access, SMS link. Registered: protected web/PDF plus email. Staff can obtain print-ready output for invoice/paper handling where required. |
| DOC-05 | QR links use revocable scoped access, not raw PII or a predictable order identifier. Never expose full addresses through a public search by tracking number. |
| DOC-06 | Issued document numbering is unique and auditable; voids remain recorded. Corrections create linked documents, not overwritten PDFs. Invoice numbering requirements are finalized under EXT-03. |
| DOC-07 | PDF jobs are durable, access-controlled and retriable; document generation/email failure does not undo an accepted order. Templates are constrained and sanitized. |

## 14. Notifications, engagement and marketing

| ID | Requirement |
|---|---|
| ENG-01 | Registered customers can like/unlike products idempotently. Archived products disappear from active recommendations but historical references remain safe. |
| ENG-02 | Restock subscription is per variant, not every item in the store. Queue one notification when stock becomes available; unsubscribe after provider acceptance, track later delivery failure, and provide an explicit resubscribe action. |
| ENG-03 | Customers can suggest unavailable products with bounded text/media. States SUBMITTED, UNDER_REVIEW, ACCEPTED, REJECTED, ADDED; owner may link a created product. Acceptance is not a promise of stock or an order. |
| ENG-04 | Persist in-app notifications with read state for registered users; push is an optional configured channel with permission/subscription lifecycle. No browser push implementation in this backend delivery. |
| NTF-01 | Events produce notification intents via transactional outbox. Deduplicate by event, recipient and template purpose. |
| NTF-02 | SMS for OTP and selected order milestones; email for registered receipts/recovery/consented announcements; in-app for registered engagement. Owner can choose templates but cannot turn transaction messages into undisclosed marketing. |
| NTF-03 | Separate authentication quotas from transactional and marketing quotas. Preserve v4 in-app/email defaults as configurable budgets; critical account/security messages have a separate abuse-controlled path. |
| NTF-04 | Delivery states QUEUED, SUBMITTED, DELIVERED, FAILED, SUPPRESSED, EXPIRED. Provider acceptance and human receipt are not equivalent. Retry transient failures only; uncertain sends may produce duplicates and need provider idempotency/lookup where available. |
| NTF-05 | Language fallback: customer's supported preference, then merchant default. Store the sent template version, not sensitive rendered content in generic logs. |
| MKT-01 | Keep PageView, ViewContent, AddToCart, InitiateCheckout, Purchase and optional Lead contracts. Browser events will be implemented later by React; backend issues/accepts event identity and sends permitted CAPI events. |
| MKT-02 | Preserve one configured Purchase event at accepted checkout for original v4 behavior. Delivered outcome uses a distinct OrderDelivered custom event; do not emit a second Purchase merely to measure delivery. |
| MKT-03 | The same browser/server event uses the same event name and ID. A server retry reuses that identity. Provider acceptance does not prove provider deduplication or ad optimization. |
| MKT-04 | Recheck applicable consent before dispatch. No tracking payload is sent when required consent is absent/withdrawn. Hashing phone/email does not make the event anonymous. |
| MKT-05 | Marketing settings contain account IDs, encrypted tokens, reviewed API version, permitted event mapping and approved transfer/processor profile. No live marketing activation before EXT-05 and EXT-08. |
| MKT-06 | Capture permitted UTM/click attribution separately from operational orders. Cost data starts with manual/CSV import; Meta ad-spend API ingestion is a separate supported capability, not assumed from CAPI access. |
| MKT-07 | Visit analytics use purpose-limited event IDs, define unique-visitor/session windows and exclude known bots/test traffic. Label consent-related coverage gaps. Remove unverified market conversion-loss percentages from product claims. |

## 15. Administration and reporting contracts

| ID | Required backend read model / operation |
|---|---|
| ADM-01 | Work queues: pending review, stock recheck, shipment failures/uncertain operations, overdue delivery, RTO awaiting receipt, return inspection, refund due, settlement discrepancy and missing costs. Each exposes count, age, owner and next permitted action. |
| ADM-02 | Order list filters: created/delivered dates, independent statuses, zone, courier, payment, customer and risk. Detail includes timeline, lines, parcels, documents, cases, money summary and permission-filtered actions. |
| ADM-03 | Financial summary separates placed projection, delivered sales, net revenue, contribution, RTO loss, refunds payable, collected COD, remitted cash, courier receivable/payable and completeness. Equations live only in file 03. |
| ADM-04 | Reports by period, product, wilaya, courier and campaign include cost basis and allocation version. All projections reconcile to source ledger or explicitly declare estimated inputs. |
| ADM-05 | Staff/roles, merchant settings, consent/privacy requests, legal holds, provider health, notification failures and audit search are API-backed admin capabilities. |
| ADM-06 | Bulk imports/exports run asynchronously with validation preview, per-row errors, deduplication and access-controlled expiring download links. CSV values are safe against formula execution. |
| ADM-07 | Financial period close freezes a report revision; late events post in their defined effective/reporting period with disclosed adjustments. Never silently rewrite a previously exported closed report. |
| ADM-08 | Dashboard returns fresh-as-of timestamp, date basis, currency, coverage, incomplete-cost counts and zero-denominator N/A values. A missing courier payout is never displayed as zero debt by omission. |

## 16. Shared acceptance rules

Every mutating feature specifies actor, permission, input validation, state guard, transaction boundary, audit event, retry behavior and visible error code. Operations that affect money, stock, external shipment creation or invitations require idempotency. No owner configuration may violate immutable historical evidence or mandatory system invariants.

Backend delivery includes all domains above. A production capability can remain disabled pending a named external gate; its underlying configuration, validations, manual/test pathway and contract are still in scope. Full test scenarios and delivery gates are defined in file 04.
