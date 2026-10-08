"""Day 5 returns, refunds, settlement, rewards, customers, and risk routes."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, status
from sqlalchemy import select

from app.config import settings
from app.dependencies import db_dependency, get_current_user, require, user_dependency
from app.errors import AppError, ErrorCode
from app.models.catalog_inventory import StockBalance
from app.models.engagement import RiskCase
from app.models.finance import (
    RefundObligation,
    RefundPreview,
    RemittanceAllocation,
    SettlementBatch,
    SettlementDiscrepancy,
)
from app.models.governance import HandlerExecution
from app.models.identity import Customer, User
from app.models.orders_shipping import CourierOperation, Order, Shipment
from app.models.returns import ReturnCase
from app.permissions import Permission
from app.schemas.returns_finance import (
    AfterSalesResponse,
    CodCollectionRequest,
    CouponListResponse,
    CourierChargeRequest,
    CustomerAdminResponse,
    CustomerPage,
    ExchangeCreate,
    ExchangeQuoteRequest,
    FinanceAdjustmentRequest,
    ManualPaymentRequest,
    PeriodCloseRequest,
    RefundCommand,
    RefundExecute,
    RefundObligationCreate,
    RefundOutcome,
    RefundPreviewRequest,
    RefundPreviewResponse,
    RefundResponse,
    RemittanceRequest,
    RepairCreate,
    ReturnHandover,
    ReturnInspect,
    ReturnPage,
    ReturnReceive,
    ReturnRequest,
    ReturnResolve,
    ReturnResponse,
    ReturnReview,
    RewardResponse,
    RiskDecisionRequest,
    SettlementImportRequest,
    SettlementReconcileRequest,
    SettlementResponse,
    StoreCreditResponse,
)
from app.services import finance, idempotency, orders, returns, rewards_risk

router = APIRouter(tags=["returns and finance"])

ReturnsReader = Annotated[User, Depends(require(Permission.RETURNS_READ))]
ReturnsReviewer = Annotated[User, Depends(require(Permission.RETURNS_REVIEW))]
ReturnsInspector = Annotated[User, Depends(require(Permission.RETURNS_INSPECT))]
ExchangeManager = Annotated[User, Depends(require(Permission.EXCHANGES_MANAGE))]
RefundRequester = Annotated[User, Depends(require(Permission.REFUNDS_REQUEST))]
RefundApprover = Annotated[User, Depends(require(Permission.REFUNDS_APPROVE))]
RefundExecutor = Annotated[User, Depends(require(Permission.REFUNDS_EXECUTE))]
SettlementImporter = Annotated[User, Depends(require(Permission.SETTLEMENTS_IMPORT))]
SettlementReconciler = Annotated[User, Depends(require(Permission.SETTLEMENTS_RECONCILE))]
FinanceAdjuster = Annotated[User, Depends(require(Permission.FINANCE_ADJUST))]
CustomerReader = Annotated[User, Depends(require(Permission.CUSTOMERS_READ))]
RiskReviewer = Annotated[User, Depends(require(Permission.RISK_REVIEW))]
IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=255)]


async def _customer_from_session(request: Request, db) -> Customer | None:
    token = request.cookies.get(settings.session_cookie_name)
    if not token:
        return None
    user = await get_current_user(request, db, token)
    customer = await db.scalar(
        select(Customer).where(
            Customer.registered_user_id == user.id,
            Customer.state.not_in(["ANONYMIZED", "DELETION_REQUESTED"]),
        )
    )
    if customer is None:
        raise AppError(ErrorCode.PERMISSION_DENIED, "Customer access is required.", 403)
    return customer


async def _return_access(
    request: Request,
    db,
    *,
    order: Order,
    scope: str,
    raw_token: str | None,
) -> Customer:
    customer = await _customer_from_session(request, db)
    if customer:
        if order.customer_id != customer.id:
            raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Order was not found.", 404)
        return customer
    if not raw_token:
        raise AppError(ErrorCode.AUTH_REQUIRED, "Order access is required.", 401)
    await orders.order_access_grant(
        db,
        order_id=order.id,
        raw_token=raw_token,
        required_scope=scope,
    )
    customer = await db.get(Customer, order.customer_id)
    if customer is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Order was not found.", 404)
    return customer


def _preview_payload(row: RefundPreview) -> dict:
    return {
        "id": row.id,
        "return_case_id": row.return_case_id,
        "calculation": row.calculation,
        "total_minor": row.total_minor,
        "currency": row.currency,
        "expires_at": row.expires_at,
    }


async def _claim(db, *, actor_id: UUID, route: str, key: str, payload: dict):
    return await idempotency.claim(
        db,
        scope=f"staff:{actor_id}",
        route=route,
        key=key,
        payload=payload,
    )


@router.post(
    "/orders/{order_id}/return-requests",
    response_model=ReturnResponse,
    status_code=status.HTTP_201_CREATED,
)
async def request_return(
    order_id: UUID,
    body: ReturnRequest,
    request: Request,
    db: db_dependency,
    order_access_token: Annotated[str | None, Header(alias="X-Order-Access-Token")] = None,
) -> dict:
    order = await db.get(Order, order_id)
    if order is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Order was not found.", 404)
    customer = await _return_access(
        request,
        db,
        order=order,
        scope="return.create",
        raw_token=order_access_token,
    )
    case = await returns.create_return_request(
        db,
        order_id=order.id,
        customer_id=customer.id,
        expected_order_version=body.expected_order_version,
        case_type=body.case_type,
        reason=body.reason,
        reason_detail=body.reason_detail,
        requested_remedy=body.requested_remedy,
        lines=[item.model_dump() for item in body.lines],
        evidence_refs=body.evidence_refs,
    )
    await db.commit()
    return await returns.return_payload(db, case)


@router.get("/returns/{case_id}", response_model=ReturnResponse)
async def get_return(
    case_id: UUID,
    request: Request,
    db: db_dependency,
    order_access_token: Annotated[str | None, Header(alias="X-Order-Access-Token")] = None,
) -> dict:
    case = await db.get(ReturnCase, case_id)
    if case is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Return case was not found.", 404)
    order = await db.get(Order, case.order_id)
    await _return_access(
        request,
        db,
        order=order,
        scope="return.read",
        raw_token=order_access_token,
    )
    return await returns.return_payload(db, case)


@router.post("/returns/{case_id}/handover-evidence", response_model=ReturnResponse)
async def return_handover(
    case_id: UUID,
    body: ReturnHandover,
    request: Request,
    db: db_dependency,
    order_access_token: Annotated[str | None, Header(alias="X-Order-Access-Token")] = None,
) -> dict:
    case = await db.get(ReturnCase, case_id)
    if case is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Return case was not found.", 404)
    order = await db.get(Order, case.order_id)
    await _return_access(
        request,
        db,
        order=order,
        scope="return.handover",
        raw_token=order_access_token,
    )
    case = await returns.record_handover(db, case_id=case_id, body=body)
    await db.commit()
    return await returns.return_payload(db, case)


@router.get("/admin/returns", response_model=ReturnPage)
async def admin_returns(
    db: db_dependency,
    actor: ReturnsReader,
    cursor: UUID | None = None,
    limit: int = Query(default=25, ge=1, le=100),
    case_status: str | None = Query(default=None, alias="status"),
) -> dict:
    del actor
    query = select(ReturnCase).order_by(ReturnCase.id).limit(limit)
    if cursor:
        query = query.where(ReturnCase.id > cursor)
    if case_status:
        query = query.where(ReturnCase.status == case_status)
    rows = list((await db.scalars(query)).all())
    return {
        "items": [await returns.return_payload(db, row) for row in rows],
        "next_cursor": str(rows[-1].id) if len(rows) == limit else None,
    }


@router.post("/admin/returns/{case_id}/review", response_model=ReturnResponse)
async def review_return(
    case_id: UUID, body: ReturnReview, db: db_dependency, actor: ReturnsReviewer
) -> dict:
    row = await returns.review_return(db, case_id=case_id, body=body, actor_user_id=actor.id)
    await db.commit()
    return await returns.return_payload(db, row)


@router.post("/admin/returns/{case_id}/receive", response_model=ReturnResponse)
async def receive_return(
    case_id: UUID, body: ReturnReceive, db: db_dependency, actor: ReturnsInspector
) -> dict:
    row = await returns.receive_return(db, case_id=case_id, body=body, actor_user_id=actor.id)
    await db.commit()
    return await returns.return_payload(db, row)


@router.post("/admin/returns/{case_id}/inspect", response_model=ReturnResponse)
async def inspect_return(
    case_id: UUID, body: ReturnInspect, db: db_dependency, actor: ReturnsInspector
) -> dict:
    row = await returns.inspect_return(db, case_id=case_id, body=body, actor_user_id=actor.id)
    await db.commit()
    return await returns.return_payload(db, row)


@router.post("/admin/returns/{case_id}/resolve", response_model=ReturnResponse)
async def resolve_return(
    case_id: UUID, body: ReturnResolve, db: db_dependency, actor: ReturnsReviewer
) -> dict:
    row = await returns.resolve_return(db, case_id=case_id, body=body, actor_user_id=actor.id)
    await db.commit()
    return await returns.return_payload(db, row)


@router.post("/admin/returns/{case_id}/exchange-quotes", response_model=AfterSalesResponse)
async def exchange_quote(
    case_id: UUID, body: ExchangeQuoteRequest, db: db_dependency, actor: ExchangeManager
) -> dict:
    del actor
    row = await returns.create_exchange_quote(db, case_id=case_id, body=body)
    await db.commit()
    return {
        "id": row.id,
        "return_case_id": row.return_case_id,
        "status": row.status,
        "details": {
            **(row.quote_snapshot or {}),
            "credit_applied_minor": row.credit_applied_minor,
            "difference_due_minor": row.difference_due_minor,
            "currency": row.currency,
            "expires_at": row.quote_expires_at,
        },
        "version": row.version,
    }


@router.post("/admin/returns/{case_id}/exchanges", response_model=AfterSalesResponse)
async def create_exchange(
    case_id: UUID, body: ExchangeCreate, db: db_dependency, actor: ExchangeManager
) -> dict:
    del actor
    row = await returns.accept_exchange(db, case_id=case_id, body=body)
    await db.commit()
    return {
        "id": row.id,
        "return_case_id": row.return_case_id,
        "status": row.status,
        "details": {
            **(row.quote_snapshot or {}),
            "credit_applied_minor": row.credit_applied_minor,
            "difference_due_minor": row.difference_due_minor,
            "replacement_order_id": str(row.replacement_order_id),
        },
        "version": row.version,
    }


@router.post("/admin/returns/{case_id}/repairs", response_model=AfterSalesResponse)
async def create_repair(
    case_id: UUID, body: RepairCreate, db: db_dependency, actor: ExchangeManager
) -> dict:
    del actor
    row = await returns.create_repair(db, case_id=case_id, body=body)
    await db.commit()
    return {
        "id": row.id,
        "return_case_id": row.return_case_id,
        "status": row.status,
        "details": {
            "provider_name": row.provider_name,
            "provider_ref": row.provider_ref,
            "promised_at": row.promised_at,
            "cost_minor": row.cost_minor,
            "currency": row.currency,
        },
        "version": row.version,
    }


@router.post(
    "/admin/refund-previews",
    response_model=RefundPreviewResponse,
    status_code=status.HTTP_201_CREATED,
)
async def refund_preview(
    body: RefundPreviewRequest,
    db: db_dependency,
    actor: RefundRequester,
    idempotency_key: IdempotencyKey,
) -> dict:
    payload = body.model_dump(mode="json")
    claim = await _claim(
        db, actor_id=actor.id, route="refund-previews", key=idempotency_key, payload=payload
    )
    if claim.replay:
        return claim.replay
    row = await finance.create_refund_preview(
        db,
        return_case_id=body.return_case_id,
        components=payload,
        currency=body.currency,
        business_key=f"refund-preview:{actor.id}:{idempotency_key}",
        expires_at=None,
    )
    response = _preview_payload(row)
    idempotency.complete(
        claim.record,
        response_status=201,
        response=response,
        result_type="refund_preview",
        result_id=row.id,
    )
    await db.commit()
    return response


@router.post(
    "/admin/refund-obligations",
    response_model=RefundResponse,
    status_code=status.HTTP_201_CREATED,
)
async def refund_obligation(
    body: RefundObligationCreate,
    db: db_dependency,
    actor: RefundRequester,
    idempotency_key: IdempotencyKey,
) -> dict:
    payload = body.model_dump(mode="json")
    claim = await _claim(
        db, actor_id=actor.id, route="refund-obligations", key=idempotency_key, payload=payload
    )
    if claim.replay:
        return claim.replay
    row = await finance.create_refund_obligation(
        db,
        preview_id=body.refund_preview_id,
        component=body.component,
        amount_minor=body.amount_minor,
        due_at=body.due_at,
    )
    response = await finance.refund_payload(db, row)
    idempotency.complete(
        claim.record,
        response_status=201,
        response=response,
        result_type="refund_obligation",
        result_id=row.id,
    )
    await db.commit()
    return response


@router.post("/admin/refunds/{refund_id}/approve", response_model=RefundResponse)
async def approve_refund(
    refund_id: UUID,
    body: RefundCommand,
    db: db_dependency,
    actor: RefundApprover,
    idempotency_key: IdempotencyKey,
) -> dict:
    payload = body.model_dump(mode="json")
    claim = await _claim(
        db,
        actor_id=actor.id,
        route=f"refunds:{refund_id}:approve",
        key=idempotency_key,
        payload=payload,
    )
    if claim.replay:
        return claim.replay
    row = await finance.approve_refund(
        db,
        obligation_id=refund_id,
        expected_version=body.expected_version,
        actor_user_id=actor.id,
        reason=body.reason,
    )
    response = await finance.refund_payload(db, row)
    idempotency.complete(
        claim.record,
        response_status=200,
        response=response,
        result_type="refund_obligation",
        result_id=row.id,
    )
    await db.commit()
    return response


@router.post("/admin/refunds/{refund_id}/execute", response_model=RefundResponse)
async def execute_refund(
    refund_id: UUID,
    body: RefundExecute,
    db: db_dependency,
    actor: RefundExecutor,
    idempotency_key: IdempotencyKey,
) -> dict:
    payload = body.model_dump(mode="json")
    claim = await _claim(
        db,
        actor_id=actor.id,
        route=f"refunds:{refund_id}:execute",
        key=idempotency_key,
        payload=payload,
    )
    if claim.replay:
        return claim.replay
    row, payment = await finance.execute_refund(
        db,
        obligation_id=refund_id,
        expected_version=body.expected_version,
        method=body.method,
        amount_minor=body.amount_minor,
        verified_destination_ref=body.verified_destination_ref,
        operation_identity=f"refund:{refund_id}:{idempotency_key}",
        actor_user_id=actor.id,
        reason=body.reason,
    )
    response = await finance.refund_payload(db, row)
    idempotency.complete(
        claim.record,
        response_status=200,
        response=response,
        result_type="refund_payment",
        result_id=payment.id,
    )
    await db.commit()
    return response


@router.post("/admin/refunds/{refund_id}/record-outcome", response_model=RefundResponse)
async def refund_outcome(
    refund_id: UUID,
    body: RefundOutcome,
    db: db_dependency,
    actor: RefundExecutor,
    idempotency_key: IdempotencyKey,
) -> dict:
    payload = body.model_dump(mode="json")
    claim = await _claim(
        db,
        actor_id=actor.id,
        route=f"refunds:{refund_id}:outcome",
        key=idempotency_key,
        payload=payload,
    )
    if claim.replay:
        return claim.replay
    row = await finance.record_refund_outcome(
        db,
        obligation_id=refund_id,
        expected_version=body.expected_version,
        outcome=body.outcome,
        external_ref=body.external_ref,
        evidence_ref=body.evidence_ref,
        completed_at=body.completed_at,
        actor_user_id=actor.id,
    )
    response = await finance.refund_payload(db, row)
    idempotency.complete(
        claim.record,
        response_status=200,
        response=response,
        result_type="refund_obligation",
        result_id=row.id,
    )
    await db.commit()
    return response


@router.post("/admin/payments/manual", status_code=status.HTTP_201_CREATED)
async def manual_payment(
    body: ManualPaymentRequest,
    db: db_dependency,
    actor: SettlementReconciler,
    idempotency_key: IdempotencyKey,
) -> dict:
    payload = body.model_dump(mode="json")
    claim = await _claim(
        db, actor_id=actor.id, route="payments:manual", key=idempotency_key, payload=payload
    )
    if claim.replay:
        return claim.replay
    row = await finance.record_manual_payment(db, body=body)
    response = {
        "id": str(row.id),
        "state": row.state,
        "amount_minor": row.amount_minor,
        "currency": row.currency,
    }
    idempotency.complete(
        claim.record,
        response_status=201,
        response=response,
        result_type="customer_payment",
        result_id=row.id,
    )
    await db.commit()
    return response


@router.post("/admin/cod-collections", status_code=status.HTTP_201_CREATED)
async def cod_collection(
    body: CodCollectionRequest,
    db: db_dependency,
    actor: SettlementReconciler,
    idempotency_key: IdempotencyKey,
) -> dict:
    payload = body.model_dump(mode="json")
    claim = await _claim(
        db, actor_id=actor.id, route="cod-collections", key=idempotency_key, payload=payload
    )
    if claim.replay:
        return claim.replay
    row = await finance.record_cod_collection(db, **body.model_dump())
    response = {"id": str(row.id), "amount_minor": row.amount_minor, "currency": row.currency}
    idempotency.complete(
        claim.record,
        response_status=201,
        response=response,
        result_type="cod_collection",
        result_id=row.id,
    )
    await db.commit()
    return response


@router.post("/admin/courier-charges", status_code=status.HTTP_201_CREATED)
async def courier_charge(
    body: CourierChargeRequest,
    db: db_dependency,
    actor: SettlementReconciler,
    idempotency_key: IdempotencyKey,
) -> dict:
    payload = body.model_dump(mode="json")
    claim = await _claim(
        db, actor_id=actor.id, route="courier-charges", key=idempotency_key, payload=payload
    )
    if claim.replay:
        return claim.replay
    row = await finance.record_courier_charge(
        db,
        courier_account_id=body.courier_account_id,
        shipment_id=body.shipment_id,
        fee_type=(f"CREDIT:{body.fee_type}" if body.kind == "CREDIT" else body.fee_type),
        amount_minor=body.amount_minor,
        tax_minor=body.tax_minor,
        currency=body.currency,
        estimate_or_actual="ACTUAL",
        source_ref=body.source_ref,
        effective_at=body.effective_at,
    )
    response = {"id": str(row.id), "amount_minor": row.amount_minor, "currency": row.currency}
    idempotency.complete(
        claim.record,
        response_status=201,
        response=response,
        result_type="courier_charge",
        result_id=row.id,
    )
    await db.commit()
    return response


@router.post("/admin/settlement-imports", response_model=SettlementResponse)
async def settlement_import(
    body: SettlementImportRequest,
    db: db_dependency,
    actor: SettlementImporter,
    idempotency_key: IdempotencyKey,
) -> dict:
    payload = body.model_dump(mode="json")
    claim = await _claim(
        db, actor_id=actor.id, route="settlement-imports", key=idempotency_key, payload=payload
    )
    if claim.replay:
        return claim.replay
    row = await finance.import_settlement_statement(
        db,
        courier_account_id=body.courier_account_id,
        statement_hash=body.statement_hash,
        statement_ref=body.statement_ref,
        period_start=body.period_start,
        period_end=body.period_end,
        lines=[finance.SettlementLineDraft(**line.model_dump()) for line in body.lines],
        import_metadata={"format_version": body.format_version, "preview_validated": True},
    )
    response = await finance.settlement_payload(db, row)
    idempotency.complete(
        claim.record,
        response_status=200,
        response=response,
        result_type="settlement_batch",
        result_id=row.id,
    )
    await db.commit()
    return response


@router.get("/admin/settlement-imports/{batch_id}", response_model=SettlementResponse)
async def settlement_detail(batch_id: UUID, db: db_dependency, actor: SettlementImporter) -> dict:
    del actor
    row = await db.get(SettlementBatch, batch_id)
    if row is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Settlement was not found.", 404)
    return await finance.settlement_payload(db, row)


@router.post("/admin/settlements/{batch_id}/reconcile", response_model=SettlementResponse)
async def settlement_reconcile(
    batch_id: UUID,
    body: SettlementReconcileRequest,
    db: db_dependency,
    actor: SettlementReconciler,
    idempotency_key: IdempotencyKey,
) -> dict:
    payload = body.model_dump(mode="json")
    claim = await _claim(
        db,
        actor_id=actor.id,
        route=f"settlements:{batch_id}:reconcile",
        key=idempotency_key,
        payload=payload,
    )
    if claim.replay:
        return claim.replay
    row = await finance.reconcile_settlement(
        db,
        batch_id=batch_id,
        expected_version=body.expected_version,
        matches=[item.model_dump() for item in body.matches],
        bank_received_minor=body.bank_received_minor,
        discrepancy_reason=body.discrepancy_reason,
        evidence_ref=body.evidence_ref,
        actor_user_id=actor.id,
    )
    response = await finance.settlement_payload(db, row)
    idempotency.complete(
        claim.record,
        response_status=200,
        response=response,
        result_type="settlement_batch",
        result_id=row.id,
    )
    await db.commit()
    return response


@router.post("/admin/remittances", status_code=status.HTTP_201_CREATED)
async def remittance(
    body: RemittanceRequest,
    db: db_dependency,
    actor: SettlementReconciler,
    idempotency_key: IdempotencyKey,
) -> dict:
    payload = body.model_dump(mode="json")
    claim = await _claim(
        db, actor_id=actor.id, route="remittances", key=idempotency_key, payload=payload
    )
    if claim.replay:
        return claim.replay
    row = await finance.record_remittance(
        db,
        courier_account_id=body.courier_account_id,
        amount_minor=body.amount_minor,
        currency=body.currency,
        received_at=body.received_at,
        state="CONFIRMED",
        bank_ref=body.bank_ref,
        external_ref=body.external_ref,
    )
    if body.settlement_batch_id:
        allocation = await db.scalar(
            select(RemittanceAllocation).where(
                RemittanceAllocation.remittance_id == row.id,
                RemittanceAllocation.settlement_batch_id == body.settlement_batch_id,
            )
        )
        if allocation is None:
            db.add(
                RemittanceAllocation(
                    remittance_id=row.id,
                    settlement_batch_id=body.settlement_batch_id,
                    amount_minor=body.amount_minor,
                )
            )
    response = {
        "id": str(row.id),
        "state": row.state,
        "amount_minor": row.amount_minor,
        "currency": row.currency,
    }
    idempotency.complete(
        claim.record,
        response_status=201,
        response=response,
        result_type="remittance",
        result_id=row.id,
    )
    await db.commit()
    return response


@router.post("/admin/finance/adjustments", status_code=status.HTTP_201_CREATED)
async def finance_adjustment(
    body: FinanceAdjustmentRequest,
    db: db_dependency,
    actor: FinanceAdjuster,
    idempotency_key: IdempotencyKey,
) -> dict:
    payload = body.model_dump(mode="json")
    claim = await _claim(
        db, actor_id=actor.id, route="finance-adjustments", key=idempotency_key, payload=payload
    )
    if claim.replay:
        return claim.replay
    row = await finance.record_finance_adjustment(
        db,
        body=body,
        business_event_key=f"finance-adjustment:{actor.id}:{idempotency_key}",
        actor_user_id=actor.id,
    )
    response = {"id": str(row.id), "state": row.state, "effective_at": row.effective_at}
    idempotency.complete(
        claim.record,
        response_status=201,
        response=response,
        result_type="journal_entry",
        result_id=row.id,
    )
    await db.commit()
    return response


@router.post("/admin/finance/periods/{period_id}/close")
async def close_period(
    period_id: UUID,
    body: PeriodCloseRequest,
    db: db_dependency,
    actor: FinanceAdjuster,
    idempotency_key: IdempotencyKey,
) -> dict:
    payload = body.model_dump(mode="json")
    claim = await _claim(
        db,
        actor_id=actor.id,
        route=f"finance-periods:{period_id}:close",
        key=idempotency_key,
        payload=payload,
    )
    if claim.replay:
        return claim.replay
    row = await finance.close_financial_period(
        db,
        period_id=period_id,
        expected_version=body.expected_version,
        source_revision=body.source_revision,
        actor_user_id=actor.id,
    )
    response = {
        "id": row.id,
        "state": row.state,
        "closed_at": row.closed_at,
        "version": row.version,
    }
    idempotency.complete(
        claim.record,
        response_status=200,
        response=response,
        result_type="financial_period",
        result_id=row.id,
    )
    await db.commit()
    return response


@router.get("/me/rewards", response_model=RewardResponse)
async def my_rewards(request: Request, db: db_dependency) -> dict:
    customer = await _customer_from_session(request, db)
    if customer is None:
        raise AppError(ErrorCode.AUTH_REQUIRED, "Registered customer access is required.", 401)
    return await rewards_risk.reward_payload(db, customer.id)


@router.get("/me/coupons", response_model=CouponListResponse)
async def my_coupons(request: Request, db: db_dependency) -> dict:
    customer = await _customer_from_session(request, db)
    if customer is None:
        raise AppError(ErrorCode.AUTH_REQUIRED, "Registered customer access is required.", 401)
    return await rewards_risk.coupon_payload(db, customer.id)


@router.get("/me/store-credit", response_model=StoreCreditResponse)
async def my_store_credit(request: Request, db: db_dependency) -> dict:
    customer = await _customer_from_session(request, db)
    if customer is None:
        raise AppError(ErrorCode.AUTH_REQUIRED, "Registered customer access is required.", 401)
    return await rewards_risk.store_credit_payload(db, customer.id)


@router.get("/admin/customers", response_model=CustomerPage)
async def admin_customers(
    db: db_dependency,
    actor: CustomerReader,
    cursor: UUID | None = None,
    limit: int = Query(default=25, ge=1, le=100),
) -> dict:
    permissions = await _actor_permissions(db, actor.id)
    query = select(Customer).order_by(Customer.id).limit(limit)
    if cursor:
        query = query.where(Customer.id > cursor)
    rows = list((await db.scalars(query)).all())
    return {
        "items": [
            await rewards_risk.customer_admin_payload(
                db, row, show_phone=Permission.PII_PHONE_READ.value in permissions
            )
            for row in rows
        ],
        "next_cursor": str(rows[-1].id) if len(rows) == limit else None,
    }


@router.get("/admin/customers/{customer_id}", response_model=CustomerAdminResponse)
async def admin_customer(customer_id: UUID, db: db_dependency, actor: CustomerReader) -> dict:
    row = await db.get(Customer, customer_id)
    if row is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Customer was not found.", 404)
    permissions = await _actor_permissions(db, actor.id)
    return await rewards_risk.customer_admin_payload(
        db, row, show_phone=Permission.PII_PHONE_READ.value in permissions
    )


async def _actor_permissions(db, user_id: UUID) -> set[str]:
    from app.models.identity import Permission as PermissionModel
    from app.models.identity import Role, RolePermission, UserRole

    return set(
        (
            await db.scalars(
                select(PermissionModel.key)
                .join(RolePermission, RolePermission.permission_id == PermissionModel.id)
                .join(Role, Role.id == RolePermission.role_id)
                .join(UserRole, UserRole.role_id == Role.id)
                .where(UserRole.user_id == user_id, UserRole.revoked_at.is_(None))
            )
        ).all()
    )


def _work_queue_payload(items: list[dict], *, next_action: str) -> dict:
    for item in items:
        item.setdefault("age_seconds", None)
        item.setdefault("owner", None)
        item.setdefault("next_action", next_action)
    return {"count": len(items), "items": items}


@router.post("/admin/risk-cases/{case_id}/decisions")
async def risk_decision(
    case_id: UUID, body: RiskDecisionRequest, db: db_dependency, actor: RiskReviewer
) -> dict:
    row = await rewards_risk.decide_risk_case(
        db, case_id=case_id, body=body, actor_user_id=actor.id
    )
    await db.commit()
    return {"id": row.id, "state": row.state, "decision": row.decision, "version": row.version}


@router.get("/admin/work-queues/{queue_type}")
async def day5_work_queue(
    queue_type: str,
    db: db_dependency,
    actor: user_dependency,
    limit: int = Query(default=50, ge=1, le=200),
) -> dict:
    required = {
        "refunds": Permission.FINANCE_READ,
        "refund-due": Permission.FINANCE_READ,
        "returns": Permission.RETURNS_READ,
        "inspections": Permission.RETURNS_READ,
        "settlements": Permission.FINANCE_READ,
        "discrepancies": Permission.FINANCE_READ,
        "operations": Permission.AUDIT_READ,
        "failed-integrations": Permission.AUDIT_READ,
        "reviews": Permission.RISK_READ,
        "stock-rechecks": Permission.ORDERS_READ,
        "shipment-failures": Permission.SHIPMENTS_RETRY,
        "overdue-delivery": Permission.ORDERS_READ,
        "rto-receipt": Permission.RETURNS_READ,
        "missing-costs": Permission.INVENTORY_READ,
    }.get(queue_type)
    if required is None:
        raise AppError(ErrorCode.VALIDATION_ERROR, "Unknown work queue type.", 422)
    if actor.account_type not in {
        "OWNER",
        "STAFF",
    } or required.value not in await _actor_permissions(db, actor.id):
        raise AppError(ErrorCode.PERMISSION_DENIED, "Work queue permission is required.", 403)
    if queue_type == "refunds":
        rows = list(
            (
                await db.scalars(
                    select(RefundObligation)
                    .where(
                        RefundObligation.state.in_(
                            ["APPROVAL_REQUIRED", "PROCESSING", "UNKNOWN_OUTCOME", "FAILED"]
                        )
                    )
                    .order_by(RefundObligation.due_at.nulls_last(), RefundObligation.id)
                    .limit(limit)
                )
            ).all()
        )
        return _work_queue_payload(
            [await finance.refund_payload(db, row) for row in rows], next_action="review_refund"
        )
    if queue_type == "returns":
        rows = list(
            (
                await db.scalars(
                    select(ReturnCase)
                    .where(ReturnCase.status.not_in(["RESOLVED", "REJECTED", "WITHDRAWN"]))
                    .order_by(ReturnCase.deadline.nulls_last(), ReturnCase.id)
                    .limit(limit)
                )
            ).all()
        )
        return _work_queue_payload(
            [await returns.return_payload(db, row) for row in rows], next_action="review_return"
        )
    if queue_type == "settlements":
        rows = list(
            (
                await db.scalars(
                    select(SettlementBatch)
                    .where(SettlementBatch.state.in_(["IMPORTED", "DISPUTED"]))
                    .order_by(SettlementBatch.id)
                    .limit(limit)
                )
            ).all()
        )
        return _work_queue_payload(
            [await finance.settlement_payload(db, row) for row in rows],
            next_action="reconcile_settlement",
        )
    if queue_type == "operations":
        rows = list(
            (
                await db.scalars(
                    select(HandlerExecution)
                    .where(HandlerExecution.state.in_(["FAILED", "DEAD_LETTER"]))
                    .order_by(HandlerExecution.next_attempt_at.nulls_last(), HandlerExecution.id)
                    .limit(limit)
                )
            ).all()
        )
        return _work_queue_payload(
            [{"id": str(row.id), "state": row.state, "error": row.error} for row in rows],
            next_action="retry_operation",
        )
    if queue_type == "reviews":
        rows = list(
            (
                await db.scalars(
                    select(RiskCase)
                    .where(RiskCase.state.in_(["OPEN", "UNDER_REVIEW"]))
                    .order_by(RiskCase.id)
                    .limit(limit)
                )
            ).all()
        )
        return _work_queue_payload(
            [{"id": str(row.id), "state": row.state, "reason": row.reason} for row in rows],
            next_action="review_risk",
        )
    if queue_type == "stock-rechecks":
        rows = list(
            (
                await db.scalars(
                    select(Order)
                    .where(Order.decision_state == "STOCK_RECHECK_REQUIRED")
                    .order_by(Order.placed_at, Order.id)
                    .limit(limit)
                )
            ).all()
        )
        return _work_queue_payload(
            [
                {"id": str(row.id), "order_number": row.order_number, "state": row.decision_state}
                for row in rows
            ],
            next_action="recheck_stock",
        )
    if queue_type == "shipment-failures":
        rows = list(
            (
                await db.scalars(
                    select(CourierOperation)
                    .where(CourierOperation.state.in_(["FAILED", "UNCERTAIN"]))
                    .order_by(CourierOperation.id)
                    .limit(limit)
                )
            ).all()
        )
        return _work_queue_payload(
            [
                {
                    "id": str(row.id),
                    "shipment_id": str(row.shipment_id),
                    "state": row.state,
                    "error": row.last_error,
                }
                for row in rows
            ],
            next_action="reconcile_shipment_operation",
        )
    if queue_type == "overdue-delivery":
        rows = list(
            (
                await db.scalars(
                    select(Shipment)
                    .where(
                        Shipment.handed_over_at.is_not(None),
                        Shipment.delivered_at.is_(None),
                        Shipment.physical_state.not_in(["RTO_RECEIVED", "LOST", "DAMAGED"]),
                    )
                    .order_by(Shipment.handed_over_at, Shipment.id)
                    .limit(limit)
                )
            ).all()
        )
        return _work_queue_payload(
            [
                {
                    "id": str(row.id),
                    "state": row.physical_state,
                    "handed_over_at": row.handed_over_at,
                }
                for row in rows
            ],
            next_action="review_tracking",
        )
    if queue_type == "rto-receipt":
        rows = list(
            (
                await db.scalars(
                    select(Shipment)
                    .where(Shipment.physical_state == "RTO_IN_TRANSIT")
                    .order_by(Shipment.last_tracking_at, Shipment.id)
                    .limit(limit)
                )
            ).all()
        )
        return _work_queue_payload(
            [{"id": str(row.id), "state": row.physical_state} for row in rows],
            next_action="record_rto_receipt",
        )
    if queue_type == "inspections":
        rows = list(
            (
                await db.scalars(
                    select(ReturnCase)
                    .where(ReturnCase.status.in_(["RECEIVED", "INSPECTED", "RESOLUTION_PENDING"]))
                    .order_by(ReturnCase.received_at, ReturnCase.id)
                    .limit(limit)
                )
            ).all()
        )
        return _work_queue_payload(
            [{"id": str(row.id), "status": row.status} for row in rows],
            next_action="inspect_return",
        )
    if queue_type == "refund-due":
        rows = list(
            (
                await db.scalars(
                    select(RefundObligation)
                    .where(RefundObligation.state.not_in(["SUCCEEDED", "CANCELLED"]))
                    .order_by(RefundObligation.due_at.nulls_last(), RefundObligation.id)
                    .limit(limit)
                )
            ).all()
        )
        return _work_queue_payload(
            [await finance.refund_payload(db, row) for row in rows], next_action="execute_refund"
        )
    if queue_type == "discrepancies":
        rows = list(
            (
                await db.scalars(
                    select(SettlementDiscrepancy)
                    .where(SettlementDiscrepancy.state == "OPEN")
                    .order_by(SettlementDiscrepancy.id)
                    .limit(limit)
                )
            ).all()
        )
        return _work_queue_payload(
            [{"id": str(row.id), "reason": row.reason, "state": row.state} for row in rows],
            next_action="resolve_discrepancy",
        )
    if queue_type == "missing-costs":
        rows = list(
            (
                await db.scalars(
                    select(StockBalance)
                    .where(StockBalance.valuation_state != "KNOWN")
                    .order_by(StockBalance.id)
                    .limit(limit)
                )
            ).all()
        )
        return _work_queue_payload(
            [
                {"id": str(row.id), "variant_id": str(row.variant_id), "state": row.valuation_state}
                for row in rows
            ],
            next_action="record_inventory_cost",
        )
    if queue_type == "failed-integrations":
        rows = list(
            (
                await db.scalars(
                    select(HandlerExecution)
                    .where(HandlerExecution.state.in_(["FAILED", "DEAD_LETTER"]))
                    .order_by(HandlerExecution.next_attempt_at.nulls_last(), HandlerExecution.id)
                    .limit(limit)
                )
            ).all()
        )
        return _work_queue_payload(
            [{"id": str(row.id), "state": row.state, "error": row.error} for row in rows],
            next_action="retry_integration",
        )
    raise AppError(ErrorCode.VALIDATION_ERROR, "Unknown work queue type.", 422)
