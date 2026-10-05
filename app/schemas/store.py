"""Public store identity and capability schemas."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field


class PublicStorePolicy(BaseModel):
    id: UUID
    kind: str
    terms: dict
    effective_at: datetime


class PublicStoreResponse(BaseModel):
    display_name: str
    support_email: str | None = None
    support_phone: str | None = None
    privacy_email: str | None = None
    address: dict | None = None
    currency: str
    timezone: str
    supported_locales: list[str] = Field(default_factory=lambda: ["ar", "fr"])
    capabilities: dict = Field(default_factory=dict)
    policies: list[PublicStorePolicy] = Field(default_factory=list)
