"""Administration command schemas for Day 2 configuration and stock work."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class CategoryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label_ar: str = Field(min_length=1)
    label_fr: str = Field(min_length=1)
    parent_id: UUID | None = None


class CategoryUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    label_ar: str = Field(min_length=1)
    label_fr: str = Field(min_length=1)
    parent_id: UUID | None = None


class TranslationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1)
    description: str = Field(min_length=1)


class ProductCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category_id: UUID
    translations: dict[Literal["ar", "fr"], TranslationInput]


class ProductUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    category_id: UUID


class VariantCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sku: str = Field(min_length=1)
    option_values: dict[str, str] = Field(min_length=1)
    weight_grams: int | None = Field(default=None, gt=0)
    length_mm: int | None = Field(default=None, gt=0)
    width_mm: int | None = Field(default=None, gt=0)
    height_mm: int | None = Field(default=None, gt=0)
    low_stock_threshold: int | None = Field(default=None, ge=0)


class DirectVariantCreate(VariantCreate):
    product_id: UUID


class VariantUpdate(VariantCreate):
    expected_version: int = Field(ge=1)


class ProductTranslationUpdate(TranslationInput):
    expected_version: int = Field(ge=1)


class PriceChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    variant_id: UUID
    customer_amount_minor: int = Field(ge=0)
    currency: str = Field(pattern="^[A-Za-z]{3}$")
    tax_profile_id: UUID
    effective_at: datetime | None = None


class ConfigurationDraftInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    family: str = Field(min_length=1)
    schema_version: str = Field(min_length=1)
    payload: dict
    change_reason: str | None = None


class ConfigurationDraftUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    schema_version: str | None = Field(default=None, min_length=1)
    payload: dict
    change_reason: str | None = None


class PolicyDraftInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str = Field(min_length=1)
    terms: dict
    product_id: UUID | None = None
    category_id: UUID | None = None
    variant_id: UUID | None = None


class PolicyDraftUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    terms: dict


class PublishCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)


class ReceiptCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    variant_id: UUID
    location_id: UUID
    quantity: int = Field(gt=0)
    business_key: str = Field(min_length=1)
    unit_cost: Decimal | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, pattern="^[A-Za-z]{3}$")
    reference: str | None = None


class ExpenseCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: str = Field(min_length=1)
    amount_minor: int = Field(ge=0)
    currency: str = Field(pattern="^[A-Za-z]{3}$")
    effective_at: datetime
    tax_minor: int = Field(default=0, ge=0)
    tax_recoverable_minor: int | None = Field(default=None, ge=0)
    source_type: str | None = None
    source_ref: str | None = None
    period_start: datetime | None = None
    period_end: datetime | None = None
    actual_state: Literal["ACTUAL", "ESTIMATED"] = "ACTUAL"


class StockLocationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1)
    label: str | None = None
    address_line1: str | None = None
    address_line2: str | None = None
    city: str | None = None
    wilaya_code: str | None = None
    is_default: bool = False


class MediaMetadataCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    owner_type: Literal["PRODUCT", "VARIANT"]
    owner_id: UUID
    object_key: str = Field(min_length=1)
    mime_type: str = Field(min_length=3)
    size_bytes: int = Field(ge=0)
    checksum: str = Field(min_length=1)
    purpose: str = Field(min_length=1)


class MediaScanUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    scan_state: Literal["CLEAN", "REJECTED"]


class InventoryAdjustmentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    variant_id: UUID
    location_id: UUID
    bucket: Literal["SELLABLE", "QUARANTINE"]
    quantity_delta: int
    business_key: str = Field(min_length=1, max_length=255)
    reason: str = Field(min_length=1, max_length=2000)


class InventoryTransferDispatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["DISPATCH"]
    transfer_id: UUID
    variant_id: UUID
    source_location_id: UUID
    destination_location_id: UUID
    quantity: int = Field(gt=0)
    business_key: str = Field(min_length=1, max_length=255)
    reason: str = Field(min_length=1, max_length=2000)


class InventoryTransferReceive(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["RECEIVE"]
    transfer_id: UUID
    business_key: str = Field(min_length=1, max_length=255)
    reason: str | None = Field(default=None, max_length=2000)


InventoryTransferCommand = Annotated[
    InventoryTransferDispatch | InventoryTransferReceive,
    Field(discriminator="action"),
]


class BusinessProfileCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    legal_name: str = Field(min_length=1)
    display_name: str = Field(min_length=1)
    legal_form: str | None = None
    registration_id: str | None = None
    tax_id: str | None = None
    support_email: EmailStr
    support_phone: str | None = None
    privacy_email: EmailStr
    address_snapshot: dict = Field(min_length=1)
    currency: str = Field(pattern="^[A-Za-z]{3}$")
    timezone: str = "Africa/Algiers"


class BusinessProfileUpdate(BusinessProfileCreate):
    expected_version: int = Field(ge=1)


class CategoryResponse(BaseModel):
    id: UUID
    parent_id: UUID | None = None
    status: str
    label_ar: str
    label_fr: str
    version: int


class StatusVersionResponse(BaseModel):
    id: UUID
    status: str
    version: int


class ProductResponse(BaseModel):
    id: UUID
    category_id: UUID | None = None
    status: str
    version: int


class ProductUpdateResponse(ProductResponse):
    pass


class ProductTranslationResponse(BaseModel):
    product_id: UUID
    locale: str
    title: str
    description: str
    version: int


class VariantPriceDetail(BaseModel):
    id: UUID
    customer_amount_minor: int
    currency: str
    tax_profile_id: UUID
    valid_from: datetime
    valid_to: datetime | None = None


class CatalogMediaDetail(BaseModel):
    id: UUID
    owner_type: str
    owner_id: UUID
    mime_type: str
    size_bytes: int
    scan_state: str
    purpose: str
    version: int


class VariantResponse(BaseModel):
    id: UUID
    product_id: UUID | None = None
    sku: str | None = None
    option_values: dict[str, str] | None = None
    weight_grams: int | None = None
    length_mm: int | None = None
    width_mm: int | None = None
    height_mm: int | None = None
    low_stock_threshold: int | None = None
    status: str
    version: int
    prices: list[VariantPriceDetail] = Field(default_factory=list)
    media: list[CatalogMediaDetail] = Field(default_factory=list)


class ProductDetailResponse(ProductResponse):
    translations: list[ProductTranslationResponse] = Field(default_factory=list)
    variants: list[VariantResponse] = Field(default_factory=list)
    media: list[CatalogMediaDetail] = Field(default_factory=list)


class CategoryPage(BaseModel):
    items: list[CategoryResponse]
    next_cursor: str | None = None


class ProductPage(BaseModel):
    items: list[ProductResponse]
    next_cursor: str | None = None


class VariantPage(BaseModel):
    items: list[VariantResponse]
    next_cursor: str | None = None


class MediaMetadataResponse(BaseModel):
    id: UUID
    owner_type: str
    owner_id: UUID
    mime_type: str
    size_bytes: int
    scan_state: str
    purpose: str
    version: int


class PriceResponse(BaseModel):
    id: UUID
    variant_id: UUID
    customer_amount_minor: int
    currency: str
    valid_from: datetime
    valid_to: datetime | None = None


class ConfigurationResponse(BaseModel):
    id: UUID
    family: str
    revision: int
    schema_version: str | None = None
    payload: dict | None = None
    status: str
    effective_at: datetime | None = None
    change_reason: str | None = None
    version: int


class PolicyResponse(BaseModel):
    id: UUID
    kind: str | None = None
    terms: dict | None = None
    product_id: UUID | None = None
    category_id: UUID | None = None
    variant_id: UUID | None = None
    status: str
    effective_at: datetime | None = None
    change_reason: str | None = None
    version: int


class PolicyPage(BaseModel):
    items: list[PolicyResponse]
    next_cursor: str | None = None


class BusinessProfileResponse(BusinessProfileCreate):
    id: UUID
    lifecycle_state: str
    version: int


class BusinessActivationResponse(BaseModel):
    id: UUID
    lifecycle_state: str
    version: int


class StockLocationResponse(BaseModel):
    id: UUID
    code: str
    label: str | None = None
    state: str
    is_default: bool
    version: int


class StockLocationPage(BaseModel):
    items: list[StockLocationResponse]
    next_cursor: str | None = None


class ReceiptResponse(BaseModel):
    id: UUID
    variant_id: UUID
    location_id: UUID
    received_qty: int
    cost_state: str
    allocated_value_minor: int | None = None
    currency: str | None = None


class ExpenseResponse(BaseModel):
    id: UUID
    category: str
    amount_minor: int
    currency: str
    actual_state: str
    effective_at: datetime
    tax_minor: int = 0
    tax_recoverable_minor: int | None = None
    source_type: str | None = None
    source_ref: str | None = None
    period_start: datetime | None = None
    period_end: datetime | None = None


class ExpensePage(BaseModel):
    items: list[ExpenseResponse]
    next_cursor: str | None = None


class InventoryAdjustmentResponse(BaseModel):
    movement_id: UUID
    variant_id: UUID
    location_id: UUID
    bucket: str
    quantity_delta: int
    business_key: str


class InventoryTransferResponse(BaseModel):
    movement_id: UUID
    transfer_id: UUID
    state: Literal["DISPATCHED", "RECEIVED"]
    variant_id: UUID
    source_location_id: UUID
    destination_location_id: UUID
    quantity: int


class InventoryBalanceResponse(BaseModel):
    id: UUID
    variant_id: UUID
    sku: str
    location_id: UUID
    location_code: str
    sellable_on_hand: int
    quarantine: int
    cart_held: int
    order_allocated: int
    in_transit: int
    available_to_sell: int
    low_stock: bool
    currency: str | None = None
    valuation_state: str | None = None
    version: int


class InventoryBalancePage(BaseModel):
    items: list[InventoryBalanceResponse]
    next_cursor: str | None = None


class InventoryMovementResponse(BaseModel):
    id: UUID
    occurred_at: datetime
    recorded_at: datetime
    variant_id: UUID
    from_location_id: UUID | None = None
    to_location_id: UUID | None = None
    from_bucket: str | None = None
    to_bucket: str | None = None
    quantity: int
    cost_minor: int | None = None
    currency: str | None = None
    source_type: str
    source_id: UUID | None = None
    actor_user_id: UUID | None = None
    reason: str | None = None
    business_key: str


class InventoryMovementPage(BaseModel):
    items: list[InventoryMovementResponse]
    next_cursor: str | None = None


class ReservationResponse(BaseModel):
    id: UUID
    cart_line_id: UUID
    cart_id: UUID
    variant_id: UUID
    location_id: UUID
    quantity: int
    state: str
    expires_at: datetime
    converted_order_line_id: UUID | None = None
    version: int


class ReservationPage(BaseModel):
    items: list[ReservationResponse]
    next_cursor: str | None = None
