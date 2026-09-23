# Algerian COD Commerce Backend — Specification Package

Version: 1.0 · Prepared: 16 September 2026 · Language: English

**Product:** a configurable, standalone commerce backend installed for one business. The merchant owns its catalog, customer relationships, prices, policies, staff, courier contracts, and proceeds. The software exposes APIs for a future React storefront and admin application. No frontend implementation is included.

**Status:** implementation planning baseline, with explicit external verification gates. This is not a claim that legal review, provider certification, load testing, or development has already happened.

## Read in this order

| File | Authority |
|---|---|
| [01_PRODUCT_SPECIFICATION.md](01_PRODUCT_SPECIFICATION.md) | Scope, user behavior, configuration, permissions, workflows, and business rules |
| [02_TECHNICAL_DATA_API.md](02_TECHNICAL_DATA_API.md) | Architecture, implementation boundaries, database design, transactions, and API contracts |
| [03_MONEY_AND_CALCULATIONS.md](03_MONEY_AND_CALCULATIONS.md) | Financial definitions, ledger effects, equations, reconciliation, and worked examples |
| [04_VALIDATION_DELIVERY_OPERATIONS.md](04_VALIDATION_DELIVERY_OPERATIONS.md) | Acceptance scenarios, quality targets, tests, delivery sequence, monitoring, and recovery |

Read this file first for decision status and evidence. Requirements in these files supersede conflicting suggestions in the previous calculation reference. The user's latest instructions take precedence over the original v4 document.

## 1. Confirmed scope and decision status

| Topic | Decision | Basis |
|---|---|---|
| Delivery model | One business per installation, own database, credentials, deployment and backups | Confirmed by user |
| Backend foundation | FastAPI, PostgreSQL, Docker | Confirmed by user |
| Frontend | API contracts only; React will consume them later | Confirmed by user |
| Functional scope | Preserve all v4 capabilities; deepen their rules and failure handling | Confirmed by user |
| Pricing and policies | Merchant configures prices, delivery charges, return terms and reward values through admin APIs | Confirmed by user |
| Courier choice | Merchant-specific courier accounts; adapter implementation for each supported provider | Confirmed direction; provider still unknown |
| Staff | Owner invites staff by email; staff set their own password; custom permission sets | Confirmed by user |
| Inventory | Temporary cart hold; checkout commits held units; warehouse quantities remain physically accurate | User behavior translated into explicit inventory states |
| Reward timing | Pending at checkout; earned on verified delivery; reverse earnings on refunds | Selected recommendation, user delegated choice |
| Coupon restoration | Restore on pre-dispatch cancellation and merchant/courier fault; customer-choice cases configurable; no automatic restoration on customer-caused RTO | Selected recommendation; details in REW rules |
| Exchanges | Return, inspect, then replace by default; linked replacement order and explicit price difference | Selected recommendation, user delegated choice |
| Financial design | Append-only operational double-entry ledger plus order financial projections | Selected engineering design; not a complete statutory accounting package |
| Fraud policy | Review-first, evidence-based, no automatic punishment for legitimate returns | Selected recommendation, not a claim about national market averages |
| Architecture | Modular monolith with separate durable worker processes | Selected engineering design |

“Selected recommendation” means a concrete design choice made under the user's request to choose appropriate behavior. It is not an assertion that the original MD specified that choice. Merchant-configurable values must be saved explicitly during onboarding where no default is stated.

## 2. Important corrections to the original documents

| Original ambiguity or problem | Replacement rule |
|---|---|
| One order status mixes delivery, refunds and payment | Independent order, shipment, collection, settlement, return and refund states |
| All delivered orders remain in refund status | Only an actual case creates a return/refund status; eligibility is a separate time window |
| Expired guarantee means paid | Payment and settlement require transaction evidence; window expiry creates neither cash nor revenue |
| Refund starts from courier payout | Refund starts from eligible customer charges and payment allocations |
| RTO loses only delivery fee | Include actual transport, ads, packaging, processing and inventory damage/loss once |
| Courier fees subtracted from payout and again from profit | Recognize each expense once; settlement offsets a balance |
| Courier return event instantly restores sellable stock | Physical receipt plus inspection determines sellable quantity |
| Cart and checkout both subtract available stock | Checkout transfers cart-held units to order allocation without a second availability reduction |
| All returns cause fraud flags | Store neutral return history; only verified customer-caused failures affect restriction rules |
| A 10% reward reset ambiguously reduces the next spending target | Each coupon requires the owner's explicit spend target; the reset floor is presentation, not spendable credit; carry qualifying excess forward |
| Phone identifies the same person forever | Use a stable internal customer ID; phone ownership can change and requires controlled recovery |
| Two admins always mandatory | At least one active owner; prevent last-owner removal; recommend a second owner and recovery setup |
| All communication shares OTP limits | Separate authentication, transactional and marketing budgets so promotions cannot block access |
| Always live-fetch courier tracking | Persist local tracking history; refresh asynchronously; show freshness |
| One hardcoded courier API or Graph version | Versioned adapters and contracts; provider acceptance checks before activation |
| Fixed nationwide location count | Versioned official geography and separately mapped courier codes |
| Five-year retention asserted for every order | Category-specific retention schedule with legal basis; no unsupported universal duration |

## 3. Algerian evidence and its implementation consequences

Research was checked on 16 September 2026. Sources describe legal texts or particular organizations' published practices. They do not prove every merchant or courier follows the same practice.

### Legal findings

| Evidence | Product consequence |
|---|---|
| Law 18-05 art. 8 addresses registration and an Algeria-hosted `.com.dz` site/page; arts. 19–20 address electronic contract copies and invoices. | Merchant legal identity, document generation and deployment checks are required. |
| Arts. 22–23 provide specific remedies for late, nonconforming or defective deliveries: relevant four-working-day return provisions and fifteen-day reimbursement deadlines from receipt. Article 23 places return costs on the supplier. These are not a universal change-of-mind window. | Reason-specific legal profiles must outrank merchant policy; preserve delivery, dispatch and return receipt evidence. |
| Art. 24 prohibits confirming unavailable stock; art. 25 addresses commercial transaction records and transmission to CNRC. | Atomic stock allocation and exportable transaction records; verify the applicable submission procedure. |

Source: [Official Gazette, Law 18-05, especially arts. 8 and 19–25](https://www.joradp.dz/FTP/jo-francais/2018/F2018028.pdf).

The commerce ministry also describes tax-inclusive offers, merchant identification, availability, delivery terms, guarantees, complaint/return terms and invoicing. These support a required merchant profile and versioned checkout disclosures. [Ministry of Commerce explanation](https://commerce.gov.dz/fr/actualites/la-loi-relative-au-commerce-electronique-fixant-les-regles-generales-du-commerce-electronique-des-biens-et-des-services).

Law 18-07 contains consent requirements and exceptions, data-quality/retention principles, and overseas-transfer provisions including arts. 44–45. Do not assume consent alone settles all export requirements. Record purposes, recipients, retention and the applicable transfer basis. [Official text](https://www.joradp.dz/FTP/jo-francais/2018/F2018034.pdf).

Law 25-11 amended 18-07 in 2025, including provisions for a data-protection delegate, processing registers and operation logs. Some added provisions concern criminal-law processing: do not copy their deadlines into an ordinary retail system without checking applicability. [2025 amendment](https://www.joradp.dz/FTP/jo-francais/2025/F2025048.pdf), [Ministry of Justice consolidated reference](https://droit.mjustice.gov.dz/fr/content/protection-des-personnes-physiques-dans-le-traitement-des-donn%C3%A9es-%C3%A0-caract%C3%A8re-personnel).

The Ministry of Commerce lists decree 05-468 on invoice and related document requirements. The merchant's tax regime, exact invoice fields, numbering, issuance timing, tax rates and any cash-payment stamp treatment require an accountant-approved profile, not a guessed national default. [Official decree reference](https://commerce.gov.dz/fr/reglementation/decret-executif-n05-468).

The old “58 wilayas” assumption is stale: official public reporting identifies law 26-06 and a 69-wilaya division in 2026. Operational courier code adoption must still be verified per account. [Algerian Radio / APS report](https://news.radioalgerie.dz/fr/node/83097), [Ministry of Interior territorial reform announcement](https://interieur.gov.dz/2025/12/18/le-ministre-de-linterieur-des-collectivites-locales-et-des-transports-presente-le-projet-de-loi-relatif-a-lorganisation-territoriale-du-pays-devant-la-commission-competente-du-conse/).

### Observed local business practices — not universal rules

| Primary source | Observation | Design choice |
|---|---|---|
| [Decathlon Algeria online purchases and returns](https://www.decathlon.com.dz/content/194-achat-en-ligne-decathlon-algerie) | Distinguishes customer-choice transport costs from shipping-error costs and describes inspection and bank-transfer refunds | Configure fees by reason; support inspection and evidenced bank refunds |
| [Yalidine published transport conditions](https://yalidine.app/app/conditions_transport.php) | Describes paid returns, COD charges, weight-based billing, exchange services and negotiated pricing | Store each merchant's contract and actual charge lines; no universal courier fee |
| [ZR Express integration page](https://zrexpress.com/ZREXPRESS_WEB/FR/Developpement.awp) | Shows shipment, tariff, status and exchange-related fields | Provider capabilities need explicit mapping |
| [ZR Express migration notice](https://zrexpress.com/ZREXPRESS_WEB/FR/Connexion/ZRexpress.awp) | Directs new orders to another platform | Treat public legacy API examples as discovery material until provider validates them |

Selected default: merchant pays courier invoices. If a customer-choice return permits a disclosed customer contribution, record it separately from the courier bill. Merchant fault and protected remedies must not inherit a customer-choice deduction. No nationwide arbitrary “refund handling fee” is built in.

## 4. Established-system inspiration

This package adapts patterns; it does not claim these products use our exact code or accounting design.

| Pattern | Primary reference |
|---|---|
| Separate payment, fulfillment and return states | [Shopify order statuses](https://help.shopify.com/en/manual/fulfillment/managing-orders/order-status) |
| Item-level returns, inspection and exchanges | [Shopify returns and exchanges](https://help.shopify.com/en/manual/fulfillment/managing-orders/returns/creating-returns) |
| Explicit authorization and recovery controls | [OWASP Authorization](https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html), [Forgot Password](https://cheatsheetseries.owasp.org/cheatsheets/Forgot_Password_Cheat_Sheet.html) |
| Password hashing and session handling | [OWASP Password Storage](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html), [Session Management](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html) |
| FastAPI containers, CORS and worker boundary | [Containers](https://fastapi.tiangolo.com/deployment/docker/), [CORS](https://fastapi.tiangolo.com/tutorial/cors/), [Background tasks](https://fastapi.tiangolo.com/tutorial/background-tasks/) |
| Idempotent durable work | [Celery task semantics](https://docs.celeryq.dev/en/latest/userguide/tasks.html?highlight=request) |
| Transaction lifecycle, explicit validation, reviewed migrations | [SQLAlchemy sessions](https://docs.sqlalchemy.org/en/20/orm/session_basics.html), [Pydantic strict validation](https://pydantic.dev/docs/validation/latest/concepts/strict_mode/), [Alembic migration review](https://alembic.sqlalchemy.org/en/latest/autogenerate.html) |
| Concurrent stock changes and recovery | [PostgreSQL locking](https://www.postgresql.org/docs/17/explicit-locking.html), [PostgreSQL continuous archiving](https://www.postgresql.org/docs/18/continuous-archiving.html) |

Meta's [official deduplication documentation](https://developers.facebook.com/docs/marketing-api/conversions-api/deduplicate-pixel-and-server-events/) could not be retrieved successfully in this research session. Matching event identity is specified as the intended contract; current API version, eligible events and provider behavior remain an integration verification gate.

## 5. Open external decisions — precise release gates

| ID | Missing fact / decision | Owner | Work that can proceed | Gate |
|---|---|---|---|---|
| EXT-01 | First courier, current API, sandbox, signature method, capabilities and contract | Merchant + integration engineer | Generic adapter, manual workflows, test adapter | Live courier activation |
| EXT-02 | SMS, email and optional voice providers; sender approval and delivery coverage | Merchant + engineer | Provider interfaces and mock contracts | Live invitations/OTP/notifications |
| EXT-03 | Tax/invoice profile, cash stamp applicability, fiscal retention and export requirements | Merchant + Algerian accountant | Typed money engine and document templates | Production invoices and final profit labels |
| EXT-04 | Consolidated consumer policy, working-day calendar, category warranties and prohibited goods | Merchant + Algerian legal reviewer | Reason-based policy engine and evidence capture | Store activation |
| EXT-05 | Privacy formalities, delegate/process register obligations, retention, external processors/transfers | Merchant + privacy reviewer | Privacy controls and processor inventory | Live personal-data processing/export |
| EXT-06 | Hosting, backup location and operational support arrangement | Buyer + deployment engineer | Portable container deployment | Production deployment |
| EXT-07 | Peak users/orders, catalog size, hosting budget and recovery commitments | Buyer + engineering lead | Proposed test envelope in file 04 | Contractual performance/SLA commitment |
| EXT-08 | Current Meta integration version and account permissions | Marketing owner + engineer | Consent/event/outbox design | Live Meta delivery |
| EXT-09 | Merchant actual settings: delivery rates, voluntary return window, rewards, COD caps, courier fees | Merchant owner | Configuration API and validation | Checkout activation |

These are not reasons to stop the specification or all development. Each gate blocks the dependent production capability. Test fixtures must be visibly marked as test data and must not become live commercial policy by accident.

## 6. Change control and completion definition

Use IDs in the specifications in code, acceptance tests and work items. A behavior change updates the rule, affected API/schema, financial event mapping, acceptance test and change log in the same change request. Never fix an implementation limitation by silently changing the product rule.

Implementation completion requires all in-scope backend features, documented contracts, migrations, tests, operational runbooks, restore evidence and the applicable external gates. Future UI accessibility, pixel execution and browser flows are integration obligations for the later frontend; backend tests cannot certify an interface that has not been built.

The quoted project value is not a basis for inventing delivery dates, throughput guarantees, provider support or legal compliance. Estimate the implementation by the work packages in file 04 after validating the named gates.

## 7. Specification verification

The package was checked for valid internal file links, defined/unique requirement identifiers, balanced Markdown code fences and the requested standalone scope. The published worked examples passed 22 arithmetic assertions; reward target/carryover arithmetic was checked across 160,404 input combinations. These checks validate the document's examples and structure. The 90 acceptance scenarios describe tests still to implement against the backend.
