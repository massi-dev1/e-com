"""Public catalog routes."""

from uuid import UUID

from fastapi import APIRouter, Query

from app.dependencies import db_dependency
from app.errors import AppError, ErrorCode
from app.schemas.catalog import PublicCategoryPage, PublicProduct, PublicProductPage
from app.services.catalog import (
    get_public_product,
    list_public_categories,
    list_public_products,
)

router = APIRouter(prefix="/catalog", tags=["catalog"])


@router.get("/categories", response_model=PublicCategoryPage)
async def categories(
    db: db_dependency,
    locale: str = Query(default="ar", pattern="^(ar|fr)$"),
    cursor: UUID | None = None,
    limit: int = Query(default=25, ge=1, le=100),
    search: str | None = Query(default=None, min_length=1, max_length=200),
) -> PublicCategoryPage:
    items = await list_public_categories(
        db,
        locale=locale,
        after_id=cursor,
        limit=limit,
        search=search,
    )
    next_cursor = str(items[-1].id) if len(items) == limit else None
    return PublicCategoryPage(items=items, next_cursor=next_cursor)


@router.get("/products", response_model=PublicProductPage)
async def products(
    db: db_dependency,
    locale: str = Query(default="ar", pattern="^(ar|fr)$"),
    cursor: UUID | None = None,
    limit: int = Query(default=25, ge=1, le=100),
    search: str | None = Query(default=None, min_length=1, max_length=200),
    category_id: UUID | None = None,
    available_only: bool = False,
    option_key: str | None = Query(default=None, min_length=1, max_length=100),
    option_value: str | None = Query(default=None, min_length=1, max_length=100),
) -> PublicProductPage:
    if (option_key is None) != (option_value is None):
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Both option_key and option_value are required together.",
            422,
        )
    options = {option_key: option_value} if option_key and option_value else None
    kwargs = {"locale": locale, "after_id": cursor, "limit": limit}
    if search is not None:
        kwargs["search"] = search
    if category_id is not None:
        kwargs["category_id"] = category_id
    if available_only:
        kwargs["available_only"] = True
    if options:
        kwargs["option_values"] = options
    items = await list_public_products(db, **kwargs)
    next_cursor = str(items[-1].id) if len(items) == limit else None
    return PublicProductPage(items=items, next_cursor=next_cursor)


@router.get("/products/{product_id}", response_model=PublicProduct)
async def product_detail(
    product_id: UUID,
    db: db_dependency,
    locale: str = Query(default="ar", pattern="^(ar|fr)$"),
) -> PublicProduct:
    product = await get_public_product(
        db,
        product_id=product_id,
        locale=locale,
    )
    if product is None:
        raise AppError(
            ErrorCode.RESOURCE_NOT_FOUND,
            "Product was not found.",
            404,
        )
    return product
