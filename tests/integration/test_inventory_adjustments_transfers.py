"""Day 2 adjustment and two-stage transfer contract tests."""

from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError, ErrorCode
from app.models.catalog_inventory import Category, Product, StockBalance, StockLocation, Variant
from app.models.identity import User
from app.services.inventory import (
    adjust_stock,
    dispatch_transfer,
    receive_stock,
    receive_transfer,
)


async def _stock_graph(db: AsyncSession):
    category = Category(status="ACTIVE", label_ar="فئة", label_fr="Catégorie")
    actor = User(
        email=f"inventory.{uuid4()}@example.test",
        account_type="OWNER",
        state="ACTIVE",
    )
    db.add_all([category, actor])
    await db.flush()
    product = Product(category_id=category.id, status="DRAFT")
    source = StockLocation(code=f"SRC-{uuid4()}", state="ACTIVE", is_default=False)
    destination = StockLocation(code=f"DST-{uuid4()}", state="ACTIVE", is_default=False)
    db.add_all([product, source, destination])
    await db.flush()
    variant = Variant(
        product_id=product.id,
        sku=f"TR-{uuid4()}",
        option_values={"size": "M"},
        status="ACTIVE",
    )
    db.add(variant)
    await db.flush()
    await receive_stock(
        db,
        variant_id=variant.id,
        location_id=source.id,
        quantity=10,
        business_key=f"receipt:{uuid4()}",
        unit_cost=Decimal("1.00"),
        currency="DZD",
    )
    return actor, variant, source, destination


@pytest.mark.asyncio
async def test_adjustment_requires_available_stock_and_appends_movement(
    db_session: AsyncSession,
) -> None:
    actor, variant, source, _ = await _stock_graph(db_session)
    movement = await adjust_stock(
        db_session,
        variant_id=variant.id,
        location_id=source.id,
        bucket="SELLABLE",
        quantity_delta=-3,
        business_key=f"adjust:{uuid4()}",
        reason="Verified physical count",
        actor_user_id=actor.id,
    )
    balance = await db_session.scalar(
        select(StockBalance).where(
            StockBalance.variant_id == variant.id,
            StockBalance.location_id == source.id,
        )
    )
    assert movement.source_type == "ADJUSTMENT"
    assert movement.from_bucket == "SELLABLE"
    assert movement.quantity == 3
    assert movement.reason == "Verified physical count"
    assert balance is not None
    assert balance.sellable_on_hand == 7
    assert balance.sellable_value_minor == 700

    with pytest.raises(AppError) as failure:
        await adjust_stock(
            db_session,
            variant_id=variant.id,
            location_id=source.id,
            bucket="SELLABLE",
            quantity_delta=-8,
            business_key=f"adjust:{uuid4()}",
            reason="Invalid count",
            actor_user_id=actor.id,
        )
    assert failure.value.code == ErrorCode.INSUFFICIENT_STOCK


@pytest.mark.asyncio
async def test_transfer_requires_dispatch_then_destination_receipt(
    db_session: AsyncSession,
) -> None:
    actor, variant, source, destination = await _stock_graph(db_session)
    transfer_id = uuid4()
    dispatch = await dispatch_transfer(
        db_session,
        transfer_id=transfer_id,
        variant_id=variant.id,
        source_location_id=source.id,
        destination_location_id=destination.id,
        quantity=4,
        business_key=f"transfer-dispatch:{uuid4()}",
        reason="Replenish destination",
        actor_user_id=actor.id,
    )
    source_balance = await db_session.scalar(
        select(StockBalance).where(
            StockBalance.variant_id == variant.id,
            StockBalance.location_id == source.id,
        )
    )
    assert dispatch.source_type == "TRANSFER_DISPATCH"
    assert source_balance is not None
    assert source_balance.sellable_on_hand == 6
    assert source_balance.in_transit == 4
    assert source_balance.sellable_value_minor == 600
    assert source_balance.transit_value_minor == 400

    receipt = await receive_transfer(
        db_session,
        transfer_id=transfer_id,
        business_key=f"transfer-receipt:{uuid4()}",
        reason="Counted at destination",
        actor_user_id=actor.id,
    )
    destination_balance = await db_session.scalar(
        select(StockBalance).where(
            StockBalance.variant_id == variant.id,
            StockBalance.location_id == destination.id,
        )
    )
    assert receipt.source_type == "TRANSFER_RECEIPT"
    assert source_balance.in_transit == 0
    assert source_balance.transit_value_minor == 0
    assert destination_balance is not None
    assert destination_balance.sellable_on_hand == 4
    assert destination_balance.valuation_state == "KNOWN"
    assert destination_balance.sellable_value_minor == 400

    with pytest.raises(AppError) as repeated:
        await receive_transfer(
            db_session,
            transfer_id=transfer_id,
            business_key=f"transfer-receipt:{uuid4()}",
            reason=None,
            actor_user_id=actor.id,
        )
    assert repeated.value.code == ErrorCode.VERSION_CONFLICT
