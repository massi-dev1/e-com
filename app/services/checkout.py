"""Day 3 carts, deterministic stock holds, and side-effect-free quotes."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, timedelta
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common import utcnow
from app.config import settings
from app.errors import AppError, ErrorCode
from app.models.catalog_inventory import (
    Cart,
    CartLine,
    CheckoutQuote,
    PriceVersion,
    Reservation,
    StockBalance,
    StockLocation,
    Variant,
)
from app.models.configuration import ConfigurationVersion, PolicyVersion
from app.models.engagement import Coupon
from app.models.orders_shipping import Commune, DeliveryRate, ServiceabilityRule
from app.services.inventory import DEFAULT_RESERVATION_MINUTES, available_to_sell


def _owner_filter(*, customer_id: UUID | None, guest_session_id: UUID | None):
    if (customer_id is None) == (guest_session_id is None):
        raise AppError(ErrorCode.AUTH_REQUIRED, "A customer or guest session is required.", 401)
    if customer_id is not None:
        return Cart.customer_id == customer_id
    return Cart.guest_session_id == guest_session_id


async def owned_cart(
    db: AsyncSession,
    *,
    cart_id: UUID,
    customer_id: UUID | None,
    guest_session_id: UUID | None,
    lock: bool = False,
    active_only: bool = True,
) -> Cart:
    query = select(Cart).where(
        Cart.id == cart_id,
        _owner_filter(customer_id=customer_id, guest_session_id=guest_session_id),
    )
    if active_only:
        query = query.where(Cart.state == "ACTIVE")
    if lock:
        query = query.with_for_update()
    cart = await db.scalar(query)
    if cart is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Cart was not found.", 404)
    return cart


async def cart_payload(db: AsyncSession, cart: Cart) -> dict:
    lines = list(
        (
            await db.scalars(
                select(CartLine).where(CartLine.cart_id == cart.id).order_by(CartLine.id)
            )
        ).all()
    )
    lines = [line for line in lines if line.state == "ACTIVE"]
    reservations = (
        list(
            (
                await db.scalars(
                    select(Reservation)
                    .where(
                        Reservation.cart_line_id.in_([line.id for line in lines]),
                        Reservation.state == "ACTIVE",
                    )
                    .order_by(Reservation.location_id)
                )
            ).all()
        )
        if lines
        else []
    )
    by_line: dict[UUID, list[Reservation]] = {}
    for reservation in reservations:
        by_line.setdefault(reservation.cart_line_id, []).append(reservation)
    return {
        "id": cart.id,
        "state": cart.state,
        "lines": [
            {
                "id": line.id,
                "variant_id": line.variant_id,
                "quantity": line.quantity,
                "version": line.version,
                "reservations": [
                    {
                        "id": str(item.id),
                        "location_id": str(item.location_id),
                        "quantity": item.quantity,
                        "expires_at": item.expires_at.isoformat(),
                    }
                    for item in by_line.get(line.id, [])
                ],
            }
            for line in lines
        ],
        "version": cart.version,
        "expires_at": cart.expires_at,
    }


async def _release_line_holds(db: AsyncSession, line: CartLine) -> None:
    reservations = list(
        (
            await db.scalars(
                select(Reservation)
                .where(
                    Reservation.cart_line_id == line.id,
                    Reservation.state == "ACTIVE",
                )
                .order_by(Reservation.location_id)
                .with_for_update()
            )
        ).all()
    )
    for reservation in reservations:
        balance = await db.scalar(
            select(StockBalance)
            .where(
                StockBalance.variant_id == reservation.variant_id,
                StockBalance.location_id == reservation.location_id,
            )
            .with_for_update()
        )
        if balance is None or balance.cart_held < reservation.quantity:
            raise RuntimeError("reservation balance invariant violated")
        balance.cart_held -= reservation.quantity
        reservation.state = "RELEASED"
    await db.flush()


async def _allocate_line_holds(
    db: AsyncSession, *, line: CartLine, quantity: int, expires_at
) -> None:
    balances = list(
        (
            await db.scalars(
                select(StockBalance)
                .join(StockLocation, StockLocation.id == StockBalance.location_id)
                .where(
                    StockBalance.variant_id == line.variant_id,
                    StockLocation.state == "ACTIVE",
                )
                .order_by(StockBalance.location_id)
                .with_for_update()
            )
        ).all()
    )
    remaining = quantity
    allocations: list[tuple[StockBalance, int]] = []
    for balance in balances:
        take = min(remaining, available_to_sell(balance))
        if take > 0:
            allocations.append((balance, take))
            remaining -= take
        if remaining == 0:
            break
    if remaining:
        raise AppError(
            ErrorCode.INSUFFICIENT_STOCK,
            "The requested stock is unavailable.",
            409,
            field_errors=[{"path": "quantity", "code": "INSUFFICIENT_STOCK"}],
        )
    for balance, allocated in allocations:
        balance.cart_held += allocated
        db.add(
            Reservation(
                cart_line_id=line.id,
                variant_id=line.variant_id,
                location_id=balance.location_id,
                quantity=allocated,
                state="ACTIVE",
                expires_at=expires_at,
            )
        )
    await db.flush()


async def set_cart_line(
    db: AsyncSession,
    *,
    cart_id: UUID,
    variant_id: UUID,
    quantity: int,
    expected_version: int,
    customer_id: UUID | None,
    guest_session_id: UUID | None,
) -> Cart:
    cart = await owned_cart(
        db,
        cart_id=cart_id,
        customer_id=customer_id,
        guest_session_id=guest_session_id,
        lock=True,
    )
    if cart.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The cart has changed.",
            409,
            current_version=cart.version,
        )
    variant = await db.scalar(
        select(Variant).where(Variant.id == variant_id, Variant.status == "ACTIVE")
    )
    if variant is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Active variant was not found.", 404)
    line = await db.scalar(
        select(CartLine)
        .where(CartLine.cart_id == cart.id, CartLine.variant_id == variant_id)
        .with_for_update()
    )
    if line is not None and line.quantity == quantity:
        if line.state == "ACTIVE":
            return cart
    if line is None:
        line = CartLine(cart_id=cart.id, variant_id=variant_id, quantity=quantity)
        db.add(line)
        await db.flush()
    else:
        if line.state == "ACTIVE":
            await _release_line_holds(db, line)
        line.quantity = quantity
        line.state = "ACTIVE"
        await db.flush()
    expiry = utcnow() + timedelta(minutes=DEFAULT_RESERVATION_MINUTES)
    await _allocate_line_holds(db, line=line, quantity=quantity, expires_at=expiry)
    cart.preview_revision += 1
    cart.expires_at = expiry
    await db.flush()
    return cart


async def delete_cart_line(
    db: AsyncSession,
    *,
    cart_id: UUID,
    variant_id: UUID,
    expected_version: int,
    customer_id: UUID | None,
    guest_session_id: UUID | None,
) -> Cart:
    cart = await owned_cart(
        db,
        cart_id=cart_id,
        customer_id=customer_id,
        guest_session_id=guest_session_id,
        lock=True,
    )
    if cart.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The cart has changed.",
            409,
            current_version=cart.version,
        )
    line = await db.scalar(
        select(CartLine)
        .where(CartLine.cart_id == cart.id, CartLine.variant_id == variant_id)
        .with_for_update()
    )
    if line is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Cart line was not found.", 404)
    await _release_line_holds(db, line)
    line.state = "REMOVED"
    cart.preview_revision += 1
    await db.flush()
    return cart


async def merge_carts(
    db: AsyncSession,
    *,
    target_cart_id: UUID,
    source_cart_id: UUID,
    expected_version: int,
    source_expected_version: int,
    target_customer_id: UUID | None,
    target_guest_session_id: UUID | None,
    source_customer_id: UUID | None,
    source_guest_session_id: UUID | None,
) -> tuple[Cart, list[dict]]:
    if target_cart_id == source_cart_id:
        raise AppError(ErrorCode.VALIDATION_ERROR, "Source and target carts must differ.", 422)
    # Stable lock order avoids reciprocal merge deadlocks.
    owners = {
        target_cart_id: (target_customer_id, target_guest_session_id),
        source_cart_id: (source_customer_id, source_guest_session_id),
    }
    carts: dict[UUID, Cart] = {}
    for current_id in sorted([target_cart_id, source_cart_id]):
        owner_customer_id, owner_guest_id = owners[current_id]
        carts[current_id] = await owned_cart(
            db,
            cart_id=current_id,
            customer_id=owner_customer_id,
            guest_session_id=owner_guest_id,
            lock=True,
        )
    target = carts[target_cart_id]
    source = carts[source_cart_id]
    if target.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The target cart has changed.",
            409,
            current_version=target.version,
        )
    if source.version != source_expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The source cart has changed.",
            409,
            current_version=source.version,
        )
    source_lines = list(
        (
            await db.scalars(
                select(CartLine)
                .where(CartLine.cart_id == source.id, CartLine.state == "ACTIVE")
                .order_by(CartLine.id)
            )
        ).all()
    )
    conflicts: list[dict] = []
    for source_line in source_lines:
        try:
            async with db.begin_nested():
                current = await db.scalar(
                    select(CartLine).where(
                        CartLine.cart_id == target.id,
                        CartLine.variant_id == source_line.variant_id,
                        CartLine.state == "ACTIVE",
                    )
                )
                desired = source_line.quantity + (current.quantity if current else 0)
                await _release_line_holds(db, source_line)
                target = await set_cart_line(
                    db,
                    cart_id=target.id,
                    variant_id=source_line.variant_id,
                    quantity=desired,
                    expected_version=target.version,
                    customer_id=target_customer_id,
                    guest_session_id=target_guest_session_id,
                )
                source_line.state = "REMOVED"
                source.preview_revision += 1
                await db.flush()
        except AppError as exc:
            if exc.code != ErrorCode.INSUFFICIENT_STOCK:
                raise
            conflicts.append(
                {
                    "variant_id": str(source_line.variant_id),
                    "code": "INSUFFICIENT_STOCK",
                    "source_quantity": source_line.quantity,
                }
            )
    remaining = await db.scalar(
        select(func.count())
        .select_from(CartLine)
        .where(CartLine.cart_id == source.id, CartLine.state == "ACTIVE")
    )
    if not remaining:
        source.state = "ABANDONED"
    await db.flush()
    return target, conflicts


def largest_remainder(total: int, amounts: list[tuple[str, int]]) -> dict[str, int]:
    """Allocate integer minor units exactly, with stable line-id tie breaking."""
    basis = sum(amount for _, amount in amounts)
    if total <= 0 or basis <= 0:
        return {key: 0 for key, _ in amounts}
    exact = [(key, Decimal(total) * Decimal(amount) / Decimal(basis)) for key, amount in amounts]
    result = {key: int(value) for key, value in exact}
    remainder = total - sum(result.values())
    ranked = sorted(exact, key=lambda item: (-(item[1] - int(item[1])), item[0]))
    for key, _ in ranked[:remainder]:
        result[key] += 1
    return result


def _rate_total(rate: DeliveryRate, weight: int) -> int:
    extra_units = 0
    if rate.weight_min_grams is not None and weight > rate.weight_min_grams:
        extra_units = (weight - rate.weight_min_grams + 999) // 1000
    return (
        rate.base_amount_minor
        + extra_units * rate.extra_weight_amount_minor
        + rate.cod_amount_minor
        + rate.insurance_amount_minor
    )


async def create_quote(
    db: AsyncSession,
    *,
    cart_id: UUID,
    expected_version: int,
    destination_commune_id: UUID,
    delivery_method: str,
    coupon_id: UUID | None,
    cod: bool,
    customer_id: UUID | None,
    guest_session_id: UUID | None,
) -> CheckoutQuote:
    cart = await owned_cart(
        db,
        cart_id=cart_id,
        customer_id=customer_id,
        guest_session_id=guest_session_id,
        lock=False,
    )
    if cart.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The cart has changed.",
            409,
            current_version=cart.version,
        )
    now = utcnow()
    commune = await db.scalar(
        select(Commune).where(
            Commune.id == destination_commune_id,
            or_(Commune.valid_to.is_(None), Commune.valid_to > now),
        )
    )
    if commune is None:
        raise AppError("SHIPPING_UNAVAILABLE", "Destination commune is unsupported.", 422)
    rows = (
        await db.execute(
            select(CartLine, Variant, PriceVersion)
            .join(Variant, Variant.id == CartLine.variant_id)
            .join(
                PriceVersion,
                and_(
                    PriceVersion.variant_id == Variant.id,
                    PriceVersion.valid_from <= now,
                    or_(PriceVersion.valid_to.is_(None), PriceVersion.valid_to > now),
                ),
            )
            .where(
                CartLine.cart_id == cart.id,
                CartLine.state == "ACTIVE",
                Variant.status == "ACTIVE",
            )
            .order_by(CartLine.id)
        )
    ).all()
    if not rows:
        raise AppError(ErrorCode.VALIDATION_ERROR, "The cart is empty.", 422)
    reservations = list(
        (
            await db.scalars(
                select(Reservation).where(
                    Reservation.cart_line_id.in_([line.id for line, _, _ in rows]),
                    Reservation.state == "ACTIVE",
                    Reservation.expires_at > now,
                )
            )
        ).all()
    )
    held = {line.id: 0 for line, _, _ in rows}
    for reservation in reservations:
        held[reservation.cart_line_id] += reservation.quantity
    if any(held[line.id] != line.quantity for line, _, _ in rows):
        raise AppError(ErrorCode.INSUFFICIENT_STOCK, "A cart reservation has expired.", 409)
    currencies = {price.currency for _, _, price in rows}
    if len(currencies) != 1:
        raise AppError(ErrorCode.VALIDATION_ERROR, "Cart currencies do not match.", 409)
    currency = currencies.pop()
    weight = sum((variant.weight_grams or 0) * line.quantity for line, variant, _ in rows)

    service_rules = list(
        (
            await db.scalars(
                select(ServiceabilityRule)
                .where(
                    ServiceabilityRule.destination_area_id == destination_commune_id,
                    ServiceabilityRule.delivery_method == delivery_method,
                    ServiceabilityRule.state == "PUBLISHED",
                    ServiceabilityRule.effective_from <= now,
                    or_(
                        ServiceabilityRule.effective_to.is_(None),
                        ServiceabilityRule.effective_to > now,
                    ),
                    or_(
                        ServiceabilityRule.weight_min_grams.is_(None),
                        ServiceabilityRule.weight_min_grams <= weight,
                    ),
                    or_(
                        ServiceabilityRule.weight_max_grams.is_(None),
                        ServiceabilityRule.weight_max_grams >= weight,
                    ),
                    or_(not cod, ServiceabilityRule.cod_supported.is_(True)),
                )
                .order_by(ServiceabilityRule.id)
            )
        ).all()
    )
    if len(service_rules) != 1:
        message = (
            "Shipping configuration is ambiguous."
            if service_rules
            else "Destination is not serviceable."
        )
        raise AppError("SHIPPING_UNAVAILABLE", message, 422)
    rule = service_rules[0]
    rate_filter = (
        DeliveryRate.destination_area_id == destination_commune_id,
        DeliveryRate.delivery_method == delivery_method,
        DeliveryRate.currency == currency,
        DeliveryRate.state == "PUBLISHED",
        DeliveryRate.effective_from <= now,
        or_(DeliveryRate.effective_to.is_(None), DeliveryRate.effective_to > now),
        or_(DeliveryRate.weight_min_grams.is_(None), DeliveryRate.weight_min_grams <= weight),
        or_(DeliveryRate.weight_max_grams.is_(None), DeliveryRate.weight_max_grams >= weight),
    )
    customer_rates = list(
        (
            await db.scalars(
                select(DeliveryRate)
                .where(DeliveryRate.kind == "CUSTOMER", *rate_filter)
                .order_by(DeliveryRate.is_fallback, DeliveryRate.id)
            )
        ).all()
    )
    direct_customer = [rate for rate in customer_rates if not rate.is_fallback]
    selected_customer = direct_customer or [rate for rate in customer_rates if rate.is_fallback]
    if len(selected_customer) != 1:
        message = (
            "Shipping rate configuration is ambiguous."
            if selected_customer
            else "No published delivery rate is available."
        )
        raise AppError("SHIPPING_RATE_UNAVAILABLE", message, 422)
    customer_rate = selected_customer[0]
    courier_rates = list(
        (
            await db.scalars(
                select(DeliveryRate)
                .where(
                    DeliveryRate.kind == "COURIER_ESTIMATE",
                    DeliveryRate.courier_account_id == rule.courier_account_id,
                    *rate_filter,
                )
                .order_by(DeliveryRate.is_fallback, DeliveryRate.id)
            )
        ).all()
    )
    direct_courier = [rate for rate in courier_rates if not rate.is_fallback]
    selected_courier = direct_courier or [rate for rate in courier_rates if rate.is_fallback]
    if len(selected_courier) > 1:
        raise AppError("SHIPPING_RATE_UNAVAILABLE", "Courier rate configuration is ambiguous.", 422)
    courier_rate = selected_courier[0] if selected_courier else None
    if rule.courier_account_id is not None and courier_rate is None:
        raise AppError(
            "SHIPPING_RATE_UNAVAILABLE",
            "No courier estimate or published fallback is available.",
            422,
        )

    line_values = [
        (str(line.id), price.customer_amount_minor * line.quantity) for line, _, price in rows
    ]
    items_total = sum(value for _, value in line_values)
    discount = 0
    coupon = None
    if coupon_id is not None:
        coupon = await db.scalar(select(Coupon).where(Coupon.id == coupon_id).with_for_update())
        if (
            coupon is None
            or coupon.state != "ACTIVE"
            or (coupon.expires_at is not None and coupon.expires_at <= now)
            or (coupon.customer_id is not None and coupon.customer_id != customer_id)
            or (coupon.currency is not None and coupon.currency != currency)
            or (
                coupon.minimum_basket_minor is not None
                and items_total < coupon.minimum_basket_minor
            )
        ):
            raise AppError("COUPON_INVALID", "Coupon is not available for this cart.", 422)
        if coupon.value_type == "FIXED":
            discount = min(items_total, coupon.value_minor or 0)
        else:
            discount = int(
                (Decimal(items_total) * (coupon.rate or Decimal("0"))).quantize(
                    Decimal("1"), rounding=ROUND_HALF_UP
                )
            )
            if coupon.cap_minor is not None:
                discount = min(discount, coupon.cap_minor)
    allocations = largest_remainder(discount, line_values)

    tax_config = await db.scalar(
        select(ConfigurationVersion).where(
            ConfigurationVersion.family == "TAX",
            ConfigurationVersion.status == "PUBLISHED",
            ConfigurationVersion.effective_at <= now,
        )
    )
    tax_rate = Decimal(str((tax_config.payload if tax_config else {}).get("rate", "0")))
    if tax_rate < 0 or tax_rate > 1:
        raise AppError(
            ErrorCode.SETTINGS_INCOMPLETE, "Published tax configuration is invalid.", 409
        )
    taxable = items_total - discount
    tax_total = int((Decimal(taxable) * tax_rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    delivery_total = _rate_total(customer_rate, weight)
    courier_estimate = _rate_total(courier_rate, weight) if courier_rate else None
    line_snapshot = {
        "items": [
            {
                "line_id": str(line.id),
                "variant_id": str(line.variant_id),
                "quantity": line.quantity,
                "unit_price_minor": price.customer_amount_minor,
                "price_version_id": str(price.id),
                "discount_minor": allocations[str(line.id)],
                "line_total_minor": price.customer_amount_minor * line.quantity
                - allocations[str(line.id)],
            }
            for line, _, price in rows
        ],
        "coupon_id": str(coupon.id) if coupon else None,
    }
    delivery_snapshot = {
        "destination_commune_id": str(destination_commune_id),
        "delivery_method": delivery_method,
        "weight_grams": weight,
        "serviceability_rule_id": str(rule.id),
        "customer_rate_id": str(customer_rate.id),
        "customer_rate_source": "FALLBACK" if customer_rate.is_fallback else "PUBLISHED_RATE",
        "courier_rate_id": str(courier_rate.id) if courier_rate else None,
        "courier_rate_source": (
            "FALLBACK" if courier_rate and courier_rate.is_fallback else "PUBLISHED_RATE"
        )
        if courier_rate
        else None,
    }
    policies = list(
        (
            await db.scalars(
                select(PolicyVersion).where(
                    PolicyVersion.status == "PUBLISHED",
                    PolicyVersion.effective_at <= now,
                )
            )
        ).all()
    )
    request_snapshot = {
        "destination_commune_id": str(destination_commune_id),
        "delivery_method": delivery_method,
        "coupon_id": str(coupon_id) if coupon_id else None,
        "cod": cod,
    }
    rate_versions = {
        "serviceability": {"id": str(rule.id), "version": rule.version},
        "customer": {"id": str(customer_rate.id), "version": customer_rate.version},
        "courier": (
            {"id": str(courier_rate.id), "version": courier_rate.version} if courier_rate else None
        ),
    }
    policy_versions = {item.kind: str(item.id) for item in policies}
    configuration_versions = {"tax": str(tax_config.id) if tax_config else None}
    expires_at = min(
        [now + timedelta(minutes=15)]
        + [item.expires_at for item in reservations]
        + [
            value
            for value in [
                rule.effective_to,
                customer_rate.effective_to,
                courier_rate.effective_to if courier_rate else None,
            ]
            if value is not None
        ]
    )
    canonical = {
        "cart_id": str(cart.id),
        "cart_version": cart.version,
        "line_snapshot": line_snapshot,
        "delivery_snapshot": delivery_snapshot,
        "request_snapshot": request_snapshot,
        "rate_versions": rate_versions,
        "policy_versions": policy_versions,
        "configuration_versions": configuration_versions,
        "items_total_minor": items_total,
        "delivery_total_minor": delivery_total,
        "courier_estimate_minor": courier_estimate,
        "tax_total_minor": tax_total,
        "discount_total_minor": discount,
        "grand_total_minor": taxable + tax_total + delivery_total,
        "currency": currency,
        "expires_at": expires_at.astimezone(UTC).isoformat(),
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()
    quote_hash = hashlib.sha256(encoded).hexdigest()
    existing = await db.scalar(select(CheckoutQuote).where(CheckoutQuote.quote_hash == quote_hash))
    if existing is not None:
        return existing
    signature = hmac.new(
        settings.session_secret.get_secret_value().encode(), encoded, hashlib.sha256
    ).hexdigest()
    quote = CheckoutQuote(
        cart_id=cart.id,
        cart_version=cart.version,
        items_total_minor=items_total,
        delivery_total_minor=delivery_total,
        courier_estimate_minor=courier_estimate,
        tax_total_minor=tax_total,
        discount_total_minor=discount,
        grand_total_minor=taxable + tax_total + delivery_total,
        currency=currency,
        line_snapshot=line_snapshot,
        delivery_snapshot=delivery_snapshot,
        request_snapshot=request_snapshot,
        rate_versions=rate_versions,
        policy_versions=policy_versions,
        configuration_versions=configuration_versions,
        expires_at=expires_at,
        quote_hash=quote_hash,
        signature=signature,
    )
    db.add(quote)
    await db.flush()
    return quote
