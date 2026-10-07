"""Checkout, order administration, shipment, tracking, and webhook routes."""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, status
from sqlalchemy import select

from app.common import utcnow
from app.config import settings
from app.dependencies import db_dependency, get_current_user, require
from app.errors import AppError, ErrorCode
from app.integrations.couriers import courier_adapter
from app.models.identity import Customer, GuestSession, User
from app.models.orders_shipping import (
    CourierAccount,
    CourierOperation,
    Order,
    OrderAccessGrant,
    OrderEvent,
    OrderLine,
    OrderNote,
    PackingItem,
    Shipment,
)
from app.permissions import Permission
from app.schemas.orders import (
    AmendmentRequest,
    CancellationRequest,
    CancellationResponse,
    CheckoutRequest,
    CheckoutResponse,
    OrderCommand,
    OrderDetail,
    OrderListResponse,
    PackingResponse,
    PackRequest,
    ShipmentCommand,
    ShipmentCreate,
    ShipmentResponse,
    TrackingAccessRequest,
    TrackingAccessResponse,
    TrackingResponse,
    WebhookResponse,
)
from app.security import hash_token, unseal_secret
from app.services import fulfillment, orders, provider_inbox, staff

router = APIRouter(tags=["orders and fulfillment"])

OrdersReader = Annotated[User, Depends(require(Permission.ORDERS_READ))]
OrdersConfirmer = Annotated[User, Depends(require(Permission.ORDERS_CONFIRM))]
OrdersHolder = Annotated[User, Depends(require(Permission.ORDERS_HOLD))]
OrdersPacker = Annotated[User, Depends(require(Permission.ORDERS_PACK))]
OrdersCanceller = Annotated[User, Depends(require(Permission.ORDERS_CANCEL))]
OrdersCorrector = Annotated[User, Depends(require(Permission.ORDERS_CORRECT))]
ShipmentCreator = Annotated[User, Depends(require(Permission.SHIPMENTS_CREATE))]
ShipmentRetrier = Annotated[User, Depends(require(Permission.SHIPMENTS_RETRY))]
IdempotencyKey = Annotated[
    str,
    Header(alias="Idempotency-Key", min_length=8, max_length=255),
]


async def _request_identity(
    request: Request, db
) -> tuple[Customer | None, User | None, UUID | None]:
    token = request.cookies.get(settings.session_cookie_name)
    if token:
        user = await get_current_user(request, db, token)
        customer = await db.scalar(
            select(Customer).where(
                Customer.registered_user_id == user.id,
                Customer.state.not_in(["ANONYMIZED", "DELETION_REQUESTED"]),
            )
        )
        if customer is None:
            raise AppError(ErrorCode.PERMISSION_DENIED, "Customer access is required.", 403)
        return customer, user, None
    guest_token = request.cookies.get(settings.guest_session_cookie_name)
    if guest_token:
        guest = await db.scalar(
            select(GuestSession).where(
                GuestSession.token_hash == hash_token(guest_token),
                GuestSession.revoked_at.is_(None),
                GuestSession.expires_at > utcnow(),
            )
        )
        if guest:
            return None, None, guest.id
    raise AppError(ErrorCode.AUTH_REQUIRED, "Customer or guest access is required.", 401)


def _summary(order: Order) -> dict:
    return {
        "id": order.id,
        "order_number": order.order_number,
        "placed_at": order.placed_at,
        "decision_state": order.decision_state,
        "fulfillment_state": order.fulfillment_projection,
        "collection_state": order.collection_state,
        "grand_total_minor": order.grand_total_minor,
        "currency": order.currency,
        "version": order.version,
    }


def _allowed_actions(order: Order, *, admin: bool) -> list[str]:
    if order.decision_state == "CANCELLED":
        return []
    if not admin:
        return ["request_cancellation"] if order.fulfillment_projection == "UNFULFILLED" else []
    actions = ["cancel"]
    if order.decision_state in {"PLACED", "PENDING_REVIEW", "STOCK_RECHECK_REQUIRED"}:
        actions.extend(["confirm", "hold"])
    if order.decision_state == "CONFIRMED":
        actions.extend(["pack", "amend", "create_shipment"])
    return actions


async def _detail(
    db,
    order: Order,
    *,
    admin: bool = False,
    show_phone: bool = False,
    show_cost: bool = False,
) -> dict:
    lines = list(
        (
            await db.scalars(
                select(OrderLine).where(OrderLine.order_id == order.id).order_by(OrderLine.id)
            )
        ).all()
    )
    events = list(
        (
            await db.scalars(
                select(OrderEvent)
                .where(OrderEvent.order_id == order.id)
                .order_by(OrderEvent.occurred_at, OrderEvent.id)
            )
        ).all()
    )
    shipments = list(
        (
            await db.scalars(
                select(Shipment).where(Shipment.order_id == order.id).order_by(Shipment.id)
            )
        ).all()
    )
    contact = dict(order.contact_snapshot)
    if admin and not show_phone and contact.get("phone"):
        phone = str(contact["phone"])
        contact["phone"] = f"***{phone[-4:]}"
    line_payload = []
    for line in lines:
        item = {
            "id": str(line.id),
            "variant_id": str(line.variant_id) if line.variant_id else None,
            "sku": line.sku_snapshot,
            "title": line.title_snapshot,
            "options": line.options_snapshot,
            "quantity": line.quantity,
            "unit_price_minor": line.unit_price_minor,
            "discount_minor": line.discount_allocation_minor,
            "tax_minor": line.tax_minor,
            "gross_minor": line.gross_amount_minor,
        }
        if admin and show_cost:
            item.update(
                estimated_cost_minor=line.estimated_cost_minor,
                cost_state=line.cost_state,
            )
        line_payload.append(item)
    payload = {
        **_summary(order),
        "lines": line_payload,
        "contact": contact,
        "address": order.address_snapshot,
        "delivery": order.delivery_snapshot,
        "events": [
            {"type": event.event_type, "occurred_at": event.occurred_at, "payload": event.payload}
            for event in events
        ],
        "shipments": [
            {
                "id": str(shipment.id),
                "booking_state": shipment.booking_state,
                "physical_state": shipment.physical_state,
                "tracking_code": shipment.provider_tracking_id,
                "last_refreshed_at": shipment.last_tracking_at,
            }
            for shipment in shipments
        ],
        "allowed_actions": _allowed_actions(order, admin=admin),
        "risk": order.risk_snapshot if admin else None,
        "internal_notes": None,
    }
    if admin:
        notes = list(
            (
                await db.scalars(
                    select(OrderNote)
                    .where(OrderNote.order_id == order.id, OrderNote.visibility == "INTERNAL")
                    .order_by(OrderNote.created_at, OrderNote.id)
                )
            ).all()
        )
        payload["internal_notes"] = [
            {"id": str(note.id), "body": note.body, "created_at": note.created_at}
            for note in notes
        ]
    return payload


async def _customer_for_user(db, user: User) -> Customer:
    customer = await db.scalar(
        select(Customer).where(
            Customer.registered_user_id == user.id,
            Customer.state.not_in(["ANONYMIZED", "DELETION_REQUESTED"]),
        )
    )
    if customer is None:
        raise AppError(ErrorCode.PERMISSION_DENIED, "Customer access is required.", 403)
    return customer


@router.post("/checkouts", response_model=CheckoutResponse, status_code=status.HTTP_201_CREATED)
async def checkout(
    body: CheckoutRequest,
    request: Request,
    db: db_dependency,
    idempotency_key: IdempotencyKey,
) -> dict:
    customer, user, guest_id = await _request_identity(request, db)
    response = await orders.submit_checkout(
        db,
        body=body,
        idempotency_key=idempotency_key,
        customer_id=customer.id if customer else None,
        user_id=user.id if user else None,
        guest_session_id=guest_id,
    )
    await db.commit()
    return response


@router.get("/me/orders", response_model=OrderListResponse)
async def my_orders(
    request: Request,
    db: db_dependency,
    cursor: UUID | None = None,
    limit: int = Query(default=25, ge=1, le=100),
) -> dict:
    customer, _, _ = await _request_identity(request, db)
    if customer is None:
        raise AppError(ErrorCode.AUTH_REQUIRED, "Registered customer access is required.", 401)
    query = select(Order).where(Order.customer_id == customer.id).order_by(Order.id).limit(limit)
    if cursor:
        query = query.where(Order.id > cursor)
    rows = list((await db.scalars(query)).all())
    return {
        "items": [_summary(row) for row in rows],
        "next_cursor": str(rows[-1].id) if len(rows) == limit else None,
    }


@router.get("/me/orders/{order_id}", response_model=OrderDetail)
async def my_order(order_id: UUID, request: Request, db: db_dependency) -> dict:
    customer, _, _ = await _request_identity(request, db)
    order = await db.get(Order, order_id)
    if customer is None or order is None or order.customer_id != customer.id:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Order was not found.", 404)
    return await _detail(db, order)


@router.post(
    "/orders/{order_id}/cancel-requests",
    response_model=CancellationResponse,
    status_code=status.HTTP_201_CREATED,
)
async def cancel_request(
    order_id: UUID,
    body: CancellationRequest,
    request: Request,
    db: db_dependency,
    order_access_token: Annotated[str | None, Header(alias="X-Order-Access-Token")] = None,
) -> dict:
    user = None
    grant = None
    token = request.cookies.get(settings.session_cookie_name)
    if token:
        user = await get_current_user(request, db, token)
        customer = await _customer_for_user(db, user)
        order = await db.get(Order, order_id)
        if order is None or order.customer_id != customer.id:
            raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Order was not found.", 404)
    elif order_access_token:
        grant = await orders.order_access_grant(
            db,
            order_id=order_id,
            raw_token=order_access_token,
            required_scope="order.cancel",
        )
    else:
        raise AppError(ErrorCode.AUTH_REQUIRED, "Order access is required.", 401)
    row = await orders.request_cancellation(
        db,
        order_id=order_id,
        expected_version=body.expected_version,
        requested_lines=[item.model_dump(mode="json") for item in body.lines],
        reason=body.reason,
        requester_user_id=user.id if user else None,
        grant=grant,
    )
    await db.commit()
    return {
        "id": row.id,
        "order_id": row.order_id,
        "state": row.state,
        "requested_lines": row.requested_lines,
        "version": row.version,
    }


@router.post(
    "/tracking/access",
    response_model=TrackingAccessResponse,
    status_code=status.HTTP_201_CREATED,
)
async def tracking_access(
    body: TrackingAccessRequest, request: Request, db: db_dependency
) -> dict:
    customer_id = None
    if body.order_id:
        token = request.cookies.get(settings.session_cookie_name)
        if not token:
            raise AppError(ErrorCode.AUTH_REQUIRED, "Authentication is required.", 401)
        user = await get_current_user(request, db, token)
        customer_id = (await _customer_for_user(db, user)).id
        order_id = body.order_id
    else:
        grant = await db.scalar(
            select(OrderAccessGrant).where(
                OrderAccessGrant.token_hash == hash_token(body.order_access_token)
            )
        )
        if grant is None:
            raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Order was not found.", 404)
        order_id = grant.order_id
    access = await orders.create_tracking_access(
        db,
        order_id=order_id,
        customer_id=customer_id,
        access_token=body.order_access_token,
    )
    await db.commit()
    return {"access_id": access.id, "expires_at": access.expires_at}


@router.get("/tracking/{access_id}", response_model=TrackingResponse)
async def tracking(access_id: UUID, db: db_dependency) -> dict:
    return await orders.tracking_payload(db, access_id)


@router.get("/admin/orders", response_model=OrderListResponse)
async def admin_orders(
    db: db_dependency,
    actor: OrdersReader,
    cursor: UUID | None = None,
    limit: int = Query(default=25, ge=1, le=100),
    decision_state: str | None = None,
    fulfillment_state: str | None = None,
) -> dict:
    del actor
    query = select(Order).order_by(Order.id).limit(limit)
    if cursor:
        query = query.where(Order.id > cursor)
    if decision_state:
        query = query.where(Order.decision_state == decision_state)
    if fulfillment_state:
        query = query.where(Order.fulfillment_projection == fulfillment_state)
    rows = list((await db.scalars(query)).all())
    return {
        "items": [_summary(row) for row in rows],
        "next_cursor": str(rows[-1].id) if len(rows) == limit else None,
    }


@router.get("/admin/orders/{order_id}", response_model=OrderDetail)
async def admin_order(order_id: UUID, db: db_dependency, actor: OrdersReader) -> dict:
    order = await db.get(Order, order_id)
    if order is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Order was not found.", 404)
    permissions = await staff.permission_keys_for_user(db, actor.id)
    return await _detail(
        db,
        order,
        admin=True,
        show_phone=Permission.PII_PHONE_READ.value in permissions,
        show_cost=bool(
            {Permission.FINANCE_READ.value, Permission.COSTS_WRITE.value} & permissions
        ),
    )


async def _transition(
    order_id: UUID, body: OrderCommand, db, actor: User, command: str
) -> dict:
    order = await orders.transition_order(
        db,
        order_id=order_id,
        expected_version=body.expected_version,
        command=command,
        reason=body.reason,
        actor_user_id=actor.id,
    )
    await db.commit()
    return await _detail(db, order, admin=True)


@router.post("/admin/orders/{order_id}/confirm", response_model=OrderDetail)
async def confirm_order(
    order_id: UUID, body: OrderCommand, db: db_dependency, actor: OrdersConfirmer
) -> dict:
    return await _transition(order_id, body, db, actor, "confirm")


@router.post("/admin/orders/{order_id}/hold", response_model=OrderDetail)
async def hold_order(
    order_id: UUID, body: OrderCommand, db: db_dependency, actor: OrdersHolder
) -> dict:
    return await _transition(order_id, body, db, actor, "hold")


@router.post("/admin/orders/{order_id}/release", response_model=OrderDetail)
async def release_order(
    order_id: UUID, body: OrderCommand, db: db_dependency, actor: OrdersConfirmer
) -> dict:
    return await _transition(order_id, body, db, actor, "release")


@router.post("/admin/orders/{order_id}/pack", response_model=PackingResponse)
async def pack_order(
    order_id: UUID, body: PackRequest, db: db_dependency, actor: OrdersPacker
) -> dict:
    record = await orders.pack_order(
        db,
        order_id=order_id,
        expected_version=body.expected_version,
        location_id=body.location_id,
        lines=[item.model_dump() for item in body.lines],
        actor_user_id=actor.id,
        evidence_ref=body.evidence_ref,
    )
    await db.commit()
    packed = list(
        (
            await db.scalars(
                select(PackingItem).where(PackingItem.packing_record_id == record.id)
            )
        ).all()
    )
    order = await db.get(Order, order_id)
    return {
        "id": record.id,
        "order_id": record.order_id,
        "state": record.state,
        "packed_at": record.packed_at,
        "lines": [
            {"order_line_id": str(item.order_line_id), "quantity": item.quantity}
            for item in packed
        ],
        "order_version": order.version,
    }


@router.post("/admin/orders/{order_id}/cancel", response_model=CancellationResponse)
async def admin_cancel_order(
    order_id: UUID, body: CancellationRequest, db: db_dependency, actor: OrdersCanceller
) -> dict:
    row = await orders.request_cancellation(
        db,
        order_id=order_id,
        expected_version=body.expected_version,
        requested_lines=[item.model_dump(mode="json") for item in body.lines],
        reason=body.reason,
        requester_user_id=None,
        grant=None,
        actor_user_id=actor.id,
    )
    await db.commit()
    return {
        "id": row.id,
        "order_id": row.order_id,
        "state": row.state,
        "requested_lines": row.requested_lines,
        "version": row.version,
    }


@router.post("/admin/orders/{order_id}/amendments", response_model=OrderDetail)
async def amend_order(
    order_id: UUID, body: AmendmentRequest, db: db_dependency, actor: OrdersCorrector
) -> dict:
    order = await orders.amend_order(
        db, order_id=order_id, body=body, actor_user_id=actor.id
    )
    await db.commit()
    return await _detail(db, order, admin=True)


@router.post(
    "/admin/orders/{order_id}/shipments",
    response_model=ShipmentResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def create_shipment(
    order_id: UUID, body: ShipmentCreate, db: db_dependency, actor: ShipmentCreator
) -> dict:
    shipment, operation = await fulfillment.create_shipment(
        db,
        order_id=order_id,
        expected_version=body.expected_version,
        courier_account_id=body.courier_account_id,
        delivery_method=body.delivery_method,
        location_id=body.location_id,
        lines=[item.model_dump() for item in body.lines],
        weight_grams=body.weight_grams,
        dimensions=body.dimensions,
        cod_amount_minor=body.cod_amount_minor,
        actor_user_id=actor.id,
    )
    await db.commit()
    if operation.state == "PENDING":
        shipment, operation = await fulfillment.process_booking(
            db, operation_id=operation.id
        )
        await db.commit()
    return fulfillment.shipment_response(shipment, operation)


@router.post("/admin/shipments/{shipment_id}/handover", response_model=ShipmentResponse)
async def handover_shipment(
    shipment_id: UUID,
    body: ShipmentCommand,
    db: db_dependency,
    actor: ShipmentCreator,
) -> dict:
    shipment = await fulfillment.handover_shipment(
        db,
        shipment_id=shipment_id,
        expected_version=body.expected_version,
        evidence_ref=body.evidence_ref,
        actor_user_id=actor.id,
    )
    operation = await db.scalar(
        select(CourierOperation)
        .where(CourierOperation.shipment_id == shipment.id)
        .order_by(CourierOperation.created_at.desc())
    )
    await db.commit()
    return fulfillment.shipment_response(shipment, operation)


@router.post("/admin/shipments/{shipment_id}/cancel", response_model=ShipmentResponse)
async def cancel_shipment(
    shipment_id: UUID,
    body: ShipmentCommand,
    db: db_dependency,
    actor: ShipmentCreator,
) -> dict:
    shipment, operation = await fulfillment.cancel_shipment(
        db,
        shipment_id=shipment_id,
        expected_version=body.expected_version,
        evidence_ref=body.evidence_ref,
        reason=body.reason,
        actor_user_id=actor.id,
    )
    await db.commit()
    if operation.state == "PENDING":
        shipment, operation = await fulfillment.process_cancellation(
            db, operation_id=operation.id
        )
        await db.commit()
    return fulfillment.shipment_response(shipment, operation)


@router.post(
    "/admin/shipments/{shipment_id}/reconcile-operation",
    response_model=ShipmentResponse,
)
async def reconcile_shipment(
    shipment_id: UUID,
    body: ShipmentCommand,
    db: db_dependency,
    actor: ShipmentRetrier,
) -> dict:
    del actor
    shipment, operation = await fulfillment.reconcile_operation(
        db, shipment_id=shipment_id, expected_version=body.expected_version
    )
    await db.commit()
    return fulfillment.shipment_response(shipment, operation)


@router.post(
    "/integrations/{provider}/{account_id}/webhooks",
    response_model=WebhookResponse,
)
async def courier_webhook(
    provider: str,
    account_id: UUID,
    request: Request,
    db: db_dependency,
    signature: Annotated[str, Header(alias="X-Courier-Signature")],
    callback_identity: Annotated[
        str | None, Header(alias="X-Courier-Identity")
    ] = None,
) -> dict:
    account = await db.get(CourierAccount, account_id)
    if account is None or account.adapter_type != provider or not account.enabled:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Courier account was not found.", 404)
    raw = await request.body()
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise AppError(ErrorCode.VALIDATION_ERROR, "Webhook payload is invalid.", 422) from exc
    event_key = str(parsed.get("event_id") or hashlib.sha256(raw).hexdigest())
    credentials = {}
    if account.encrypted_credentials:
        credentials = json.loads(
            unseal_secret(
                settings.session_secret.get_secret_value(), account.encrypted_credentials
            )
        )
    secret = str(credentials.get("webhook_secret") or "")
    inbox, created = await provider_inbox.ingest_provider_event(
        db,
        provider=provider,
        account_ref=str(account.id),
        external_event_key=event_key,
        payload=parsed,
        raw_body=raw,
        supplied_signature=(
            signature
            if account.callback_identity is None
            or hmac.compare_digest(account.callback_identity, callback_identity or "")
            else "identity-mismatch"
        ),
        signing_secret=secret,
    )
    if inbox.authentication_state != "AUTHENTICATED":
        await db.commit()
        raise AppError(ErrorCode.PERMISSION_DENIED, "Webhook authentication failed.", 401)
    if not created:
        return {"event_id": inbox.id, "accepted": True, "duplicate": True}
    adapter = courier_adapter(account.adapter_type)
    try:
        result = await adapter.parse_webhook(raw, dict(request.headers))
    except (AppError, KeyError, TypeError, ValueError) as exc:
        inbox.processing_state = "FAILED"
        await db.commit()
        raise AppError(
            ErrorCode.VALIDATION_ERROR, "Webhook payload could not be processed.", 422
        ) from exc
    await fulfillment.apply_tracking_result(
        db,
        account=account,
        result=result,
        event_key=event_key,
        raw_ref=inbox.raw_ref,
    )
    inbox.processing_state = "SUCCEEDED"
    await db.commit()
    return {"event_id": inbox.id, "accepted": True, "duplicate": False}
