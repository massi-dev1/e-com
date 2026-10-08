"""Return eligibility, review, receipt, inspection, and resolution."""

from dataclasses import dataclass
from uuid import UUID, uuid4

from sqlalchemy import func, select

from app.common import utcnow
from app.errors import AppError, ErrorCode
from app.events import EventEnvelope, enqueue_event, record_audit_event
from app.models.catalog_inventory import (
    InventoryMovement,
    OrderAllocation,
    PriceVersion,
    StockBalance,
    Variant,
)
from app.models.orders_shipping import Order, OrderEvent, OrderLine, Shipment, ShipmentItem
from app.models.returns import Exchange, RepairCase, ReturnCase, ReturnInspection, ReturnItem


@dataclass(frozen=True)
class ReturnDecision:
    eligible: bool
    basis: str
    terms: dict


def resolve_return_precedence(
    *,
    legal_remedy: dict | None,
    merchant_policy: dict | None,
    approved_goodwill: dict | None,
) -> ReturnDecision:
    """Apply legal remedy, then merchant policy, then explicit goodwill."""
    if legal_remedy and legal_remedy.get("eligible") is True:
        return ReturnDecision(True, "LEGAL", legal_remedy)
    if merchant_policy and merchant_policy.get("eligible") is True:
        return ReturnDecision(True, "MERCHANT_POLICY", merchant_policy)
    if approved_goodwill and approved_goodwill.get("approved") is True:
        return ReturnDecision(True, "GOODWILL", approved_goodwill)
    return ReturnDecision(False, "NONE", {})


async def reserve_return_quantity(
    session,
    *,
    return_case_id,
    order_line_id,
    requested_qty: int,
):
    if requested_qty <= 0:
        raise ValueError("return quantity must be positive")
    case = await session.scalar(
        select(ReturnCase).where(ReturnCase.id == return_case_id).with_for_update()
    )
    line = await session.scalar(
        select(OrderLine).where(OrderLine.id == order_line_id).with_for_update()
    )
    if case is None or line is None or line.order_id != case.order_id:
        raise ValueError("return case and order line do not match")
    already_reserved = await session.scalar(
        select(func.coalesce(func.sum(ReturnItem.requested_qty), 0))
        .join(ReturnCase, ReturnCase.id == ReturnItem.return_case_id)
        .where(
            ReturnItem.order_line_id == line.id,
            ReturnCase.status.not_in(["REJECTED", "WITHDRAWN"]),
        )
    )
    if int(already_reserved or 0) + requested_qty > line.quantity:
        raise ValueError("return quantity exceeds remaining line eligibility")
    item = ReturnItem(
        return_case_id=case.id,
        order_line_id=line.id,
        requested_qty=requested_qty,
        approved_qty=0,
        dispatched_qty=0,
        received_qty=0,
        inspected_qty=0,
        credited_qty=0,
    )
    session.add(item)
    await session.flush()
    return item


def _version(row, expected_version: int, label: str) -> None:
    if row.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            f"The {label} has changed.",
            409,
            current_version=row.version,
        )


async def return_payload(db, case: ReturnCase) -> dict:
    items = list(
        (
            await db.scalars(
                select(ReturnItem)
                .where(ReturnItem.return_case_id == case.id)
                .order_by(ReturnItem.id)
            )
        ).all()
    )
    return {
        "id": case.id,
        "order_id": case.order_id,
        "customer_id": case.customer_id,
        "case_type": case.case_type,
        "reason": case.reason,
        "requested_remedy": case.requested_remedy,
        "status": case.status,
        "decision_basis": case.decision_basis,
        "deadline": case.deadline,
        "authorization": case.authorization_snapshot,
        "resolution": case.resolution_snapshot,
        "items": [
            {
                "id": str(item.id),
                "order_line_id": str(item.order_line_id),
                "requested_qty": item.requested_qty,
                "approved_qty": item.approved_qty,
                "dispatched_qty": item.dispatched_qty,
                "received_qty": item.received_qty,
                "inspected_qty": item.inspected_qty,
                "credited_qty": item.credited_qty,
            }
            for item in items
        ],
        "version": case.version,
    }


async def create_return_request(
    db,
    *,
    order_id: UUID,
    customer_id: UUID,
    expected_order_version: int,
    case_type: str,
    reason: str,
    reason_detail: str | None,
    requested_remedy: str,
    lines: list[dict],
    evidence_refs: list[str],
) -> ReturnCase:
    order = await db.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if order is None or order.customer_id != customer_id:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Order was not found.", 404)
    _version(order, expected_order_version, "order")
    if len({item["order_line_id"] for item in lines}) != len(lines):
        raise AppError(ErrorCode.VALIDATION_ERROR, "Return lines must be unique.", 422)
    order_lines = {
        row.id: row
        for row in (
            await db.scalars(
                select(OrderLine)
                .where(OrderLine.order_id == order.id)
                .order_by(OrderLine.id)
                .with_for_update()
            )
        ).all()
    }
    if any(item["order_line_id"] not in order_lines for item in lines):
        raise AppError(ErrorCode.VALIDATION_ERROR, "A return line is invalid.", 422)
    if case_type in {"DELIVERED_RETURN", "DEFECT_CLAIM"}:
        delivered_rows = (
            await db.execute(
                select(ShipmentItem.order_line_id, func.sum(ShipmentItem.delivered_qty))
                .join(Shipment, Shipment.id == ShipmentItem.shipment_id)
                .where(
                    Shipment.order_id == order.id,
                    ShipmentItem.order_line_id.in_(order_lines),
                )
                .group_by(ShipmentItem.order_line_id)
            )
        ).all()
        delivered = {line_id: int(quantity or 0) for line_id, quantity in delivered_rows}
        for requested in lines:
            available = delivered.get(requested["order_line_id"], 0)
            if available == 0 and order.fulfillment_projection == "DELIVERED":
                available = order_lines[requested["order_line_id"]].quantity
            if requested["quantity"] > available:
                raise AppError(
                    "RETURN_QUANTITY_CONFLICT",
                    "Return quantity exceeds delivered quantity.",
                    409,
                )
    case = ReturnCase(
        order_id=order.id,
        customer_id=customer_id,
        case_type=case_type,
        reason=reason,
        reason_detail=reason_detail,
        requested_remedy=requested_remedy,
        status="REQUESTED",
        requested_at=utcnow(),
        delivery_date=max(
            (
                shipment.delivered_at
                for shipment in (
                    await db.scalars(select(Shipment).where(Shipment.order_id == order.id))
                ).all()
                if shipment.delivered_at
            ),
            default=None,
        ),
        decision_evidence_ref=evidence_refs[0] if evidence_refs else None,
    )
    db.add(case)
    await db.flush()
    for requested in lines:
        try:
            await reserve_return_quantity(
                db,
                return_case_id=case.id,
                order_line_id=requested["order_line_id"],
                requested_qty=requested["quantity"],
            )
        except ValueError as exc:
            raise AppError("RETURN_QUANTITY_CONFLICT", str(exc), 409) from exc
    enqueue_event(
        db,
        EventEnvelope(
            event_type="return.requested",
            aggregate_type="return_case",
            aggregate_id=case.id,
            aggregate_version=case.version,
            payload={"order_id": str(order.id), "reason": reason},
        ),
    )
    await db.flush()
    return case


async def review_return(db, *, case_id: UUID, body, actor_user_id: UUID) -> ReturnCase:
    case = await db.scalar(select(ReturnCase).where(ReturnCase.id == case_id).with_for_update())
    if case is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Return case was not found.", 404)
    _version(case, body.expected_version, "return case")
    if case.status not in {"REQUESTED", "UNDER_REVIEW"}:
        raise AppError("RETURN_STATE_CONFLICT", "The return cannot be reviewed.", 409)
    protected = case.case_type == "DEFECT_CLAIM" or case.reason.upper() in {
        "DEFECTIVE",
        "DAMAGED",
        "WRONG_ITEM",
        "NONCONFORMING",
    }
    if protected and body.decision == "DENY_COMMERCIAL_POLICY":
        raise AppError(
            "PROTECTED_CLAIM_REVIEW_REQUIRED",
            "A protected or defect claim requires legal/manual review.",
            409,
        )
    items = list(
        (
            await db.scalars(
                select(ReturnItem)
                .where(ReturnItem.return_case_id == case.id)
                .order_by(ReturnItem.order_line_id)
                .with_for_update()
            )
        ).all()
    )
    approved = {str(key): value for key, value in body.approved_quantities.items()}
    for item in items:
        qty = int(
            approved.get(
                str(item.order_line_id), item.requested_qty if body.decision == "ALLOW" else 0
            )
        )
        if qty < 0 or qty > item.requested_qty:
            raise AppError(ErrorCode.VALIDATION_ERROR, "Approved return quantity is invalid.", 422)
        item.approved_qty = qty
    case.decision_basis = body.decision_basis
    case.decision_evidence_ref = body.evidence_ref
    case.deadline = body.deadline
    if body.decision == "ALLOW":
        case.status = "AWAITING_HANDOVER"
        case.authorized_at = utcnow()
        case.authorization_snapshot = {
            "instructions": body.instructions,
            "approved_quantities": approved,
            "decision": body.decision,
        }
    elif body.decision == "MANUAL_REVIEW":
        case.status = "UNDER_REVIEW"
    else:
        case.status = "REJECTED"
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor_user_id,
        action="return.review",
        object_type="return_case",
        object_id=case.id,
        after_diff={"status": case.status, "decision_basis": case.decision_basis},
        reason=body.reason,
    )
    enqueue_event(
        db,
        EventEnvelope(
            event_type="return.reviewed",
            aggregate_type="return_case",
            aggregate_id=case.id,
            aggregate_version=case.version,
            payload={"status": case.status},
        ),
    )
    await db.flush()
    return case


async def record_handover(db, *, case_id: UUID, body) -> ReturnCase:
    case = await db.scalar(select(ReturnCase).where(ReturnCase.id == case_id).with_for_update())
    if case is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Return case was not found.", 404)
    _version(case, body.expected_version, "return case")
    if case.status != "AWAITING_HANDOVER":
        raise AppError("RETURN_STATE_CONFLICT", "Return handover is not expected.", 409)
    items = list(
        (
            await db.scalars(
                select(ReturnItem).where(ReturnItem.return_case_id == case.id).with_for_update()
            )
        ).all()
    )
    quantities = {str(key): value for key, value in body.quantities.items()}
    for item in items:
        qty = int(quantities.get(str(item.id), 0))
        if qty < 0 or qty > item.approved_qty:
            raise AppError(ErrorCode.VALIDATION_ERROR, "Dispatched quantity is invalid.", 422)
        item.dispatched_qty = qty
    if sum(item.dispatched_qty for item in items) <= 0:
        raise AppError(ErrorCode.VALIDATION_ERROR, "A dispatched quantity is required.", 422)
    case.handover_evidence_ref = body.evidence_ref
    case.handed_over_at = body.handed_over_at
    case.dispatched_at = body.handed_over_at
    case.status = "IN_TRANSIT"
    enqueue_event(
        db,
        EventEnvelope(
            event_type="return.handed_over",
            aggregate_type="return_case",
            aggregate_id=case.id,
            aggregate_version=case.version,
            payload={"parcel_ref": body.parcel_ref},
        ),
    )
    await db.flush()
    return case


async def receive_return(db, *, case_id: UUID, body, actor_user_id: UUID) -> ReturnCase:
    case = await db.scalar(select(ReturnCase).where(ReturnCase.id == case_id).with_for_update())
    if case is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Return case was not found.", 404)
    _version(case, body.expected_version, "return case")
    if case.status not in {"IN_TRANSIT", "APPROVED"}:
        raise AppError("RETURN_STATE_CONFLICT", "The return cannot be received.", 409)
    items = list(
        (
            await db.scalars(
                select(ReturnItem).where(ReturnItem.return_case_id == case.id).with_for_update()
            )
        ).all()
    )
    quantities = {str(key): value for key, value in body.quantities.items()}
    for item in items:
        qty = int(quantities.get(str(item.id), 0))
        maximum = item.dispatched_qty or item.approved_qty
        if qty < 0 or qty > maximum:
            raise AppError(ErrorCode.VALIDATION_ERROR, "Received quantity is invalid.", 422)
        delta = qty - item.received_qty
        if delta < 0:
            raise AppError(ErrorCode.VALIDATION_ERROR, "Received quantity cannot decrease.", 422)
        item.received_qty = qty
        if delta:
            line = await db.get(OrderLine, item.order_line_id)
            shipment = await db.scalar(
                select(Shipment)
                .join(ShipmentItem, ShipmentItem.shipment_id == Shipment.id)
                .where(ShipmentItem.order_line_id == item.order_line_id)
                .order_by(Shipment.handed_over_at.desc().nullslast())
            )
            location_raw = (
                (shipment.request_snapshot or {}).get("location_id") if shipment else None
            )
            if line and line.variant_id and location_raw:
                location_id = UUID(location_raw)
                balance = await db.scalar(
                    select(StockBalance)
                    .where(
                        StockBalance.variant_id == line.variant_id,
                        StockBalance.location_id == location_id,
                    )
                    .with_for_update()
                )
                if balance:
                    balance.quarantine += delta
                    db.add(
                        InventoryMovement(
                            occurred_at=body.received_at,
                            variant_id=line.variant_id,
                            from_location_id=None,
                            to_location_id=location_id,
                            from_bucket="RETURN_TRANSIT",
                            to_bucket="QUARANTINE",
                            quantity=delta,
                            currency="DZD",
                            source_type="RETURN_RECEIPT",
                            source_id=case.id,
                            actor_user_id=actor_user_id,
                            reason=body.evidence_ref,
                            business_key=f"return:{case.id}:receipt:{item.id}:{qty}",
                        )
                    )
    case.received_at = body.received_at
    case.status = "RECEIVED"
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor_user_id,
        action="return.receive",
        object_type="return_case",
        object_id=case.id,
        after_diff={"status": case.status, "parcel_ref": body.parcel_ref},
        reason=body.evidence_ref,
    )
    enqueue_event(
        db,
        EventEnvelope(
            event_type="return.received",
            aggregate_type="return_case",
            aggregate_id=case.id,
            aggregate_version=case.version,
            payload={"parcel_ref": body.parcel_ref},
        ),
    )
    await db.flush()
    return case


async def inspect_return(db, *, case_id: UUID, body, actor_user_id: UUID) -> ReturnCase:
    case = await db.scalar(select(ReturnCase).where(ReturnCase.id == case_id).with_for_update())
    if case is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Return case was not found.", 404)
    _version(case, body.expected_version, "return case")
    if case.status not in {"RECEIVED", "INSPECTED"}:
        raise AppError("RETURN_STATE_CONFLICT", "The return cannot be inspected.", 409)
    items = {
        row.id: row
        for row in (
            await db.scalars(
                select(ReturnItem).where(ReturnItem.return_case_id == case.id).with_for_update()
            )
        ).all()
    }
    existing_rows = (
        await db.execute(
            select(ReturnInspection.return_item_id, func.sum(ReturnInspection.quantity))
            .where(ReturnInspection.return_item_id.in_(items))
            .group_by(ReturnInspection.return_item_id)
        )
    ).all()
    totals = {item_id: int(qty) for item_id, qty in existing_rows}
    for entry in body.inspections:
        item = items.get(entry.return_item_id)
        if item is None:
            raise AppError(ErrorCode.VALIDATION_ERROR, "Inspection item is invalid.", 422)
        new_total = totals.get(item.id, 0) + entry.quantity
        if new_total > item.received_qty:
            raise AppError("INSPECTION_QUANTITY_CONFLICT", "Inspection exceeds receipt.", 409)
        db.add(
            ReturnInspection(
                return_item_id=item.id,
                condition=entry.condition,
                disposition=entry.disposition,
                quantity=entry.quantity,
                recoverable_cost_minor=entry.recoverable_cost_minor,
                inspector_user_id=actor_user_id,
                evidence_ref=entry.evidence_ref,
                inspected_at=body.inspected_at,
            )
        )
        totals[item.id] = new_total
        item.inspected_qty = new_total
        if entry.disposition in {"SELLABLE", "DAMAGED_REWORK", "MISSING", "DISPUTED"}:
            line = await db.get(OrderLine, item.order_line_id)
            shipment = await db.scalar(
                select(Shipment)
                .join(ShipmentItem, ShipmentItem.shipment_id == Shipment.id)
                .where(ShipmentItem.order_line_id == item.order_line_id)
                .order_by(Shipment.handed_over_at.desc().nullslast())
            )
            location_raw = (
                (shipment.request_snapshot or {}).get("location_id") if shipment else None
            )
            if line and line.variant_id and location_raw:
                location_id = UUID(location_raw)
                balance = await db.scalar(
                    select(StockBalance)
                    .where(
                        StockBalance.variant_id == line.variant_id,
                        StockBalance.location_id == location_id,
                    )
                    .with_for_update()
                )
                if balance:
                    if balance.quarantine < entry.quantity:
                        raise RuntimeError("return quarantine invariant violated")
                    balance.quarantine -= entry.quantity
                    if entry.disposition == "SELLABLE":
                        balance.sellable_on_hand += entry.quantity
                    db.add(
                        InventoryMovement(
                            occurred_at=body.inspected_at,
                            variant_id=line.variant_id,
                            from_location_id=location_id,
                            to_location_id=location_id if entry.disposition == "SELLABLE" else None,
                            from_bucket="QUARANTINE",
                            to_bucket=entry.disposition,
                            quantity=entry.quantity,
                            cost_minor=entry.recoverable_cost_minor,
                            currency="DZD",
                            source_type="RETURN_INSPECTION",
                            source_id=case.id,
                            actor_user_id=actor_user_id,
                            reason=entry.evidence_ref,
                            business_key=(
                                f"return:{case.id}:inspection:{item.id}:{totals[item.id]}"
                            ),
                        )
                    )
    complete = all(totals.get(item.id, 0) == item.received_qty for item in items.values())
    case.status = "INSPECTED" if complete else "RECEIVED"
    enqueue_event(
        db,
        EventEnvelope(
            event_type="return.inspected",
            aggregate_type="return_case",
            aggregate_id=case.id,
            aggregate_version=case.version,
            payload={"complete": complete},
        ),
    )
    await db.flush()
    return case


async def resolve_return(db, *, case_id: UUID, body, actor_user_id: UUID) -> ReturnCase:
    case = await db.scalar(select(ReturnCase).where(ReturnCase.id == case_id).with_for_update())
    if case is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Return case was not found.", 404)
    _version(case, body.expected_version, "return case")
    if case.status not in {"INSPECTED", "UNDER_REVIEW", "RESOLUTION_PENDING"}:
        raise AppError("RETURN_STATE_CONFLICT", "The return cannot be resolved.", 409)
    case.resolution_snapshot = {
        "type": body.resolution,
        "evidence_ref": body.evidence_ref,
        "notes": body.notes,
        "resolved_at": utcnow().isoformat(),
    }
    case.status = "RESOLVED" if body.resolution == "REJECTED" else "RESOLUTION_PENDING"
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor_user_id,
        action="return.resolve",
        object_type="return_case",
        object_id=case.id,
        after_diff={"resolution": body.resolution, "status": case.status},
        reason=body.reason,
    )
    enqueue_event(
        db,
        EventEnvelope(
            event_type="return.resolution_selected",
            aggregate_type="return_case",
            aggregate_id=case.id,
            aggregate_version=case.version,
            payload={"resolution": body.resolution},
        ),
    )
    await db.flush()
    return case


async def create_exchange_quote(db, *, case_id: UUID, body) -> Exchange:
    case = await db.scalar(select(ReturnCase).where(ReturnCase.id == case_id).with_for_update())
    if case is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Return case was not found.", 404)
    _version(case, body.expected_version, "return case")
    price = await db.scalar(
        select(PriceVersion)
        .where(
            PriceVersion.variant_id == body.replacement_variant_id,
            PriceVersion.valid_from <= utcnow(),
            (PriceVersion.valid_to.is_(None) | (PriceVersion.valid_to > utcnow())),
        )
        .order_by(PriceVersion.valid_from.desc())
    )
    if price is None:
        raise AppError("REPLACEMENT_UNAVAILABLE", "The replacement is unavailable.", 409)
    items = list(
        (await db.scalars(select(ReturnItem).where(ReturnItem.return_case_id == case.id))).all()
    )
    lines = {
        row.id: row
        for row in (
            await db.scalars(select(OrderLine).where(OrderLine.order_id == case.order_id))
        ).all()
    }
    credit = sum(
        (lines[item.order_line_id].gross_amount_minor * item.approved_qty)
        // lines[item.order_line_id].quantity
        for item in items
    )
    replacement = price.customer_amount_minor * body.quantity + body.customer_charge_minor
    exchange = Exchange(
        return_case_id=case.id,
        credit_applied_minor=credit,
        difference_due_minor=replacement - credit,
        currency=price.currency,
        quote_snapshot={
            "quote_id": str(uuid4()),
            "replacement_variant_id": str(body.replacement_variant_id),
            "quantity": body.quantity,
            "replacement_price_minor": replacement,
            "customer_charge_minor": body.customer_charge_minor,
            "price_version_id": str(price.id),
        },
        quote_expires_at=body.expires_at,
        status="QUOTE_READY",
    )
    db.add(exchange)
    await db.flush()
    enqueue_event(
        db,
        EventEnvelope(
            event_type="exchange.quote_created",
            aggregate_type="exchange",
            aggregate_id=exchange.id,
            aggregate_version=exchange.version,
            payload={"return_case_id": str(case.id)},
        ),
    )
    return exchange


async def accept_exchange(db, *, case_id: UUID, body) -> Exchange:
    case = await db.scalar(select(ReturnCase).where(ReturnCase.id == case_id).with_for_update())
    if case is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Return case was not found.", 404)
    _version(case, body.expected_version, "return case")
    exchange = await db.scalar(
        select(Exchange)
        .where(Exchange.return_case_id == case.id, Exchange.status == "QUOTE_READY")
        .order_by(Exchange.created_at.desc())
        .with_for_update()
    )
    if exchange is None or str((exchange.quote_snapshot or {}).get("quote_id")) != str(
        body.quote_id
    ):
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Exchange quote was not found.", 404)
    if exchange.quote_expires_at and exchange.quote_expires_at <= utcnow():
        exchange.status = "EXPIRED"
        raise AppError("EXCHANGE_QUOTE_EXPIRED", "The exchange quote has expired.", 409)
    exchange.status = "ACCEPTED"
    exchange.quote_snapshot = {
        **(exchange.quote_snapshot or {}),
        "acceptance_evidence": body.accepted_by_customer_evidence,
    }
    snapshot = exchange.quote_snapshot or {}
    variant_id = UUID(snapshot["replacement_variant_id"])
    quantity = int(snapshot["quantity"])
    variant = await db.get(Variant, variant_id)
    if variant is None or variant.status != "ACTIVE":
        exchange.status = "QUOTE_READY"
        raise AppError(
            "REPLACEMENT_UNAVAILABLE",
            "The replacement is unavailable; issue a revised quote or refund.",
            409,
        )
    balances = list(
        (
            await db.scalars(
                select(StockBalance)
                .where(StockBalance.variant_id == variant.id)
                .order_by(StockBalance.location_id)
                .with_for_update()
            )
        ).all()
    )
    available = sum(row.sellable_on_hand - row.cart_held - row.order_allocated for row in balances)
    if available < quantity:
        exchange.status = "QUOTE_READY"
        raise AppError(
            "REPLACEMENT_UNAVAILABLE",
            "The replacement is unavailable; issue a revised quote or refund.",
            409,
        )
    original = await db.get(Order, case.order_id)
    from app.services.orders import _next_order_number

    replacement_price = int(snapshot["replacement_price_minor"])
    credit = exchange.credit_applied_minor
    amount_due = max(exchange.difference_due_minor, 0)
    replacement = Order(
        order_number=await _next_order_number(db),
        customer_id=case.customer_id,
        contact_snapshot=original.contact_snapshot,
        address_snapshot=original.address_snapshot,
        decision_state="PENDING_REVIEW" if amount_due else "CONFIRMED",
        fulfillment_projection="UNFULFILLED",
        collection_state="UNPAID" if amount_due else "PAID",
        reconciliation_state="NOT_DUE",
        currency=exchange.currency,
        items_total_minor=replacement_price,
        delivery_total_minor=0,
        tax_total_minor=0,
        discount_total_minor=min(credit, replacement_price),
        grand_total_minor=amount_due,
        accepted_quote_id=None,
        placed_at=utcnow(),
        policy_snapshot=original.policy_snapshot,
        terms_snapshot={"after_sales": True, "return_case_id": str(case.id)},
        delivery_snapshot=original.delivery_snapshot,
        risk_snapshot=original.risk_snapshot,
    )
    db.add(replacement)
    await db.flush()
    replacement_line = OrderLine(
        order_id=replacement.id,
        variant_id=variant.id,
        sku_snapshot=variant.sku,
        title_snapshot="After-sales replacement",
        options_snapshot=variant.option_values,
        quantity=quantity,
        unit_price_minor=replacement_price // quantity,
        discount_allocation_minor=min(credit, replacement_price),
        tax_minor=0,
        net_amount_minor=replacement_price,
        gross_amount_minor=replacement_price,
        cost_state="UNKNOWN",
    )
    db.add(replacement_line)
    await db.flush()
    remaining = quantity
    for balance in balances:
        allocatable = balance.sellable_on_hand - balance.cart_held - balance.order_allocated
        take = min(remaining, allocatable)
        if take <= 0:
            continue
        balance.order_allocated += take
        db.add(
            OrderAllocation(
                order_line_id=replacement_line.id,
                variant_id=variant.id,
                location_id=balance.location_id,
                quantity=take,
                state="ACTIVE",
            )
        )
        remaining -= take
        if remaining == 0:
            break
    exchange.replacement_order_id = replacement.id
    if exchange.difference_due_minor < 0:
        from app.models.finance import RefundObligation

        db.add(
            RefundObligation(
                customer_id=case.customer_id,
                return_case_id=case.id,
                source_type="EXCHANGE_DIFFERENCE",
                approved_minor=-exchange.difference_due_minor,
                currency=exchange.currency,
                state="APPROVAL_REQUIRED",
            )
        )
    db.add(
        OrderEvent(
            occurred_at=utcnow(),
            order_id=replacement.id,
            event_type="EXCHANGE_ORDER_CREATED",
            payload={"exchange_id": str(exchange.id), "return_case_id": str(case.id)},
            business_key=f"exchange:{exchange.id}:replacement-order",
        )
    )
    case.status = "RESOLUTION_PENDING"
    enqueue_event(
        db,
        EventEnvelope(
            event_type="exchange.accepted",
            aggregate_type="exchange",
            aggregate_id=exchange.id,
            aggregate_version=exchange.version,
            payload={"return_case_id": str(case.id)},
        ),
    )
    await db.flush()
    return exchange


async def create_repair(db, *, case_id: UUID, body) -> RepairCase:
    case = await db.scalar(select(ReturnCase).where(ReturnCase.id == case_id).with_for_update())
    if case is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Return case was not found.", 404)
    _version(case, body.expected_version, "return case")
    repair = RepairCase(
        return_case_id=case.id,
        provider_name=body.provider_name,
        provider_ref=body.provider_ref,
        status="PENDING",
        promised_at=body.promised_at,
        cost_minor=body.cost_minor,
        currency=body.currency,
        communication_ref=body.communication_ref,
    )
    db.add(repair)
    case.status = "RESOLUTION_PENDING"
    await db.flush()
    enqueue_event(
        db,
        EventEnvelope(
            event_type="repair.created",
            aggregate_type="repair_case",
            aggregate_id=repair.id,
            aggregate_version=repair.version,
            payload={"return_case_id": str(case.id)},
        ),
    )
    return repair
