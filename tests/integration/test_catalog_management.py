from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common import utcnow
from app.errors import AppError, ErrorCode
from app.models.catalog_inventory import Category, PriceVersion, Product
from app.services.catalog import (
    archive_media,
    archive_product,
    create_category,
    create_product,
    create_variant,
    publish_product,
    register_media_metadata,
    set_variant_price,
    update_category,
    update_media_scan_state,
)


@pytest.mark.asyncio
async def test_product_draft_variant_price_publish_and_archive(
    db_session: AsyncSession,
) -> None:
    category = await create_category(
        db_session,
        label_ar="منتجات",
        label_fr="Produits",
    )
    product = await create_product(
        db_session,
        category_id=category.id,
        translations={
            "ar": ("منتج", "وصف"),
            "fr": ("Produit", "Description"),
        },
    )
    variant = await create_variant(
        db_session,
        product_id=product.id,
        sku=f"sku-{uuid4()}",
        option_values={"size": "M"},
        weight_grams=250,
        low_stock_threshold=2,
    )
    await set_variant_price(
        db_session,
        variant_id=variant.id,
        customer_amount_minor=250_000,
        currency="dzd",
        tax_profile_id=uuid4(),
    )

    published = await publish_product(
        db_session,
        product_id=product.id,
        expected_version=product.version,
    )
    assert published.status == "ACTIVE"

    archived = await archive_product(
        db_session,
        product_id=product.id,
        expected_version=published.version,
    )
    assert archived.status == "ARCHIVED"


@pytest.mark.asyncio
async def test_product_cannot_publish_without_current_variant_price(
    db_session: AsyncSession,
) -> None:
    category = Category(
        status="ACTIVE",
        label_ar="فئة",
        label_fr="Catégorie",
    )
    db_session.add(category)
    await db_session.flush()
    product = await create_product(
        db_session,
        category_id=category.id,
        translations={
            "ar": ("منتج", "وصف"),
            "fr": ("Produit", "Description"),
        },
    )
    await create_variant(
        db_session,
        product_id=product.id,
        sku=f"sku-{uuid4()}",
        option_values={"size": "L"},
    )

    with pytest.raises(AppError) as failure:
        await publish_product(
            db_session,
            product_id=product.id,
            expected_version=product.version,
        )

    assert failure.value.code == ErrorCode.VALIDATION_ERROR
    await db_session.refresh(product)
    assert product.status == "DRAFT"


@pytest.mark.asyncio
async def test_price_change_closes_previous_price_without_overwriting_it(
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
    db_session.add(product)
    await db_session.flush()
    variant = await create_variant(
        db_session,
        product_id=product.id,
        sku=f"sku-{uuid4()}",
        option_values={"size": "S"},
    )
    tax_profile_id = uuid4()
    first = await set_variant_price(
        db_session,
        variant_id=variant.id,
        customer_amount_minor=1000,
        currency="DZD",
        tax_profile_id=tax_profile_id,
    )
    second = await set_variant_price(
        db_session,
        variant_id=variant.id,
        customer_amount_minor=1200,
        currency="DZD",
        tax_profile_id=tax_profile_id,
        effective_at=utcnow() + timedelta(seconds=1),
    )

    stored_prices = list(
        (
            await db_session.scalars(
                select(PriceVersion)
                .where(PriceVersion.variant_id == variant.id)
                .order_by(PriceVersion.valid_from)
            )
        ).all()
    )
    assert [price.customer_amount_minor for price in stored_prices] == [1000, 1200]
    assert stored_prices[0].valid_to == second.valid_from
    assert first.valid_to == second.valid_from


@pytest.mark.asyncio
async def test_category_update_rejects_hierarchy_cycle(
    db_session: AsyncSession,
) -> None:
    parent = await create_category(
        db_session,
        label_ar="أصل",
        label_fr="Parent",
    )
    child = await create_category(
        db_session,
        label_ar="فرع",
        label_fr="Child",
        parent_id=parent.id,
    )

    with pytest.raises(AppError) as cycle:
        await update_category(
            db_session,
            category_id=parent.id,
            expected_version=parent.version,
            label_ar=parent.label_ar,
            label_fr=parent.label_fr,
            parent_id=child.id,
        )

    assert cycle.value.code == ErrorCode.VALIDATION_ERROR


@pytest.mark.asyncio
async def test_media_metadata_starts_unpublished_pending_scan(
    db_session: AsyncSession,
) -> None:
    category = await create_category(
        db_session,
        label_ar="منتجات",
        label_fr="Produits",
    )
    product = await create_product(
        db_session,
        category_id=category.id,
        translations={"ar": ("منتج", "وصف")},
    )

    asset = await register_media_metadata(
        db_session,
        owner_type="PRODUCT",
        owner_id=product.id,
        object_key=f"catalog/{uuid4()}.jpg",
        mime_type="image/jpeg",
        size_bytes=1024,
        checksum="a" * 64,
        purpose="PRODUCT_IMAGE",
    )

    assert asset.owner_id == product.id
    assert asset.scan_state == "PENDING"

    clean = await update_media_scan_state(
        db_session,
        media_id=asset.id,
        expected_version=asset.version,
        scan_state="CLEAN",
    )
    assert clean.scan_state == "CLEAN"

    archived = await archive_media(
        db_session,
        media_id=clean.id,
        expected_version=clean.version,
    )
    assert archived.scan_state == "ARCHIVED"
