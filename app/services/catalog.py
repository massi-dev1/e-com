"""Small catalog read foundations used by later public and admin services."""

import uuid
from datetime import datetime

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common import utcnow
from app.models.catalog_inventory import PriceVersion, Product, Variant


async def get_active_product(session: AsyncSession, product_id: uuid.UUID) -> Product | None:
    return await session.scalar(
        select(Product).where(Product.id == product_id, Product.status == "ACTIVE")
    )


async def get_active_variant(session: AsyncSession, variant_id: uuid.UUID) -> Variant | None:
    return await session.scalar(
        select(Variant)
        .join(Product, Product.id == Variant.product_id)
        .where(
            Variant.id == variant_id,
            Variant.status == "ACTIVE",
            Product.status == "ACTIVE",
        )
    )


async def get_current_price(
    session: AsyncSession,
    variant_id: uuid.UUID,
    *,
    at: datetime | None = None,
) -> PriceVersion | None:
    at = at or utcnow()
    return await session.scalar(
        select(PriceVersion).where(
            PriceVersion.variant_id == variant_id,
            PriceVersion.valid_from <= at,
            or_(PriceVersion.valid_to.is_(None), PriceVersion.valid_to > at),
        )
    )
