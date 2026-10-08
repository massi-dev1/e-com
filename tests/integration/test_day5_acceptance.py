"""PostgreSQL acceptance evidence for the Day 5 lifecycle."""

import asyncio
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.common import utcnow
from app.database import SessionLocal, engine
from app.errors import AppError
from app.integrations.couriers import CourierResult
from app.main import app
from app.models.base import Base
from app.models.catalog_inventory import InventoryMovement, PriceVersion, StockBalance, Variant
from app.models.engagement import RewardEntry, RiskEvent
from app.models.finance import (
    Account,
    AdSpend,
    CostAllocation,
    RefundObligation,
    RefundPayment,
    SettlementDiscrepancy,
    StoreCreditEntry,
)
from app.models.governance import FinancialPeriod, ReportSnapshot
from app.models.orders_shipping import CourierAccount, Order, OrderLine, Shipment, ShipmentItem
from app.schemas.returns_finance import (
    ExchangeCreate,
    ExchangeQuoteRequest,
    FinanceAdjustmentRequest,
    InspectionLine,
    RefundOutcome,
    ReturnHandover,
    ReturnInspect,
    ReturnReceive,
    ReturnResolve,
    ReturnReview,
    RiskDecisionRequest,
)
from app.services import finance, fulfillment, returns, rewards_risk
from app.services.finance import SettlementLineDraft
from tests.integration.test_day4_acceptance import _checkout_graph, _submit


@pytest_asyncio.fixture
async def isolated_day5_database(migrated_test_database: None):
    del migrated_test_database
    names = ", ".join(f'"{name}"' for name in Base.metadata.tables)
    async with engine.begin() as connection:
        await connection.execute(text(f"TRUNCATE TABLE {names} CASCADE"))
    try:
        yield
    finally:
        async with engine.begin() as connection:
            await connection.execute(text(f"TRUNCATE TABLE {names} CASCADE"))


async def _delivered_order(db: AsyncSession, *, quantity: int = 2) -> dict:
    graph = await _checkout_graph(db, quantity=quantity)
    response = await _submit(db, graph)
    order = await db.get(Order, response["order_id"])
    line = await db.scalar(select(OrderLine).where(OrderLine.order_id == order.id))
    account = CourierAccount(
        adapter_type="manual",
        adapter_version="manual-v1",
        capabilities={},
        enabled=True,
        verified_at=utcnow(),
    )
    db.add(account)
    await db.flush()
    shipment = Shipment(
        order_id=order.id,
        direction="OUTBOUND",
        courier_account_id=account.id,
        external_ref=f"D5-{uuid4().hex}",
        booking_state="BOOKED",
        physical_state="DELIVERED",
        currency="DZD",
        request_snapshot={"location_id": str(graph["location"].id)},
        delivered_at=utcnow(),
    )
    db.add(shipment)
    await db.flush()
    item = ShipmentItem(
        shipment_id=shipment.id,
        order_line_id=line.id,
        quantity=quantity,
        issue_cost_minor=1_000 * quantity,
        delivered_qty=quantity,
    )
    db.add(item)
    order.fulfillment_projection = "DELIVERED"
    graph["balance"].order_allocated = 0
    graph["balance"].sellable_on_hand -= quantity
    await db.flush()
    return {**graph, "order": order, "line": line, "account": account, "shipment": shipment}


@pytest.mark.asyncio
async def test_at_045_047_048_partial_delivery_conserves_stock_and_not_payment(
    db_session: AsyncSession,
) -> None:
    graph = await _checkout_graph(db_session, quantity=2)
    response = await _submit(db_session, graph)
    order = await db_session.get(Order, response["order_id"])
    line = await db_session.scalar(select(OrderLine).where(OrderLine.order_id == order.id))
    account = CourierAccount(
        adapter_type="test",
        adapter_version="mapping-v1",
        capabilities={"webhook": True},
        enabled=True,
        verified_at=utcnow(),
    )
    db_session.add(account)
    await db_session.flush()
    shipments = []
    for suffix in ("a", "b"):
        shipment = Shipment(
            order_id=order.id,
            direction="OUTBOUND",
            courier_account_id=account.id,
            external_ref=f"parcel-{suffix}-{uuid4().hex}",
            booking_state="BOOKED",
            physical_state="IN_TRANSIT",
            currency="DZD",
            request_snapshot={"location_id": str(graph["location"].id)},
        )
        db_session.add(shipment)
        await db_session.flush()
        db_session.add(
            ShipmentItem(
                shipment_id=shipment.id,
                order_line_id=line.id,
                quantity=1,
                issue_cost_minor=1_000,
            )
        )
        shipments.append(shipment)
    graph["balance"].order_allocated = 0
    graph["balance"].sellable_on_hand -= 2
    graph["balance"].in_transit = 2
    await db_session.flush()
    first_time = utcnow()
    pending_reward = await db_session.scalar(
        select(RewardEntry).where(
            RewardEntry.order_id == order.id,
            RewardEntry.entry_type == "PENDING_CHECKOUT",
        )
    )
    first = CourierResult(shipments[0].external_ref, "DELIVERED", first_time, {})
    event = await fulfillment.apply_tracking_result(
        db_session,
        account=account,
        result=first,
        event_key="delivery-a",
        raw_ref="raw-a",
    )
    replay = await fulfillment.apply_tracking_result(
        db_session,
        account=account,
        result=first,
        event_key="delivery-a",
        raw_ref="raw-a",
    )
    assert replay.id == event.id
    assert order.fulfillment_projection == "PARTIALLY_DELIVERED"
    assert order.collection_state == "UNPAID"
    assert graph["balance"].in_transit == 1
    reward = await rewards_risk.reward_payload(db_session, graph["customer"].id)
    assert reward["earned_minor"] == pending_reward.qualifying_spend_minor // 2
    assert reward["pending_minor"] == pending_reward.qualifying_spend_minor // 2
    await fulfillment.apply_tracking_result(
        db_session,
        account=account,
        result=CourierResult(shipments[1].external_ref, "DELIVERED", utcnow(), {}),
        event_key="delivery-b",
        raw_ref="raw-b",
    )
    assert order.fulfillment_projection == "DELIVERED"
    assert order.collection_state == "UNPAID"
    assert graph["balance"].in_transit == 0
    reward = await rewards_risk.reward_payload(db_session, graph["customer"].id)
    assert reward["earned_minor"] == pending_reward.qualifying_spend_minor
    assert reward["pending_minor"] == 0


@pytest.mark.asyncio
async def test_at_045_refusal_waits_for_rto_before_quarantine(
    db_session: AsyncSession,
) -> None:
    graph = await _checkout_graph(db_session, quantity=1)
    response = await _submit(db_session, graph)
    order = await db_session.get(Order, response["order_id"])
    line = await db_session.scalar(select(OrderLine).where(OrderLine.order_id == order.id))
    account = CourierAccount(
        adapter_type="test",
        adapter_version="mapping-v1",
        capabilities={"webhook": True},
        enabled=True,
        verified_at=utcnow(),
    )
    db_session.add(account)
    await db_session.flush()
    shipment = Shipment(
        order_id=order.id,
        direction="OUTBOUND",
        courier_account_id=account.id,
        external_ref=f"refusal-{uuid4().hex}",
        booking_state="BOOKED",
        physical_state="IN_TRANSIT",
        currency="DZD",
        request_snapshot={"location_id": str(graph["location"].id)},
    )
    db_session.add(shipment)
    await db_session.flush()
    db_session.add(
        ShipmentItem(
            shipment_id=shipment.id,
            order_line_id=line.id,
            quantity=1,
            issue_cost_minor=1_000,
        )
    )
    graph["balance"].order_allocated = 0
    graph["balance"].sellable_on_hand -= 1
    graph["balance"].in_transit = 1
    await db_session.flush()
    await fulfillment.apply_tracking_result(
        db_session,
        account=account,
        result=CourierResult(shipment.external_ref, "REFUSED", utcnow(), {}),
        event_key="refused-1",
        raw_ref="raw-refused-1",
    )
    assert order.fulfillment_projection == "REFUSED"
    assert order.collection_state == "UNPAID"
    assert graph["balance"].in_transit == 1
    assert graph["balance"].quarantine == 0
    assert (
        await db_session.scalar(
            select(func.count())
            .select_from(RefundObligation)
            .where(RefundObligation.order_id == order.id)
        )
        == 0
    )
    await fulfillment.apply_tracking_result(
        db_session,
        account=account,
        result=CourierResult(shipment.external_ref, "RTO_RECEIVED", utcnow(), {}),
        event_key="rto-1",
        raw_ref="raw-rto-1",
    )
    assert graph["balance"].in_transit == 0
    assert graph["balance"].quarantine == 1


@pytest.mark.asyncio
async def test_at_053_return_overlap_and_protected_review(db_session: AsyncSession) -> None:
    graph = await _delivered_order(db_session)
    case = await returns.create_return_request(
        db_session,
        order_id=graph["order"].id,
        customer_id=graph["customer"].id,
        expected_order_version=graph["order"].version,
        case_type="DEFECT_CLAIM",
        reason="DEFECTIVE",
        reason_detail="Does not power on",
        requested_remedy="REFUND",
        lines=[{"order_line_id": graph["line"].id, "quantity": 1}],
        evidence_refs=["evidence:defect"],
    )
    with pytest.raises(AppError, match="remaining line eligibility"):
        await returns.create_return_request(
            db_session,
            order_id=graph["order"].id,
            customer_id=graph["customer"].id,
            expected_order_version=graph["order"].version,
            case_type="DELIVERED_RETURN",
            reason="CUSTOMER_CHOICE",
            reason_detail=None,
            requested_remedy="REFUND",
            lines=[{"order_line_id": graph["line"].id, "quantity": 2}],
            evidence_refs=[],
        )
    denial = ReturnReview(
        expected_version=case.version,
        reason="window expired",
        decision="DENY_COMMERCIAL_POLICY",
        decision_basis="MERCHANT_POLICY",
        approved_quantities={},
        instructions={},
    )
    with pytest.raises(AppError) as protected:
        await returns.review_return(
            db_session, case_id=case.id, body=denial, actor_user_id=graph["user"].id
        )
    assert protected.value.code == "PROTECTED_CLAIM_REVIEW_REQUIRED"


@pytest.mark.asyncio
async def test_at_046_060_return_quarantine_inspection_and_deadline(
    db_session: AsyncSession,
) -> None:
    graph = await _delivered_order(db_session, quantity=4)
    case = await returns.create_return_request(
        db_session,
        order_id=graph["order"].id,
        customer_id=graph["customer"].id,
        expected_order_version=graph["order"].version,
        case_type="DEFECT_CLAIM",
        reason="DEFECTIVE",
        reason_detail="broken",
        requested_remedy="REFUND",
        lines=[{"order_line_id": graph["line"].id, "quantity": 4}],
        evidence_refs=["photo:1"],
    )
    review = ReturnReview(
        expected_version=case.version,
        reason="protected remedy",
        decision="ALLOW",
        decision_basis="LEGAL",
        approved_quantities={graph["line"].id: 4},
        evidence_ref="review:1",
        instructions={"method": "DROP_OFF"},
        deadline=utcnow() + timedelta(days=5),
    )
    await returns.review_return(
        db_session, case_id=case.id, body=review, actor_user_id=graph["user"].id
    )
    payload = await returns.return_payload(db_session, case)
    return_item_id = payload["items"][0]["id"]
    await returns.record_handover(
        db_session,
        case_id=case.id,
        body=ReturnHandover(
            expected_version=case.version,
            parcel_ref="RET-PARCEL-1",
            quantities={return_item_id: 4},
            evidence_ref="handover:1",
            handed_over_at=utcnow(),
        ),
    )
    await returns.receive_return(
        db_session,
        case_id=case.id,
        body=ReturnReceive(
            expected_version=case.version,
            parcel_ref="RET-PARCEL-1",
            quantities={return_item_id: 4},
            evidence_ref="receipt:1",
            received_at=utcnow(),
        ),
        actor_user_id=graph["user"].id,
    )
    assert graph["balance"].quarantine == 4
    await returns.inspect_return(
        db_session,
        case_id=case.id,
        body=ReturnInspect(
            expected_version=case.version,
            inspections=[
                InspectionLine(
                    return_item_id=return_item_id,
                    condition="resellable",
                    disposition="SELLABLE",
                    quantity=1,
                    recoverable_cost_minor=1_000,
                    evidence_ref="inspection:1",
                ),
                InspectionLine(
                    return_item_id=return_item_id,
                    condition="repairable",
                    disposition="DAMAGED_REWORK",
                    quantity=1,
                    recoverable_cost_minor=500,
                    evidence_ref="inspection:2",
                ),
                InspectionLine(
                    return_item_id=return_item_id,
                    condition="missing",
                    disposition="MISSING",
                    quantity=1,
                    recoverable_cost_minor=0,
                    evidence_ref="inspection:3",
                ),
                InspectionLine(
                    return_item_id=return_item_id,
                    condition="disputed",
                    disposition="DISPUTED",
                    quantity=1,
                    recoverable_cost_minor=None,
                    evidence_ref="inspection:4",
                ),
            ],
            inspected_at=utcnow(),
        ),
        actor_user_id=graph["user"].id,
    )
    assert graph["balance"].quarantine == 0
    assert graph["balance"].sellable_on_hand == 7
    buckets = set(
        (
            await db_session.scalars(
                select(InventoryMovement.to_bucket).where(
                    InventoryMovement.source_type == "RETURN_INSPECTION",
                    InventoryMovement.source_id == case.id,
                )
            )
        ).all()
    )
    assert buckets == {"SELLABLE", "DAMAGED_REWORK", "MISSING", "DISPUTED"}
    assert case.deadline == review.deadline


@pytest.mark.asyncio
async def test_at_050_051_refund_capacity_and_unknown_outcome(
    db_session: AsyncSession,
) -> None:
    graph = await _delivered_order(db_session, quantity=1)
    case = await returns.create_return_request(
        db_session,
        order_id=graph["order"].id,
        customer_id=graph["customer"].id,
        expected_order_version=graph["order"].version,
        case_type="DEFECT_CLAIM",
        reason="DEFECTIVE",
        reason_detail=None,
        requested_remedy="REFUND",
        lines=[{"order_line_id": graph["line"].id, "quantity": 1}],
        evidence_refs=[],
    )
    item = (await returns.return_payload(db_session, case))["items"][0]
    await returns.review_return(
        db_session,
        case_id=case.id,
        body=ReturnReview(
            expected_version=case.version,
            decision="ALLOW",
            decision_basis="LEGAL",
            approved_quantities={graph["line"].id: 1},
            instructions={},
        ),
        actor_user_id=graph["user"].id,
    )
    case.status = "INSPECTED"
    await db_session.flush()
    await returns.resolve_return(
        db_session,
        case_id=case.id,
        body=ReturnResolve(expected_version=case.version, resolution="REFUND"),
        actor_user_id=graph["user"].id,
    )
    preview = await finance.create_refund_preview(
        db_session,
        return_case_id=case.id,
        components={
            "sale_credit_minor": graph["line"].net_amount_minor,
            "refundable_delivery_minor": 0,
            "tax_credit_minor": graph["line"].tax_minor,
            "permitted_deduction_minor": 0,
            "unpaid_charge_credit_minor": 0,
            "exchange_credit_minor": 0,
            "transport_reimbursement_minor": 0,
            "goodwill_minor": 0,
        },
        currency="DZD",
        business_key=f"preview:{uuid4()}",
        expires_at=utcnow() + timedelta(hours=1),
    )
    obligation = await finance.create_refund_obligation(
        db_session,
        preview_id=preview.id,
        component="SALE_REFUND",
        amount_minor=preview.calculation["sale_refund_due_minor"],
        due_at=utcnow() + timedelta(days=1),
    )
    await finance.approve_refund(
        db_session,
        obligation_id=obligation.id,
        expected_version=obligation.version,
        actor_user_id=graph["user"].id,
        reason="approved",
    )
    _, payment = await finance.execute_refund(
        db_session,
        obligation_id=obligation.id,
        expected_version=obligation.version,
        method="BANK_TRANSFER",
        amount_minor=obligation.approved_minor,
        verified_destination_ref="verified:bank:1",
        operation_identity=f"refund:{uuid4()}",
        actor_user_id=graph["user"].id,
        reason="execute",
    )
    await finance.record_refund_outcome(
        db_session,
        obligation_id=obligation.id,
        expected_version=obligation.version,
        outcome=RefundOutcome(
            expected_version=obligation.version,
            outcome="UNKNOWN_OUTCOME",
        ).outcome,
        external_ref=None,
        evidence_ref="provider-timeout",
        completed_at=None,
        actor_user_id=graph["user"].id,
    )
    assert payment.state == "UNKNOWN_OUTCOME"
    with pytest.raises(AppError) as reserved:
        await finance.execute_refund(
            db_session,
            obligation_id=obligation.id,
            expected_version=obligation.version,
            method="BANK_TRANSFER",
            amount_minor=obligation.approved_minor,
            verified_destination_ref="verified:bank:1",
            operation_identity=f"refund:{uuid4()}",
            actor_user_id=graph["user"].id,
            reason="blind retry",
        )
    assert reserved.value.code == "REFUND_CAP_EXCEEDED"
    assert item["requested_qty"] == 1
    await finance.record_refund_outcome(
        db_session,
        obligation_id=obligation.id,
        expected_version=obligation.version,
        outcome="SUCCEEDED",
        external_ref="bank-confirmed-1",
        evidence_ref="bank-statement-1",
        completed_at=utcnow(),
        actor_user_id=graph["user"].id,
    )
    assert obligation.state == "SUCCEEDED"


@pytest.mark.asyncio
async def test_at_050_concurrent_refund_execution_locks_capacity(
    isolated_day5_database,
) -> None:
    del isolated_day5_database
    async with SessionLocal() as setup:
        graph = await _checkout_graph(setup, quantity=1)
        response = await _submit(setup, graph)
        obligation = RefundObligation(
            customer_id=graph["customer"].id,
            order_id=response["order_id"],
            source_type="PREPAYMENT_CANCELLATION",
            approved_minor=2_000,
            currency="DZD",
            state="APPROVED",
        )
        setup.add(obligation)
        await setup.commit()
        obligation_id = obligation.id
        expected_version = obligation.version
        actor_id = graph["user"].id

    async def execute_once(operation: str) -> str:
        async with SessionLocal() as session:
            try:
                await finance.execute_refund(
                    session,
                    obligation_id=obligation_id,
                    expected_version=expected_version,
                    method="BANK_TRANSFER",
                    amount_minor=2_000,
                    verified_destination_ref="verified:bank",
                    operation_identity=operation,
                    actor_user_id=actor_id,
                    reason="concurrency test",
                )
                await session.commit()
                return "accepted"
            except AppError as exc:
                await session.rollback()
                return exc.code

    results = await asyncio.gather(
        execute_once(f"refund:{uuid4()}"), execute_once(f"refund:{uuid4()}")
    )
    assert results.count("accepted") == 1
    assert any(result in {"REFUND_CAP_EXCEEDED", "VERSION_CONFLICT"} for result in results)
    async with SessionLocal() as check:
        assert (
            await check.scalar(
                select(func.count())
                .select_from(RefundPayment)
                .where(RefundPayment.refund_obligation_id == obligation_id)
            )
            == 1
        )


@pytest.mark.asyncio
async def test_at_063_065_settlement_duplicates_and_open_discrepancy(
    db_session: AsyncSession,
) -> None:
    graph = await _delivered_order(db_session, quantity=1)
    collection = await finance.record_cod_collection(
        db_session,
        shipment_id=graph["shipment"].id,
        courier_account_id=graph["account"].id,
        amount_minor=20_000,
        currency="DZD",
        collected_at=utcnow(),
        provider_ref=f"collection-{uuid4()}",
        evidence_ref="statement",
    )
    duplicate_collection = await finance.record_cod_collection(
        db_session,
        shipment_id=collection.shipment_id,
        courier_account_id=collection.courier_account_id,
        amount_minor=collection.amount_minor,
        currency=collection.currency,
        collected_at=collection.collected_at,
        provider_ref=collection.provider_ref,
        evidence_ref="statement-replay",
    )
    assert duplicate_collection.id == collection.id
    charge = await finance.record_courier_charge(
        db_session,
        courier_account_id=graph["account"].id,
        shipment_id=graph["shipment"].id,
        fee_type="DELIVERY",
        amount_minor=2_000,
        tax_minor=0,
        currency="DZD",
        estimate_or_actual="ACTUAL",
        source_ref=f"fee-{uuid4()}",
        effective_at=utcnow(),
    )
    duplicate_charge = await finance.record_courier_charge(
        db_session,
        courier_account_id=charge.courier_account_id,
        shipment_id=charge.shipment_id,
        fee_type=charge.fee_type,
        amount_minor=charge.amount_minor,
        tax_minor=charge.tax_minor,
        currency=charge.currency,
        estimate_or_actual=charge.estimate_or_actual,
        source_ref=charge.source_ref,
        effective_at=charge.effective_at,
    )
    assert duplicate_charge.id == charge.id
    statement_hash = uuid4().hex
    batch = await finance.import_settlement_statement(
        db_session,
        courier_account_id=graph["account"].id,
        statement_hash=statement_hash,
        statement_ref="statement-1",
        period_start=utcnow() - timedelta(days=1),
        period_end=utcnow(),
        lines=[
            SettlementLineDraft("COLLECTION", "c1", 20_000, "DZD"),
            SettlementLineDraft("FEE", "f1", -2_000, "DZD"),
        ],
    )
    duplicate = await finance.import_settlement_statement(
        db_session,
        courier_account_id=graph["account"].id,
        statement_hash=statement_hash,
        statement_ref="statement-1",
        period_start=batch.period_start,
        period_end=batch.period_end,
        lines=[SettlementLineDraft("COLLECTION", "ignored", 1, "DZD")],
    )
    assert duplicate.id == batch.id
    lines = (await finance.settlement_payload(db_session, batch))["lines"]
    by_type = {line["component_type"]: line for line in lines}
    await finance.reconcile_settlement(
        db_session,
        batch_id=batch.id,
        expected_version=batch.version,
        matches=[
            {
                "settlement_line_id": UUID(by_type["COLLECTION"]["id"]),
                "target_type": "COD_COLLECTION",
                "target_id": collection.id,
                "amount_minor": 20_000,
            },
            {
                "settlement_line_id": UUID(by_type["FEE"]["id"]),
                "target_type": "COURIER_CHARGE",
                "target_id": charge.id,
                "amount_minor": 2_000,
            },
        ],
        bank_received_minor=17_500,
        discrepancy_reason="bank transfer short",
        evidence_ref="bank:1",
        actor_user_id=graph["user"].id,
    )
    discrepancy = await db_session.scalar(
        select(SettlementDiscrepancy).where(SettlementDiscrepancy.settlement_batch_id == batch.id)
    )
    assert batch.state == "DISPUTED"
    assert discrepancy.amount_minor == 500
    bank_ref = f"bank-{uuid4()}"
    remittance = await finance.record_remittance(
        db_session,
        courier_account_id=graph["account"].id,
        amount_minor=17_500,
        currency="DZD",
        received_at=utcnow(),
        state="CONFIRMED",
        bank_ref=bank_ref,
        external_ref=None,
    )
    replay = await finance.record_remittance(
        db_session,
        courier_account_id=graph["account"].id,
        amount_minor=17_500,
        currency="DZD",
        received_at=utcnow(),
        state="CONFIRMED",
        bank_ref=bank_ref,
        external_ref=None,
    )
    assert replay.id == remittance.id


@pytest.mark.asyncio
async def test_at_061_exchange_links_replacement_order_and_difference(
    db_session: AsyncSession,
) -> None:
    graph = await _delivered_order(db_session, quantity=1)
    case = await returns.create_return_request(
        db_session,
        order_id=graph["order"].id,
        customer_id=graph["customer"].id,
        expected_order_version=graph["order"].version,
        case_type="DELIVERED_RETURN",
        reason="SIZE_EXCHANGE",
        reason_detail=None,
        requested_remedy="EXCHANGE",
        lines=[{"order_line_id": graph["line"].id, "quantity": 1}],
        evidence_refs=[],
    )
    await returns.review_return(
        db_session,
        case_id=case.id,
        body=ReturnReview(
            expected_version=case.version,
            decision="ALLOW",
            decision_basis="MERCHANT_POLICY",
            approved_quantities={graph["line"].id: 1},
            instructions={},
        ),
        actor_user_id=graph["user"].id,
    )
    case.status = "INSPECTED"
    replacement = Variant(
        product_id=graph["variant"].product_id,
        sku=f"replacement-{uuid4()}",
        option_values={"size": "L"},
        status="ACTIVE",
    )
    db_session.add(replacement)
    await db_session.flush()
    db_session.add_all(
        [
            PriceVersion(
                variant_id=replacement.id,
                customer_amount_minor=2_500,
                currency="DZD",
                tax_profile_id=uuid4(),
                valid_from=utcnow() - timedelta(minutes=1),
            ),
            StockBalance(
                variant_id=replacement.id,
                location_id=graph["location"].id,
                sellable_on_hand=1,
                sellable_value_minor=1_500,
                cart_held=0,
                order_allocated=0,
                quarantine=0,
                in_transit=0,
                currency="DZD",
            ),
        ]
    )
    await db_session.flush()
    quote = await returns.create_exchange_quote(
        db_session,
        case_id=case.id,
        body=ExchangeQuoteRequest(
            expected_version=case.version,
            replacement_variant_id=replacement.id,
            quantity=1,
            expires_at=utcnow() + timedelta(hours=1),
        ),
    )
    accepted = await returns.accept_exchange(
        db_session,
        case_id=case.id,
        body=ExchangeCreate(
            expected_version=case.version,
            quote_id=quote.quote_snapshot["quote_id"],
            accepted_by_customer_evidence="customer-confirmation",
        ),
    )
    replacement_order = await db_session.get(Order, accepted.replacement_order_id)
    assert accepted.difference_due_minor == 500
    assert accepted.replacement_order_id == replacement_order.id
    assert replacement_order.grand_total_minor == 500


@pytest.mark.asyncio
async def test_at_056_066_069_store_credit_reports_and_cost_pool(
    db_session: AsyncSession,
) -> None:
    graph = await _delivered_order(db_session, quantity=1)
    credit = StoreCreditEntry(
        occurred_at=utcnow(),
        customer_id=graph["customer"].id,
        source_type="CUSTOMER_AGREEMENT",
        source_id=graph["order"].id,
        business_key=f"store-credit:{uuid4()}",
        signed_amount_minor=1_000,
        currency="DZD",
    )
    db_session.add(credit)
    await db_session.flush()
    key = f"store-credit-redemption:{uuid4()}"
    first = await rewards_risk.consume_store_credit(
        db_session,
        customer_id=graph["customer"].id,
        amount_minor=400,
        currency="DZD",
        source_type="ORDER_REDEMPTION",
        source_id=graph["order"].id,
        business_key=key,
    )
    replay = await rewards_risk.consume_store_credit(
        db_session,
        customer_id=graph["customer"].id,
        amount_minor=400,
        currency="DZD",
        source_type="ORDER_REDEMPTION",
        source_id=graph["order"].id,
        business_key=key,
    )
    assert replay.id == first.id
    assert (await rewards_risk.store_credit_payload(db_session, graph["customer"].id))[
        "balance_minor"
    ] == 600

    incomplete = await finance.record_contribution_snapshot(
        db_session,
        order_id=graph["order"].id,
        source_revision="cost-v1",
        revenue_minor=2_000,
        product_cost_minor=None,
        courier_cost_minor=200,
        ad_cost_minor=100,
        variable_cost_minor=50,
    )
    complete = await finance.record_contribution_snapshot(
        db_session,
        order_id=graph["order"].id,
        source_revision="cost-v2",
        revenue_minor=2_000,
        product_cost_minor=1_000,
        courier_cost_minor=200,
        ad_cost_minor=100,
        variable_cost_minor=50,
    )
    assert incomplete.is_complete is False
    assert incomplete.result["contribution_minor"] is None
    assert complete.is_complete is True
    assert complete.report_version == incomplete.report_version + 1
    assert (
        await db_session.scalar(
            select(func.count())
            .select_from(ReportSnapshot)
            .where(
                ReportSnapshot.report_type == "ORDER_CONTRIBUTION",
                ReportSnapshot.parameters["order_id"].astext == str(graph["order"].id),
            )
        )
        == 2
    )

    spend = AdSpend(
        source="TEST",
        campaign_ref="campaign-1",
        period_start=utcnow() - timedelta(days=1),
        period_end=utcnow(),
        amount_minor=1_000,
        currency="DZD",
        import_ref=f"ad-spend-{uuid4()}",
        evidence_ref="test-statement",
    )
    db_session.add(spend)
    await db_session.flush()
    allocation = await finance.allocate_ad_spend(
        db_session,
        ad_spend_id=spend.id,
        allocations=[
            {"order_id": graph["order"].id, "amount_minor": 600},
            {"order_line_id": graph["line"].id, "amount_minor": 250},
        ],
        method="DELIVERED_QUANTITY",
    )
    assert allocation["allocated_minor"] + allocation["unallocated_minor"] == 1_000
    assert (
        await db_session.scalar(
            select(func.sum(CostAllocation.amount_minor)).where(
                CostAllocation.ad_spend_id == spend.id
            )
        )
        == 850
    )


@pytest.mark.asyncio
async def test_at_070_closed_period_correction_creates_new_revision(
    db_session: AsyncSession,
) -> None:
    graph = await _delivered_order(db_session, quantity=1)
    now = utcnow()
    closed = FinancialPeriod(
        period_start=now - timedelta(days=10),
        period_end=now - timedelta(days=5),
        state="OPEN",
    )
    current = FinancialPeriod(
        period_start=now - timedelta(days=1),
        period_end=now + timedelta(days=1),
        state="OPEN",
    )
    debit = Account(
        code=f"ADJUSTMENT-DEBIT-{uuid4()}",
        name="Adjustment debit",
        type="EXPENSE",
        normal_balance="DEBIT",
        currency="DZD",
        state="ACTIVE",
    )
    credit = Account(
        code=f"ADJUSTMENT-CREDIT-{uuid4()}",
        name="Adjustment credit",
        type="LIABILITY",
        normal_balance="CREDIT",
        currency="DZD",
        state="ACTIVE",
    )
    db_session.add_all([closed, current, debit, credit])
    await db_session.flush()
    await finance.close_financial_period(
        db_session,
        period_id=closed.id,
        expected_version=closed.version,
        source_revision="close-v1",
        actor_user_id=graph["user"].id,
    )
    entry = await finance.record_finance_adjustment(
        db_session,
        body=FinanceAdjustmentRequest(
            effective_at=closed.period_start + timedelta(days=1),
            reason="late courier correction",
            evidence_ref="courier-statement-corrected",
            lines=[
                {"account_id": str(debit.id), "debit_minor": 500, "currency": "DZD"},
                {"account_id": str(credit.id), "credit_minor": 500, "currency": "DZD"},
            ],
        ),
        business_event_key=f"late-adjustment:{uuid4()}",
        actor_user_id=graph["user"].id,
    )
    assert entry.effective_at >= current.period_start
    revisions = list(
        (
            await db_session.scalars(
                select(ReportSnapshot)
                .where(
                    ReportSnapshot.report_type == "PERIOD_CLOSE",
                    ReportSnapshot.parameters["period_id"].astext == str(closed.id),
                )
                .order_by(ReportSnapshot.report_version)
            )
        ).all()
    )
    assert [row.report_version for row in revisions] == [1, 2]
    assert revisions[1].result["late_adjustment"] is True


@pytest.mark.asyncio
async def test_at_076_078_risk_signals_require_review_and_two_refusals_restrict(
    db_session: AsyncSession,
) -> None:
    graph = await _delivered_order(db_session, quantity=1)
    first = await rewards_risk.record_refusal_signal(
        db_session,
        customer_id=graph["customer"].id,
        order_id=graph["order"].id,
        shipment_id=graph["shipment"].id,
        evidence_ref="courier-proof-1",
    )
    assert graph["customer"].state == "ACTIVE"
    await rewards_risk.decide_risk_case(
        db_session,
        case_id=first.id,
        body=RiskDecisionRequest(
            expected_version=first.version,
            decision="WARN",
            reason="validated refusal",
            evidence_ref="review-1",
        ),
        actor_user_id=graph["user"].id,
    )
    second_shipment = Shipment(
        order_id=graph["order"].id,
        direction="OUTBOUND",
        courier_account_id=graph["account"].id,
        external_ref=f"D5-{uuid4().hex}",
        booking_state="BOOKED",
        physical_state="REFUSED",
        currency="DZD",
    )
    db_session.add(second_shipment)
    await db_session.flush()
    second = await rewards_risk.record_refusal_signal(
        db_session,
        customer_id=graph["customer"].id,
        order_id=graph["order"].id,
        shipment_id=second_shipment.id,
        evidence_ref="courier-proof-2",
    )
    await rewards_risk.decide_risk_case(
        db_session,
        case_id=second.id,
        body=RiskDecisionRequest(
            expected_version=second.version,
            decision="WARN",
            reason="validated refusal",
            evidence_ref="review-2",
        ),
        actor_user_id=graph["user"].id,
    )
    assert graph["customer"].state == "RESTRICTED"
    await rewards_risk.decide_risk_case(
        db_session,
        case_id=first.id,
        body=RiskDecisionRequest(
            expected_version=first.version,
            decision="CLEAR",
            reason="courier fault confirmed",
            evidence_ref="courier-investigation-1",
        ),
        actor_user_id=graph["user"].id,
    )
    assert graph["customer"].state == "ACTIVE"
    history = list(
        (
            await db_session.scalars(select(RiskEvent).where(RiskEvent.risk_case_id == first.id))
        ).all()
    )
    assert len(history) == 2
    assert all(event.is_countable is False for event in history)


def test_day5_openapi_route_matrix() -> None:
    paths = app.openapi()["paths"]
    required = {
        "/api/v1/orders/{order_id}/return-requests",
        "/api/v1/returns/{case_id}",
        "/api/v1/returns/{case_id}/handover-evidence",
        "/api/v1/admin/returns",
        "/api/v1/admin/returns/{case_id}/review",
        "/api/v1/admin/returns/{case_id}/receive",
        "/api/v1/admin/returns/{case_id}/inspect",
        "/api/v1/admin/returns/{case_id}/resolve",
        "/api/v1/admin/returns/{case_id}/exchange-quotes",
        "/api/v1/admin/returns/{case_id}/exchanges",
        "/api/v1/admin/returns/{case_id}/repairs",
        "/api/v1/admin/refund-previews",
        "/api/v1/admin/refund-obligations",
        "/api/v1/admin/refunds/{refund_id}/approve",
        "/api/v1/admin/refunds/{refund_id}/execute",
        "/api/v1/admin/refunds/{refund_id}/record-outcome",
        "/api/v1/admin/payments/manual",
        "/api/v1/admin/cod-collections",
        "/api/v1/admin/courier-charges",
        "/api/v1/admin/settlement-imports",
        "/api/v1/admin/settlement-imports/{batch_id}",
        "/api/v1/admin/settlements/{batch_id}/reconcile",
        "/api/v1/admin/remittances",
        "/api/v1/admin/finance/adjustments",
        "/api/v1/admin/finance/periods/{period_id}/close",
        "/api/v1/admin/customers",
        "/api/v1/admin/customers/{customer_id}",
        "/api/v1/admin/risk-cases/{case_id}/decisions",
        "/api/v1/me/rewards",
        "/api/v1/me/coupons",
        "/api/v1/me/store-credit",
    }
    assert required <= paths.keys()
