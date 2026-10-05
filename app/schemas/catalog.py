"""Catalog and availability schemas."""

from uuid import UUID

from pydantic import BaseModel, Field

from app.common import Money


class PublicVariant(BaseModel):
    id: UUID
    sku: str
    option_values: dict[str, str]
    price: Money
    available: bool = False
    low_stock: bool = False


class PublicMedia(BaseModel):
    id: UUID
    owner_type: str
    owner_id: UUID
    mime_type: str
    purpose: str


class PublicProduct(BaseModel):
    id: UUID
    category_id: UUID
    title: str
    description: str
    variants: list[PublicVariant]
    media: list[PublicMedia] = Field(default_factory=list)


class PublicProductPage(BaseModel):
    items: list[PublicProduct]
    next_cursor: str | None = None


class PublicCategory(BaseModel):
    id: UUID
    parent_id: UUID | None = None
    label: str


class PublicCategoryPage(BaseModel):
    items: list[PublicCategory]
    next_cursor: str | None = None
