"""Day 3 cart, reservation, and immutable quote schemas."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class CartCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CartLineWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    quantity: int = Field(ge=1, le=999)
    expected_version: int = Field(ge=1)


class CartLineDelete(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)


class CartLineResponse(BaseModel):
    id: UUID
    variant_id: UUID
    quantity: int
    reservations: list[dict]
    version: int


class CartResponse(BaseModel):
    id: UUID
    state: str
    lines: list[CartLineResponse]
    version: int
    expires_at: datetime | None


class CartMergeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_cart_id: UUID
    expected_version: int = Field(ge=1)
    source_expected_version: int = Field(ge=1)


class CartMergeResponse(BaseModel):
    cart: CartResponse
    conflicts: list[dict]


class QuoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)
    destination_commune_id: UUID
    delivery_method: Literal["HOME", "PICKUP"]
    coupon_id: UUID | None = None
    cod: bool = True


class QuoteResponse(BaseModel):
    id: UUID
    cart_id: UUID
    cart_version: int
    lines: list[dict]
    items_total_minor: int
    delivery_total_minor: int
    courier_estimate_minor: int | None
    tax_total_minor: int
    discount_total_minor: int
    grand_total_minor: int
    currency: str
    delivery: dict
    rate_versions: dict | None
    policy_versions: dict | None
    configuration_versions: dict | None
    expires_at: datetime
    quote_hash: str
    signature: str
