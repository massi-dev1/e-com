"""Authentication, OTP, MFA, invitation, and recovery schemas."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class OTPRequest(BaseModel):
    purpose: Literal["REGISTER_EMAIL", "REGISTER_PHONE", "CHECKOUT"]
    channel: Literal["EMAIL", "SMS"]
    destination: str = Field(min_length=3, max_length=320)
    checkout_id: UUID | None = None


class OTPChallengeResponse(BaseModel):
    challenge_id: UUID
    expires_at: datetime
    development_code: str | None = Field(
        default=None,
        description="Local-development code; never returned outside development.",
    )


class OTPVerifyRequest(BaseModel):
    challenge_id: UUID
    code: str = Field(pattern=r"^\d{6}$")


class OTPProofResponse(BaseModel):
    proof_id: UUID
    purpose: str
    expires_at: datetime


class MFAVerifyRequest(BaseModel):
    challenge_id: UUID
    code: str = Field(pattern=r"^\d{6}$")


class MFAChallengeResponse(BaseModel):
    mfa_required: Literal[True] = True
    challenge_id: UUID
    expires_at: datetime
    development_code: str | None = Field(
        default=None,
        description="Local-development code; never returned outside development.",
    )

class RegisterRequest(BaseModel):
    email: EmailStr
    phone: str = Field(min_length=8, max_length=32)
    password: str = Field(min_length=8, max_length=1024)
    email_proof_id: UUID
    phone_proof_id: UUID
    preferred_locale: Literal["ar", "fr"] = "ar"


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=1024)


class UserResponse(BaseModel):
    id: UUID
    email: str
    account_type: str
    customer_id: UUID | None = None
    preferred_locale: str | None = None
    version: int | None = None


class CustomerProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preferred_locale: Literal["ar", "fr"]
    expected_version: int = Field(ge=1)


class PasswordResetRequest(BaseModel):
    email: EmailStr


class PasswordResetComplete(BaseModel):
    challenge_id: UUID
    token: str = Field(min_length=16, max_length=512)
    new_password: str = Field(min_length=8, max_length=1024)


class MessageResponse(BaseModel):
    message: str
