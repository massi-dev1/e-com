"""Public and internal catalog read services."""

import re
import uuid
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.common import Money, utcnow
from app.errors import AppError, ErrorCode
from app.models.catalog_inventory import (
    Category,
    MediaAsset,
    PriceVersion,
    Product,
    ProductTranslation,
    StockBalance,
    Variant,
)
from app.models.configuration import BusinessProfile, ConfigurationVersion
from app.schemas.catalog import PublicCategory, PublicMedia, PublicProduct, PublicVariant

ALLOWED_MEDIA_TYPES = {"image/jpeg", "image/png", "image/webp", "application/pdf"}
MAX_MEDIA_BYTES = 10 * 1024 * 1024
ALLOWED_MEDIA_PURPOSES = {"PRODUCT_IMAGE", "VARIANT_IMAGE", "PRODUCT_DOCUMENT"}


async def create_category(
    session: AsyncSession,
    *,
    label_ar: str,
    label_fr: str,
    parent_id: UUID | None = None,
) -> Category:
    if not label_ar.strip() or not label_fr.strip():
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Arabic and French category labels are required.",
            422,
        )
    if parent_id is not None:
        parent = await session.scalar(
            select(Category).where(
                Category.id == parent_id,
                Category.status == "ACTIVE",
            )
        )
        if parent is None:
            raise AppError(
                ErrorCode.RESOURCE_NOT_FOUND,
                "Active parent category was not found.",
                404,
            )
    category = Category(
        parent_id=parent_id,
        status="ACTIVE",
        label_ar=label_ar.strip(),
        label_fr=label_fr.strip(),
    )
    session.add(category)
    await session.flush()
    return category


async def update_category(
    session: AsyncSession,
    *,
    category_id: UUID,
    expected_version: int,
    label_ar: str,
    label_fr: str,
    parent_id: UUID | None,
) -> Category:
    category = await session.scalar(
        select(Category).where(Category.id == category_id).with_for_update()
    )
    if category is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Category was not found.", 404)
    if category.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The category has changed.",
            409,
            current_version=category.version,
        )
    if category.status == "ARCHIVED":
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Archived categories cannot be edited.",
            409,
        )
    if not label_ar.strip() or not label_fr.strip() or parent_id == category.id:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Category labels are required and a category cannot parent itself.",
            422,
        )
    if parent_id is not None:
        parent = await session.scalar(
            select(Category).where(
                Category.id == parent_id,
                Category.status == "ACTIVE",
            )
        )
        if parent is None:
            raise AppError(
                ErrorCode.RESOURCE_NOT_FOUND,
                "Active parent category was not found.",
                404,
            )
        descendants = (
            select(Category.id)
            .where(Category.parent_id == category.id)
            .cte(name="category_descendants", recursive=True)
        )
        descendants = descendants.union(
            select(Category.id).join(
                descendants,
                Category.parent_id == descendants.c.id,
            )
        )
        if await session.scalar(
            select(descendants.c.id).where(descendants.c.id == parent_id).limit(1)
        ):
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "A category cannot be moved beneath one of its descendants.",
                422,
            )
    category.label_ar = label_ar.strip()
    category.label_fr = label_fr.strip()
    category.parent_id = parent_id
    await session.flush()
    return category


async def archive_category(
    session: AsyncSession,
    *,
    category_id: UUID,
    expected_version: int,
) -> Category:
    category = await session.scalar(
        select(Category).where(Category.id == category_id).with_for_update()
    )
    if category is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Category was not found.", 404)
    if category.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The category has changed.",
            409,
            current_version=category.version,
        )
    category.status = "ARCHIVED"
    await session.flush()
    return category


async def list_categories(
    session: AsyncSession,
    *,
    limit: int = 25,
    after_id: UUID | None = None,
    status: str | None = None,
    search: str | None = None,
) -> list[Category]:
    query = select(Category).order_by(Category.id).limit(limit)
    if after_id is not None:
        query = query.where(Category.id > after_id)
    if status is not None:
        query = query.where(Category.status == status.upper())
    if search and search.strip():
        term = f"%{search.strip()}%"
        query = query.where(or_(Category.label_ar.ilike(term), Category.label_fr.ilike(term)))
    return list((await session.scalars(query)).all())


async def get_category(session: AsyncSession, category_id: UUID) -> Category:
    category = await session.get(Category, category_id)
    if category is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Category was not found.", 404)
    return category


async def list_public_categories(
    session: AsyncSession,
    *,
    locale: str = "ar",
    limit: int = 25,
    after_id: UUID | None = None,
    search: str | None = None,
) -> list[PublicCategory]:
    if locale not in {"ar", "fr"}:
        raise ValueError("locale must be 'ar' or 'fr'")
    query = (
        select(Category)
        .where(Category.status == "ACTIVE")
        .order_by(Category.id)
        .limit(limit)
    )
    if after_id is not None:
        query = query.where(Category.id > after_id)
    if search and search.strip():
        label = Category.label_ar if locale == "ar" else Category.label_fr
        query = query.where(label.ilike(f"%{search.strip()}%"))
    categories = list((await session.scalars(query)).all())
    return [
        PublicCategory(
            id=item.id,
            parent_id=item.parent_id,
            label=item.label_ar if locale == "ar" else item.label_fr,
        )
        for item in categories
    ]


async def create_product(
    session: AsyncSession,
    *,
    category_id: UUID,
    translations: dict[str, tuple[str, str]],
) -> Product:
    category = await session.scalar(
        select(Category).where(
            Category.id == category_id,
            Category.status == "ACTIVE",
        )
    )
    if category is None:
        raise AppError(
            ErrorCode.RESOURCE_NOT_FOUND,
            "Active category was not found.",
            404,
        )
    if not translations or any(
        locale not in {"ar", "fr"} or not title.strip() or not description.strip()
        for locale, (title, description) in translations.items()
    ):
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Product translations must use Arabic or French and contain text.",
            422,
        )
    product = Product(category_id=category_id, status="DRAFT")
    session.add(product)
    await session.flush()
    session.add_all(
        [
            ProductTranslation(
                product_id=product.id,
                locale=locale,
                title=title.strip(),
                description=description.strip(),
            )
            for locale, (title, description) in translations.items()
        ]
    )
    await session.flush()
    return product


async def update_product(
    session: AsyncSession,
    *,
    product_id: UUID,
    expected_version: int,
    category_id: UUID,
) -> Product:
    product = await session.scalar(
        select(Product).where(Product.id == product_id).with_for_update()
    )
    if product is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Product was not found.", 404)
    if product.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The product has changed.",
            409,
            current_version=product.version,
        )
    if product.status == "ARCHIVED":
        raise AppError(ErrorCode.VALIDATION_ERROR, "Archived products cannot be edited.", 409)
    category = await session.scalar(
        select(Category).where(Category.id == category_id, Category.status == "ACTIVE")
    )
    if category is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Active category was not found.", 404)
    product.category_id = category_id
    await session.flush()
    return product


async def list_products(
    session: AsyncSession,
    *,
    limit: int = 25,
    after_id: UUID | None = None,
    status: str | None = None,
    category_id: UUID | None = None,
    search: str | None = None,
) -> list[Product]:
    query = select(Product).order_by(Product.id).limit(limit)
    if after_id is not None:
        query = query.where(Product.id > after_id)
    if status is not None:
        query = query.where(Product.status == status.upper())
    if category_id is not None:
        query = query.where(Product.category_id == category_id)
    if search and search.strip():
        term = f"%{search.strip()}%"
        query = query.where(
            Product.id.in_(
                select(ProductTranslation.product_id).where(
                    or_(
                        ProductTranslation.title.ilike(term),
                        ProductTranslation.description.ilike(term),
                    )
                )
            )
        )
    return list((await session.scalars(query)).all())


async def get_product(session: AsyncSession, product_id: UUID) -> Product:
    product = await session.scalar(
        select(Product)
        .where(Product.id == product_id)
        .options(
            selectinload(Product.translations),
            selectinload(Product.variants).selectinload(Variant.prices),
        )
    )
    if product is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Product was not found.", 404)
    return product


async def create_variant(
    session: AsyncSession,
    *,
    product_id: UUID,
    sku: str,
    option_values: dict[str, str],
    weight_grams: int | None = None,
    length_mm: int | None = None,
    width_mm: int | None = None,
    height_mm: int | None = None,
    low_stock_threshold: int | None = None,
) -> Variant:
    product = await session.scalar(
        select(Product).where(Product.id == product_id).with_for_update()
    )
    if product is None or product.status == "ARCHIVED":
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Product was not found.", 404)
    if not sku.strip() or not option_values:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "SKU and variant options are required.",
            422,
        )
    if any(
        value is not None and value <= 0 for value in (weight_grams, length_mm, width_mm, height_mm)
    ) or (low_stock_threshold is not None and low_stock_threshold < 0):
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Variant dimensions must be positive and stock threshold nonnegative.",
            422,
        )
    variant = Variant(
        product_id=product_id,
        sku=sku.strip(),
        option_values=option_values,
        weight_grams=weight_grams,
        length_mm=length_mm,
        width_mm=width_mm,
        height_mm=height_mm,
        low_stock_threshold=low_stock_threshold,
        status="ACTIVE",
    )
    session.add(variant)
    await session.flush()
    return variant


async def update_variant(
    session: AsyncSession,
    *,
    variant_id: UUID,
    expected_version: int,
    sku: str,
    option_values: dict[str, str],
    weight_grams: int | None = None,
    length_mm: int | None = None,
    width_mm: int | None = None,
    height_mm: int | None = None,
    low_stock_threshold: int | None = None,
) -> Variant:
    variant = await session.scalar(
        select(Variant).where(Variant.id == variant_id).with_for_update()
    )
    if variant is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Variant was not found.", 404)
    if variant.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The variant has changed.",
            409,
            current_version=variant.version,
        )
    if variant.status != "ACTIVE":
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Only active variants can be edited.",
            409,
        )
    if not sku.strip() or not option_values:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "SKU and variant options are required.",
            422,
        )
    if any(
        value is not None and value <= 0 for value in (weight_grams, length_mm, width_mm, height_mm)
    ) or (low_stock_threshold is not None and low_stock_threshold < 0):
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Variant dimensions must be positive and stock threshold nonnegative.",
            422,
        )
    variant.sku = sku.strip()
    variant.option_values = option_values
    variant.weight_grams = weight_grams
    variant.length_mm = length_mm
    variant.width_mm = width_mm
    variant.height_mm = height_mm
    variant.low_stock_threshold = low_stock_threshold
    await session.flush()
    return variant


async def archive_variant(
    session: AsyncSession,
    *,
    variant_id: UUID,
    expected_version: int,
) -> Variant:
    variant = await session.scalar(
        select(Variant).where(Variant.id == variant_id).with_for_update()
    )
    if variant is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Variant was not found.", 404)
    if variant.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The variant has changed.",
            409,
            current_version=variant.version,
        )
    variant.status = "ARCHIVED"
    await session.flush()
    return variant


async def list_variants(
    session: AsyncSession,
    *,
    limit: int = 25,
    after_id: UUID | None = None,
    status: str | None = None,
    product_id: UUID | None = None,
    sku: str | None = None,
) -> list[Variant]:
    query = select(Variant).order_by(Variant.id).limit(limit)
    if after_id is not None:
        query = query.where(Variant.id > after_id)
    if status is not None:
        query = query.where(Variant.status == status.upper())
    if product_id is not None:
        query = query.where(Variant.product_id == product_id)
    if sku and sku.strip():
        query = query.where(Variant.sku.ilike(f"%{sku.strip()}%"))
    return list((await session.scalars(query)).all())


async def get_variant(session: AsyncSession, variant_id: UUID) -> Variant:
    variant = await session.scalar(
        select(Variant)
        .where(Variant.id == variant_id)
        .options(selectinload(Variant.prices))
    )
    if variant is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Variant was not found.", 404)
    return variant


async def register_media_metadata(
    session: AsyncSession,
    *,
    owner_type: str,
    owner_id: UUID,
    object_key: str,
    mime_type: str,
    size_bytes: int,
    checksum: str,
    purpose: str,
) -> MediaAsset:
    if owner_type not in {"PRODUCT", "VARIANT"}:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Media must belong to a product or variant.",
            422,
        )
    if (
        not object_key.strip()
        or re.fullmatch(r"[A-Za-z0-9.+-]+/[A-Za-z0-9.+-]+", mime_type) is None
        or size_bytes <= 0
        or size_bytes > MAX_MEDIA_BYTES
        or re.fullmatch(r"[a-fA-F0-9]{64}", checksum) is None
        or purpose not in ALLOWED_MEDIA_PURPOSES
        or mime_type not in ALLOWED_MEDIA_TYPES
        or object_key.startswith(("/", "\\"))
        or ".." in object_key.split("/")
        or "\\" in object_key
    ):
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Media metadata violates the allowed type, size, key, checksum, or purpose policy.",
            422,
        )
    if purpose.endswith("IMAGE") and not mime_type.startswith("image/"):
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Image media purposes require an image MIME type.",
            422,
        )
    if owner_type == "PRODUCT":
        owner = await session.scalar(
            select(Product).where(
                Product.id == owner_id,
                Product.status != "ARCHIVED",
            )
        )
    else:
        owner = await session.scalar(
            select(Variant).where(
                Variant.id == owner_id,
                Variant.status != "ARCHIVED",
            )
        )
    if owner is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Media owner was not found.", 404)

    asset = MediaAsset(
        object_key=object_key,
        mime_type=mime_type,
        size_bytes=size_bytes,
        checksum=checksum,
        scan_state="PENDING",
        owner_type=owner_type,
        owner_id=owner_id,
        purpose=purpose,
    )
    session.add(asset)
    await session.flush()
    return asset


async def update_media_scan_state(
    session: AsyncSession,
    *,
    media_id: UUID,
    expected_version: int,
    scan_state: str,
) -> MediaAsset:
    asset = await session.scalar(
        select(MediaAsset).where(MediaAsset.id == media_id).with_for_update()
    )
    if asset is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Media asset was not found.", 404)
    if asset.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The media asset has changed.",
            409,
            current_version=asset.version,
        )
    if asset.scan_state != "PENDING" or scan_state not in {"CLEAN", "REJECTED"}:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Only pending media can receive a clean or rejected scan result.",
            409,
        )
    asset.scan_state = scan_state
    await session.flush()
    return asset


async def archive_media(
    session: AsyncSession,
    *,
    media_id: UUID,
    expected_version: int,
) -> MediaAsset:
    asset = await session.scalar(
        select(MediaAsset).where(MediaAsset.id == media_id).with_for_update()
    )
    if asset is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Media asset was not found.", 404)
    if asset.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The media asset has changed.",
            409,
            current_version=asset.version,
        )
    asset.scan_state = "ARCHIVED"
    await session.flush()
    return asset


async def set_product_translation(
    session: AsyncSession,
    *,
    product_id: UUID,
    locale: str,
    title: str,
    description: str,
    expected_version: int | None = None,
) -> ProductTranslation:
    if locale not in {"ar", "fr"} or not title.strip() or not description.strip():
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "A supported locale, title, and description are required.",
            422,
        )
    product = await session.scalar(
        select(Product).where(Product.id == product_id).with_for_update()
    )
    if product is None or product.status == "ARCHIVED":
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Product was not found.", 404)
    translation = await session.scalar(
        select(ProductTranslation)
        .where(
            ProductTranslation.product_id == product_id,
            ProductTranslation.locale == locale,
        )
        .with_for_update()
    )
    if translation is None:
        if expected_version is not None and expected_version != 1:
            raise AppError(
                ErrorCode.VERSION_CONFLICT,
                "The translation has changed.",
                409,
                current_version=1,
            )
        translation = ProductTranslation(
            product_id=product_id,
            locale=locale,
            title=title,
            description=description,
        )
        session.add(translation)
    else:
        if expected_version is not None and translation.version != expected_version:
            raise AppError(
                ErrorCode.VERSION_CONFLICT,
                "The translation has changed.",
                409,
                current_version=translation.version,
            )
        translation.title = title
        translation.description = description
    await session.flush()
    return translation


async def set_variant_price(
    session: AsyncSession,
    *,
    variant_id: UUID,
    customer_amount_minor: int,
    currency: str,
    tax_profile_id: UUID,
    effective_at: datetime | None = None,
) -> PriceVersion:
    if isinstance(customer_amount_minor, bool) or customer_amount_minor < 0:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Customer price must be a non-negative integer amount.",
            422,
            field_errors=[{"path": "customer_amount_minor", "code": "INVALID_AMOUNT"}],
        )
    currency = currency.upper()
    if len(currency) != 3 or not currency.isascii() or not currency.isalpha():
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Currency must be a three-letter code.",
            422,
        )
    profile_currency = await session.scalar(
        select(BusinessProfile.currency).where(BusinessProfile.lifecycle_state != "ARCHIVED")
    )
    if profile_currency is not None and currency != profile_currency:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Price currency must match the business currency.",
            422,
            field_errors=[{"path": "currency", "code": "CURRENCY_MISMATCH"}],
        )
    tax_configuration = await session.scalar(
        select(ConfigurationVersion).where(
            ConfigurationVersion.family == "TAX",
            ConfigurationVersion.status == "PUBLISHED",
        )
    )
    if tax_configuration is not None:
        profiles = tax_configuration.payload.get("profiles", {})
        if isinstance(profiles, dict):
            profile_ids = {str(key) for key in profiles}
        elif isinstance(profiles, list):
            profile_ids = {
                str(item.get("id"))
                for item in profiles
                if isinstance(item, dict) and item.get("id")
            }
        else:
            profile_ids = set()
        if str(tax_profile_id) not in profile_ids:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Tax profile is not present in the published tax configuration.",
                422,
                field_errors=[{"path": "tax_profile_id", "code": "UNKNOWN_TAX_PROFILE"}],
            )
    effective_at = effective_at or utcnow()
    variant = await session.scalar(
        select(Variant).where(Variant.id == variant_id).with_for_update()
    )
    if variant is None or variant.status != "ACTIVE":
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Active variant was not found.", 404)

    current = await session.scalar(
        select(PriceVersion)
        .where(
            PriceVersion.variant_id == variant_id,
            PriceVersion.valid_from <= effective_at,
            or_(
                PriceVersion.valid_to.is_(None),
                PriceVersion.valid_to > effective_at,
            ),
        )
        .with_for_update()
    )
    if current is not None:
        if effective_at <= current.valid_from:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "A replacement price must begin after the current price.",
                409,
            )
        current.valid_to = effective_at

    price = PriceVersion(
        variant_id=variant_id,
        customer_amount_minor=customer_amount_minor,
        currency=currency,
        tax_profile_id=tax_profile_id,
        valid_from=effective_at,
        valid_to=None,
    )
    session.add(price)
    await session.flush()
    return price


async def publish_product(
    session: AsyncSession,
    *,
    product_id: UUID,
    expected_version: int,
    at: datetime | None = None,
) -> Product:
    product = await session.scalar(
        select(Product).where(Product.id == product_id).with_for_update()
    )
    if product is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Product was not found.", 404)
    if product.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The product has changed.",
            409,
            current_version=product.version,
        )
    if product.status != "DRAFT":
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Only draft products can be published.",
            409,
        )
    at = at or utcnow()
    category = await session.scalar(
        select(Category).where(
            Category.id == product.category_id,
            Category.status == "ACTIVE",
        )
    )
    locales = set(
        (
            await session.scalars(
                select(ProductTranslation.locale).where(ProductTranslation.product_id == product.id)
            )
        ).all()
    )
    saleable_variant = await session.scalar(
        select(Variant.id)
        .join(PriceVersion, PriceVersion.variant_id == Variant.id)
        .where(
            Variant.product_id == product.id,
            Variant.status == "ACTIVE",
            PriceVersion.valid_from <= at,
            or_(PriceVersion.valid_to.is_(None), PriceVersion.valid_to > at),
        )
        .limit(1)
    )
    if category is None or not {"ar", "fr"} <= locales or saleable_variant is None:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Product requires an active category, Arabic and French content, "
            "and an active priced variant.",
            422,
        )
    product.status = "ACTIVE"
    await session.flush()
    return product


async def archive_product(
    session: AsyncSession,
    *,
    product_id: UUID,
    expected_version: int,
) -> Product:
    product = await session.scalar(
        select(Product).where(Product.id == product_id).with_for_update()
    )
    if product is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Product was not found.", 404)
    if product.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The product has changed.",
            409,
            current_version=product.version,
        )
    if product.status == "ARCHIVED":
        return product
    product.status = "ARCHIVED"
    await session.flush()
    return product


async def get_active_product(
    session: AsyncSession,
    product_id: uuid.UUID,
) -> Product | None:
    return await session.scalar(
        select(Product).where(
            Product.id == product_id,
            Product.status == "ACTIVE",
        )
    )


async def get_active_variant(
    session: AsyncSession,
    variant_id: uuid.UUID,
) -> Variant | None:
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
            or_(
                PriceVersion.valid_to.is_(None),
                PriceVersion.valid_to > at,
            ),
        )
    )


def _build_public_products(rows: list) -> list[PublicProduct]:
    products: dict[uuid.UUID, PublicProduct] = {}

    for product, translation, variant, price in rows:
        public_product = products.get(product.id)

        if public_product is None:
            public_product = PublicProduct(
                id=product.id,
                category_id=product.category_id,
                title=translation.title,
                description=translation.description,
                variants=[],
            )
            products[product.id] = public_product

        public_product.variants.append(
            PublicVariant(
                id=variant.id,
                sku=variant.sku,
                option_values=variant.option_values,
                price=Money(
                    amount_minor=price.customer_amount_minor,
                    currency=price.currency,
                ),
            )
        )

    return list(products.values())


async def _enrich_public_products(
    session: AsyncSession,
    products: list[PublicProduct],
) -> list[PublicProduct]:
    if not products:
        return products
    product_ids = [product.id for product in products]
    variants = [variant for product in products for variant in product.variants]
    variant_ids = [variant.id for variant in variants]
    availability_rows = (
        await session.execute(
            select(
                StockBalance.variant_id,
                func.coalesce(
                    func.sum(
                        StockBalance.sellable_on_hand
                        - StockBalance.cart_held
                        - StockBalance.order_allocated
                    ),
                    0,
                ),
                Variant.low_stock_threshold,
            )
            .join(Variant, Variant.id == StockBalance.variant_id)
            .where(StockBalance.variant_id.in_(variant_ids))
            .group_by(StockBalance.variant_id, Variant.low_stock_threshold)
        )
    ).all()
    availability = {
        variant_id: (int(quantity), threshold)
        for variant_id, quantity, threshold in availability_rows
    }
    for variant in variants:
        quantity, threshold = availability.get(variant.id, (0, None))
        variant.available = quantity > 0
        variant.low_stock = threshold is not None and 0 < quantity <= threshold

    media_rows = list(
        (
            await session.scalars(
                select(MediaAsset).where(
                    MediaAsset.scan_state == "CLEAN",
                    or_(
                        (
                            (MediaAsset.owner_type == "PRODUCT")
                            & (MediaAsset.owner_id.in_(product_ids))
                        ),
                        (
                            (MediaAsset.owner_type == "VARIANT")
                            & (MediaAsset.owner_id.in_(variant_ids))
                        ),
                    ),
                )
            )
        ).all()
    )
    products_by_id = {product.id: product for product in products}
    variant_to_product = {
        variant.id: product
        for product in products
        for variant in product.variants
    }
    for asset in media_rows:
        product = (
            products_by_id.get(asset.owner_id)
            if asset.owner_type == "PRODUCT"
            else variant_to_product.get(asset.owner_id)
        )
        if product is not None:
            product.media.append(
                PublicMedia(
                    id=asset.id,
                    owner_type=asset.owner_type,
                    owner_id=asset.owner_id,
                    mime_type=asset.mime_type,
                    purpose=asset.purpose,
                )
            )
    return products


async def get_public_product(
    session: AsyncSession,
    product_id: uuid.UUID,
    *,
    locale: str = "ar",
    at: datetime | None = None,
) -> PublicProduct | None:
    """Return one published product with active variants and current prices."""
    if locale not in {"ar", "fr"}:
        raise ValueError("locale must be 'ar' or 'fr'")

    at = at or utcnow()

    rows = (
        await session.execute(
            select(
                Product,
                ProductTranslation,
                Variant,
                PriceVersion,
            )
            .join(Category, Category.id == Product.category_id)
            .join(
                ProductTranslation,
                ProductTranslation.product_id == Product.id,
            )
            .join(Variant, Variant.product_id == Product.id)
            .join(PriceVersion, PriceVersion.variant_id == Variant.id)
            .where(
                Product.id == product_id,
                Product.status == "ACTIVE",
                Category.status == "ACTIVE",
                ProductTranslation.locale == locale,
                Variant.status == "ACTIVE",
                PriceVersion.valid_from <= at,
                or_(
                    PriceVersion.valid_to.is_(None),
                    PriceVersion.valid_to > at,
                ),
            )
            .order_by(Variant.id)
        )
    ).all()

    products = await _enrich_public_products(session, _build_public_products(rows))
    return products[0] if products else None


async def list_public_products(
    session: AsyncSession,
    *,
    locale: str = "ar",
    limit: int = 25,
    after_id: uuid.UUID | None = None,
    at: datetime | None = None,
    search: str | None = None,
    category_id: uuid.UUID | None = None,
    available_only: bool = False,
    option_values: dict[str, str] | None = None,
) -> list[PublicProduct]:
    """Return published products using stable UUID cursor pagination."""
    if locale not in {"ar", "fr"}:
        raise ValueError("locale must be 'ar' or 'fr'")
    if limit < 1 or limit > 100:
        raise ValueError("limit must be between 1 and 100")

    at = at or utcnow()

    product_ids_query = (
        select(Product.id)
        .join(Category, Category.id == Product.category_id)
        .join(
            ProductTranslation,
            ProductTranslation.product_id == Product.id,
        )
        .join(Variant, Variant.product_id == Product.id)
        .join(PriceVersion, PriceVersion.variant_id == Variant.id)
        .where(
            Product.status == "ACTIVE",
            Category.status == "ACTIVE",
            ProductTranslation.locale == locale,
            Variant.status == "ACTIVE",
            PriceVersion.valid_from <= at,
            or_(
                PriceVersion.valid_to.is_(None),
                PriceVersion.valid_to > at,
            ),
        )
        .distinct()
        .order_by(Product.id)
        .limit(limit)
    )

    if after_id is not None:
        product_ids_query = product_ids_query.where(Product.id > after_id)
    if category_id is not None:
        product_ids_query = product_ids_query.where(Product.category_id == category_id)
    if search and search.strip():
        search_term = f"%{search.strip()}%"
        product_ids_query = product_ids_query.where(
            or_(
                ProductTranslation.title.ilike(search_term),
                ProductTranslation.description.ilike(search_term),
            )
        )
    if option_values:
        product_ids_query = product_ids_query.where(Variant.option_values.contains(option_values))
    if available_only:
        product_ids_query = product_ids_query.join(
            StockBalance,
            StockBalance.variant_id == Variant.id,
        ).where(
            StockBalance.sellable_on_hand
            - StockBalance.cart_held
            - StockBalance.order_allocated
            > 0
        )

    product_ids = list((await session.scalars(product_ids_query)).all())

    if not product_ids:
        return []

    rows = (
        await session.execute(
            select(
                Product,
                ProductTranslation,
                Variant,
                PriceVersion,
            )
            .join(Category, Category.id == Product.category_id)
            .join(
                ProductTranslation,
                ProductTranslation.product_id == Product.id,
            )
            .join(Variant, Variant.product_id == Product.id)
            .join(PriceVersion, PriceVersion.variant_id == Variant.id)
            .where(
                Product.id.in_(product_ids),
                Product.status == "ACTIVE",
                Category.status == "ACTIVE",
                ProductTranslation.locale == locale,
                Variant.status == "ACTIVE",
                PriceVersion.valid_from <= at,
                or_(
                    PriceVersion.valid_to.is_(None),
                    PriceVersion.valid_to > at,
                ),
            )
            .order_by(Product.id, Variant.id)
        )
    ).all()

    built = await _enrich_public_products(session, _build_public_products(rows))
    products_by_id = {product.id: product for product in built}

    return [
        products_by_id[product_id] for product_id in product_ids if product_id in products_by_id
    ]
