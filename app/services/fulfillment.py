"""Shipment booking, handover, cancellation, and tracking projection updates."""

from __future__ import annotations

import hashlib
import json
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common import utcnow
from app.errors import AppError, ErrorCode
from app.events import EventEnvelope, enqueue_event, record_audit_event
from app.integrations.couriers import CourierAdapter, CourierResult, courier_adapter
from app.models.catalog_inventory import InventoryMovement, OrderAllocation, StockBalance
from app.models.orders_shipping import (
    CourierAccount,
    CourierOperation,
    Order,
    OrderCancellationRequest,
    OrderLine,
    PackingItem,
    PackingRecord,
    Shipment,
    ShipmentEvent,
    ShipmentItem,
)
from app.models.returns import CourierClaim
from app.services import engagement, rewards_risk

TRACKING_STATES = {
    "READY",
    "HANDED_OVER",
    "IN_TRANSIT",
    "OUT_FOR_DELIVERY",
    "AVAILABLE_AT_STOPDESK",
    "DELIVERED",
    "REFUSED",
    "DELIVERY_FAILED",
    "RTO_IN_TRANSIT",
    "RTO_RECEIVED",
    "LOST",
    "DAMAGED",
}
STATE_RANK = {
    "READY": 0,
    "HANDED_OVER": 1,
    "IN_TRANSIT": 2,
    "OUT_FOR_DELIVERY": 3,
    "AVAILABLE_AT_STOPDESK": 3,
    "DELIVERED": 5,
    "REFUSED": 4,
    "DELIVERY_FAILED": 4,
    "RTO_IN_TRANSIT": 5,
    "RTO_RECEIVED": 6,
    "LOST": 5,
    "DAMAGED": 5,
}


def shipment_response(shipment: Shipment, operation: CourierOperation) -> dict:
    return {
        "shipment_id": shipment.id,
        "operation_id": operation.id,
        "external_ref": shipment.external_ref,
        "booking_state": shipment.booking_state,
        "physical_state": shipment.physical_state,
        "operation_state": operation.state,
        "version": shipment.version,
    }


async def create_shipment(
    db: AsyncSession,
    *,
    order_id: UUID,
    expected_version: int,
    courier_account_id: UUID,
    delivery_method: str,
    location_id: UUID,
    lines: list[dict],
    weight_grams: int,
    dimensions: dict | None,
    cod_amount_minor: int,
    actor_user_id: UUID,
) -> tuple[Shipment, CourierOperation]:
    """Persist a stable shipment intent; remote submission happens after commit."""
    order = await db.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if order is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Order was not found.", 404)
    if order.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The order has changed.",
            409,
            current_version=order.version,
        )
    if order.decision_state != "CONFIRMED" or order.cancelled_at is not None:
        raise AppError("ORDER_STATE_CONFLICT", "Only confirmed orders can ship.", 409)
    account = await db.get(CourierAccount, courier_account_id)
    if account is None or not account.enabled or account.verified_at is None:
        raise AppError(ErrorCode.SETTINGS_INCOMPLETE, "Courier account is unavailable.", 409)
    adapter = courier_adapter(account.adapter_type)
    if not adapter.capabilities().create and account.adapter_type != "manual":
        raise AppError(ErrorCode.DEPENDENCY_UNAVAILABLE, "Courier booking is unavailable.", 503)
    if len({item["order_line_id"] for item in lines}) != len(lines):
        raise AppError(ErrorCode.VALIDATION_ERROR, "Shipment lines must be unique.", 422)

    order_lines = {
        line.id: line
        for line in (
            await db.scalars(select(OrderLine).where(OrderLine.order_id == order.id))
        ).all()
    }
    shipped_rows = (
        await db.execute(
            select(ShipmentItem.order_line_id, func.sum(ShipmentItem.quantity))
            .join(Shipment, Shipment.id == ShipmentItem.shipment_id)
            .where(
                Shipment.order_id == order.id,
                Shipment.booking_state != "CANCELLED",
            )
            .group_by(ShipmentItem.order_line_id)
        )
    ).all()
    shipped = {line_id: int(quantity) for line_id, quantity in shipped_rows}
    packed_rows = (
        await db.execute(
            select(PackingItem.order_line_id, func.sum(PackingItem.quantity))
            .join(PackingRecord, PackingRecord.id == PackingItem.packing_record_id)
            .where(
                PackingRecord.order_id == order.id,
                PackingRecord.location_id == location_id,
                PackingRecord.state == "ACTIVE",
            )
            .group_by(PackingItem.order_line_id)
        )
    ).all()
    packed = {line_id: int(quantity) for line_id, quantity in packed_rows}
    for item in lines:
        line = order_lines.get(item["order_line_id"])
        already = shipped.get(item["order_line_id"], 0)
        if (
            line is None
            or already + item["quantity"] > line.quantity
            or already + item["quantity"] > packed.get(item["order_line_id"], 0)
        ):
            raise AppError("ORDER_STATE_CONFLICT", "Shipment exceeds packed quantity.", 409)

    existing_cod = await db.scalar(
        select(func.coalesce(func.sum(Shipment.cod_request_minor), 0)).where(
            Shipment.order_id == order.id,
            Shipment.booking_state != "CANCELLED",
        )
    )
    if int(existing_cod or 0) + cod_amount_minor > order.grand_total_minor:
        raise AppError("COD_AMOUNT_INVALID", "Shipment COD exceeds the order obligation.", 409)

    external_ref = f"SHP-{uuid4().hex.upper()}"
    request_snapshot = {
        "order_id": str(order.id),
        "location_id": str(location_id),
        "delivery_method": delivery_method,
        "weight_grams": weight_grams,
        "dimensions": dimensions,
        "cod_amount_minor": cod_amount_minor,
        "lines": [
            {"order_line_id": str(item["order_line_id"]), "quantity": item["quantity"]}
            for item in lines
        ],
        "destination": order.address_snapshot,
        "contact": order.contact_snapshot,
        "external_ref": external_ref,
    }
    manual = account.adapter_type == "manual"
    shipment = Shipment(
        order_id=order.id,
        direction="OUTBOUND",
        purpose="ORDER_FULFILLMENT",
        courier_account_id=account.id,
        external_ref=external_ref,
        booking_state="NOT_REQUESTED" if manual else "QUEUED",
        physical_state="READY",
        cod_request_minor=cod_amount_minor,
        currency=order.currency,
        delivery_method=delivery_method,
        request_snapshot=request_snapshot,
    )
    db.add(shipment)
    await db.flush()
    for item in lines:
        db.add(
            ShipmentItem(
                shipment_id=shipment.id,
                order_line_id=item["order_line_id"],
                quantity=item["quantity"],
            )
        )
    operation = CourierOperation(
        operation_type="CREATE_SHIPMENT",
        courier_account_id=account.id,
        shipment_id=shipment.id,
        local_ref=external_ref,
        business_key=f"shipment:{shipment.id}:create",
        payload_hash=hashlib.sha256(
            json.dumps(request_snapshot, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
        state="SUCCEEDED" if manual else "PENDING",
        attempts=0,
        request_snapshot=request_snapshot,
        evidence_ref="manual-intent" if manual else None,
    )
    db.add(operation)
    order.updated_at = utcnow()
    enqueue_event(
        db,
        EventEnvelope(
            event_type="shipment.booking_requested",
            aggregate_type="shipment",
            aggregate_id=shipment.id,
            aggregate_version=shipment.version,
            payload={"operation_id": str(operation.id), "external_ref": external_ref},
        ),
    )
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor_user_id,
        action="shipment.create",
        object_type="shipment",
        object_id=shipment.id,
    )
    await db.flush()
    return shipment, operation


async def process_booking(
    db: AsyncSession,
    *,
    operation_id: UUID,
    adapter_override: CourierAdapter | None = None,
) -> tuple[Shipment, CourierOperation]:
    operation = await db.scalar(
        select(CourierOperation).where(CourierOperation.id == operation_id).with_for_update()
    )
    if operation is None or operation.shipment_id is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Courier operation was not found.", 404)
    shipment = await db.scalar(
        select(Shipment).where(Shipment.id == operation.shipment_id).with_for_update()
    )
    if operation.state == "SUCCEEDED":
        return shipment, operation
    account = await db.get(CourierAccount, operation.courier_account_id)
    adapter = adapter_override or courier_adapter(account.adapter_type)
    operation.state = "SUBMITTING"
    operation.attempts += 1
    shipment.booking_state = "SUBMITTING"
    await db.flush()
    try:
        result = await adapter.create_shipment(
            operation.request_snapshot or {}, operation.business_key
        )
    except TimeoutError as exc:
        operation.state = "UNCERTAIN"
        operation.last_error = str(exc) or "provider timeout"
        shipment.booking_state = "UNCERTAIN"
    except AppError as exc:
        operation.state = "FAILED"
        operation.last_error = exc.message
        shipment.booking_state = "FAILED"
    else:
        _booking_succeeded(shipment, operation, result)
    await db.flush()
    return shipment, operation


def _booking_succeeded(
    shipment: Shipment, operation: CourierOperation, result: CourierResult
) -> None:
    operation.state = "SUCCEEDED"
    operation.provider_key = result.external_ref
    operation.response_ref = hashlib.sha256(
        json.dumps(result.raw_evidence, sort_keys=True, default=str).encode()
    ).hexdigest()
    operation.last_error = None
    shipment.booking_state = "BOOKED"
    shipment.provider_tracking_id = str(
        result.raw_evidence.get("tracking_id") or result.external_ref
    )
    shipment.booked_at = result.occurred_at
    shipment.last_tracking_at = result.occurred_at


async def reconcile_operation(
    db: AsyncSession,
    *,
    shipment_id: UUID,
    expected_version: int,
) -> tuple[Shipment, CourierOperation]:
    shipment = await db.scalar(select(Shipment).where(Shipment.id == shipment_id).with_for_update())
    if shipment is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Shipment was not found.", 404)
    if shipment.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The shipment has changed.",
            409,
            current_version=shipment.version,
        )
    operation = await db.scalar(
        select(CourierOperation)
        .where(
            CourierOperation.shipment_id == shipment.id,
            CourierOperation.operation_type == "CREATE_SHIPMENT",
        )
        .with_for_update()
    )
    if operation is None or operation.state != "UNCERTAIN":
        raise AppError("OPERATION_STATE_CONFLICT", "No uncertain booking exists.", 409)
    account = await db.get(CourierAccount, shipment.courier_account_id)
    adapter = courier_adapter(account.adapter_type)
    if not adapter.capabilities().lookup:
        raise AppError(ErrorCode.DEPENDENCY_UNAVAILABLE, "Courier lookup is unavailable.", 503)
    result = await adapter.find_shipment(shipment.external_ref)
    operation.attempts += 1
    if result is None:
        operation.state = "FAILED"
        operation.last_error = "Original reference was not found by provider lookup."
        shipment.booking_state = "FAILED"
    else:
        _booking_succeeded(shipment, operation, result)
    await db.flush()
    return shipment, operation


async def handover_shipment(
    db: AsyncSession,
    *,
    shipment_id: UUID,
    expected_version: int,
    evidence_ref: str | None,
    actor_user_id: UUID,
) -> Shipment:
    shipment = await db.scalar(select(Shipment).where(Shipment.id == shipment_id).with_for_update())
    if shipment is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Shipment was not found.", 404)
    if shipment.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The shipment has changed.",
            409,
            current_version=shipment.version,
        )
    if shipment.physical_state != "READY":
        raise AppError("SHIPMENT_STATE_CONFLICT", "Shipment is not ready for handover.", 409)
    order = await db.get(Order, shipment.order_id, with_for_update=True)
    cancellation_count = await db.scalar(
        select(func.count(OrderCancellationRequest.id)).where(
            OrderCancellationRequest.order_id == shipment.order_id,
            OrderCancellationRequest.state.in_(["PENDING", "COMPLETED", "EXCEPTION"]),
        )
    )
    if order.decision_state == "CANCELLED" or int(cancellation_count or 0):
        raise AppError(
            "SHIPMENT_STATE_CONFLICT",
            "Cancellation must be resolved before shipment handover.",
            409,
        )
    account = await db.get(CourierAccount, shipment.courier_account_id)
    if shipment.booking_state != "BOOKED" and not (
        account.adapter_type == "manual" and evidence_ref
    ):
        raise AppError(
            "HANDOVER_EVIDENCE_REQUIRED",
            "A booked parcel or manual dispatch evidence is required.",
            409,
        )
    location_id = UUID((shipment.request_snapshot or {})["location_id"])
    items = list(
        (
            await db.scalars(select(ShipmentItem).where(ShipmentItem.shipment_id == shipment.id))
        ).all()
    )
    for item in sorted(items, key=lambda row: str(row.order_line_id)):
        allocation = await db.scalar(
            select(OrderAllocation)
            .where(
                OrderAllocation.order_line_id == item.order_line_id,
                OrderAllocation.location_id == location_id,
                OrderAllocation.state == "ACTIVE",
                OrderAllocation.quantity >= item.quantity,
            )
            .with_for_update()
        )
        if allocation is None:
            raise AppError("STOCK_RECHECK_REQUIRED", "Shipment stock is not allocated.", 409)
        balance = await db.scalar(
            select(StockBalance)
            .where(
                StockBalance.variant_id == allocation.variant_id,
                StockBalance.location_id == location_id,
            )
            .with_for_update()
        )
        if (
            balance is None
            or balance.order_allocated < item.quantity
            or balance.sellable_on_hand < item.quantity
        ):
            raise RuntimeError("allocation balance invariant violated")
        balance.order_allocated -= item.quantity
        balance.sellable_on_hand -= item.quantity
        balance.in_transit += item.quantity
        if allocation.quantity == item.quantity:
            allocation.state = "DISPATCHED"
        else:
            allocation.quantity -= item.quantity
            db.add(
                OrderAllocation(
                    order_line_id=allocation.order_line_id,
                    variant_id=allocation.variant_id,
                    location_id=allocation.location_id,
                    quantity=item.quantity,
                    state="DISPATCHED",
                )
            )
        db.add(
            InventoryMovement(
                occurred_at=utcnow(),
                variant_id=allocation.variant_id,
                from_location_id=location_id,
                to_location_id=None,
                from_bucket="SELLABLE_ALLOCATED",
                to_bucket="IN_TRANSIT",
                quantity=item.quantity,
                cost_minor=item.issue_cost_minor,
                currency=shipment.currency,
                source_type="SHIPMENT_HANDOVER",
                source_id=shipment.id,
                actor_user_id=actor_user_id,
                reason=evidence_ref,
                business_key=f"shipment:{shipment.id}:handover:line:{item.order_line_id}",
            )
        )
    shipment.physical_state = "HANDED_OVER"
    shipment.handed_over_at = utcnow()
    shipment.last_tracking_at = shipment.handed_over_at
    total_lines = await db.scalar(
        select(func.coalesce(func.sum(OrderLine.quantity), 0)).where(OrderLine.order_id == order.id)
    )
    dispatched = await db.scalar(
        select(func.coalesce(func.sum(OrderAllocation.quantity), 0))
        .join(OrderLine, OrderLine.id == OrderAllocation.order_line_id)
        .where(
            OrderLine.order_id == order.id,
            OrderAllocation.state == "DISPATCHED",
        )
    )
    order.fulfillment_projection = (
        "SHIPPED" if int(dispatched or 0) == int(total_lines or 0) else "PARTIALLY_SHIPPED"
    )
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor_user_id,
        action="shipment.handover",
        object_type="shipment",
        object_id=shipment.id,
        after_diff={"physical_state": "HANDED_OVER"},
        reason=evidence_ref,
    )
    enqueue_event(
        db,
        EventEnvelope(
            event_type="shipment.handed_over",
            aggregate_type="shipment",
            aggregate_id=shipment.id,
            aggregate_version=shipment.version,
            payload={"order_id": str(order.id)},
        ),
    )
    await db.flush()
    return shipment


async def cancel_shipment(
    db: AsyncSession,
    *,
    shipment_id: UUID,
    expected_version: int,
    evidence_ref: str | None,
    reason: str | None,
    actor_user_id: UUID,
) -> tuple[Shipment, CourierOperation]:
    shipment = await db.scalar(select(Shipment).where(Shipment.id == shipment_id).with_for_update())
    if shipment is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Shipment was not found.", 404)
    if shipment.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The shipment has changed.",
            409,
            current_version=shipment.version,
        )
    if shipment.physical_state != "READY" or shipment.booking_state == "CANCELLED":
        raise AppError("SHIPMENT_STATE_CONFLICT", "Shipment cannot be cancelled.", 409)
    account = await db.get(CourierAccount, shipment.courier_account_id)
    manual = account.adapter_type == "manual"
    if manual and not evidence_ref:
        raise AppError(
            "CANCELLATION_EVIDENCE_REQUIRED",
            "Manual shipment cancellation requires evidence.",
            409,
        )
    shipment.booking_state = "CANCELLED" if manual else "CANCEL_REQUESTED"
    operation = CourierOperation(
        operation_type="CANCEL_SHIPMENT",
        courier_account_id=account.id,
        shipment_id=shipment.id,
        local_ref=shipment.external_ref,
        business_key=f"shipment:{shipment.id}:cancel",
        state="SUCCEEDED" if manual else "PENDING",
        attempts=0,
        evidence_ref=evidence_ref,
        request_snapshot={"external_ref": shipment.external_ref, "reason": reason},
    )
    db.add(operation)
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor_user_id,
        action="shipment.cancel",
        object_type="shipment",
        object_id=shipment.id,
        reason=reason,
    )
    await db.flush()
    return shipment, operation


async def process_cancellation(
    db: AsyncSession, *, operation_id: UUID
) -> tuple[Shipment, CourierOperation]:
    operation = await db.scalar(
        select(CourierOperation).where(CourierOperation.id == operation_id).with_for_update()
    )
    shipment = await db.scalar(
        select(Shipment).where(Shipment.id == operation.shipment_id).with_for_update()
    )
    if operation.state == "SUCCEEDED":
        return shipment, operation
    account = await db.get(CourierAccount, operation.courier_account_id)
    adapter = courier_adapter(account.adapter_type)
    operation.state = "SUBMITTING"
    operation.attempts += 1
    try:
        result = await adapter.cancel_shipment(shipment.external_ref)
    except TimeoutError as exc:
        operation.state = "UNCERTAIN"
        operation.last_error = str(exc) or "provider timeout"
    except AppError as exc:
        operation.state = "FAILED"
        operation.last_error = exc.message
    else:
        operation.state = "SUCCEEDED"
        operation.provider_key = result.external_ref
        shipment.booking_state = "CANCELLED"
    await db.flush()
    return shipment, operation


async def apply_tracking_result(
    db: AsyncSession,
    *,
    account: CourierAccount,
    result: CourierResult,
    event_key: str,
    raw_ref: str | None,
) -> ShipmentEvent:
    existing_event = await db.scalar(
        select(ShipmentEvent).where(
            ShipmentEvent.courier_account_id == account.id,
            ShipmentEvent.provider_event_key == event_key,
        )
    )
    if existing_event is not None:
        return existing_event
    shipment = await db.scalar(
        select(Shipment)
        .where(
            Shipment.courier_account_id == account.id,
            Shipment.external_ref == result.external_ref,
        )
        .with_for_update()
    )
    if shipment is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Shipment was not found.", 404)
    normalized = result.state if result.state in TRACKING_STATES else None
    event = ShipmentEvent(
        occurred_at=result.occurred_at,
        shipment_id=shipment.id,
        courier_account_id=account.id,
        provider_event_key=event_key,
        raw_ref=raw_ref,
        normalized_status=normalized,
        mapping_version=account.adapter_version,
        received_at=utcnow(),
        processing_state="SUCCEEDED" if normalized else "MAPPING_REVIEW",
    )
    db.add(event)
    if normalized:
        current_rank = STATE_RANK.get(shipment.physical_state, 0)
        incoming_rank = STATE_RANK[normalized]
        if incoming_rank >= current_rank and (
            shipment.last_tracking_at is None or result.occurred_at >= shipment.last_tracking_at
        ):
            shipment.physical_state = normalized
        if shipment.last_tracking_at is None or result.occurred_at > shipment.last_tracking_at:
            shipment.last_tracking_at = result.occurred_at
        if normalized in {"DELIVERED", "REFUSED", "RTO_RECEIVED", "LOST", "DAMAGED"}:
            await _apply_terminal_outcome(
                db,
                shipment=shipment,
                normalized=normalized,
                raw_evidence=result.raw_evidence,
                event_key=event_key,
                occurred_at=result.occurred_at,
            )
    await db.flush()
    return event


async def _apply_terminal_outcome(
    db: AsyncSession,
    *,
    shipment: Shipment,
    normalized: str,
    raw_evidence: dict,
    event_key: str,
    occurred_at,
) -> None:
    """Apply per-line physical effects exactly once from an authenticated event."""
    order = await db.get(Order, shipment.order_id, with_for_update=True)
    items = list(
        (
            await db.scalars(
                select(ShipmentItem)
                .where(ShipmentItem.shipment_id == shipment.id)
                .order_by(ShipmentItem.order_line_id)
                .with_for_update()
            )
        ).all()
    )
    supplied = raw_evidence.get("line_outcomes") or []
    quantities = {
        str(row["order_line_id"]): int(row["quantity"])
        for row in supplied
        if isinstance(row, dict) and row.get("order_line_id") and row.get("quantity") is not None
    }
    field_by_state = {
        "DELIVERED": "delivered_qty",
        "REFUSED": "refused_qty",
        "RTO_RECEIVED": "rto_received_qty",
        "LOST": "lost_qty",
        "DAMAGED": "damaged_qty",
    }
    target_field = field_by_state[normalized]
    location_raw = (shipment.request_snapshot or {}).get("location_id")
    location_id = UUID(location_raw) if location_raw else None
    delivered_lines: dict[UUID, int] = {}
    for item in items:
        wanted = quantities.get(str(item.order_line_id), item.quantity if not supplied else 0)
        current_terminal_total = sum(
            (
                item.delivered_qty,
                item.rto_received_qty,
                item.lost_qty,
                item.damaged_qty,
            )
        )
        current_target = getattr(item, target_field)
        delta = wanted - current_target
        if delta <= 0:
            continue
        if normalized == "REFUSED":
            if wanted > item.quantity:
                raise AppError("SHIPMENT_QUANTITY_CONFLICT", "Refusal exceeds quantity.", 409)
        elif current_terminal_total + delta > item.quantity:
            raise AppError("SHIPMENT_QUANTITY_CONFLICT", "Shipment outcomes exceed quantity.", 409)
        setattr(item, target_field, wanted)
        line = await db.get(OrderLine, item.order_line_id)
        if line is None or line.variant_id is None:
            continue
        balance = None
        if location_id is not None:
            balance = await db.scalar(
                select(StockBalance)
                .where(
                    StockBalance.variant_id == line.variant_id,
                    StockBalance.location_id == location_id,
                )
                .with_for_update()
            )
        if normalized == "DELIVERED":
            delivered_lines[line.id] = delivered_lines.get(line.id, 0) + delta
            if balance is None or balance.in_transit < delta:
                raise RuntimeError("in-transit stock invariant violated")
            balance.in_transit -= delta
            db.add(
                InventoryMovement(
                    occurred_at=occurred_at,
                    variant_id=line.variant_id,
                    from_location_id=location_id,
                    to_location_id=None,
                    from_bucket="IN_TRANSIT",
                    to_bucket="DELIVERED_COGS",
                    quantity=delta,
                    cost_minor=(item.issue_cost_minor * delta // item.quantity)
                    if item.issue_cost_minor is not None
                    else None,
                    currency=shipment.currency,
                    source_type="SHIPMENT_DELIVERY",
                    source_id=shipment.id,
                    reason=raw_evidence.get("evidence_ref"),
                    business_key=f"shipment:{shipment.id}:event:{event_key}:line:{line.id}:delivered",
                )
            )
        elif normalized == "RTO_RECEIVED":
            if balance is None or balance.in_transit < delta:
                raise RuntimeError("in-transit stock invariant violated")
            balance.in_transit -= delta
            balance.quarantine += delta
            db.add(
                InventoryMovement(
                    occurred_at=occurred_at,
                    variant_id=line.variant_id,
                    from_location_id=None,
                    to_location_id=location_id,
                    from_bucket="IN_TRANSIT",
                    to_bucket="QUARANTINE",
                    quantity=delta,
                    cost_minor=(item.issue_cost_minor * delta // item.quantity)
                    if item.issue_cost_minor is not None
                    else None,
                    currency=shipment.currency,
                    source_type="SHIPMENT_RTO_RECEIPT",
                    source_id=shipment.id,
                    reason=raw_evidence.get("evidence_ref"),
                    business_key=f"shipment:{shipment.id}:event:{event_key}:line:{line.id}:rto",
                )
            )
        elif normalized in {"LOST", "DAMAGED"}:
            if balance is None or balance.in_transit < delta:
                raise RuntimeError("in-transit stock invariant violated")
            balance.in_transit -= delta
            db.add(
                InventoryMovement(
                    occurred_at=occurred_at,
                    variant_id=line.variant_id,
                    from_location_id=location_id,
                    to_location_id=None,
                    from_bucket="IN_TRANSIT",
                    to_bucket=f"{normalized}_CLAIM_PENDING",
                    quantity=delta,
                    cost_minor=(item.issue_cost_minor * delta // item.quantity)
                    if item.issue_cost_minor is not None
                    else None,
                    currency=shipment.currency,
                    source_type=f"SHIPMENT_{normalized}",
                    source_id=shipment.id,
                    reason=raw_evidence.get("evidence_ref"),
                    business_key=f"shipment:{shipment.id}:event:{event_key}:line:{line.id}:{normalized.lower()}",
                )
            )
            existing_claim = await db.scalar(
                select(CourierClaim).where(
                    CourierClaim.shipment_id == shipment.id,
                    CourierClaim.reason == normalized,
                    CourierClaim.status.not_in(["REJECTED", "CLOSED"]),
                )
            )
            if existing_claim is None:
                cost = (
                    item.issue_cost_minor * delta // item.quantity
                    if item.issue_cost_minor is not None
                    else 0
                )
                db.add(
                    CourierClaim(
                        shipment_id=shipment.id,
                        reason=normalized,
                        evidence_ref=raw_evidence.get("evidence_ref"),
                        claimed_amount_minor=cost,
                        currency=shipment.currency,
                        status="DRAFT",
                    )
                )
    all_items = list(
        (
            await db.scalars(
                select(ShipmentItem)
                .join(Shipment, Shipment.id == ShipmentItem.shipment_id)
                .where(Shipment.order_id == order.id)
            )
        ).all()
    )
    total = int(
        await db.scalar(
            select(func.coalesce(func.sum(OrderLine.quantity), 0)).where(
                OrderLine.order_id == order.id
            )
        )
        or 0
    )
    delivered = sum(item.delivered_qty for item in all_items)
    refused = sum(item.refused_qty for item in all_items)
    resolved_other = sum(
        item.rto_received_qty + item.lost_qty + item.damaged_qty for item in all_items
    )
    if all_items and delivered == total:
        order.fulfillment_projection = "DELIVERED"
    elif all_items and delivered > 0 and delivered + resolved_other >= total:
        order.fulfillment_projection = "RESOLVED_MIXED"
    elif all_items and delivered > 0:
        order.fulfillment_projection = "PARTIALLY_DELIVERED"
    elif all_items and refused >= total:
        order.fulfillment_projection = "REFUSED"
    elif all_items and resolved_other >= total:
        order.fulfillment_projection = "FAILED"
    if normalized == "DELIVERED":
        shipment.delivered_at = occurred_at
        await rewards_risk.activate_delivered_rewards(
            db,
            customer_id=order.customer_id,
            order_id=order.id,
            delivered_line_quantities=delivered_lines,
            source_key=f"shipment:{shipment.id}:event:{event_key}",
            reward_policy=(order.policy_snapshot or {}).get("rewards"),
        )
        if order.fulfillment_projection == "DELIVERED":
            consent = await engagement.current_consent(
                db, subject_type="CUSTOMER", subject_id=order.customer_id,
                purpose="MARKETING",
            )
            await engagement.create_marketing_event(
                db,
                event_name="OrderDelivered",
                event_id=f"order:{order.id}",
                subject_type="CUSTOMER",
                subject_id=order.customer_id,
                quote_id=order.accepted_quote_id,
                order_id=order.id,
                source="SERVER",
                consent_ref=(str(consent.id) if consent and consent.action == "GRANT" else None),
                payload={"currency": order.currency, "value_minor": order.grand_total_minor},
            )
    elif normalized == "REFUSED":
        await rewards_risk.record_refusal_signal(
            db,
            customer_id=order.customer_id,
            order_id=order.id,
            shipment_id=shipment.id,
            evidence_ref=raw_evidence.get("evidence_ref"),
        )
    enqueue_event(
        db,
        EventEnvelope(
            event_type=f"shipment.{normalized.lower()}",
            aggregate_type="shipment",
            aggregate_id=shipment.id,
            aggregate_version=shipment.version,
            payload={"order_id": str(order.id), "event_key": event_key},
        ),
    )


__all__ = [
    "apply_tracking_result",
    "cancel_shipment",
    "create_shipment",
    "handover_shipment",
    "process_booking",
    "process_cancellation",
    "reconcile_operation",
    "shipment_response",
]
