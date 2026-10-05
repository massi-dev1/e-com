"""Authenticated customer profile, ownership, and engagement routes."""

from fastapi import APIRouter
from sqlalchemy import select

from app.dependencies import customer_dependency, db_dependency, user_dependency
from app.errors import AppError, ErrorCode
from app.events import record_audit_event
from app.models.identity import Customer
from app.schemas.auth import CustomerProfileUpdate, UserResponse

router = APIRouter(tags=["customer"])


@router.get("/me", response_model=UserResponse)
async def get_me(
    user: user_dependency,
    customer: customer_dependency,
) -> UserResponse:
    return UserResponse(
        id=user.id,
        email=user.email,
        account_type=user.account_type,
        customer_id=customer.id,
        preferred_locale=customer.preferred_locale,
        version=customer.version,
    )


@router.patch("/me", response_model=UserResponse)
async def update_me(
    body: CustomerProfileUpdate,
    db: db_dependency,
    user: user_dependency,
    customer: customer_dependency,
) -> UserResponse:
    locked = await db.scalar(
        select(Customer).where(Customer.id == customer.id).with_for_update()
    )
    if locked is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Customer was not found.", 404)
    if locked.version != body.expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The customer profile has changed.",
            409,
            current_version=locked.version,
        )
    locked.preferred_locale = body.preferred_locale
    await db.flush()
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=user.id,
        action="customer.profile.update",
        object_type="customer",
        object_id=locked.id,
        after_diff={"preferred_locale": locked.preferred_locale},
    )
    await db.commit()
    return UserResponse(
        id=user.id,
        email=user.email,
        account_type=user.account_type,
        customer_id=locked.id,
        preferred_locale=locked.preferred_locale,
        version=locked.version,
    )
