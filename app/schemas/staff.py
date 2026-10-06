"""Day 3 staff delegation and account-lifecycle API schemas."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class RoleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)
    permission_keys: list[str] = Field(default_factory=list, max_length=100)
    grantable_scope: dict | None = None


class RoleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)
    permission_keys: list[str] | None = Field(default=None, max_length=100)
    grantable_scope: dict | None = None
    state: Literal["ACTIVE", "DISABLED"] | None = None


class RoleResponse(BaseModel):
    id: UUID
    name: str
    description: str | None
    state: str
    permission_keys: list[str]
    grantable_scope: dict | None
    version: int


class PermissionResponse(BaseModel):
    id: UUID
    key: str
    description: str | None


class StaffInvitationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: EmailStr
    role_ids: list[UUID] = Field(min_length=1, max_length=20)
    record_scope: dict | None = None


class StaffInvitationResponse(BaseModel):
    id: UUID
    recipient_email: str
    status: str
    roles: list[dict]
    expires_at: datetime
    token: str | None = None


class StaffInvitationAccept(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str = Field(min_length=8, max_length=1024)
    phone_proof_id: UUID
    mfa_type: Literal["SMS"] = "SMS"


class StaffResponse(BaseModel):
    id: UUID
    email: str
    account_type: str
    state: str
    roles: list[dict]
    version: int


class StaffUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)
    state: Literal["ACTIVE", "SUSPENDED", "DEACTIVATED"] | None = None
    role_ids: list[UUID] | None = Field(default=None, min_length=1, max_length=20)
    record_scope: dict | None = None


class OwnershipTransfer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_user_id: UUID


class ContactChangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    contact_type: Literal["PHONE", "EMAIL"]
    verification_proof_id: UUID
    expected_version: int = Field(ge=1)


class RecoveryIntake(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: EmailStr | None = None
    phone: str | None = Field(default=None, min_length=8, max_length=32)
    evidence_description: str = Field(min_length=10, max_length=2000)


class DeletionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str | None = Field(default=None, max_length=1000)


class IntakeResponse(BaseModel):
    id: UUID
    state: str
    due_at: datetime | None = None
    expires_at: datetime | None = None


class ContactChangeResponse(BaseModel):
    id: UUID
    state: str
    version: int


class GuestSessionResponse(BaseModel):
    id: UUID
    expires_at: datetime
