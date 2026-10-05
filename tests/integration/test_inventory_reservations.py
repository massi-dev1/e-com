from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.common import utcnow
from app.errors import AppError, ErrorCode
from app.models.catalog_inventory import (
    Cart,
    CartLine,
    Category,
    Product,
    Reservation,
    StockBalance,
    StockLocation,
    Variant,
)
from app.models.identity import Customer
from app.services.inventory import (
    expire_reservations,
    release_reservation,
    renew_reservation,
)


async def _reservation_graph(
    db_session: AsyncSession,
    *,
    expires_at,
) -> tuple[Reservation, CartLine, Cart, Customer, StockBalance]:
    category = Category(
        status="ACTIVE",
        label_ar="فئة",
        label_fr="Catégorie",
    )
    db_session.add(category)
    await db_session.flush()
    product = Product(category_id=category.id, status="ACTIVE")
    location = StockLocation(
        code=f"RES-{uuid4()}",
        state="ACTIVE",
        is_default=False,
    )
    customer = Customer(state="ACTIVE")
    db_session.add_all([product, location, customer])
    await db_session.flush()
    variant = Variant(
        product_id=product.id,
        sku=f"RES-{uuid4()}",
        option_values={"size": "M"},
        status="ACTIVE",
    )
    db_session.add(variant)
    await db_session.flush()
    cart = Cart(customer_id=customer.id, state="ACTIVE")
    balance = StockBalance(
        variant_id=variant.id,
        location_id=location.id,
        sellable_on_hand=3,
        cart_held=1,
        order_allocated=0,
        quarantine=0,
        in_transit=0,
    )
    db_session.add_all([cart, balance])
    await db_session.flush()
    cart_line = CartLine(
        cart_id=cart.id,
        variant_id=variant.id,
        quantity=1,
    )
    db_session.add(cart_line)
    await db_session.flush()
    reservation = Reservation(
        cart_line_id=cart_line.id,
        variant_id=variant.id,
        location_id=location.id,
        quantity=1,
        state="ACTIVE",
        expires_at=expires_at,
    )
    db_session.add(reservation)
    await db_session.flush()
    return reservation, cart_line, cart, customer, balance


@pytest.mark.asyncio
async def test_expiry_worker_releases_expired_holds(
    db_session: AsyncSession,
) -> None:
    now = utcnow()
    reservation, _, _, _, balance = await _reservation_graph(
        db_session,
        expires_at=now - timedelta(seconds=1),
    )

    expired_count = await expire_reservations(db_session, now=now)

    assert expired_count >= 1
    assert reservation.state == "EXPIRED"
    assert balance.cart_held == 0


@pytest.mark.asyncio
async def test_reservation_renewal_requires_owned_cart_activity_and_is_capped(
    db_session: AsyncSession,
) -> None:
    now = utcnow()
    reservation, cart_line, _, customer, _ = await _reservation_graph(
        db_session,
        expires_at=now + timedelta(minutes=15),
    )
    cart_line.updated_at = reservation.created_at + timedelta(seconds=1)

    renewed = await renew_reservation(
        db_session,
        reservation_id=reservation.id,
        customer_id=customer.id,
        now=now,
    )

    assert renewed.expires_at <= renewed.created_at + timedelta(minutes=30)
    assert renewed.expires_at > now + timedelta(minutes=19)


@pytest.mark.asyncio
async def test_reservation_renewal_rejects_wrong_owner(
    db_session: AsyncSession,
) -> None:
    reservation, _, _, _, _ = await _reservation_graph(
        db_session,
        expires_at=utcnow() + timedelta(minutes=20),
    )

    with pytest.raises(AppError) as denied:
        await renew_reservation(
            db_session,
            reservation_id=reservation.id,
            customer_id=uuid4(),
        )

    assert denied.value.code == ErrorCode.RESOURCE_NOT_FOUND


@pytest.mark.asyncio
async def test_reservation_release_releases_stock_for_cart_owner(
    db_session: AsyncSession,
) -> None:
    reservation, _, _, customer, balance = await _reservation_graph(
        db_session,
        expires_at=utcnow() + timedelta(minutes=20),
    )

    released = await release_reservation(
        db_session,
        reservation_id=reservation.id,
        customer_id=customer.id,
    )

    assert released.state == "RELEASED"
    assert balance.cart_held == 0
