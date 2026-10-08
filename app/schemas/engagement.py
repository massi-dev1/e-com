"""Day 6 engagement, notification, document, export, and reporting schemas."""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator


class SuggestionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject: str = Field(min_length=3, max_length=2000)
    media_refs: list[str] = Field(default_factory=list, max_length=5)


class SuggestionModerate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    status: Literal["UNDER_REVIEW", "ACCEPTED", "REJECTED", "ADDED"]
    response: str | None = Field(default=None, max_length=2000)
    linked_product_id: UUID | None = None


class SuggestionResponse(BaseModel):
    id: UUID
    subject: str
    media_refs: list[str] = Field(default_factory=list)
    status: str
    response: str | None = None
    linked_product_id: UUID | None = None
    version: int
    created_at: datetime


class ConsentCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")

    purpose: Literal["TERMS", "PRIVACY", "MARKETING", "ANALYTICS"]
    action: Literal["GRANT", "REVOKE"]
    document_version: str | None = Field(default=None, max_length=100)


class ConsentResponse(BaseModel):
    id: UUID
    purpose: str
    action: str
    document_version: str | None = None
    evidence_ref: str | None = None
    occurred_at: datetime
    current: bool


class PushSubscriptionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    endpoint: HttpUrl
    p256dh: str = Field(min_length=1, max_length=1000)
    auth: str = Field(min_length=1, max_length=1000)


class PushSubscriptionResponse(BaseModel):
    id: UUID
    state: str
    version: int


class BrowserMarketingEventCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_name: Literal[
        "PageView", "ViewContent", "AddToCart", "InitiateCheckout", "Purchase", "Lead"
    ]
    event_id: str = Field(min_length=8, max_length=200)
    quote_id: UUID | None = None
    session_id: UUID | None = None
    consent_evidence_ref: str | None = Field(default=None, max_length=255)
    properties: dict[str, Any] = Field(default_factory=dict)


class NotificationResponse(BaseModel):
    id: UUID
    payload: dict[str, Any] | None = None
    reference_url: str | None = None
    read_at: datetime | None = None
    created_at: datetime
    version: int


class AnnouncementCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    purpose: Literal["TRANSACTIONAL", "MARKETING"]
    channel: Literal["IN_APP", "EMAIL", "SMS", "PUSH"]
    locale: Literal["ar", "fr"]
    template_version: str = Field(min_length=1, max_length=100)
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=4000)


class DocumentResponse(BaseModel):
    id: UUID
    type: str
    issued_number: str | None = None
    order_id: UUID | None = None
    status: str
    locale: str
    checksum: str | None = None
    issued_at: datetime | None = None
    version: int


class DownloadLinkResponse(BaseModel):
    access_id: UUID
    token: str
    expires_at: datetime
    download_path: str


class AdSpendCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str = Field(min_length=1, max_length=100)
    campaign_ref: str | None = Field(default=None, max_length=255)
    period_start: datetime
    period_end: datetime
    amount_minor: int = Field(ge=0)
    currency: str = Field(pattern="^[A-Za-z]{3}$")
    import_ref: str = Field(min_length=1, max_length=255)
    evidence_ref: str = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def validate_period(self) -> "AdSpendCreate":
        if self.period_end <= self.period_start:
            raise ValueError("period_end must be after period_start")
        return self


class CostAllocationItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: UUID | None = None
    order_line_id: UUID | None = None
    amount_minor: int = Field(gt=0)

    @model_validator(mode="after")
    def validate_target(self) -> "CostAllocationItem":
        if self.order_id is None and self.order_line_id is None:
            raise ValueError("order_id or order_line_id is required")
        return self


class CostAllocationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_type: Literal["EXPENSE", "AD_SPEND"]
    source_id: UUID
    expected_version: int = Field(ge=1)
    method: str = Field(min_length=1, max_length=100)
    allocations: list[CostAllocationItem] = Field(min_length=1, max_length=1000)


class ExportCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    export_type: Literal["ORDERS", "CUSTOMERS", "FINANCE", "INVENTORY"]
    filters: dict[str, Any] = Field(default_factory=dict)


class JobResponse(BaseModel):
    id: UUID
    job_type: str
    state: str
    progress: dict[str, Any] | None = None
    result: str | None = None
    error: str | None = None
    finished_at: datetime | None = None


class ReportEnvelope(BaseModel):
    report_type: str
    date_range: dict[str, datetime]
    basis: str
    currency: str
    filters: dict[str, Any]
    freshness_at: datetime
    source_revision: str
    coverage: dict[str, Any]
    allocation_version: int | None = None
    completeness: Literal["COMPLETE", "INCOMPLETE"]
    metrics: dict[str, Any]
