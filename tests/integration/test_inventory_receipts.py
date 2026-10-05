from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError, ErrorCode
from app.models.catalog_inventory import (
    Category,
    InventoryMovement,
    Product,
    StockBalance,
    StockLocation,
    Variant,
)
from app.services.inventory import create_stock_location, receive_stock


@pytest.mark.asyncio
async def test_default_stock_location_is_replaced_without_deleting_history(
    db_session: AsyncSession,
) -> None:
    first = await create_stock_location(
        db_session,
        code=f"LOC-{uuid4()}",
        is_default=True,
    )
    second = await create_stock_location(
        db_session,
        code=f"LOC-{uuid4()}",
        is_default=True,
    )
    await db_session.refresh(first)

    assert first.is_default is False
    assert first.state == "ACTIVE"
    assert second.is_default is True


@pytest.mark.asyncio
async def test_receipt_records_movement_and_known_weighted_value(
    db_session: AsyncSession,
) -> None:
    category = Category(
        status="ACTIVE",
        label_ar="فئة",
        label_fr="Catégorie",
    )
    db_session.add(category)
    await db_session.flush()
    product = Product(category_id=category.id, status="DRAFT")
    location = StockLocation(
        code=f"REC-{uuid4()}",
        state="ACTIVE",
        is_default=False,
    )
    db_session.add_all([product, location])
    await db_session.flush()
    variant = Variant(
        product_id=product.id,
        sku=f"RCV-{uuid4()}",
        option_values={"size": "M"},
        status="ACTIVE",
    )
    db_session.add(variant)
    await db_session.flush()

    receipt = await receive_stock(
        db_session,
        variant_id=variant.id,
        location_id=location.id,
        quantity=3,
        business_key=f"receipt:{uuid4()}",
        unit_cost=Decimal("125.50"),
        currency="DZD",
        reference="Supplier invoice",
    )

    balance = await db_session.scalar(
        select(StockBalance).where(
            StockBalance.variant_id == variant.id,
            StockBalance.location_id == location.id,
        )
    )
    movement = await db_session.scalar(
        select(InventoryMovement).where(InventoryMovement.source_id == receipt.id)
    )
    assert receipt.cost_state == "KNOWN"
    assert receipt.allocated_value_minor == 37_650
    assert balance is not None
    assert balance.sellable_on_hand == 3
    assert balance.valuation_state == "KNOWN"
    assert balance.sellable_value_minor == 37_650
    assert movement is not None
    assert movement.to_bucket == "SELLABLE"
    assert movement.quantity == 3


@pytest.mark.asyncio
async def test_unknown_cost_receipt_stays_explicitly_unknown(
    db_session: AsyncSession,
) -> None:
    category = Category(
        status="ACTIVE",
        label_ar="فئة",
        label_fr="Catégorie",
    )
    db_session.add(category)
    await db_session.flush()
    product = Product(category_id=category.id, status="DRAFT")
    location = StockLocation(
        code=f"UNK-{uuid4()}",
        state="ACTIVE",
        is_default=False,
    )
    db_session.add_all([product, location])
    await db_session.flush()
    variant = Variant(
        product_id=product.id,
        sku=f"UNK-{uuid4()}",
        option_values={"size": "S"},
        status="ACTIVE",
    )
    db_session.add(variant)
    await db_session.flush()

    receipt = await receive_stock(
        db_session,
        variant_id=variant.id,
        location_id=location.id,
        quantity=2,
        business_key=f"receipt:{uuid4()}",
    )
    balance = await db_session.scalar(
        select(StockBalance).where(
            StockBalance.variant_id == variant.id,
            StockBalance.location_id == location.id,
        )
    )

    assert receipt.cost_state == "UNKNOWN"
    assert receipt.unit_cost is None
    assert balance is not None
    assert balance.sellable_on_hand == 2
    assert balance.valuation_state == "UNKNOWN"
    assert balance.sellable_value_minor is None


@pytest.mark.asyncio
async def test_repeated_receipt_business_key_is_rejected(
    db_session: AsyncSession,
) -> None:
    category = Category(
        status="ACTIVE",
        label_ar="فئة",
        label_fr="Catégorie",
    )
    db_session.add(category)
    await db_session.flush()
    product = Product(category_id=category.id, status="DRAFT")
    location = StockLocation(
        code=f"DUP-{uuid4()}",
        state="ACTIVE",
        is_default=False,
    )
    db_session.add_all([product, location])
    await db_session.flush()
    variant = Variant(
        product_id=product.id,
        sku=f"DUP-{uuid4()}",
        option_values={"size": "S"},
        status="ACTIVE",
    )
    db_session.add(variant)
    await db_session.flush()
    business_key = f"receipt:{uuid4()}"

    await receive_stock(
        db_session,
        variant_id=variant.id,
        location_id=location.id,
        quantity=1,
        business_key=business_key,
    )
    with pytest.raises(AppError) as repeated:
        await receive_stock(
            db_session,
            variant_id=variant.id,
            location_id=location.id,
            quantity=1,
            business_key=business_key,
        )
    assert repeated.value.code == ErrorCode.VERSION_CONFLICT
