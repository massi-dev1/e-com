from datetime import timedelta
from uuid import uuid4

import pytest

from app.common import utcnow
from app.models.catalog_inventory import (
    Category,
    PriceVersion,
    Product,
    ProductTranslation,
    Variant,
)
from app.services.catalog import list_public_products


@pytest.mark.asyncio
async def test_public_catalog_filters_unpublished_and_expired_prices(
    db_session,
) -> None:
    now = utcnow()

    category = Category(
        status="ACTIVE",
        label_ar="Catégorie",
        label_fr="Category",
    )
    db_session.add(category)
    await db_session.flush()

    draft_product = Product(category_id=category.id, status="DRAFT")
    archived_product = Product(category_id=category.id, status="ARCHIVED")
    active_hidden_product = Product(category_id=category.id, status="ACTIVE")
    active_visible_product = Product(category_id=category.id, status="ACTIVE")

    db_session.add_all(
        [
            draft_product,
            archived_product,
            active_hidden_product,
            active_visible_product,
        ]
    )
    await db_session.flush()

    db_session.add_all(
        [
            ProductTranslation(
                product_id=draft_product.id,
                locale="ar",
                title="Draft product",
                description="draft description",
            ),
            ProductTranslation(
                product_id=archived_product.id,
                locale="ar",
                title="Archived product",
                description="archived description",
            ),
            ProductTranslation(
                product_id=active_hidden_product.id,
                locale="ar",
                title="Hidden product",
                description="hidden description",
            ),
            ProductTranslation(
                product_id=active_visible_product.id,
                locale="ar",
                title="Visible product",
                description="visible description",
            ),
        ]
    )

    hidden_variant = Variant(
        product_id=active_hidden_product.id,
        sku=f"hidden-{uuid4()}",
        option_values={"size": "S"},
        status="INACTIVE",
    )
    visible_variant = Variant(
        product_id=active_visible_product.id,
        sku=f"visible-{uuid4()}",
        option_values={"size": "M"},
        status="ACTIVE",
    )
    expired_variant = Variant(
        product_id=active_visible_product.id,
        sku=f"expired-{uuid4()}",
        option_values={"size": "L"},
        status="ACTIVE",
    )
    future_variant = Variant(
        product_id=active_visible_product.id,
        sku=f"future-{uuid4()}",
        option_values={"size": "XL"},
        status="ACTIVE",
    )

    db_session.add_all([hidden_variant, visible_variant, expired_variant, future_variant])
    await db_session.flush()

    expired_price = PriceVersion(
        variant_id=expired_variant.id,
        customer_amount_minor=1200,
        currency="DZD",
        tax_profile_id=uuid4(),
        valid_from=now - timedelta(days=10),
        valid_to=now - timedelta(days=1),
    )
    future_price = PriceVersion(
        variant_id=future_variant.id,
        customer_amount_minor=1500,
        currency="DZD",
        tax_profile_id=uuid4(),
        valid_from=now + timedelta(days=2),
        valid_to=now + timedelta(days=5),
    )
    current_price = PriceVersion(
        variant_id=visible_variant.id,
        customer_amount_minor=2000,
        currency="DZD",
        tax_profile_id=uuid4(),
        valid_from=now - timedelta(days=1),
        valid_to=None,
    )

    db_session.add_all([expired_price, future_price, current_price])
    await db_session.commit()

    products = await list_public_products(db_session, locale="ar")

    assert {p.id for p in products} == {active_visible_product.id}

    visible_product = next(p for p in products if p.id == active_visible_product.id)
    assert len(visible_product.variants) == 1
    assert visible_product.variants[0].sku == visible_variant.sku
    assert visible_product.variants[0].price.amount_minor == 2000
    assert visible_product.variants[0].price.amount_minor != 1200
    assert visible_product.variants[0].price.amount_minor != 1500