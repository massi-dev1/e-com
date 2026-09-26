"""Inventory availability and row-lock foundations."""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.catalog_inventory import StockBalance


def available_to_sell(balance: StockBalance) -> int:
    available = balance.sellable_on_hand - balance.cart_held - balance.order_allocated
    if available < 0:
        raise RuntimeError("stock balance invariant violated")
    return available


async def lock_stock_balance(
    session: AsyncSession,
    *,
    variant_id: uuid.UUID,
    location_id: uuid.UUID,
) -> StockBalance | None:
    """Lock one balance; multi-row callers must sort IDs before calling."""
    return await session.scalar(
        select(StockBalance)
        .where(
            StockBalance.variant_id == variant_id,
            StockBalance.location_id == location_id,
        )
        .with_for_update()
    )
