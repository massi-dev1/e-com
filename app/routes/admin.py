"""Day 2 staff/owner configuration, catalog, and inventory commands."""

import json
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, status
from sqlalchemy import and_, not_, or_, select

from app.dependencies import db_dependency, require, require_record_scope
from app.errors import AppError, ErrorCode
from app.events import record_audit_event
from app.idempotency import (
    ClaimDisposition,
    claim_idempotency,
    complete_idempotency,
    request_hash,
)
from app.models.catalog_inventory import (
    CartLine,
    InventoryMovement,
    MediaAsset,
    Reservation,
    StockBalance,
    StockLocation,
    Variant,
)
from app.models.configuration import BusinessProfile, PolicyVersion
from app.models.finance import Expense
from app.models.identity import User
from app.permissions import Permission
from app.schemas.admin import (
    BusinessActivationResponse,
    BusinessProfileCreate,
    BusinessProfileResponse,
    BusinessProfileUpdate,
    CategoryCreate,
    CategoryPage,
    CategoryResponse,
    CategoryUpdate,
    ConfigurationDraftInput,
    ConfigurationDraftUpdate,
    ConfigurationResponse,
    DirectVariantCreate,
    ExpenseCreate,
    ExpensePage,
    ExpenseResponse,
    InventoryAdjustmentCreate,
    InventoryAdjustmentResponse,
    InventoryBalancePage,
    InventoryMovementPage,
    InventoryTransferCommand,
    InventoryTransferDispatch,
    InventoryTransferResponse,
    MediaMetadataCreate,
    MediaMetadataResponse,
    MediaScanUpdate,
    PolicyDraftInput,
    PolicyDraftUpdate,
    PolicyPage,
    PolicyResponse,
    PriceChange,
    PriceResponse,
    ProductCreate,
    ProductDetailResponse,
    ProductPage,
    ProductResponse,
    ProductTranslationResponse,
    ProductTranslationUpdate,
    ProductUpdate,
    PublishCommand,
    ReceiptCreate,
    ReceiptResponse,
    ReservationPage,
    StatusVersionResponse,
    StockLocationCreate,
    StockLocationPage,
    StockLocationResponse,
    VariantCreate,
    VariantPage,
    VariantResponse,
    VariantUpdate,
)
from app.services import catalog, configuration, inventory
from app.services.finance import ExpenseDraft, record_expense

router = APIRouter(prefix="/admin", tags=["administration"])

CatalogWriter = Annotated[User, Depends(require(Permission.CATALOG_WRITE))]
CatalogReader = Annotated[User, Depends(require(Permission.CATALOG_READ))]
SettingsWriter = Annotated[User, Depends(require(Permission.SETTINGS_WRITE))]
PolicyPublisher = Annotated[User, Depends(require(Permission.POLICIES_PUBLISH))]
PriceWriter = Annotated[User, Depends(require(Permission.PRICES_WRITE))]
InventoryAdjuster = Annotated[User, Depends(require(Permission.INVENTORY_ADJUST))]
InventoryReader = Annotated[User, Depends(require(Permission.INVENTORY_READ))]
ScopedInventoryAdjuster = Annotated[
    User,
    Depends(require(Permission.INVENTORY_ADJUST, allow_scoped=True)),
]
CostWriter = Annotated[User, Depends(require(Permission.COSTS_WRITE))]
FinanceReader = Annotated[User, Depends(require(Permission.FINANCE_READ))]
IdempotencyKey = Annotated[
    str,
    Header(alias="Idempotency-Key", min_length=8, max_length=255),
]


async def _claim_command(db, *, actor_id: UUID, route: str, key: str, payload: dict):
    claim = await claim_idempotency(
        db,
        scope=f"user:{actor_id}",
        route=route,
        key=key,
        fingerprint=request_hash(payload),
    )
    if claim.disposition == ClaimDisposition.REPLAY:
        return claim, json.loads(claim.record.response_body_ref or "{}")
    if claim.disposition == ClaimDisposition.IN_PROGRESS:
        raise AppError(
            ErrorCode.REQUEST_IN_PROGRESS,
            "A request with this idempotency key is still in progress.",
            409,
        )
    return claim, None


def _category_response(category) -> dict:
    return {
        "id": category.id,
        "parent_id": category.parent_id,
        "status": category.status,
        "label_ar": category.label_ar,
        "label_fr": category.label_fr,
        "version": category.version,
    }


def _product_response(product) -> dict:
    return {
        "id": product.id,
        "category_id": product.category_id,
        "status": product.status,
        "version": product.version,
    }


def _media_response(asset) -> dict:
    return {
        "id": asset.id,
        "owner_type": asset.owner_type,
        "owner_id": asset.owner_id,
        "mime_type": asset.mime_type,
        "size_bytes": asset.size_bytes,
        "scan_state": asset.scan_state,
        "purpose": asset.purpose,
        "version": asset.version,
    }


def _variant_response(variant, *, include_prices: bool = False, media: list | None = None) -> dict:
    response = {
        "id": variant.id,
        "product_id": variant.product_id,
        "sku": variant.sku,
        "option_values": variant.option_values,
        "weight_grams": variant.weight_grams,
        "length_mm": variant.length_mm,
        "width_mm": variant.width_mm,
        "height_mm": variant.height_mm,
        "low_stock_threshold": variant.low_stock_threshold,
        "status": variant.status,
        "version": variant.version,
        "media": [_media_response(asset) for asset in media or []],
    }
    if include_prices:
        response["prices"] = [
            {
                "id": price.id,
                "customer_amount_minor": price.customer_amount_minor,
                "currency": price.currency,
                "tax_profile_id": price.tax_profile_id,
                "valid_from": price.valid_from,
                "valid_to": price.valid_to,
            }
            for price in sorted(variant.prices, key=lambda item: item.valid_from)
        ]
    return response


def _policy_response(policy) -> dict:
    return {
        "id": policy.id,
        "kind": policy.kind,
        "terms": policy.terms,
        "product_id": policy.product_id,
        "category_id": policy.category_id,
        "variant_id": policy.variant_id,
        "status": policy.status,
        "effective_at": policy.effective_at,
        "change_reason": policy.change_reason,
        "version": policy.version,
    }


@router.get("/catalog/categories", response_model=CategoryPage)
async def get_categories(
    db: db_dependency,
    actor: CatalogReader,
    cursor: UUID | None = None,
    limit: int = Query(default=25, ge=1, le=100),
    status_filter: str | None = Query(default=None, alias="status"),
    search: str | None = Query(default=None, min_length=1, max_length=200),
) -> dict:
    del actor
    rows = await catalog.list_categories(
        db,
        after_id=cursor,
        limit=limit,
        status=status_filter,
        search=search,
    )
    return {
        "items": [_category_response(row) for row in rows],
        "next_cursor": str(rows[-1].id) if len(rows) == limit else None,
    }


@router.get("/catalog/categories/{category_id}", response_model=CategoryResponse)
async def get_category(
    category_id: UUID,
    db: db_dependency,
    actor: CatalogReader,
) -> dict:
    del actor
    return _category_response(await catalog.get_category(db, category_id))


@router.post(
    "/catalog/categories",
    status_code=status.HTTP_201_CREATED,
    response_model=CategoryResponse,
)
async def create_category(
    body: CategoryCreate,
    db: db_dependency,
    actor: CatalogWriter,
) -> dict:
    category = await catalog.create_category(
        db,
        label_ar=body.label_ar,
        label_fr=body.label_fr,
        parent_id=body.parent_id,
    )
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="catalog.category.create",
        object_type="category",
        object_id=category.id,
        after_diff={"status": category.status},
    )
    await db.commit()
    return {
        "id": category.id,
        "parent_id": category.parent_id,
        "status": category.status,
        "label_ar": category.label_ar,
        "label_fr": category.label_fr,
        "version": category.version,
    }


@router.patch("/catalog/categories/{category_id}", response_model=CategoryResponse)
async def update_category(
    category_id: UUID,
    body: CategoryUpdate,
    db: db_dependency,
    actor: CatalogWriter,
) -> dict:
    category = await catalog.update_category(
        db,
        category_id=category_id,
        expected_version=body.expected_version,
        label_ar=body.label_ar,
        label_fr=body.label_fr,
        parent_id=body.parent_id,
    )
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="catalog.category.update",
        object_type="category",
        object_id=category.id,
        after_diff={"version": category.version},
    )
    await db.commit()
    return {
        "id": category.id,
        "label_ar": category.label_ar,
        "label_fr": category.label_fr,
        "parent_id": category.parent_id,
        "status": category.status,
        "version": category.version,
    }


@router.post(
    "/catalog/categories/{category_id}/archive",
    response_model=StatusVersionResponse,
)
async def archive_category(
    category_id: UUID,
    body: PublishCommand,
    db: db_dependency,
    actor: CatalogWriter,
) -> dict:
    category = await catalog.archive_category(
        db,
        category_id=category_id,
        expected_version=body.expected_version,
    )
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="catalog.category.archive",
        object_type="category",
        object_id=category.id,
        after_diff={"status": category.status},
    )
    await db.commit()
    return {"id": category.id, "status": category.status, "version": category.version}


@router.post(
    "/catalog/products",
    status_code=status.HTTP_201_CREATED,
    response_model=ProductResponse,
)
async def create_product(
    body: ProductCreate,
    db: db_dependency,
    actor: CatalogWriter,
) -> dict:
    product = await catalog.create_product(
        db,
        category_id=body.category_id,
        translations={
            locale: (translation.title, translation.description)
            for locale, translation in body.translations.items()
        },
    )
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="catalog.product.create",
        object_type="product",
        object_id=product.id,
        after_diff={"category_id": str(product.category_id), "status": product.status},
    )
    await db.commit()
    return {
        "id": product.id,
        "category_id": product.category_id,
        "status": product.status,
        "version": product.version,
    }


@router.get("/catalog/products", response_model=ProductPage)
async def get_products(
    db: db_dependency,
    actor: CatalogReader,
    cursor: UUID | None = None,
    limit: int = Query(default=25, ge=1, le=100),
    status_filter: str | None = Query(default=None, alias="status"),
    category_id: UUID | None = None,
    search: str | None = Query(default=None, min_length=1, max_length=200),
) -> dict:
    del actor
    rows = await catalog.list_products(
        db,
        after_id=cursor,
        limit=limit,
        status=status_filter,
        category_id=category_id,
        search=search,
    )
    return {
        "items": [_product_response(row) for row in rows],
        "next_cursor": str(rows[-1].id) if len(rows) == limit else None,
    }


@router.get("/catalog/products/{product_id}", response_model=ProductDetailResponse)
async def get_product(
    product_id: UUID,
    db: db_dependency,
    actor: CatalogReader,
) -> dict:
    del actor
    product = await catalog.get_product(db, product_id)
    variant_ids = [variant.id for variant in product.variants]
    media = list(
        (
            await db.scalars(
                select(MediaAsset).where(
                    or_(
                        (MediaAsset.owner_type == "PRODUCT")
                        & (MediaAsset.owner_id == product.id),
                        (MediaAsset.owner_type == "VARIANT")
                        & (MediaAsset.owner_id.in_(variant_ids)),
                    )
                )
            )
        ).all()
    )
    media_by_variant = {
        variant_id: [
            asset
            for asset in media
            if asset.owner_type == "VARIANT" and asset.owner_id == variant_id
        ]
        for variant_id in variant_ids
    }
    return {
        **_product_response(product),
        "translations": [
            {
                "product_id": item.product_id,
                "locale": item.locale,
                "title": item.title,
                "description": item.description,
                "version": item.version,
            }
            for item in sorted(product.translations, key=lambda value: value.locale)
        ],
        "variants": [
            _variant_response(
                item,
                include_prices=True,
                media=media_by_variant[item.id],
            )
            for item in sorted(product.variants, key=lambda value: value.sku)
        ],
        "media": [
            _media_response(asset) for asset in media if asset.owner_type == "PRODUCT"
        ],
    }


@router.patch("/catalog/products/{product_id}", response_model=ProductResponse)
async def update_product(
    product_id: UUID,
    body: ProductUpdate,
    db: db_dependency,
    actor: CatalogWriter,
) -> dict:
    product = await catalog.update_product(
        db,
        product_id=product_id,
        expected_version=body.expected_version,
        category_id=body.category_id,
    )
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="catalog.product.update",
        object_type="product",
        object_id=product.id,
        after_diff={"category_id": str(product.category_id), "version": product.version},
    )
    await db.commit()
    return _product_response(product)


@router.patch(
    "/catalog/products/{product_id}/translations/{locale}",
    response_model=ProductTranslationResponse,
)
async def update_product_translation(
    product_id: UUID,
    locale: str,
    body: ProductTranslationUpdate,
    db: db_dependency,
    actor: CatalogWriter,
) -> dict:
    translation = await catalog.set_product_translation(
        db,
        product_id=product_id,
        locale=locale,
        expected_version=body.expected_version,
        title=body.title,
        description=body.description,
    )
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="catalog.translation.update",
        object_type="product_translation",
        object_id=translation.id,
        after_diff={"product_id": str(product_id), "locale": locale},
    )
    await db.commit()
    return {
        "product_id": translation.product_id,
        "locale": translation.locale,
        "title": translation.title,
        "description": translation.description,
        "version": translation.version,
    }


@router.post(
    "/catalog/products/{product_id}/variants",
    status_code=status.HTTP_201_CREATED,
    response_model=VariantResponse,
)
async def create_variant(
    product_id: UUID,
    body: VariantCreate,
    db: db_dependency,
    actor: CatalogWriter,
) -> dict:
    variant = await catalog.create_variant(
        db,
        product_id=product_id,
        sku=body.sku,
        option_values=body.option_values,
        weight_grams=body.weight_grams,
        length_mm=body.length_mm,
        width_mm=body.width_mm,
        height_mm=body.height_mm,
        low_stock_threshold=body.low_stock_threshold,
    )
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="catalog.variant.create",
        object_type="variant",
        object_id=variant.id,
        after_diff={"product_id": str(product_id), "status": variant.status},
    )
    await db.commit()
    return {
        "id": variant.id,
        "product_id": variant.product_id,
        "sku": variant.sku,
        "option_values": variant.option_values,
        "status": variant.status,
        "version": variant.version,
    }


@router.post(
    "/catalog/variants",
    status_code=status.HTTP_201_CREATED,
    response_model=VariantResponse,
)
async def create_direct_variant(
    body: DirectVariantCreate,
    db: db_dependency,
    actor: CatalogWriter,
) -> dict:
    variant = await catalog.create_variant(
        db,
        product_id=body.product_id,
        sku=body.sku,
        option_values=body.option_values,
        weight_grams=body.weight_grams,
        length_mm=body.length_mm,
        width_mm=body.width_mm,
        height_mm=body.height_mm,
        low_stock_threshold=body.low_stock_threshold,
    )
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="catalog.variant.create",
        object_type="variant",
        object_id=variant.id,
        after_diff={"product_id": str(variant.product_id), "status": variant.status},
    )
    await db.commit()
    return _variant_response(variant)


@router.get("/catalog/variants", response_model=VariantPage)
async def get_variants(
    db: db_dependency,
    actor: CatalogReader,
    cursor: UUID | None = None,
    limit: int = Query(default=25, ge=1, le=100),
    status_filter: str | None = Query(default=None, alias="status"),
    product_id: UUID | None = None,
    sku: str | None = Query(default=None, min_length=1, max_length=200),
) -> dict:
    del actor
    rows = await catalog.list_variants(
        db,
        after_id=cursor,
        limit=limit,
        status=status_filter,
        product_id=product_id,
        sku=sku,
    )
    return {
        "items": [_variant_response(row) for row in rows],
        "next_cursor": str(rows[-1].id) if len(rows) == limit else None,
    }


@router.get("/catalog/variants/{variant_id}", response_model=VariantResponse)
async def get_variant(
    variant_id: UUID,
    db: db_dependency,
    actor: CatalogReader,
) -> dict:
    del actor
    variant = await catalog.get_variant(db, variant_id)
    media = list(
        (
            await db.scalars(
                select(MediaAsset).where(
                    MediaAsset.owner_type == "VARIANT",
                    MediaAsset.owner_id == variant_id,
                )
            )
        ).all()
    )
    return _variant_response(variant, include_prices=True, media=media)


@router.patch("/catalog/variants/{variant_id}", response_model=VariantResponse)
async def update_variant(
    variant_id: UUID,
    body: VariantUpdate,
    db: db_dependency,
    actor: CatalogWriter,
) -> dict:
    variant = await catalog.update_variant(
        db,
        variant_id=variant_id,
        expected_version=body.expected_version,
        sku=body.sku,
        option_values=body.option_values,
        weight_grams=body.weight_grams,
        length_mm=body.length_mm,
        width_mm=body.width_mm,
        height_mm=body.height_mm,
        low_stock_threshold=body.low_stock_threshold,
    )
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="catalog.variant.update",
        object_type="variant",
        object_id=variant.id,
        after_diff={"version": variant.version},
    )
    await db.commit()
    return {
        "id": variant.id,
        "sku": variant.sku,
        "option_values": variant.option_values,
        "status": variant.status,
        "version": variant.version,
    }


@router.post(
    "/catalog/variants/{variant_id}/archive",
    response_model=StatusVersionResponse,
)
async def archive_variant(
    variant_id: UUID,
    body: PublishCommand,
    db: db_dependency,
    actor: CatalogWriter,
) -> dict:
    variant = await catalog.archive_variant(
        db,
        variant_id=variant_id,
        expected_version=body.expected_version,
    )
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="catalog.variant.archive",
        object_type="variant",
        object_id=variant.id,
        after_diff={"status": variant.status},
    )
    await db.commit()
    return {"id": variant.id, "status": variant.status, "version": variant.version}


@router.post(
    "/catalog/media",
    status_code=status.HTTP_201_CREATED,
    response_model=MediaMetadataResponse,
)
async def register_media_metadata(
    body: MediaMetadataCreate,
    db: db_dependency,
    actor: CatalogWriter,
) -> dict:
    asset = await catalog.register_media_metadata(
        db,
        owner_type=body.owner_type,
        owner_id=body.owner_id,
        object_key=body.object_key,
        mime_type=body.mime_type,
        size_bytes=body.size_bytes,
        checksum=body.checksum,
        purpose=body.purpose,
    )
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="catalog.media.register",
        object_type="media_asset",
        object_id=asset.id,
        after_diff={
            "owner_type": asset.owner_type,
            "owner_id": str(asset.owner_id),
            "scan_state": asset.scan_state,
        },
    )
    await db.commit()
    return {
        "id": asset.id,
        "owner_type": asset.owner_type,
        "owner_id": asset.owner_id,
        "mime_type": asset.mime_type,
        "size_bytes": asset.size_bytes,
        "scan_state": asset.scan_state,
        "purpose": asset.purpose,
        "version": asset.version,
    }


@router.post("/catalog/media/{media_id}/scan-result", response_model=MediaMetadataResponse)
async def record_media_scan_result(
    media_id: UUID,
    body: MediaScanUpdate,
    db: db_dependency,
    actor: CatalogWriter,
) -> dict:
    asset = await catalog.update_media_scan_state(
        db,
        media_id=media_id,
        expected_version=body.expected_version,
        scan_state=body.scan_state,
    )
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="catalog.media.scan_result",
        object_type="media_asset",
        object_id=asset.id,
        after_diff={"scan_state": asset.scan_state},
    )
    await db.commit()
    return {
        "id": asset.id,
        "owner_type": asset.owner_type,
        "owner_id": asset.owner_id,
        "mime_type": asset.mime_type,
        "size_bytes": asset.size_bytes,
        "scan_state": asset.scan_state,
        "purpose": asset.purpose,
        "version": asset.version,
    }


@router.post("/catalog/media/{media_id}/archive", response_model=MediaMetadataResponse)
async def archive_media(
    media_id: UUID,
    body: PublishCommand,
    db: db_dependency,
    actor: CatalogWriter,
) -> dict:
    asset = await catalog.archive_media(
        db,
        media_id=media_id,
        expected_version=body.expected_version,
    )
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="catalog.media.archive",
        object_type="media_asset",
        object_id=asset.id,
        after_diff={"scan_state": asset.scan_state},
    )
    await db.commit()
    return {
        "id": asset.id,
        "owner_type": asset.owner_type,
        "owner_id": asset.owner_id,
        "mime_type": asset.mime_type,
        "size_bytes": asset.size_bytes,
        "scan_state": asset.scan_state,
        "purpose": asset.purpose,
        "version": asset.version,
    }


@router.post(
    "/catalog/products/{product_id}/publish",
    response_model=StatusVersionResponse,
)
async def publish_product(
    product_id: UUID,
    body: PublishCommand,
    db: db_dependency,
    actor: CatalogWriter,
) -> dict:
    product = await catalog.publish_product(
        db,
        product_id=product_id,
        expected_version=body.expected_version,
    )
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="catalog.product.publish",
        object_type="product",
        object_id=product.id,
        after_diff={"status": product.status, "version": product.version},
    )
    await db.commit()
    return {"id": product.id, "status": product.status, "version": product.version}


@router.post(
    "/catalog/products/{product_id}/archive",
    response_model=StatusVersionResponse,
)
async def archive_product(
    product_id: UUID,
    body: PublishCommand,
    db: db_dependency,
    actor: CatalogWriter,
) -> dict:
    product = await catalog.archive_product(
        db,
        product_id=product_id,
        expected_version=body.expected_version,
    )
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="catalog.product.archive",
        object_type="product",
        object_id=product.id,
        after_diff={"status": product.status, "version": product.version},
    )
    await db.commit()
    return {"id": product.id, "status": product.status, "version": product.version}


@router.post(
    "/prices",
    status_code=status.HTTP_201_CREATED,
    response_model=PriceResponse,
)
async def change_price(
    body: PriceChange,
    db: db_dependency,
    actor: PriceWriter,
) -> dict:
    price = await catalog.set_variant_price(
        db,
        variant_id=body.variant_id,
        customer_amount_minor=body.customer_amount_minor,
        currency=body.currency,
        tax_profile_id=body.tax_profile_id,
        effective_at=body.effective_at,
    )
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="catalog.price.change",
        object_type="price_version",
        object_id=price.id,
        after_diff={
            "variant_id": str(price.variant_id),
            "currency": price.currency,
            "effective_at": price.valid_from.isoformat(),
        },
    )
    await db.commit()
    return {
        "id": price.id,
        "variant_id": price.variant_id,
        "customer_amount_minor": price.customer_amount_minor,
        "currency": price.currency,
        "valid_from": price.valid_from,
        "valid_to": price.valid_to,
    }


@router.get("/configurations", response_model=list[ConfigurationResponse])
async def get_configurations(
    db: db_dependency,
    actor: SettingsWriter,
    family: str | None = None,
) -> list[dict]:
    del actor
    rows = await configuration.list_configurations(db, family=family)
    return [
        {
            "id": row.id,
            "family": row.family,
            "revision": row.revision,
            "schema_version": row.schema_version,
            "payload": row.payload,
            "status": row.status,
            "effective_at": row.effective_at,
            "change_reason": row.change_reason,
            "version": row.version,
        }
        for row in rows
    ]


@router.get(
    "/configurations/{configuration_id}",
    response_model=ConfigurationResponse,
)
async def get_configuration(
    configuration_id: UUID,
    db: db_dependency,
    actor: SettingsWriter,
) -> dict:
    del actor
    row = await db.scalar(
        select(configuration.ConfigurationVersion).where(
            configuration.ConfigurationVersion.id == configuration_id
        )
    )
    if row is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Configuration was not found.", 404)
    return {
        "id": row.id,
        "family": row.family,
        "revision": row.revision,
        "schema_version": row.schema_version,
        "payload": row.payload,
        "status": row.status,
        "effective_at": row.effective_at,
        "change_reason": row.change_reason,
        "version": row.version,
    }


@router.post(
    "/configurations",
    status_code=status.HTTP_201_CREATED,
    response_model=ConfigurationResponse,
)
async def create_configuration_draft(
    body: ConfigurationDraftInput,
    db: db_dependency,
    actor: SettingsWriter,
) -> dict:
    draft = await configuration.create_configuration_draft(
        db,
        family=body.family,
        schema_version=body.schema_version,
        payload=body.payload,
        author_user_id=actor.id,
        change_reason=body.change_reason,
    )
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="configuration.draft.create",
        object_type="configuration",
        object_id=draft.id,
        after_diff={"family": draft.family, "revision": draft.revision},
        reason=body.change_reason,
    )
    await db.commit()
    return {
        "id": draft.id,
        "family": draft.family,
        "revision": draft.revision,
        "schema_version": draft.schema_version,
        "status": draft.status,
        "version": draft.version,
    }


def _business_response(profile) -> dict:
    return {
        "id": profile.id,
        "legal_name": profile.legal_name,
        "display_name": profile.display_name,
        "legal_form": profile.legal_form,
        "registration_id": profile.registration_id,
        "tax_id": profile.tax_id,
        "support_email": profile.support_email,
        "support_phone": profile.support_phone,
        "privacy_email": profile.privacy_email,
        "address_snapshot": profile.address_snapshot,
        "currency": profile.currency,
        "timezone": profile.timezone,
        "lifecycle_state": profile.lifecycle_state,
        "version": profile.version,
    }


@router.get("/business", response_model=BusinessProfileResponse)
async def get_business_profile(
    db: db_dependency,
    actor: SettingsWriter,
) -> dict:
    del actor
    profile = await db.scalar(
        select(BusinessProfile).where(BusinessProfile.lifecycle_state != "ARCHIVED")
    )
    if profile is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Business was not found.", 404)
    return _business_response(profile)


@router.post(
    "/business",
    status_code=status.HTTP_201_CREATED,
    response_model=BusinessProfileResponse,
)
async def create_business_profile(
    body: BusinessProfileCreate,
    db: db_dependency,
    actor: SettingsWriter,
) -> dict:
    profile = await configuration.create_business_profile(
        db,
        **body.model_dump(mode="python"),
        actor_user_id=actor.id,
    )
    await db.commit()
    return _business_response(profile)


@router.patch("/business", response_model=BusinessProfileResponse)
async def update_business_profile(
    body: BusinessProfileUpdate,
    db: db_dependency,
    actor: SettingsWriter,
) -> dict:
    profile = await db.scalar(
        select(BusinessProfile).where(BusinessProfile.lifecycle_state != "ARCHIVED")
    )
    if profile is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Business was not found.", 404)
    values = body.model_dump(mode="python", exclude={"expected_version"})
    profile = await configuration.update_business_profile(
        db,
        profile_id=profile.id,
        expected_version=body.expected_version,
        values=values,
        actor_user_id=actor.id,
    )
    await db.commit()
    return _business_response(profile)


@router.patch(
    "/configurations/{configuration_id}",
    response_model=ConfigurationResponse,
)
async def update_configuration_draft(
    configuration_id: UUID,
    body: ConfigurationDraftUpdate,
    db: db_dependency,
    actor: SettingsWriter,
) -> dict:
    draft = await configuration.update_configuration_draft(
        db,
        configuration_id=configuration_id,
        expected_version=body.expected_version,
        payload=body.payload,
        schema_version=body.schema_version,
        change_reason=body.change_reason,
    )
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="configuration.draft.update",
        object_type="configuration",
        object_id=draft.id,
        after_diff={"family": draft.family, "revision": draft.revision},
        reason=body.change_reason,
    )
    await db.commit()
    return {
        "id": draft.id,
        "family": draft.family,
        "revision": draft.revision,
        "status": draft.status,
        "version": draft.version,
    }


@router.post(
    "/configurations/{configuration_id}/validate",
    response_model=StatusVersionResponse,
)
async def validate_configuration(
    configuration_id: UUID,
    body: PublishCommand,
    db: db_dependency,
    actor: SettingsWriter,
) -> dict:
    draft = await configuration.validate_configuration(
        db,
        configuration_id=configuration_id,
        expected_version=body.expected_version,
    )
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="configuration.validate",
        object_type="configuration",
        object_id=draft.id,
        after_diff={"status": draft.status, "version": draft.version},
    )
    await db.commit()
    return {"id": draft.id, "status": draft.status, "version": draft.version}


@router.post(
    "/configurations/{configuration_id}/publish",
    response_model=ConfigurationResponse,
)
async def publish_configuration(
    configuration_id: UUID,
    body: PublishCommand,
    db: db_dependency,
    actor: SettingsWriter,
) -> dict:
    published = await configuration.publish_configuration(
        db,
        configuration_id=configuration_id,
        expected_version=body.expected_version,
        actor_user_id=actor.id,
    )
    return {
        "id": published.id,
        "family": published.family,
        "revision": published.revision,
        "status": published.status,
        "effective_at": published.effective_at,
        "version": published.version,
    }


@router.get("/policies", response_model=PolicyPage)
async def get_policies(
    db: db_dependency,
    actor: SettingsWriter,
    cursor: UUID | None = None,
    limit: int = Query(default=25, ge=1, le=100),
    kind: str | None = None,
    status_filter: str | None = Query(default=None, alias="status"),
) -> dict:
    del actor
    query = select(PolicyVersion).order_by(PolicyVersion.id).limit(limit)
    if cursor is not None:
        query = query.where(PolicyVersion.id > cursor)
    if kind is not None:
        query = query.where(PolicyVersion.kind == kind.upper())
    if status_filter is not None:
        query = query.where(PolicyVersion.status == status_filter.upper())
    rows = list((await db.scalars(query)).all())
    return {
        "items": [_policy_response(row) for row in rows],
        "next_cursor": str(rows[-1].id) if len(rows) == limit else None,
    }


@router.get("/policies/{policy_id}", response_model=PolicyResponse)
async def get_policy(
    policy_id: UUID,
    db: db_dependency,
    actor: SettingsWriter,
) -> dict:
    del actor
    policy = await db.get(PolicyVersion, policy_id)
    if policy is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Policy was not found.", 404)
    return _policy_response(policy)


@router.post(
    "/policies",
    status_code=status.HTTP_201_CREATED,
    response_model=PolicyResponse,
)
async def create_policy_draft(
    body: PolicyDraftInput,
    db: db_dependency,
    actor: SettingsWriter,
) -> dict:
    draft = await configuration.create_policy_draft(
        db,
        kind=body.kind,
        terms=body.terms,
        product_id=body.product_id,
        category_id=body.category_id,
        variant_id=body.variant_id,
        author_user_id=actor.id,
    )
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="policy.draft.create",
        object_type="policy",
        object_id=draft.id,
        after_diff={"kind": draft.kind},
    )
    await db.commit()
    return {"id": draft.id, "kind": draft.kind, "status": draft.status, "version": draft.version}


@router.patch("/policies/{policy_id}", response_model=PolicyResponse)
async def update_policy_draft(
    policy_id: UUID,
    body: PolicyDraftUpdate,
    db: db_dependency,
    actor: SettingsWriter,
) -> dict:
    draft = await configuration.update_policy_draft(
        db,
        policy_id=policy_id,
        expected_version=body.expected_version,
        terms=body.terms,
    )
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="policy.draft.update",
        object_type="policy",
        object_id=draft.id,
        after_diff={"kind": draft.kind, "version": draft.version},
    )
    await db.commit()
    return {"id": draft.id, "status": draft.status, "version": draft.version}


@router.post(
    "/policies/{policy_id}/validate",
    response_model=PolicyResponse,
)
async def validate_policy(
    policy_id: UUID,
    body: PublishCommand,
    db: db_dependency,
    actor: SettingsWriter,
) -> dict:
    validated = await configuration.validate_policy(
        db,
        policy_id=policy_id,
        expected_version=body.expected_version,
    )
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="policy.validate",
        object_type="policy",
        object_id=validated.id,
        after_diff={"kind": validated.kind, "status": validated.status},
    )
    await db.commit()
    return {"id": validated.id, "status": validated.status, "version": validated.version}


@router.post(
    "/policies/{policy_id}/publish",
    response_model=PolicyResponse,
)
async def publish_policy(
    policy_id: UUID,
    body: PublishCommand,
    db: db_dependency,
    actor: PolicyPublisher,
) -> dict:
    published = await configuration.publish_policy(
        db,
        policy_id=policy_id,
        expected_version=body.expected_version,
        actor_user_id=actor.id,
    )
    return {
        "id": published.id,
        "kind": published.kind,
        "status": published.status,
        "effective_at": published.effective_at,
        "version": published.version,
    }


@router.post(
    "/business/{profile_id}/activate",
    response_model=BusinessActivationResponse,
)
async def activate_business(
    profile_id: UUID,
    body: PublishCommand,
    db: db_dependency,
    actor: SettingsWriter,
) -> dict:
    profile = await configuration.activate_store(
        db,
        profile_id=profile_id,
        expected_version=body.expected_version,
        actor_user_id=actor.id,
    )
    return {
        "id": profile.id,
        "lifecycle_state": profile.lifecycle_state,
        "version": profile.version,
    }


@router.post(
    "/inventory/locations",
    status_code=status.HTTP_201_CREATED,
    response_model=StockLocationResponse,
)
async def create_inventory_location(
    body: StockLocationCreate,
    db: db_dependency,
    actor: InventoryAdjuster,
) -> dict:
    location = await inventory.create_stock_location(
        db,
        code=body.code,
        label=body.label,
        address_line1=body.address_line1,
        address_line2=body.address_line2,
        city=body.city,
        wilaya_code=body.wilaya_code,
        is_default=body.is_default,
        actor_user_id=actor.id,
    )
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="inventory.location.create",
        object_type="stock_location",
        object_id=location.id,
        after_diff={"code": location.code, "is_default": location.is_default},
    )
    await db.commit()
    return {
        "id": location.id,
        "code": location.code,
        "label": location.label,
        "state": location.state,
        "is_default": location.is_default,
        "version": location.version,
    }


@router.get("/inventory/locations", response_model=StockLocationPage)
async def get_inventory_locations(
    db: db_dependency,
    actor: InventoryReader,
    cursor: UUID | None = None,
    limit: int = Query(default=25, ge=1, le=100),
    state: str | None = None,
) -> dict:
    del actor
    query = select(StockLocation).order_by(StockLocation.id).limit(limit)
    if cursor is not None:
        query = query.where(StockLocation.id > cursor)
    if state is not None:
        query = query.where(StockLocation.state == state.upper())
    rows = list((await db.scalars(query)).all())
    return {
        "items": [
            {
                "id": row.id,
                "code": row.code,
                "label": row.label,
                "state": row.state,
                "is_default": row.is_default,
                "version": row.version,
            }
            for row in rows
        ],
        "next_cursor": str(rows[-1].id) if len(rows) == limit else None,
    }


@router.get("/inventory/locations/{location_id}", response_model=StockLocationResponse)
async def get_inventory_location(
    location_id: UUID,
    db: db_dependency,
    actor: InventoryReader,
) -> dict:
    del actor
    row = await db.get(StockLocation, location_id)
    if row is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Stock location was not found.", 404)
    return {
        "id": row.id,
        "code": row.code,
        "label": row.label,
        "state": row.state,
        "is_default": row.is_default,
        "version": row.version,
    }


@router.get("/inventory", response_model=InventoryBalancePage)
async def get_inventory(
    db: db_dependency,
    actor: InventoryReader,
    cursor: UUID | None = None,
    limit: int = Query(default=25, ge=1, le=100),
    variant_id: UUID | None = None,
    location_id: UUID | None = None,
    low_stock: bool | None = None,
) -> dict:
    del actor
    query = (
        select(StockBalance, Variant, StockLocation)
        .join(Variant, Variant.id == StockBalance.variant_id)
        .join(StockLocation, StockLocation.id == StockBalance.location_id)
        .order_by(StockBalance.id)
        .limit(limit)
    )
    if cursor is not None:
        query = query.where(StockBalance.id > cursor)
    if variant_id is not None:
        query = query.where(StockBalance.variant_id == variant_id)
    if location_id is not None:
        query = query.where(StockBalance.location_id == location_id)
    available_expression = (
        StockBalance.sellable_on_hand
        - StockBalance.cart_held
        - StockBalance.order_allocated
    )
    low_stock_expression = and_(
        Variant.low_stock_threshold.is_not(None),
        available_expression > 0,
        available_expression <= Variant.low_stock_threshold,
    )
    if low_stock is True:
        query = query.where(low_stock_expression)
    elif low_stock is False:
        query = query.where(not_(low_stock_expression))
    rows = (await db.execute(query)).all()
    items = []
    for balance, variant, location in rows:
        available = inventory.available_to_sell(balance)
        is_low = (
            variant.low_stock_threshold is not None
            and 0 < available <= variant.low_stock_threshold
        )
        items.append(
            {
                "id": balance.id,
                "variant_id": balance.variant_id,
                "sku": variant.sku,
                "location_id": balance.location_id,
                "location_code": location.code,
                "sellable_on_hand": balance.sellable_on_hand,
                "quarantine": balance.quarantine,
                "cart_held": balance.cart_held,
                "order_allocated": balance.order_allocated,
                "in_transit": balance.in_transit,
                "available_to_sell": available,
                "low_stock": is_low,
                "currency": balance.currency,
                "valuation_state": balance.valuation_state,
                "version": balance.version,
            }
        )
    return {
        "items": items,
        "next_cursor": str(rows[-1][0].id) if len(rows) == limit else None,
    }


@router.get("/inventory/movements", response_model=InventoryMovementPage)
async def get_inventory_movements(
    db: db_dependency,
    actor: InventoryReader,
    cursor: UUID | None = None,
    limit: int = Query(default=25, ge=1, le=100),
    variant_id: UUID | None = None,
    location_id: UUID | None = None,
    source_type: str | None = None,
) -> dict:
    del actor
    query = select(InventoryMovement).order_by(InventoryMovement.id).limit(limit)
    if cursor is not None:
        query = query.where(InventoryMovement.id > cursor)
    if variant_id is not None:
        query = query.where(InventoryMovement.variant_id == variant_id)
    if location_id is not None:
        query = query.where(
            or_(
                InventoryMovement.from_location_id == location_id,
                InventoryMovement.to_location_id == location_id,
            )
        )
    if source_type is not None:
        query = query.where(InventoryMovement.source_type == source_type.upper())
    rows = list((await db.scalars(query)).all())
    items = [
        {
            "id": row.id,
            "occurred_at": row.occurred_at,
            "recorded_at": row.recorded_at,
            "variant_id": row.variant_id,
            "from_location_id": row.from_location_id,
            "to_location_id": row.to_location_id,
            "from_bucket": row.from_bucket,
            "to_bucket": row.to_bucket,
            "quantity": row.quantity,
            "cost_minor": row.cost_minor,
            "currency": row.currency,
            "source_type": row.source_type,
            "source_id": row.source_id,
            "actor_user_id": row.actor_user_id,
            "reason": row.reason,
            "business_key": row.business_key,
        }
        for row in rows
    ]
    return {
        "items": items,
        "next_cursor": str(rows[-1].id) if len(rows) == limit else None,
    }


@router.get("/reservations", response_model=ReservationPage)
async def get_reservations(
    db: db_dependency,
    actor: InventoryReader,
    cursor: UUID | None = None,
    limit: int = Query(default=25, ge=1, le=100),
    state: str | None = None,
    variant_id: UUID | None = None,
    location_id: UUID | None = None,
) -> dict:
    del actor
    query = (
        select(Reservation, CartLine.cart_id)
        .join(CartLine, CartLine.id == Reservation.cart_line_id)
        .order_by(Reservation.id)
        .limit(limit)
    )
    if cursor is not None:
        query = query.where(Reservation.id > cursor)
    if state is not None:
        query = query.where(Reservation.state == state.upper())
    if variant_id is not None:
        query = query.where(Reservation.variant_id == variant_id)
    if location_id is not None:
        query = query.where(Reservation.location_id == location_id)
    rows = (await db.execute(query)).all()
    return {
        "items": [
            {
                "id": row.id,
                "cart_line_id": row.cart_line_id,
                "cart_id": cart_id,
                "variant_id": row.variant_id,
                "location_id": row.location_id,
                "quantity": row.quantity,
                "state": row.state,
                "expires_at": row.expires_at,
                "converted_order_line_id": row.converted_order_line_id,
                "version": row.version,
            }
            for row, cart_id in rows
        ],
        "next_cursor": str(rows[-1][0].id) if len(rows) == limit else None,
    }


@router.post(
    "/inventory/receipts",
    status_code=status.HTTP_201_CREATED,
    response_model=ReceiptResponse,
)
async def create_inventory_receipt(
    body: ReceiptCreate,
    db: db_dependency,
    actor: ScopedInventoryAdjuster,
    idempotency_key: IdempotencyKey,
) -> dict:
    payload = body.model_dump(mode="json")
    claim, replay = await _claim_command(
        db,
        actor_id=actor.id,
        route="POST /admin/inventory/receipts",
        key=idempotency_key,
        payload=payload,
    )
    if replay is not None:
        return replay
    await require_record_scope(
        db,
        user=actor,
        permission=Permission.INVENTORY_ADJUST,
        scope_key="location_ids",
        record_id=body.location_id,
    )
    receipt = await inventory.receive_stock(
        db,
        variant_id=body.variant_id,
        location_id=body.location_id,
        quantity=body.quantity,
        business_key=body.business_key,
        unit_cost=body.unit_cost,
        currency=body.currency,
        reference=body.reference,
        actor_user_id=actor.id,
    )
    response = {
        "id": receipt.id,
        "variant_id": receipt.variant_id,
        "location_id": receipt.location_id,
        "received_qty": receipt.received_qty,
        "cost_state": receipt.cost_state,
        "allocated_value_minor": receipt.allocated_value_minor,
        "currency": receipt.currency,
    }
    complete_idempotency(
        claim.record,
        response_status=status.HTTP_201_CREATED,
        response_body_ref=json.dumps(response, default=str, separators=(",", ":")),
        business_result_type="inventory_receipt",
        business_result_id=receipt.id,
    )
    await db.commit()
    return response


@router.post(
    "/inventory/adjustments",
    status_code=status.HTTP_201_CREATED,
    response_model=InventoryAdjustmentResponse,
)
async def create_inventory_adjustment(
    body: InventoryAdjustmentCreate,
    db: db_dependency,
    actor: ScopedInventoryAdjuster,
    idempotency_key: IdempotencyKey,
) -> dict:
    payload = body.model_dump(mode="json")
    claim, replay = await _claim_command(
        db,
        actor_id=actor.id,
        route="POST /admin/inventory/adjustments",
        key=idempotency_key,
        payload=payload,
    )
    if replay is not None:
        return replay
    await require_record_scope(
        db,
        user=actor,
        permission=Permission.INVENTORY_ADJUST,
        scope_key="location_ids",
        record_id=body.location_id,
    )
    movement = await inventory.adjust_stock(
        db,
        variant_id=body.variant_id,
        location_id=body.location_id,
        bucket=body.bucket,
        quantity_delta=body.quantity_delta,
        business_key=body.business_key,
        reason=body.reason,
        actor_user_id=actor.id,
    )
    response = {
        "movement_id": movement.id,
        "variant_id": movement.variant_id,
        "location_id": body.location_id,
        "bucket": body.bucket,
        "quantity_delta": body.quantity_delta,
        "business_key": movement.business_key,
    }
    complete_idempotency(
        claim.record,
        response_status=status.HTTP_201_CREATED,
        response_body_ref=json.dumps(response, default=str, separators=(",", ":")),
        business_result_type="inventory_adjustment",
        business_result_id=movement.id,
    )
    await db.commit()
    return response


@router.post(
    "/inventory/transfers",
    status_code=status.HTTP_201_CREATED,
    response_model=InventoryTransferResponse,
)
async def create_inventory_transfer(
    body: InventoryTransferCommand,
    db: db_dependency,
    actor: ScopedInventoryAdjuster,
    idempotency_key: IdempotencyKey,
) -> dict:
    payload = body.model_dump(mode="json")
    claim, replay = await _claim_command(
        db,
        actor_id=actor.id,
        route="POST /admin/inventory/transfers",
        key=idempotency_key,
        payload=payload,
    )
    if replay is not None:
        return replay
    if isinstance(body, InventoryTransferDispatch):
        source_location_id = body.source_location_id
        destination_location_id = body.destination_location_id
        for location_id in (source_location_id, destination_location_id):
            await require_record_scope(
                db,
                user=actor,
                permission=Permission.INVENTORY_ADJUST,
                scope_key="location_ids",
                record_id=location_id,
            )
        movement = await inventory.dispatch_transfer(
            db,
            transfer_id=body.transfer_id,
            variant_id=body.variant_id,
            source_location_id=source_location_id,
            destination_location_id=destination_location_id,
            quantity=body.quantity,
            business_key=body.business_key,
            reason=body.reason,
            actor_user_id=actor.id,
        )
        transfer_state = "DISPATCHED"
    else:
        dispatch = await db.scalar(
            select(InventoryMovement).where(
                InventoryMovement.source_type == "TRANSFER_DISPATCH",
                InventoryMovement.source_id == body.transfer_id,
            )
        )
        if dispatch is None:
            raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Dispatched transfer was not found.", 404)
        source_location_id = dispatch.from_location_id
        destination_location_id = dispatch.to_location_id
        if source_location_id is None or destination_location_id is None:
            raise RuntimeError("transfer movement invariant violated")
        for location_id in (source_location_id, destination_location_id):
            await require_record_scope(
                db,
                user=actor,
                permission=Permission.INVENTORY_ADJUST,
                scope_key="location_ids",
                record_id=location_id,
            )
        movement = await inventory.receive_transfer(
            db,
            transfer_id=body.transfer_id,
            business_key=body.business_key,
            reason=body.reason,
            actor_user_id=actor.id,
        )
        transfer_state = "RECEIVED"
    response = {
        "movement_id": movement.id,
        "transfer_id": body.transfer_id,
        "state": transfer_state,
        "variant_id": movement.variant_id,
        "source_location_id": source_location_id,
        "destination_location_id": destination_location_id,
        "quantity": movement.quantity,
    }
    complete_idempotency(
        claim.record,
        response_status=status.HTTP_201_CREATED,
        response_body_ref=json.dumps(response, default=str, separators=(",", ":")),
        business_result_type="inventory_transfer",
        business_result_id=body.transfer_id,
    )
    await db.commit()
    return response


@router.get("/expenses", response_model=ExpensePage)
async def get_expenses(
    db: db_dependency,
    actor: FinanceReader,
    cursor: UUID | None = None,
    limit: int = Query(default=25, ge=1, le=100),
    category: str | None = None,
    actual_state: str | None = None,
) -> dict:
    del actor
    query = select(Expense).order_by(Expense.id).limit(limit)
    if cursor is not None:
        query = query.where(Expense.id > cursor)
    if category is not None:
        query = query.where(Expense.category == category)
    if actual_state is not None:
        query = query.where(Expense.actual_state == actual_state.upper())
    rows = list((await db.scalars(query)).all())
    return {
        "items": [
            {
                "id": row.id,
                "category": row.category,
                "amount_minor": row.amount_minor,
                "currency": row.currency,
                "actual_state": row.actual_state,
                "effective_at": row.effective_at,
                "tax_minor": row.tax_minor,
                "tax_recoverable_minor": row.tax_recoverable_minor,
                "source_type": row.source_type,
                "source_ref": row.source_ref,
                "period_start": row.period_start,
                "period_end": row.period_end,
            }
            for row in rows
        ],
        "next_cursor": str(rows[-1].id) if len(rows) == limit else None,
    }


@router.post(
    "/expenses",
    status_code=status.HTTP_201_CREATED,
    response_model=ExpenseResponse,
)
async def create_expense(
    body: ExpenseCreate,
    db: db_dependency,
    actor: CostWriter,
    idempotency_key: IdempotencyKey,
) -> dict:
    payload = body.model_dump(mode="json")
    claim, replay = await _claim_command(
        db,
        actor_id=actor.id,
        route="POST /admin/expenses",
        key=idempotency_key,
        payload=payload,
    )
    if replay is not None:
        return replay
    try:
        expense = await record_expense(
            db,
            ExpenseDraft(
                category=body.category,
                amount_minor=body.amount_minor,
                currency=body.currency,
                effective_at=body.effective_at,
                tax_minor=body.tax_minor,
                tax_recoverable_minor=body.tax_recoverable_minor,
                source_type=body.source_type,
                source_ref=body.source_ref,
                period_start=body.period_start,
                period_end=body.period_end,
                actual_state=body.actual_state,
            ),
        )
    except ValueError as exc:
        raise AppError(ErrorCode.VALIDATION_ERROR, str(exc), 422) from exc
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="finance.expense.record",
        object_type="expense",
        object_id=expense.id,
        after_diff={
            "category": expense.category,
            "amount_minor": expense.amount_minor,
            "currency": expense.currency,
            "actual_state": expense.actual_state,
        },
    )
    response = {
        "id": expense.id,
        "category": expense.category,
        "amount_minor": expense.amount_minor,
        "currency": expense.currency,
        "actual_state": expense.actual_state,
        "effective_at": expense.effective_at,
    }
    complete_idempotency(
        claim.record,
        response_status=status.HTTP_201_CREATED,
        response_body_ref=json.dumps(response, default=str, separators=(",", ":")),
        business_result_type="expense",
        business_result_id=expense.id,
    )
    await db.commit()
    return response
