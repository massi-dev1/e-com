"""Transactional stock reservation operations."""

from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common import utcnow
from app.errors import AppError, ErrorCode
from app.events import record_audit_event
from app.models.catalog_inventory import (
    Cart,
    CartLine,
    InventoryMovement,
    InventoryReceipt,
    Reservation,
    StockBalance,
    StockLocation,
    Variant,
)

DEFAULT_RESERVATION_MINUTES = 20
MAX_RESERVATION_MINUTES = 30


async def create_stock_location(
    session: AsyncSession,
    *,
    code: str,
    label: str | None = None,
    address_line1: str | None = None,
    address_line2: str | None = None,
    city: str | None = None,
    wilaya_code: str | None = None,
    is_default: bool = False,
    actor_user_id: UUID | None = None,
) -> StockLocation:
    code = code.strip()
    if not code:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Stock location code is required.",
            422,
        )
    if is_default:
        defaults = (
            await session.scalars(
                select(StockLocation)
                .where(
                    StockLocation.is_default.is_(True),
                    StockLocation.state == "ACTIVE",
                )
                .with_for_update()
            )
        ).all()
        for current in defaults:
            current.is_default = False
            if actor_user_id is not None:
                record_audit_event(
                    session,
                    actor_type="USER",
                    actor_user_id=actor_user_id,
                    action="inventory.location.default_changed",
                    object_type="stock_location",
                    object_id=current.id,
                    after_diff={"is_default": False},
                )
        if defaults:
            await session.flush()
    location = StockLocation(
        code=code,
        label=label,
        address_line1=address_line1,
        address_line2=address_line2,
        city=city,
        wilaya_code=wilaya_code,
        state="ACTIVE",
        is_default=is_default,
    )
    session.add(location)
    await session.flush()
    return location


def available_to_sell(balance: StockBalance) -> int:
    available = balance.sellable_on_hand - balance.cart_held - balance.order_allocated
    if available < 0:
        raise RuntimeError("stock balance invariant violated")
    return available


async def lock_stock_balance(
    session: AsyncSession,
    *,
    variant_id: UUID,
    location_id: UUID,
) -> StockBalance | None:
    return await session.scalar(
        select(StockBalance)
        .where(
            StockBalance.variant_id == variant_id,
            StockBalance.location_id == location_id,
        )
        .with_for_update()
    )


async def assert_cart_ownership(
    session: AsyncSession,
    *,
    cart_id: UUID,
    customer_id: UUID | None = None,
    guest_session_id: UUID | None = None,
) -> Cart:
    if (customer_id is None) == (guest_session_id is None):
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Exactly one cart owner identity is required.",
            422,
        )
    cart = await session.scalar(
        select(Cart).where(
            Cart.id == cart_id,
            Cart.state == "ACTIVE",
            Cart.customer_id == customer_id,
            Cart.guest_session_id == guest_session_id,
        )
    )
    if cart is None:
        raise AppError(
            ErrorCode.RESOURCE_NOT_FOUND,
            "Cart was not found.",
            404,
        )
    return cart


async def receive_stock(
    session: AsyncSession,
    *,
    variant_id: UUID,
    location_id: UUID,
    quantity: int,
    business_key: str,
    unit_cost: Decimal | None = None,
    currency: str | None = None,
    reference: str | None = None,
    actor_user_id: UUID | None = None,
    received_at: datetime | None = None,
) -> InventoryReceipt:
    if isinstance(quantity, bool) or quantity <= 0:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Received quantity must be a positive integer.",
            422,
        )
    if not business_key.strip():
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "A receipt business key is required.",
            422,
        )
    if unit_cost is not None and (not unit_cost.is_finite() or unit_cost < 0):
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Unit cost cannot be negative.",
            422,
        )
    if unit_cost is None and currency is not None:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Unknown-cost receipts cannot declare a currency.",
            422,
        )
    if unit_cost is not None and (
        currency is None
        or len(currency) != 3
        or not currency.isascii()
        or not currency.isalpha()
    ):
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Known-cost receipts require a three-letter currency.",
            422,
        )
    await session.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(business_key, 0)))
    )
    existing = await session.scalar(
        select(InventoryMovement).where(InventoryMovement.business_key == business_key)
    )
    if existing is not None:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The inventory receipt was already recorded.",
            409,
        )

    location = await session.scalar(
        select(StockLocation)
        .where(
            StockLocation.id == location_id,
            StockLocation.state == "ACTIVE",
        )
        .with_for_update()
    )
    variant = await session.scalar(select(Variant).where(Variant.id == variant_id))
    if location is None or variant is None:
        raise AppError(
            ErrorCode.RESOURCE_NOT_FOUND,
            "Active stock location or variant was not found.",
            404,
        )

    stock_lock_key = f"{variant_id}:{location_id}"
    await session.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(stock_lock_key, 0)))
    )

    balance = await lock_stock_balance(
        session,
        variant_id=variant_id,
        location_id=location_id,
    )
    if balance is None:
        balance = StockBalance(
            variant_id=variant_id,
            location_id=location_id,
            sellable_on_hand=0,
            cart_held=0,
            order_allocated=0,
            quarantine=0,
            in_transit=0,
            currency=currency,
            valuation_state="UNKNOWN",
        )
        session.add(balance)
        await session.flush()

    received_at = received_at or utcnow()
    cost_state = "KNOWN" if unit_cost is not None else "UNKNOWN"
    allocated_value_minor: int | None = None
    unit_cost_minor: int | None = None
    if unit_cost is not None:
        unit_cost_minor = int((unit_cost * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        allocated_value_minor = unit_cost_minor * quantity

    receipt = InventoryReceipt(
        variant_id=variant_id,
        location_id=location_id,
        received_qty=quantity,
        unit_cost=unit_cost,
        allocated_value_minor=allocated_value_minor,
        currency=currency.upper() if currency else None,
        reference=reference,
        received_at=received_at,
        cost_state=cost_state,
    )
    session.add(receipt)
    await session.flush()

    was_empty = balance.sellable_on_hand == 0
    balance.sellable_on_hand += quantity
    if unit_cost is None:
        balance.valuation_state = "UNKNOWN"
        balance.sellable_value_minor = None
        balance.currency = None
    elif was_empty:
        balance.valuation_state = "KNOWN"
        balance.sellable_value_minor = allocated_value_minor
        balance.currency = currency.upper()
    elif (
        balance.valuation_state == "KNOWN"
        and balance.sellable_value_minor is not None
        and balance.currency == currency.upper()
    ):
        balance.sellable_value_minor += allocated_value_minor
    else:
        balance.valuation_state = "UNKNOWN"
        balance.sellable_value_minor = None
        balance.currency = None

    session.add(
        InventoryMovement(
            variant_id=variant_id,
            from_location_id=None,
            to_location_id=location_id,
            from_bucket=None,
            to_bucket="SELLABLE",
            quantity=quantity,
            cost_minor=allocated_value_minor,
            currency=currency.upper() if currency else None,
            source_type="RECEIPT",
            source_id=receipt.id,
            actor_user_id=actor_user_id,
            reason=reference,
            business_key=business_key,
            occurred_at=received_at,
        )
    )
    if actor_user_id is not None:
        record_audit_event(
            session,
            actor_type="USER",
            actor_user_id=actor_user_id,
            action="inventory.receipt",
            object_type="inventory_receipt",
            object_id=receipt.id,
            after_diff={
                "variant_id": str(variant_id),
                "location_id": str(location_id),
                "received_qty": quantity,
                "cost_state": cost_state,
            },
            reason=reference,
        )
    await session.flush()
    if was_empty:
        from app.services.engagement import queue_restock_notifications

        await queue_restock_notifications(
            session, variant_id=variant_id, source_event_id=receipt.id
        )
    return receipt


def _allocated_value_for_quantity(*, value_minor: int, quantity: int, total: int) -> int:
    """Allocate integer value proportionally without manufacturing fractional money."""
    if quantity == total:
        return value_minor
    return (value_minor * quantity + total // 2) // total


async def _lock_or_create_balance(
    session: AsyncSession,
    *,
    variant_id: UUID,
    location_id: UUID,
) -> StockBalance:
    lock_key = f"{variant_id}:{location_id}"
    await session.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(lock_key, 0)))
    )
    balance = await lock_stock_balance(
        session,
        variant_id=variant_id,
        location_id=location_id,
    )
    if balance is None:
        balance = StockBalance(
            variant_id=variant_id,
            location_id=location_id,
            sellable_on_hand=0,
            quarantine=0,
            cart_held=0,
            order_allocated=0,
            in_transit=0,
            valuation_state="UNKNOWN",
        )
        session.add(balance)
        await session.flush()
    return balance


async def adjust_stock(
    session: AsyncSession,
    *,
    variant_id: UUID,
    location_id: UUID,
    bucket: str,
    quantity_delta: int,
    business_key: str,
    reason: str,
    actor_user_id: UUID,
) -> InventoryMovement:
    if isinstance(quantity_delta, bool) or quantity_delta == 0:
        raise AppError(ErrorCode.VALIDATION_ERROR, "Adjustment quantity cannot be zero.", 422)
    if bucket not in {"SELLABLE", "QUARANTINE"}:
        raise AppError(ErrorCode.VALIDATION_ERROR, "Adjustment bucket is invalid.", 422)
    if not business_key.strip() or not reason.strip():
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Adjustments require a business key and reason.",
            422,
        )
    await session.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(business_key, 0)))
    )
    if await session.scalar(
        select(InventoryMovement.id).where(InventoryMovement.business_key == business_key)
    ):
        raise AppError(ErrorCode.VERSION_CONFLICT, "The adjustment was already recorded.", 409)
    location = await session.scalar(
        select(StockLocation.id).where(
            StockLocation.id == location_id,
            StockLocation.state == "ACTIVE",
        )
    )
    variant = await session.scalar(
        select(Variant.id).where(Variant.id == variant_id, Variant.status == "ACTIVE")
    )
    if location is None or variant is None:
        raise AppError(
            ErrorCode.RESOURCE_NOT_FOUND,
            "Active stock location or variant was not found.",
            404,
        )
    balance = await _lock_or_create_balance(
        session,
        variant_id=variant_id,
        location_id=location_id,
    )
    attribute = "sellable_on_hand" if bucket == "SELLABLE" else "quarantine"
    current = getattr(balance, attribute)
    updated = current + quantity_delta
    minimum = balance.cart_held + balance.order_allocated if bucket == "SELLABLE" else 0
    if updated < minimum:
        raise AppError(
            ErrorCode.INSUFFICIENT_STOCK,
            "The adjustment would make committed or physical stock negative.",
            409,
        )

    cost_minor: int | None = None
    value_attribute = (
        "sellable_value_minor" if bucket == "SELLABLE" else "quarantine_value_minor"
    )
    current_value = getattr(balance, value_attribute)
    if quantity_delta > 0:
        setattr(balance, value_attribute, None)
        balance.valuation_state = "UNKNOWN"
    elif current > 0 and current_value is not None and balance.valuation_state == "KNOWN":
        cost_minor = _allocated_value_for_quantity(
            value_minor=current_value,
            quantity=-quantity_delta,
            total=current,
        )
        setattr(balance, value_attribute, current_value - cost_minor)
    setattr(balance, attribute, updated)

    adjustment_id = uuid4()
    now = utcnow()
    movement = InventoryMovement(
        id=adjustment_id,
        variant_id=variant_id,
        from_location_id=location_id if quantity_delta < 0 else None,
        to_location_id=location_id if quantity_delta > 0 else None,
        from_bucket=bucket if quantity_delta < 0 else None,
        to_bucket=bucket if quantity_delta > 0 else None,
        quantity=abs(quantity_delta),
        cost_minor=cost_minor,
        currency=balance.currency if cost_minor is not None else None,
        source_type="ADJUSTMENT",
        source_id=adjustment_id,
        actor_user_id=actor_user_id,
        reason=reason.strip(),
        business_key=business_key.strip(),
        occurred_at=now,
    )
    session.add(movement)
    record_audit_event(
        session,
        actor_type="USER",
        actor_user_id=actor_user_id,
        action="inventory.adjustment",
        object_type="inventory_movement",
        object_id=movement.id,
        after_diff={
            "variant_id": str(variant_id),
            "location_id": str(location_id),
            "bucket": bucket,
            "quantity_delta": quantity_delta,
        },
        reason=reason.strip(),
    )
    await session.flush()
    if bucket == "SELLABLE" and quantity_delta > 0:
        from app.services.engagement import queue_restock_notifications

        await queue_restock_notifications(
            session, variant_id=variant_id, source_event_id=movement.id
        )
    return movement


async def dispatch_transfer(
    session: AsyncSession,
    *,
    transfer_id: UUID,
    variant_id: UUID,
    source_location_id: UUID,
    destination_location_id: UUID,
    quantity: int,
    business_key: str,
    reason: str,
    actor_user_id: UUID,
) -> InventoryMovement:
    if source_location_id == destination_location_id:
        raise AppError(ErrorCode.VALIDATION_ERROR, "Transfer locations must differ.", 422)
    if isinstance(quantity, bool) or quantity <= 0:
        raise AppError(ErrorCode.VALIDATION_ERROR, "Transfer quantity must be positive.", 422)
    if not business_key.strip() or not reason.strip():
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Transfer dispatch requires a business key and reason.",
            422,
        )
    await session.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(str(transfer_id), 0)))
    )
    await session.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(business_key, 0)))
    )
    duplicate = await session.scalar(
        select(InventoryMovement.id).where(
            (InventoryMovement.business_key == business_key)
            | (
                (InventoryMovement.source_type == "TRANSFER_DISPATCH")
                & (InventoryMovement.source_id == transfer_id)
            )
        )
    )
    if duplicate is not None:
        raise AppError(ErrorCode.VERSION_CONFLICT, "The transfer was already dispatched.", 409)
    locations = set(
        (
            await session.scalars(
                select(StockLocation.id).where(
                    StockLocation.id.in_([source_location_id, destination_location_id]),
                    StockLocation.state == "ACTIVE",
                )
            )
        ).all()
    )
    variant = await session.scalar(
        select(Variant.id).where(Variant.id == variant_id, Variant.status == "ACTIVE")
    )
    if locations != {source_location_id, destination_location_id} or variant is None:
        raise AppError(
            ErrorCode.RESOURCE_NOT_FOUND,
            "Active transfer locations or variant were not found.",
            404,
        )
    source = await _lock_or_create_balance(
        session,
        variant_id=variant_id,
        location_id=source_location_id,
    )
    if available_to_sell(source) < quantity:
        raise AppError(ErrorCode.INSUFFICIENT_STOCK, "Transfer stock is unavailable.", 409)

    cost_minor: int | None = None
    if (
        source.valuation_state == "KNOWN"
        and source.sellable_value_minor is not None
        and source.sellable_on_hand > 0
    ):
        cost_minor = _allocated_value_for_quantity(
            value_minor=source.sellable_value_minor,
            quantity=quantity,
            total=source.sellable_on_hand,
        )
        source.sellable_value_minor -= cost_minor
        source.transit_value_minor = (source.transit_value_minor or 0) + cost_minor
    else:
        source.transit_value_minor = None
        source.valuation_state = "UNKNOWN"
    source.sellable_on_hand -= quantity
    source.in_transit += quantity

    movement = InventoryMovement(
        variant_id=variant_id,
        from_location_id=source_location_id,
        to_location_id=destination_location_id,
        from_bucket="SELLABLE",
        to_bucket="IN_TRANSIT",
        quantity=quantity,
        cost_minor=cost_minor,
        currency=source.currency if cost_minor is not None else None,
        source_type="TRANSFER_DISPATCH",
        source_id=transfer_id,
        actor_user_id=actor_user_id,
        reason=reason.strip(),
        business_key=business_key.strip(),
        occurred_at=utcnow(),
    )
    session.add(movement)
    record_audit_event(
        session,
        actor_type="USER",
        actor_user_id=actor_user_id,
        action="inventory.transfer.dispatch",
        object_type="inventory_transfer",
        object_id=transfer_id,
        after_diff={"quantity": quantity, "variant_id": str(variant_id)},
        reason=reason.strip(),
    )
    await session.flush()
    return movement


async def receive_transfer(
    session: AsyncSession,
    *,
    transfer_id: UUID,
    business_key: str,
    reason: str | None,
    actor_user_id: UUID,
) -> InventoryMovement:
    if not business_key.strip():
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Transfer receipt requires a business key.",
            422,
        )
    await session.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(str(transfer_id), 0)))
    )
    await session.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(business_key, 0)))
    )
    dispatch = await session.scalar(
        select(InventoryMovement).where(
            InventoryMovement.source_type == "TRANSFER_DISPATCH",
            InventoryMovement.source_id == transfer_id,
        )
    )
    if dispatch is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Dispatched transfer was not found.", 404)
    duplicate = await session.scalar(
        select(InventoryMovement.id).where(
            (InventoryMovement.business_key == business_key)
            | (
                (InventoryMovement.source_type == "TRANSFER_RECEIPT")
                & (InventoryMovement.source_id == transfer_id)
            )
        )
    )
    if duplicate is not None:
        raise AppError(ErrorCode.VERSION_CONFLICT, "The transfer was already received.", 409)
    source_location_id = dispatch.from_location_id
    destination_location_id = dispatch.to_location_id
    if source_location_id is None or destination_location_id is None:
        raise RuntimeError("transfer movement invariant violated")
    for location_id in sorted([source_location_id, destination_location_id], key=str):
        await session.execute(
            select(
                func.pg_advisory_xact_lock(
                    func.hashtextextended(f"{dispatch.variant_id}:{location_id}", 0)
                )
            )
        )
    source = await lock_stock_balance(
        session,
        variant_id=dispatch.variant_id,
        location_id=source_location_id,
    )
    if source is None or source.in_transit < dispatch.quantity:
        raise RuntimeError("transfer in-transit invariant violated")
    destination = await lock_stock_balance(
        session,
        variant_id=dispatch.variant_id,
        location_id=destination_location_id,
    )
    if destination is None:
        destination = StockBalance(
            variant_id=dispatch.variant_id,
            location_id=destination_location_id,
            sellable_on_hand=0,
            quarantine=0,
            cart_held=0,
            order_allocated=0,
            in_transit=0,
            valuation_state="UNKNOWN",
        )
        session.add(destination)
        await session.flush()

    source.in_transit -= dispatch.quantity
    if dispatch.cost_minor is not None and source.transit_value_minor is not None:
        source.transit_value_minor -= dispatch.cost_minor
    else:
        source.transit_value_minor = None
    destination_was_empty = destination.sellable_on_hand == 0
    destination.sellable_on_hand += dispatch.quantity
    if dispatch.cost_minor is None or dispatch.currency is None:
        destination.sellable_value_minor = None
        destination.valuation_state = "UNKNOWN"
        destination.currency = None
    elif destination_was_empty:
        destination.sellable_value_minor = dispatch.cost_minor
        destination.valuation_state = "KNOWN"
        destination.currency = dispatch.currency
    elif (
        destination.valuation_state == "KNOWN"
        and destination.sellable_value_minor is not None
        and destination.currency == dispatch.currency
    ):
        destination.sellable_value_minor += dispatch.cost_minor
    else:
        destination.sellable_value_minor = None
        destination.valuation_state = "UNKNOWN"
        destination.currency = None

    movement = InventoryMovement(
        variant_id=dispatch.variant_id,
        from_location_id=source_location_id,
        to_location_id=destination_location_id,
        from_bucket="IN_TRANSIT",
        to_bucket="SELLABLE",
        quantity=dispatch.quantity,
        cost_minor=dispatch.cost_minor,
        currency=dispatch.currency,
        source_type="TRANSFER_RECEIPT",
        source_id=transfer_id,
        actor_user_id=actor_user_id,
        reason=reason.strip() if reason else None,
        business_key=business_key.strip(),
        occurred_at=utcnow(),
    )
    session.add(movement)
    record_audit_event(
        session,
        actor_type="USER",
        actor_user_id=actor_user_id,
        action="inventory.transfer.receive",
        object_type="inventory_transfer",
        object_id=transfer_id,
        after_diff={"quantity": dispatch.quantity, "variant_id": str(dispatch.variant_id)},
        reason=reason.strip() if reason else None,
    )
    await session.flush()
    if destination_was_empty:
        from app.services.engagement import queue_restock_notifications

        await queue_restock_notifications(
            session, variant_id=dispatch.variant_id, source_event_id=movement.id
        )
    return movement


async def _expire_locked_reservations(
    session: AsyncSession,
    *,
    balance: StockBalance,
    now: datetime,
) -> int:
    expired = list(
        (
            await session.scalars(
                select(Reservation)
                .where(
                    Reservation.variant_id == balance.variant_id,
                    Reservation.location_id == balance.location_id,
                    Reservation.state == "ACTIVE",
                    Reservation.expires_at <= now,
                )
                .with_for_update()
            )
        ).all()
    )

    released_quantity = sum(item.quantity for item in expired)
    if released_quantity > balance.cart_held:
        raise RuntimeError("reservation balance invariant violated")

    for reservation in expired:
        reservation.state = "EXPIRED"

    balance.cart_held -= released_quantity
    return len(expired)


async def expire_reservations(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    max_balances: int = 100,
) -> int:
    if not 1 <= max_balances <= 1000:
        raise ValueError("max_balances must be between 1 and 1000")
    now = now or utcnow()
    stock_keys = (
        await session.execute(
            select(Reservation.variant_id, Reservation.location_id)
            .where(
                Reservation.state == "ACTIVE",
                Reservation.expires_at <= now,
            )
            .distinct()
            .order_by(Reservation.variant_id, Reservation.location_id)
            .limit(max_balances)
        )
    ).all()
    expired_count = 0
    for variant_id, location_id in stock_keys:
        balance = await lock_stock_balance(
            session,
            variant_id=variant_id,
            location_id=location_id,
        )
        if balance is None:
            raise RuntimeError("active reservation has no stock balance")
        expired_count += await _expire_locked_reservations(
            session,
            balance=balance,
            now=now,
        )
    await session.flush()
    return expired_count


async def reserve_cart_line(
    session: AsyncSession,
    *,
    cart_line_id: UUID,
    location_id: UUID,
    quantity: int,
    expires_at: datetime,
    customer_id: UUID | None = None,
    guest_session_id: UUID | None = None,
) -> Reservation:
    if isinstance(quantity, bool) or quantity <= 0:
        raise ValueError("quantity must be a positive integer")

    now = utcnow()
    if expires_at <= now:
        raise ValueError("reservation expiry must be in the future")
    if expires_at > now + timedelta(minutes=MAX_RESERVATION_MINUTES):
        raise ValueError("reservation expiry exceeds the configured maximum")

    cart_line = await session.scalar(select(CartLine).where(CartLine.id == cart_line_id))
    if cart_line is None:
        raise AppError(
            ErrorCode.RESOURCE_NOT_FOUND,
            "Cart line was not found.",
            404,
        )
    await assert_cart_ownership(
        session,
        cart_id=cart_line.cart_id,
        customer_id=customer_id,
        guest_session_id=guest_session_id,
    )

    # PostgreSQL serializes competitors for the same stock row here.
    balance = await lock_stock_balance(
        session,
        variant_id=cart_line.variant_id,
        location_id=location_id,
    )
    if balance is None:
        raise AppError(
            ErrorCode.INSUFFICIENT_STOCK,
            "The requested stock is unavailable.",
            409,
        )

    await _expire_locked_reservations(
        session,
        balance=balance,
        now=now,
    )

    existing = await session.scalar(
        select(Reservation).where(
            Reservation.cart_line_id == cart_line_id,
            Reservation.location_id == location_id,
            Reservation.state == "ACTIVE",
        )
    )
    if existing is not None:
        raise AppError(
            ErrorCode.RESERVATION_EXISTS,
            "The cart line already has an active reservation.",
            409,
        )

    if available_to_sell(balance) < quantity:
        raise AppError(
            ErrorCode.INSUFFICIENT_STOCK,
            "The requested stock is unavailable.",
            409,
            field_errors=[
                {
                    "path": "quantity",
                    "code": "INSUFFICIENT_STOCK",
                }
            ],
        )

    reservation = Reservation(
        cart_line_id=cart_line.id,
        variant_id=cart_line.variant_id,
        location_id=location_id,
        quantity=quantity,
        state="ACTIVE",
        expires_at=expires_at,
    )
    balance.cart_held += quantity
    session.add(reservation)
    await session.flush()
    return reservation


async def release_reservation(
    session: AsyncSession,
    *,
    reservation_id: UUID,
    customer_id: UUID | None = None,
    guest_session_id: UUID | None = None,
) -> Reservation:
    reservation = await session.scalar(
        select(Reservation).where(Reservation.id == reservation_id).with_for_update()
    )
    if reservation is None:
        raise AppError(
            ErrorCode.RESOURCE_NOT_FOUND,
            "Reservation was not found.",
            404,
        )
    cart_line = await session.scalar(
        select(CartLine).where(CartLine.id == reservation.cart_line_id)
    )
    if cart_line is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Cart line was not found.", 404)
    await assert_cart_ownership(
        session,
        cart_id=cart_line.cart_id,
        customer_id=customer_id,
        guest_session_id=guest_session_id,
    )
    if reservation.state != "ACTIVE":
        return reservation

    balance = await lock_stock_balance(
        session,
        variant_id=reservation.variant_id,
        location_id=reservation.location_id,
    )
    if balance is None or balance.cart_held < reservation.quantity:
        raise RuntimeError("reservation balance invariant violated")
    balance.cart_held -= reservation.quantity
    reservation.state = "RELEASED"
    await session.flush()
    return reservation


async def renew_reservation(
    session: AsyncSession,
    *,
    reservation_id: UUID,
    customer_id: UUID | None = None,
    guest_session_id: UUID | None = None,
    now: datetime | None = None,
) -> Reservation:
    reservation = await session.scalar(
        select(Reservation).where(Reservation.id == reservation_id).with_for_update()
    )
    if reservation is None:
        raise AppError(
            ErrorCode.RESOURCE_NOT_FOUND,
            "Reservation was not found.",
            404,
        )
    cart_line = await session.scalar(
        select(CartLine).where(CartLine.id == reservation.cart_line_id)
    )
    if cart_line is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Cart line was not found.", 404)
    await assert_cart_ownership(
        session,
        cart_id=cart_line.cart_id,
        customer_id=customer_id,
        guest_session_id=guest_session_id,
    )
    now = now or utcnow()
    if reservation.state != "ACTIVE" or reservation.expires_at <= now:
        raise AppError(
            ErrorCode.INSUFFICIENT_STOCK,
            "The reservation is no longer active.",
            409,
        )
    if cart_line.updated_at <= reservation.created_at:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Cart activity is required before renewing a reservation.",
            409,
        )

    maximum_expiry = reservation.created_at + timedelta(minutes=MAX_RESERVATION_MINUTES)
    renewed_expiry = min(
        now + timedelta(minutes=DEFAULT_RESERVATION_MINUTES),
        maximum_expiry,
    )
    if renewed_expiry <= reservation.expires_at:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "The reservation has reached its renewal limit.",
            409,
        )
    reservation.expires_at = renewed_expiry
    await session.flush()
    return reservation
