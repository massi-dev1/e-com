import asyncio
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.common import utcnow
from app.database import SessionLocal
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
from app.services.inventory import reserve_cart_line


@pytest.mark.asyncio
async def test_at_019_only_one_cart_gets_the_last_unit(
    migrated_test_database: None,
) -> None:
    async with SessionLocal() as setup:
        category = Category(
            status="ACTIVE",
            label_ar=f"اختبار-{uuid4()}",
            label_fr=f"test-{uuid4()}",
        )
        setup.add(category)
        await setup.flush()

        product = Product(
            category_id=category.id,
            status="ACTIVE",
        )
        setup.add(product)
        await setup.flush()

        variant = Variant(
            product_id=product.id,
            sku=f"LAST-{uuid4()}",
            option_values={"size": str(uuid4())},
            status="ACTIVE",
        )
        location = StockLocation(
            code=f"LOC-{uuid4()}",
            state="ACTIVE",
            is_default=False,
        )
        customer_one = Customer(state="GUEST")
        customer_two = Customer(state="GUEST")
        setup.add_all([variant, location, customer_one, customer_two])
        await setup.flush()

        balance = StockBalance(
            variant_id=variant.id,
            location_id=location.id,
            sellable_on_hand=1,
            cart_held=0,
            order_allocated=0,
            quarantine=0,
            in_transit=0,
        )
        cart_one = Cart(customer_id=customer_one.id, state="ACTIVE")
        cart_two = Cart(customer_id=customer_two.id, state="ACTIVE")
        setup.add_all([balance, cart_one, cart_two])
        await setup.flush()

        line_one = CartLine(
            cart_id=cart_one.id,
            variant_id=variant.id,
            quantity=1,
        )
        line_two = CartLine(
            cart_id=cart_two.id,
            variant_id=variant.id,
            quantity=1,
        )
        setup.add_all([line_one, line_two])
        await setup.commit()

        balance_id = balance.id
        location_id = location.id
        line_ids = [line_one.id, line_two.id]
        customer_ids = [customer_one.id, customer_two.id]

    barrier = asyncio.Barrier(2)

    async def compete(cart_line_id, customer_id):
        async with SessionLocal() as session:
            await barrier.wait()
            try:
                reservation = await reserve_cart_line(
                    session,
                    cart_line_id=cart_line_id,
                    location_id=location_id,
                    quantity=1,
                    expires_at=utcnow() + timedelta(minutes=20),
                    customer_id=customer_id,
                )
                await session.commit()
                return ("SUCCESS", reservation.id)
            except AppError as exc:
                await session.rollback()
                return (exc.code, None)

    results = await asyncio.gather(
        compete(line_ids[0], customer_ids[0]),
        compete(line_ids[1], customer_ids[1]),
    )

    assert [result[0] for result in results].count("SUCCESS") == 1
    assert [result[0] for result in results].count(ErrorCode.INSUFFICIENT_STOCK) == 1

    async with SessionLocal() as verify:
        final_balance = await verify.get(StockBalance, balance_id)
        active_count = await verify.scalar(
            select(func.count(Reservation.id)).where(
                Reservation.variant_id == variant.id,
                Reservation.location_id == location_id,
                Reservation.state == "ACTIVE",
            )
        )

        assert final_balance is not None
        assert final_balance.sellable_on_hand == 1
        assert final_balance.cart_held == 1
        assert final_balance.order_allocated == 0
        assert active_count == 1
