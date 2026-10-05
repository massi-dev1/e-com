"""One-time, local initial-owner bootstrap for an empty installation."""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common import utcnow
from app.events import record_audit_event
from app.models.identity import MfaFactor, Permission, Role, RolePermission, User, UserRole
from app.permissions import Permission as PermissionKey
from app.security import hash_password
from app.services.identity import normalize_email, normalize_phone


async def bootstrap_initial_owner(
    db: AsyncSession,
    *,
    email: str,
    password: str,
    phone: str,
) -> UUID:
    """Create exactly one initial owner and the complete permission catalog."""
    if len(password) < 8:
        raise ValueError("owner password must contain at least eight characters")
    await db.execute(select(func.pg_advisory_xact_lock(0x45434F4D)))
    existing_owner = await db.scalar(
        select(User.id).where(User.account_type == "OWNER", User.state != "DEACTIVATED")
    )
    if existing_owner is not None:
        raise RuntimeError("an owner already exists; bootstrap is permanently closed")

    permission_rows: dict[str, Permission] = {}
    for key in PermissionKey:
        row = await db.scalar(select(Permission).where(Permission.key == key.value))
        if row is None:
            row = Permission(key=key.value, description=f"Specification permission {key.value}")
            db.add(row)
            await db.flush()
        permission_rows[key.value] = row

    owner_role = await db.scalar(
        select(Role).where(Role.name == "Owner", Role.state == "ACTIVE")
    )
    if owner_role is None:
        owner_role = Role(
            name="Owner",
            description="Installation ownership authority",
            state="ACTIVE",
            grantable_scope={"all": True},
        )
        db.add(owner_role)
        await db.flush()
    existing_grants = set(
        (
            await db.scalars(
                select(RolePermission.permission_id).where(
                    RolePermission.role_id == owner_role.id
                )
            )
        ).all()
    )
    for permission in permission_rows.values():
        if permission.id not in existing_grants:
            db.add(RolePermission(role_id=owner_role.id, permission_id=permission.id))

    owner = User(
        email=normalize_email(email),
        password_hash=hash_password(password),
        account_type="OWNER",
        state="ACTIVE",
        security_version=1,
    )
    db.add(owner)
    await db.flush()
    db.add_all(
        [
            MfaFactor(
                user_id=owner.id,
                factor_type="SMS",
                provider_reference=normalize_phone(phone),
                verified_at=utcnow(),
            ),
            UserRole(
                user_id=owner.id,
                role_id=owner_role.id,
                granted_by=owner.id,
                record_scope={"all": True},
            ),
        ]
    )
    record_audit_event(
        db,
        actor_type="SYSTEM",
        actor_user_id=owner.id,
        action="owner.bootstrap",
        object_type="user",
        object_id=owner.id,
        after_diff={"account_type": "OWNER", "mfa_type": "SMS"},
        reason="Initial installation bootstrap",
    )
    await db.commit()
    return owner.id
