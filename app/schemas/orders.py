"""Day 4 checkout, order, shipment, and tracking API schemas."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class AddressInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    wilaya_id: UUID
    commune_id: UUID
    address_line1: str = Field(min_length=3, max_length=300)
    address_line2: str | None = Field(default=None, max_length=300)
    recipient_name: str = Field(min_length=2, max_length=160)
    recipient_phone: str = Field(min_length=8, max_length=32)
    delivery_notes: str | None = Field(default=None, max_length=500)


class ConsentChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    purpose: str = Field(min_length=1, max_length=100)
    document_version: str = Field(min_length=1, max_length=100)
    action: Literal["GRANTED", "REVOKED"]


class CheckoutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cart_id: UUID
    expected_cart_version: int = Field(ge=1)
    quote_id: UUID
    verification_proof_id: UUID | None = None
    address: AddressInput | None = None
    pickup_point_id: UUID | None = None
    accepted_terms_version: UUID
    consents: list[ConsentChoice] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def one_destination(self) -> "CheckoutRequest":
        if (self.address is None) == (self.pickup_point_id is None):
            raise ValueError("exactly one address or pickup point is required")
        return self


class CheckoutResponse(BaseModel):
    order_id: UUID
    order_number: str
    decision_state: str
    fulfillment_state: str
    collection_state: str
    reconciliation_state: str
    items_total_minor: int
    delivery_total_minor: int
    tax_total_minor: int
    discount_total_minor: int
    grand_total_minor: int
    currency: str
    document_id: UUID
    order_access_token: str | None = None
    version: int


class CancelLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_line_id: UUID
    quantity: int = Field(ge=1)


class CancellationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    lines: list[CancelLine] = Field(default_factory=list, max_length=100)
    reason: str = Field(min_length=3, max_length=1000)


class CancellationResponse(BaseModel):
    id: UUID
    order_id: UUID
    state: str
    requested_lines: list[dict]
    version: int


class OrderSummary(BaseModel):
    id: UUID
    order_number: str
    placed_at: datetime
    decision_state: str
    fulfillment_state: str
    collection_state: str
    grand_total_minor: int
    currency: str
    version: int


class OrderListResponse(BaseModel):
    items: list[OrderSummary]
    next_cursor: str | None = None


class OrderDetail(OrderSummary):
    lines: list[dict]
    contact: dict
    address: dict
    delivery: dict | None
    events: list[dict]
    shipments: list[dict]
    allowed_actions: list[str]
    risk: dict | None = None
    internal_notes: list[dict] | None = None


class OrderCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    reason: str = Field(min_length=3, max_length=1000)


class PackLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_line_id: UUID
    quantity: int = Field(ge=1)


class PackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    location_id: UUID
    lines: list[PackLine] = Field(min_length=1, max_length=100)
    evidence_ref: str | None = Field(default=None, max_length=500)


class PackingResponse(BaseModel):
    id: UUID
    order_id: UUID
    state: str
    packed_at: datetime
    lines: list[dict]
    order_version: int


class AmendmentLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_line_id: UUID
    quantity: int = Field(ge=1)


class AmendmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    lines: list[AmendmentLine] = Field(min_length=1, max_length=100)
    address: AddressInput | None = None
    reason: str = Field(min_length=3, max_length=1000)
    customer_acceptance_evidence: str | None = Field(default=None, max_length=1000)


class ShipmentLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_line_id: UUID
    quantity: int = Field(ge=1)


class ShipmentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    courier_account_id: UUID
    delivery_method: Literal["HOME", "PICKUP"]
    location_id: UUID
    lines: list[ShipmentLine] = Field(min_length=1, max_length=100)
    weight_grams: int = Field(ge=1)
    dimensions: dict | None = None
    cod_amount_minor: int = Field(ge=0)


class ShipmentResponse(BaseModel):
    shipment_id: UUID
    operation_id: UUID
    external_ref: str
    booking_state: str
    physical_state: str
    operation_state: str
    version: int


class ShipmentCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    evidence_ref: str | None = Field(default=None, max_length=1000)
    reason: str | None = Field(default=None, max_length=1000)


class TrackingAccessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: UUID | None = None
    order_access_token: str | None = Field(default=None, min_length=20, max_length=512)

    @model_validator(mode="after")
    def one_credential(self) -> "TrackingAccessRequest":
        if (self.order_id is None) == (self.order_access_token is None):
            raise ValueError("provide exactly one order ID or order access token")
        return self


class TrackingAccessResponse(BaseModel):
    access_id: UUID
    expires_at: datetime


class TrackingResponse(BaseModel):
    order_number: str
    fulfillment_state: str
    shipments: list[dict]
    last_refreshed_at: datetime | None


class WebhookResponse(BaseModel):
    event_id: UUID
    accepted: bool
    duplicate: bool
