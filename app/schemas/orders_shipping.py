"""Order, shipment, tracking, geography, and rate schemas."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.common import utcnow


class WilayaResponse(BaseModel):
    id: UUID
    stable_id: str
    official_code: str
    name_ar: str
    name_fr: str
    geography_version: str


class CommuneResponse(BaseModel):
    id: UUID
    wilaya_id: UUID
    stable_id: str
    official_code: str
    name_ar: str
    name_fr: str
    geography_version: str


class PickupPointResponse(BaseModel):
    id: UUID
    courier_account_id: UUID
    external_code: str
    area_ref: str | None
    label_ar: str | None
    label_fr: str | None
    address: str | None


class CourierAccountCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    adapter_type: Literal["manual", "test"]
    adapter_version: str | None = Field(default=None, max_length=100)
    credentials: dict | None = None
    contract_ref: str | None = Field(default=None, max_length=255)
    callback_identity: str | None = Field(default=None, max_length=255)


class CourierAccountUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)
    credentials: dict | None = None
    contract_ref: str | None = Field(default=None, max_length=255)
    callback_identity: str | None = Field(default=None, max_length=255)
    enabled: bool | None = None


class CourierAccountResponse(BaseModel):
    id: UUID
    adapter_type: str
    adapter_version: str | None
    capabilities: dict | None
    contract_ref: str | None
    callback_identity: str | None
    enabled: bool
    verified_at: datetime | None
    has_credentials: bool
    version: int


class CourierTestResponse(BaseModel):
    verified: bool
    capabilities: dict
    details: dict


class ShippingRateWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["CUSTOMER", "COURIER_ESTIMATE"]
    courier_account_id: UUID | None = None
    origin_area_id: UUID | None = None
    destination_area_id: UUID
    delivery_method: Literal["HOME", "PICKUP"]
    weight_min_grams: int | None = Field(default=None, ge=0)
    weight_max_grams: int | None = Field(default=None, gt=0)
    base_amount_minor: int = Field(ge=0)
    extra_weight_amount_minor: int = Field(default=0, ge=0)
    cod_amount_minor: int = Field(default=0, ge=0)
    insurance_amount_minor: int = Field(default=0, ge=0)
    currency: str = Field(min_length=3, max_length=3)
    effective_from: datetime = Field(default_factory=utcnow)
    effective_to: datetime | None = None
    contract_ref: str | None = None
    source_ref: str | None = None
    state: Literal["DRAFT", "PUBLISHED", "DISABLED"] = "DRAFT"
    is_fallback: bool = False
    promise_min_days: int | None = Field(default=None, ge=0)
    promise_max_days: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def validate_bounds(self):
        if (
            self.weight_min_grams is not None
            and self.weight_max_grams is not None
            and self.weight_max_grams <= self.weight_min_grams
        ):
            raise ValueError("weight maximum must exceed minimum")
        if self.kind == "COURIER_ESTIMATE" and self.courier_account_id is None:
            raise ValueError("courier estimate requires a courier account")
        if self.effective_to is not None and self.effective_to <= self.effective_from:
            raise ValueError("effective_to must be after effective_from")
        return self


class ShippingRateUpdate(ShippingRateWrite):
    expected_version: int = Field(ge=1)


class ShippingRateResponse(ShippingRateWrite):
    id: UUID
    version: int


class ServiceabilityWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    courier_account_id: UUID | None = None
    origin_area_id: UUID | None = None
    destination_area_id: UUID
    delivery_method: Literal["HOME", "PICKUP"]
    weight_min_grams: int | None = Field(default=None, ge=0)
    weight_max_grams: int | None = Field(default=None, gt=0)
    cod_supported: bool = True
    state: Literal["DRAFT", "PUBLISHED", "DISABLED"] = "DRAFT"
    effective_from: datetime = Field(default_factory=utcnow)
    effective_to: datetime | None = None

    @model_validator(mode="after")
    def validate_bounds(self):
        if (
            self.weight_min_grams is not None
            and self.weight_max_grams is not None
            and self.weight_max_grams <= self.weight_min_grams
        ):
            raise ValueError("weight maximum must exceed minimum")
        if self.effective_to is not None and self.effective_to <= self.effective_from:
            raise ValueError("effective_to must be after effective_from")
        return self


class ServiceabilityUpdate(ServiceabilityWrite):
    expected_version: int = Field(ge=1)


class ServiceabilityResponse(ServiceabilityWrite):
    id: UUID
    version: int


class LocationMappingWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    courier_account_id: UUID
    geography_version_id: UUID
    local_area_id: UUID
    external_code: str = Field(min_length=1, max_length=255)
    external_label: str | None = Field(default=None, max_length=255)
    valid_from: datetime = Field(default_factory=utcnow)
    valid_to: datetime | None = None


class LocationMappingUpdate(LocationMappingWrite):
    expected_version: int = Field(ge=1)


class LocationMappingResponse(LocationMappingWrite):
    id: UUID
    version: int
