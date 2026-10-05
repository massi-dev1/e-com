"""Authentication, permission, and ownership dependencies."""

from collections.abc import Callable
from datetime import timedelta
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Request, Security
from fastapi.security import APIKeyCookie
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.common import utcnow
from app.config import settings
from app.database import get_db
from app.errors import AppError, ErrorCode
from app.models.identity import (
    Customer,
    Role,
    RolePermission,
    Session,
    User,
    UserRole,
)
from app.models.identity import Permission as PermissionModel
from app.permissions import Permission
from app.security import hash_token

db_dependency = Annotated[AsyncSession, Depends(get_db)]
session_scheme = APIKeyCookie(
    name=settings.session_cookie_name,
    scheme_name="SessionCookie",
    auto_error=False,
)


async def get_current_user(
    request: Request,
    db: db_dependency,
    token: Annotated[str | None, Security(session_scheme)],
) -> User:
    if not token:
        raise AppError(
            ErrorCode.AUTH_REQUIRED,
            "Authentication is required.",
            401,
        )

    row = (
        await db.execute(
            select(Session, User)
            .join(User, User.id == Session.user_id)
            .where(Session.token_hash == hash_token(token))
        )
    ).one_or_none()

    if row is None:
        raise AppError(ErrorCode.AUTH_REQUIRED, "Authentication is required.", 401)

    session, user = row
    now = utcnow()
    if (
        session.revoked_at is not None
        or session.absolute_expires_at <= now
        or session.last_seen_at is None
        or session.last_seen_at <= now - timedelta(hours=settings.session_idle_hours)
        or user.state != "ACTIVE"
        or session.security_version != user.security_version
    ):
        raise AppError(ErrorCode.AUTH_REQUIRED, "Authentication is required.", 401)

    if session.last_seen_at <= now - timedelta(minutes=settings.session_touch_interval_minutes):
        await db.execute(
            update(Session).where(Session.id == session.id).values(last_seen_at=now)
        )
        await db.commit()

    return user


user_dependency = Annotated[User, Depends(get_current_user)]


async def get_current_customer(
    user: user_dependency,
    db: db_dependency,
) -> Customer:
    customer = await db.scalar(
        select(Customer).where(
            Customer.registered_user_id == user.id,
            Customer.state.not_in(["ANONYMIZED", "DELETION_REQUESTED"]),
        )
    )
    if customer is None:
        raise AppError(
            ErrorCode.PERMISSION_DENIED,
            "Customer access is required.",
            403,
        )
    return customer


customer_dependency = Annotated[Customer, Depends(get_current_customer)]


def require(permission: Permission, *, allow_scoped: bool = False) -> Callable:
    async def dependency(
        user: user_dependency,
        db: db_dependency,
    ) -> User:
        if user.account_type not in {"OWNER", "STAFF"}:
            raise AppError(
                ErrorCode.PERMISSION_DENIED,
                "An active staff or owner account is required.",
                403,
            )
        scopes = list(
            (
                await db.scalars(
                    select(UserRole.record_scope)
                    .join(Role, Role.id == UserRole.role_id)
                    .join(RolePermission, RolePermission.role_id == Role.id)
                    .join(
                        PermissionModel,
                        PermissionModel.id == RolePermission.permission_id,
                    )
                    .where(
                        UserRole.user_id == user.id,
                        UserRole.revoked_at.is_(None),
                        Role.state == "ACTIVE",
                        PermissionModel.key == permission.value,
                    )
                )
            ).all()
        )

        has_broad_grant = any(
            scope is None or (isinstance(scope, dict) and scope.get("all") is True)
            for scope in scopes
        )
        if not scopes or (not allow_scoped and not has_broad_grant):
            raise AppError(
                ErrorCode.PERMISSION_DENIED,
                "You do not have permission to perform this operation.",
                403,
            )
        return user

    return dependency


def require_ownership(owner_customer_id: UUID, customer: Customer) -> None:
    if owner_customer_id != customer.id:
        # Use 404 to avoid confirming that another customer's object exists.
        raise AppError(
            ErrorCode.RESOURCE_NOT_FOUND,
            "The requested resource was not found.",
            404,
        )


async def require_record_scope(
    db: AsyncSession,
    *,
    user: User,
    permission: Permission,
    scope_key: str,
    record_id: UUID,
) -> None:
    """Apply the active assignment scope after the permission check."""
    scopes = list(
        (
            await db.scalars(
                select(UserRole.record_scope)
                .join(Role, Role.id == UserRole.role_id)
                .join(RolePermission, RolePermission.role_id == Role.id)
                .join(
                    PermissionModel,
                    PermissionModel.id == RolePermission.permission_id,
                )
                .where(
                    UserRole.user_id == user.id,
                    UserRole.revoked_at.is_(None),
                    Role.state == "ACTIVE",
                    PermissionModel.key == permission.value,
                )
            )
        ).all()
    )
    record_text = str(record_id)
    allowed = any(
        scope is None
        or (isinstance(scope, dict) and scope.get("all") is True)
        or (
            isinstance(scope, dict)
            and record_text in {str(value) for value in scope.get(scope_key, [])}
        )
        for scope in scopes
    )
    if not allowed:
        raise AppError(
            ErrorCode.PERMISSION_DENIED,
            "You do not have permission for this record scope.",
            403,
        )
