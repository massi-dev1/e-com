# Money, Inventory Value and Calculations

Version 1.0 · 16 September 2026

This file is the single authority for operational financial formulas. Money uses integer centimes; examples use DZD for readability. Tax, stamp treatment, invoice issuance and fiscal account mapping are reviewed under EXT-03. Examples use zero tax solely as test fixtures, not as an Algerian tax assumption.

## 1. Definitions that must not be mixed

| Name | Definition |
|---|---|
| Customer charge | Agreed item, delivery, service and tax amount the customer owes |
| Revenue | Earned sale/service amount excluding collected tax, reduced by approved sale credits |
| Collection | Confirmed payment by the customer, held by merchant or courier |
| Courier remittance | Actual money received from the courier |
| Product expense | Delivered goods' issued cost, reduced by recoverable returned inventory, plus other inventory loss not already expensed |
| Refund credit | Reduction of the customer's charge; can offset unpaid debt or create a payable |
| Refund payment | Cash transfer or issued store credit that settles an approved obligation |
| Contribution | Revenue minus attributable product, shipping, advertising and variable costs |
| Operating profit | Period ledger income minus period operating expenses/overhead; before income tax and other excluded accounting items |
| Available cash | Actual cash/bank balance, optionally reduced by declared planning reserves |

No order becomes financially paid merely because a return window expired. No receipt generated at placement proves collection. Missing amounts are UNKNOWN, not zero.

## 2. Calculation conventions and inputs

| ID | Rule |
|---|---|
| FIN-01 | Use Decimal for intermediate arithmetic and round to centimes using the approved money rounding rule; selected reference rule is half-up. Do not use binary float. |
| FIN-02 | Allocate order discounts/tax residuals using largest remainder with stable order-line IDs as tie-breaker. Allocation sum must exactly equal source amount. |
| FIN-03 | Return calculations use original line allocations, not today's product price or a fresh coupon calculation. Allocate per-unit residuals at purchase so repeated partial returns cannot create rounding gains. |
| FIN-04 | Percent function `pct(a,b)=100*a/b` when `b>0`; otherwise N/A. Never replace missing/undefined ratios with 0%. |
| FIN-05 | Every cost has kind, source, affected order/parcel where known, effective date, estimated/actual status, currency and recoverable-tax treatment. |
| FIN-06 | Direct costs attach once. Shared costs reference a source pool and explicit allocation weights/version. Allocations do not create a second expense posting. |
| FIN-07 | Missing product cost, missing fees or unallocated spend causes completeness flags. Show estimated/provisional contribution until required costs are resolved. |
| FIN-08 | User-visible sale totals are tax-inclusive under the configured profile. Revenue excludes collected tax; deductible input tax is not an operating expense. Nonrecoverable tax belongs to the associated cost. |

| Symbol | Meaning |
|---|---|
| `G` | Gross item charge before discounts, in the selected price basis |
| `D` | Allocated item/order discounts |
| `I` | Item charge after discount |
| `S` | Customer delivery charge |
| `H` | Explicit earned customer service charges |
| `T` | Total customer charge including applicable tax |
| `F` | Merchant courier expenses: outbound, collection, RTO, pickup, replacement, insurance/other charges minus fee credits |
| `C_net` | Net product expense after actual returns/writeoffs |
| `A` | Allocated actual advertising spend |
| `V` | Packaging, payment/refund processing, communication and other attributable variable costs |
| `K` | Approved/recognized courier compensation; payment timing tracked separately |
| `P` | Order contribution |

## 3. Pricing, coupon and checkout equations

| ID | Field | Equation / condition |
|---|---|---|
| EQ-01 | Item gross | `G = sum(q_i * unit_price_i)` |
| EQ-02 | Fixed coupon | `discount = min(coupon_value, eligible_item_base)` after eligibility checks |
| EQ-03 | Percentage coupon | `discount = min(round(eligible_item_base * rate), configured_cap if present, eligible_item_base)` |
| EQ-04 | Line allocation | `D_i = allocated_share(D, eligible_line_base_i)`; `sum(D_i)=D` |
| EQ-05 | Discounted item total | `I = G-D`; `0 <= D <= G` |
| EQ-06 | Tax-inclusive profile | For each component with approved rate `r`: `net = round(gross/(1+r))`, `tax = gross-net`; exemptions/stamp use profile-specific rules |
| EQ-07 | Tax-exclusive source price | `gross = net + approved_component_tax`; checkout must expose the complete gross charge |
| EQ-08 | Customer total | `T = discounted_item_gross + delivery_gross + service_gross + other_approved_tax_or_stamp_not_already_included` |
| EQ-09 | COD requested | `T - confirmed_prepayment_allocated - store_credit_allocated`; negative result becomes overpayment review, not negative COD |
| EQ-10 | Estimated contribution | `P_est = expected_revenue_ex_tax - estimated_product_cost - estimated_courier_cost - estimated_ads - estimated_variable_costs` |
| EQ-11 | 100% success forecast | `forecast_revenue = sum(expected_revenue_ex_tax)`; `forecast_contribution = sum(P_est)` for the selected placed-order cohort |

Quoted customer delivery charge and courier expense are independent. Free delivery means customer `S=0`, not merchant `F=0`. Rejected quotes or abandoned carts do not create sale revenue.

## 4. Actual order contribution

| ID | Field | Equation / interpretation |
|---|---|---|
| EQ-12 | Net revenue | `R = delivered_item_sales_ex_tax + earned_customer_delivery/service_charges_ex_tax - approved_sale_credits_ex_tax` |
| EQ-13 | Net product expense | `C_net = delivered_issue_cost - recovered_value_of_delivered_returns + other_inventory_losses_not_previously_expensed` |
| EQ-14 | Actual courier expense | `F = sum(actual_charge_expense_components) - sum(actual_fee_credits)`; quoted costs excluded |
| EQ-15 | Order contribution | `P = R - C_net - F - A - V + K` |
| EQ-16 | Contribution margin | `pct(P,R)` |
| EQ-17 | Period operating profit | Ledger revenue minus ledger product/courier/ad/other operating expenses and overhead, plus recognized compensation, filtered by effective accounting date |
| EQ-18 | Order-cohort contribution | `sum(P)` for orders selected by the declared cohort date; may differ from period accounting result because cost/delivery dates differ |

Retained customer return fees, if permitted and earned, are separate service revenue with their own tax treatment. Approved refunds reduce revenue at credit approval; paying that liability does not reduce profit a second time. Store credit redemption is payment consideration, not another sales discount.

Financially closed order means: physical outcomes resolved, relevant commercial window closed or not applicable, no open case/claim obligations, no outstanding customer balance, settlement reconciled, mandatory costs resolved. This is an operational closure rule, not a statement that all legal rights expire.

## 5. RTO, missing goods and recoverable inventory

| ID | Field | Equation / rule |
|---|---|---|
| EQ-19 | Unpaid full RTO sale revenue | `0`; a prepaid undelivered order separately retains a customer refund obligation |
| EQ-20 | RTO inventory loss | `issued_inventory_value - recoverable_return_value - value_still_verified_in_transit`; once finally resolved, transit portion is zero |
| EQ-21 | RTO loss | `L = actual_outbound + actual_return + actual_other_courier_fees + ads + packaging + other_variable_costs + inventory_loss - approved_compensation - earned_customer_charges` |
| EQ-22 | RTO contribution | `P_RTO = -L` |
| EQ-23 | Recoverable return value | `min(original_issued_value_for_returned_units, inspected_recoverable_value)` |
| EQ-24 | Lost parcel loss | `inventory_value_not_already_expensed + transport + ads + other_costs - approved_compensation` |
| EQ-25 | Total RTO loss dashboard | `sum(L)` over completed RTO cohort; this is a breakdown already included in total contribution |

Never subtract total RTO loss again from a contribution sum already containing those orders. Merchant-to-courier fee liability may remain even when no COD was collected; display a courier payable instead of pretending a zero payout clears the account.

Inventory quantities and values have separate movements. Dispatch moves asset location to transit; it does not automatically recognize cost of goods sold. A delivered return that is unsellable leaves original product cost expensed; do not also write off that same cost as a second loss.

## 6. Refund and exchange equations

| ID | Field | Equation / rule |
|---|---|---|
| EQ-26 | Eligible item credit | `E = sum(original_discounted_gross_value_of_approved_return_units)` |
| EQ-27 | Gross sale credit | `Q_sale = E + eligible_original_delivery_credit + eligible_other_sale_charge_credits` with original taxes included/reversed appropriately |
| EQ-28 | Remaining sale-credit cap | `original_charge_component - previous_approved_credits_for_component - concurrent_reserved_credit_capacity` |
| EQ-29 | Money refund obligation | `Q_due = Q_sale - credit_applied_to_unpaid_charges - permitted_customer_service_charge_offset - credit_applied_to_exchange + separately_approved_reimbursements` |
| EQ-30 | Refund available to execute | `Q_due - completed_refund_payments - agreed_store_credit_issued - amounts_reserved_by_processing_or_unknown_outcome_payments` |
| EQ-31 | Return transport reimbursement | Actual eligible customer-paid amount supported by evidence; create a separate reimbursement obligation, not excess sale credit |
| EQ-32 | Refund contribution change | `-sale_credit_ex_tax + earned_customer_fee_ex_tax + recovered_inventory_value - new_courier/processing/reimbursement_costs` |
| EQ-33 | Replacement balance | `replacement_gross_total + permitted_exchange_customer_charge - original_credit_applied - additional_confirmed_payment_allocated` |
| EQ-34 | Exchange customer collection | `max(replacement_balance,0)` |
| EQ-35 | Exchange customer refund | `max(-replacement_balance,0)` after approved credit allocation |
| EQ-36 | Exchange contribution change | `replacement_revenue - original_credited_revenue + earned_exchange_charges - replacement_issue_cost + original_recovered_value - new_logistics/packaging/processing_costs` |

Quantity condition: credited/refunded/committed quantities for a line cannot exceed delivered eligible quantity, except separately modeled pre-delivery cancellation credit against its charge. Refund cash caps must not accidentally prohibit legally required transport reimbursement above the original order payment.

Partial returns do not trigger retroactive loss of the original coupon/minimum-spend promotion unless a published and legally valid policy explicitly requires it. Selected default: preserve original per-unit paid values; no surprise repricing of retained items. Original delivery credit is decided once under the policy and allocated explicitly across cases.

Customer refund method: bank transfer, evidenced cash pickup, original electronic method when an approved adapter supports it, or agreed store credit. A courier reimbursement to the merchant is not a customer refund.

## 7. Courier account and customer balances

| ID | Field | Equation |
|---|---|---|
| EQ-37 | Expected batch remittance | `batch_collections - batch_withheld_fees - courier_paid_customer_refunds + batch_compensation/credits +/- documented_adjustments` |
| EQ-38 | Batch discrepancy | `expected_batch_remittance - confirmed_matched_remittance` |
| EQ-39 | Courier net balance | `opening_balance + collections + approved_compensation + direct_payments_to_courier - actual_fees - courier_paid_customer_refunds - remittances_received` |
| EQ-40 | Courier receivable | `max(courier_net_balance,0)` |
| EQ-41 | Courier payable | `max(-courier_net_balance,0)` |
| EQ-42 | Gross unreconciled collection | `confirmed_collection - collection_amount_allocated_to_reconciled_statement_components` |
| EQ-43 | Customer balance | `charges - sale_credits - confirmed_payments - store_credit_redeemed - approved_separate_customer_reimbursements + completed_cash_refunds + refund_store_credit_issued`; include all confirmed collection methods, including courier collections, in payments |
| EQ-44 | Cash movement | `sum(actual_cash_in) - sum(actual_cash_out)` |
| EQ-45 | Cash balance | `opening_cash + cash_movement` |
| EQ-46 | Planning available cash | `cash_balance - unpaid_approved_refunds - expected_additional_refund_reserve - other_explicit_cash_reserves` |

Courier net balance is a display calculation. Settlement/collection/payment formulas use gross payable/receivable amounts including tax, while contribution uses expenses after excluding deductible input tax. In EQ-39, actual fees mean gross billed fees net of actual fee credit notes. Maintain gross courier receivable and courier payable accounts separately; offset them only with authorized statement/netting evidence. Some providers settle fees separately; a separate paid fee is not also withheld from the same remittance.

EQ-43 is the contractual customer balance across the selected charges and allocations, not a rule to recognize revenue or a ledger receivable before delivery. A payment received before earning the sale remains an advance liability in the posting map.

Reconciliation sequence: import statement → validate identities/amounts/currency → match collections → match fees/credits → match actual bank/cash transfers → identify discrepancies → authorize documented adjustments → mark reconciled. Import alone does not prove a payout arrived.

Zero discrepancy tolerance is the selected default. Rounding allowances require a configured limit and explicit adjustment entry. Never hide discrepancy by modifying original COD collection.

## 8. Operational double-entry posting map

Chart names below are internal operational accounts, not prescribed Algerian statutory account numbers. Accountant mapping is separate. Each entry uses a unique source-event key and balances in one currency.

| Business event | Debit | Credit | Notes |
|---|---|---|---|
| Stock purchase received on credit | Inventory, recoverable input tax if applicable | Supplier payable | Payment later is a separate event |
| Supplier paid | Supplier payable | Bank/cash | Inventory purchase is not a second product expense |
| Goods dispatched | Inventory in transit | Warehouse inventory | No sales/product expense yet |
| Goods delivered | Customer receivable | Item/shipping/service revenue and output-tax liability | Only delivered/earned components |
| Product expense on delivery | Cost of goods sold | Inventory in transit | Original issue value |
| Customer prepays before sale | Bank/cash | Customer advance liability | No premature revenue |
| Apply prepayment on delivered sale | Customer advance liability | Customer receivable | Allocation links payment and order |
| Cancel prepaid order before earning a sale | Customer advance liability | Customer refund payable | No sale revenue reversal if no sale was recognized |
| Courier collects COD | Courier receivable | Customer receivable | Confirmed actual collection |
| Merchant collects directly | Bank/cash | Customer receivable | Evidence required |
| Courier issues fee | Courier expense, recoverable input tax if applicable | Courier payable | One actual source charge |
| Statement nets fee against COD | Courier payable | Courier receivable | Offsets balances, not a new expense |
| Courier remits money | Bank/cash | Courier receivable | Actual receipt evidence |
| Merchant pays courier separately | Courier payable | Bank/cash | Do not also net the paid fee |
| RTO received sellable | Warehouse inventory | Inventory in transit | Recover original value; no sale reversal because none earned |
| Transit loss/damage finalized | Inventory loss expense | Inventory in transit | Not already expensed goods |
| Delivered sale credit approved | Sales returns/allowances and applicable output-tax reversal | Customer receivable | Credit can first offset unpaid charge |
| Paid-order excess credit becomes refundable | Customer receivable | Customer refund payable | Reclassify credit balance, no new revenue reduction |
| Permitted return service fee offset | Customer refund payable | Service revenue and applicable tax | Disclosed/approved charge; no arbitrary deduction |
| Return transport reimbursement approved | Return/after-sales expense | Customer refund payable | Separate from original sale credit |
| Cash refund executed | Customer refund payable | Bank/cash | Never another refund expense |
| Courier executes authorized refund | Customer refund payable | Courier receivable | Must match provider evidence; use payable adjustment if contract requires |
| Agreed store credit issued for refund | Customer refund payable | Store-credit liability | No cash leaves |
| Store credit redeemed against sale | Store-credit liability | Customer receivable | Not a discount |
| Delivered return recovered as inventory | Warehouse inventory | Cost of goods sold | Limited to recoverable original value |
| Courier compensation recognized | Courier receivable | Compensation/recovery income | Requires accepted/evidenced claim, not merely requested amount |
| Direct compensation paid | Bank/cash | Courier receivable | Do not recognize income twice |
| Advertising or packaging consumed | Corresponding expense | Bank/cash or supplier payable | Allocation to orders is analytical, not another posting |

A replacement sale credits the original and records the replacement consideration. A free warranty replacement can instead be an after-sales expense with no artificial second customer sale. Do not mix the two methods within one case.

If a customer-paid transport bill is reimbursed, classify its expense once: either as the associated transport expense or the reimbursement expense, never both. Payment clears the payable regardless of who originally paid the carrier.

Fiscal recognition/expected-return accounting may require additional adjustments beyond the operational dashboard. The merchant accountant owns those rules; this backend must export source documents and mappings without claiming to replace full statutory accounts.

## 9. Rewards and advertising arithmetic

| ID | Field | Equation / rule |
|---|---|---|
| EQ-47 | Reward eligible spend | Delivered item net amount after discounts, minus credited item net amounts; excludes shipping/tax/non-sale replacements |
| EQ-48 | Spend toward next coupon | `B = remaining_qualifying_spend + newly_earned_qualifying_spend`; use integer money units and the saved cycle target `T > 0` |
| EQ-49 | Below threshold display | If `B < T`, issue no coupon; `bar = floor_percent + (100-floor_percent)*B/T`, where floor is 0 before the first issuance and 10 afterwards |
| EQ-50 | Threshold and carryover | With a constant cycle target: `coupons = floor(B/T)`, `remaining_spend = B mod T`; after issuance `bar = 10 + 90*remaining_spend/T`. Each coupon consumes the full spend target, not 90% of it. |
| EQ-51 | Reward reversal | Reverse original earning contribution by credited item amount and original earning-policy version; pending entries are cancelled, not earned then removed |
| EQ-52 | Reward backing deficit | `deficit = max(0, highest_consumed_milestone_cumulative_target - net_lifetime_eligible_spend)` within the saved milestone sequence; recovery of the same milestone never issues a duplicate coupon |
| EQ-53 | Ad allocation | `order_ad_cost = spend_pool * weight_order / sum(weights)`; distribute centime residuals deterministically |
| EQ-54 | Advertising conservation | `sum(allocated_ad_costs) + unallocated_ad_spend = actual_ad_spend` for the same spend pool/version |
| EQ-55 | Cost per placed/delivered order | `attributed_spend / eligible_attributed_placed_or_delivered_order_count` |

Reward progress is derived from an append-only earning/reversal ledger. Maintain sequential milestones with saved spend targets, cumulative thresholds, policy versions and a unique coupon identity per milestone. A milestone is backed when net eligible spend reaches its cumulative threshold. Negative corrections suspend unspent coupons above the backed threshold; consumed milestones instead create a backing deficit. Reaching the same threshold again can reactivate that original unspent coupon under its expiry rules, but never generates a second coupon identity. Expired coupons stay used-up entitlements, not recycled progress. No additional subtraction of the reported deficit is made from net eligible spend: that would count the reversal twice.

Existing partially completed cycles keep their saved target when the owner changes policy. Newly opened cycles snapshot the newly effective target. For differing targets, consume spend across sequential saved thresholds instead of using the constant-target shortcut in EQ-50. Pending checkout spend is excluded from milestone backing. The display floor is 10% after first issuance even if rewards are fully reversed, but grants no economic credit. A restored coupon used to pay for the returned purchase is different from a coupon earned by that purchase; a restoration cannot override an unbacked/expired entitlement.

Default advertising attribution: last eligible non-direct tagged visit before checkout within an owner-published window; until such a window is configured, record tags but report unassigned attribution. Default allocation within a selected campaign/period pool is equal across all attributed placed orders, including failures. No zero-spend estimate is presented as a measured cost when spend data is absent.

## 10. Dashboard definitions

Every report has date range, date basis, currency, filters, freshness, source revision and completeness flags. Original outward parcels exclude exchange/replacement/reverse parcels unless a report explicitly selects them.

| Metric | Definition |
|---|---|
| Placed gross order value | Accepted customer totals, labeled projected/uncollected as appropriate |
| Delivered sales | Earned delivered revenue before sale credits, excluding tax |
| Net revenue | EQ-12 across selected ledger activity or clearly labeled order cohort |
| Contribution / operating profit | EQ-15 / EQ-17; do not label contribution “after-tax net profit” |
| Parcel delivery rate | Delivered original outward parcels / shipped original outward parcels |
| Parcel completed RTO rate | RTO-received original outward parcels / shipped original outward parcels |
| Parcel open rate | Unresolved original outward parcels / shipped original outward parcels |
| Parcel terminal-loss rate | Other terminal failed original outward parcels / shipped original outward parcels |
| Outcome conservation | These mutually exclusive parcel outcomes sum to 100%; a later consumer return does not remove original delivery outcome |
| Order complete-delivery rate | Fully delivered original orders / original orders with dispatched quantities; partial/mixed orders shown separately |
| Refund order rate | Distinct delivered orders with completed refund payment / delivered orders in same cohort; also report approved-but-unpaid refunds |
| Refund value rate | Approved sale-credit value / original delivered charge value on the same tax basis |
| Exchange rate | Distinct delivered orders with completed exchange / delivered orders in same cohort |
| COD value collection rate | Confirmed COD collected / requested COD on corresponding delivered parcels; investigate >100% |
| Settlement recovery | Confirmed matched remittance / positive expected remittance due; do not include unmatured balances |
| AOV | Delivered original item amount / delivered original orders, explicitly gross or net of returns |
| Net units sold | Delivered units minus credited/accepted returned units; paid replacements included, free warranty units reported separately |
| Product/zone/courier contribution | Relevant revenue and direct costs plus allocation of shared costs; include failed shipments |
| ROAS | Attributed delivered revenue / attributed spend; net ROAS uses revenue after credits |
| Break-even RTO | `100*P_success/(P_success+L_RTO)` only for a two-outcome model with P_success>=0, L_RTO>0 and each cost included once |
| Repeat purchase rate | Customers with >=2 delivered original orders / customers with >=1 delivered original order |
| Stock turnover | Cost of goods sold / average inventory value over declared period; ratio, not percent; units-based alternative labeled separately |
| OTP success | Successful verification challenges / eligible issued challenges in same cohort; resends do not become new customers |
| Visitor conversion | Accepted orders / eligible unique visitors under the same period/consent coverage; include caveat for unobserved traffic |
| Processing times | Mean/median/p95 of actual event differences with sample count; exclude missing/invalid endpoints rather than treating them as zero |

## 11. Worked financial fixtures

All values below are illustrative DZD, no tax, not courier tariffs. Each becomes an automated integration test with journal, stock and customer/courier balance assertions.

### F-01: Ordinary delivery and remittance

Item 5,000; customer shipping 600; product cost 3,000; total actual courier fees 500; ads 500; packaging 100.

| Result | Calculation |
|---|---|
| Customer COD | 5,000 + 600 = **5,600** |
| Revenue | **5,600** |
| Courier net remittance when all fees withheld | 5,600 − 500 = **5,100** |
| Contribution | 5,600 − 3,000 − 500 − 500 − 100 = **1,500** |
| Payout after it arrives | Courier receivable clears; contribution remains **1,500** |

### F-02: Unpaid RTO, stock recovered

No collection; outbound 450; RTO 300; ads 500; packaging 100; all stock sellable; no compensation.

`RTO loss = 450+300+500+100 = 1,350`. Revenue 0; contribution **−1,350**; inventory value recovered **3,000**. Courier payable **750**, before any fee payment/offset. Do not add 3,000 to the loss.

### F-03: Full protected refund after F-01

Original delivery charge refunded; merchant pays extra return transport 300; stock recovered at 3,000.

Customer refund **5,600**. Net revenue **0**. Net product expense **0**. Total courier cost **800**. Final contribution `0−0−800−500−100 = −1,400`.

Refund approval creates payable; payment clears payable without a second expense. If courier has not yet paid out, refund remains due independently.

### F-04: Customer-choice return with a disclosed contribution

Same F-01 inputs. Approved policy retains original customer shipping 600 and permits 300 return-transport contribution; actual extra return transport is 300; item fully recovered.

Sale credit 5,000; separate customer service charge 300; cash refund **4,700**. Net revenue `5,600−5,000+300 = 900`. Contribution `900−0−800−500−100 = −500`. The merchant's return cost and customer's contribution each appear once.

### F-05: Partial return with original discount

Two items at 2,500 each; 10% item discount → paid items 4,500; shipping 600; original product cost 3,000; courier 500; ads 500; packaging 100. Initial contribution **1,000**.

One item returned; original allocated paid value **2,250**; recovered cost **1,500**; extra return transport **300**; no delivery refund or customer fee.

Final contribution `1,000−2,250+1,500−300 = −50`. Remaining item keeps its original discount. A duplicate approval must not credit another 2,250 for that same unit.

### F-06: Exchange for higher-priced item

Start F-01. Original item credit 5,000; replacement price 6,500; customer pays difference **1,500**. Original recovered cost 3,000; replacement cost 4,000; extra transport 750 and packaging 100; no added customer transport charge in this fixture.

Contribution change `6,500−5,000−4,000+3,000−750−100 = −350`. Combined original/exchange contribution **1,150**. Link both legs so the original credit is not also paid out as a refund.

### F-07: Partial settlement and mismatch

Collections 20,000; fees 2,000; expected net 18,000. Bank receives 10,000 then 7,500. Actual received **17,500**; discrepancy **500** remains open. Importing the same statement or remittance twice leaves balances unchanged.

### F-08: Refund plus customer-paid transport reimbursement

Eligible sale refund 5,600; customer paid documented return transport 300 that merchant must reimburse. Approved payable **5,900**: 5,600 sale credit plus 300 expense/reimbursement. Original-sale cap applies to 5,600, not to total cash repayment. This case prevents an incorrect refund cap from blocking a valid reimbursement.

### F-09: Reward carryover and reversal

Owner target 10,000; before the first coupon, qualifying spend 9,500 gives bar 95%. Delivered eligible spend 1,000 makes 10,500: issue one coupon, carry 500, new bar `10 + 90*500/10,000 =` **14.5%**. Duplicate delivery issues no second coupon. Refund the 1,000 earning: net spend returns to 9,500, so the 10,000 milestone is unbacked. Suspend its unspent coupon, or report a **500 eligible-spend deficit** if already consumed. When spend returns to 10,000, restore backing to that same milestone; do not issue a second coupon.

### F-10: Unknown costs

Delivered revenue 5,600; product cost absent. Response includes `contribution_status=INCOMPLETE`, `missing_inputs=[PRODUCT_COST]`; do not publish 5,600 minus known expenses as final profit. A later verified cost entry produces a versioned recalculation and audit record.
