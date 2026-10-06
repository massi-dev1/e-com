"""Day 3 guest, account lifecycle, staff, role and ownership routes."""

from datetime import timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy import select, update
from sqlalchemy.orm import selectinload

from app.common import utcnow
from app.config import settings
from app.dependencies import db_dependency, require, user_dependency
from app.errors import AppError, ErrorCode
from app.events import record_audit_event
from app.integrations.messaging import message_sender
from app.models.governance import PrivacyRequest
from app.models.identity import (
    Customer,
    GuestSession,
    Role,
    RolePermission,
    Session,
    StaffInvitation,
    User,
    UserRole,
)
from app.models.identity import (
    Permission as PermissionModel,
)
from app.permissions import Permission
from app.schemas.staff import (
    ContactChangeRequest,
    ContactChangeResponse,
    DeletionRequest,
    GuestSessionResponse,
    IntakeResponse,
    OwnershipTransfer,
    PermissionResponse,
    RecoveryIntake,
    RoleCreate,
    RoleResponse,
    RoleUpdate,
    StaffInvitationAccept,
    StaffInvitationCreate,
    StaffInvitationResponse,
    StaffResponse,
    StaffUpdate,
)
from app.security import generate_csrf_token, generate_token, hash_token, session_cookie_options
from app.services import staff

router = APIRouter(tags=["identity and staff"])

RoleManager = Annotated[User, Depends(require(Permission.ROLES_MANAGE))]
StaffReader = Annotated[User, Depends(require(Permission.STAFF_READ))]
StaffInviter = Annotated[User, Depends(require(Permission.STAFF_INVITE))]
StaffManager = Annotated[User, Depends(require(Permission.STAFF_MANAGE))]


def _invitation_payload(invitation: StaffInvitation, token: str | None = None) -> dict:
    return {
        "id": invitation.id,
        "recipient_email": invitation.recipient_email,
        "status": invitation.status,
        "roles": invitation.roles_snapshot.get("roles", []),
        "expires_at": invitation.expires_at,
        "token": token if settings.environment == "development" else None,
    }


async def _staff_payload(db, user: User) -> dict:
    assignments = list(
        (
            await db.scalars(
                select(UserRole)
                .where(UserRole.user_id == user.id, UserRole.revoked_at.is_(None))
                .options(selectinload(UserRole.role))
            )
        ).all()
    )
    return {
        "id": user.id,
        "email": user.email,
        "account_type": user.account_type,
        "state": user.state,
        "roles": [
            {
                "id": str(item.role.id),
                "name": item.role.name,
                "record_scope": item.record_scope,
            }
            for item in sorted(assignments, key=lambda value: value.role.name)
        ],
        "version": user.version,
    }


async def _require_fresh_mfa(request: Request, db, actor: User) -> None:
    token = request.cookies.get(settings.session_cookie_name)
    current = await db.scalar(
        select(Session).where(
            Session.token_hash == hash_token(token or ""),
            Session.user_id == actor.id,
            Session.revoked_at.is_(None),
        )
    )
    if current is None or current.elevation_until is None or current.elevation_until <= utcnow():
        raise AppError(ErrorCode.MFA_REQUIRED, "Fresh MFA verification is required.", 403)


@router.post(
    "/guest-sessions", response_model=GuestSessionResponse, status_code=status.HTTP_201_CREATED
)
async def create_guest_session(response: Response, db: db_dependency) -> dict:
    now = utcnow()
    raw_token = generate_token()
    guest = GuestSession(
        token_hash=hash_token(raw_token),
        expires_at=now + timedelta(hours=settings.guest_session_ttl_hours),
        last_seen_at=now,
    )
    db.add(guest)
    await db.commit()
    response.set_cookie(
        settings.guest_session_cookie_name,
        raw_token,
        max_age=settings.guest_session_ttl_hours * 3600,
        **session_cookie_options(secure=settings.cookie_secure),
    )
    csrf = generate_csrf_token()
    response.set_cookie(
        settings.csrf_cookie_name,
        csrf,
        max_age=settings.guest_session_ttl_hours * 3600,
        httponly=False,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )
    response.headers["X-CSRF-Token"] = csrf
    return {"id": guest.id, "expires_at": guest.expires_at}


@router.get("/admin/permissions", response_model=list[PermissionResponse])
async def list_permissions(db: db_dependency, actor: RoleManager) -> list[PermissionModel]:
    del actor
    return list((await db.scalars(select(PermissionModel).order_by(PermissionModel.key))).all())


@router.get("/admin/roles", response_model=list[RoleResponse])
async def list_roles(db: db_dependency, actor: RoleManager) -> list[dict]:
    del actor
    rows = list(
        (
            await db.scalars(
                select(Role)
                .options(
                    selectinload(Role.role_permissions).selectinload(RolePermission.permission)
                )
                .order_by(Role.name, Role.id)
            )
        ).all()
    )
    return [staff.role_payload(row) for row in rows]


@router.post("/admin/roles", response_model=RoleResponse, status_code=status.HTTP_201_CREATED)
async def create_role(body: RoleCreate, db: db_dependency, actor: RoleManager) -> dict:
    if body.name.casefold() == "owner":
        raise AppError(ErrorCode.PERMISSION_DENIED, "The owner role is reserved.", 403)
    await staff.assert_permissions_grantable(
        db,
        actor=actor,
        permission_keys=set(body.permission_keys),
        requested_scope=body.grantable_scope,
    )
    role = Role(
        name=body.name.strip(),
        description=body.description,
        state="ACTIVE",
        grantable_scope=body.grantable_scope,
    )
    db.add(role)
    await db.flush()
    await staff.replace_role_permissions(db, role=role, permission_keys=body.permission_keys)
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="role.create",
        object_type="role",
        object_id=role.id,
        after_diff={"permission_keys": sorted(set(body.permission_keys))},
    )
    await db.commit()
    role = await staff.role_with_permissions(db, role.id)
    return staff.role_payload(role)


@router.get("/admin/roles/{role_id}", response_model=RoleResponse)
async def get_role(role_id: UUID, db: db_dependency, actor: RoleManager) -> dict:
    del actor
    return staff.role_payload(await staff.role_with_permissions(db, role_id))


@router.patch("/admin/roles/{role_id}", response_model=RoleResponse)
async def update_role(
    role_id: UUID, body: RoleUpdate, db: db_dependency, actor: RoleManager
) -> dict:
    role = await staff.role_with_permissions(db, role_id, lock=True)
    if role.name.casefold() == "owner" or (body.name and body.name.casefold() == "owner"):
        raise AppError(ErrorCode.PERMISSION_DENIED, "The owner role is reserved.", 403)
    if role.version != body.expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The role has changed.",
            409,
            current_version=role.version,
        )
    if body.permission_keys is not None:
        await staff.assert_permissions_grantable(
            db,
            actor=actor,
            permission_keys=set(body.permission_keys),
            requested_scope=(
                body.grantable_scope if body.grantable_scope is not None else role.grantable_scope
            ),
        )
        await staff.replace_role_permissions(db, role=role, permission_keys=body.permission_keys)
    for field in ("name", "description", "state", "grantable_scope"):
        value = getattr(body, field)
        if value is not None:
            setattr(role, field, value.strip() if field == "name" else value)
    assigned_users = list(
        (
            await db.scalars(
                select(User)
                .join(UserRole, UserRole.user_id == User.id)
                .where(UserRole.role_id == role.id, UserRole.revoked_at.is_(None))
                .with_for_update()
            )
        ).all()
    )
    for assigned in assigned_users:
        await staff.invalidate_user_sessions(db, assigned)
    await db.commit()
    return staff.role_payload(await staff.role_with_permissions(db, role.id))


@router.post(
    "/admin/staff-invitations",
    response_model=StaffInvitationResponse,
    response_model_exclude_none=True,
    status_code=status.HTTP_201_CREATED,
)
async def invite_staff(body: StaffInvitationCreate, db: db_dependency, actor: StaffInviter) -> dict:
    invitation, token = await staff.create_invitation(
        db,
        actor=actor,
        email=str(body.email),
        role_ids=body.role_ids,
        record_scope=body.record_scope,
    )
    await db.commit()
    try:
        if token is None:
            return _invitation_payload(invitation)
        await message_sender.send(
            destination=invitation.recipient_email,
            template="STAFF_INVITATION",
            secret=token,
            challenge_id=invitation.id,
        )
    except AppError:
        if settings.environment != "development":
            raise
    return _invitation_payload(invitation, token)


@router.get(
    "/staff-invitations/{token}",
    response_model=StaffInvitationResponse,
    response_model_exclude_none=True,
)
async def preview_invitation(token: str, db: db_dependency) -> dict:
    invitation = await staff.invitation_by_token(db, token)
    return _invitation_payload(invitation)


@router.post("/staff-invitations/{token}/accept", response_model=StaffResponse)
async def accept_invitation(token: str, body: StaffInvitationAccept, db: db_dependency) -> dict:
    user = await staff.accept_invitation(
        db,
        token=token,
        password=body.password,
        phone_proof_id=body.phone_proof_id,
        mfa_type=body.mfa_type,
    )
    await db.commit()
    return await _staff_payload(db, user)


@router.post(
    "/admin/staff-invitations/{invitation_id}/revoke",
    response_model=StaffInvitationResponse,
)
async def revoke_invitation(invitation_id: UUID, db: db_dependency, actor: StaffInviter) -> dict:
    invitation = await db.scalar(
        select(StaffInvitation).where(StaffInvitation.id == invitation_id).with_for_update()
    )
    if invitation is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Invitation was not found.", 404)
    if invitation.status == "PENDING":
        invitation.status = "REVOKED"
        invitation.revoked_at = utcnow()
        record_audit_event(
            db,
            actor_type="USER",
            actor_user_id=actor.id,
            action="staff.invitation.revoke",
            object_type="staff_invitation",
            object_id=invitation.id,
        )
    await db.commit()
    return _invitation_payload(invitation)


@router.post(
    "/admin/staff-invitations/{invitation_id}/resend",
    response_model=StaffInvitationResponse,
    response_model_exclude_none=True,
    status_code=status.HTTP_201_CREATED,
)
async def resend_invitation(invitation_id: UUID, db: db_dependency, actor: StaffInviter) -> dict:
    previous = await db.scalar(select(StaffInvitation).where(StaffInvitation.id == invitation_id))
    if previous is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Invitation was not found.", 404)
    if previous.status == "PENDING":
        previous.status = "REVOKED"
        previous.revoked_at = utcnow()
        await db.flush()
    role_ids = [UUID(item["id"]) for item in previous.roles_snapshot.get("roles", [])]
    invitation, token = await staff.create_invitation(
        db,
        actor=actor,
        email=previous.recipient_email,
        role_ids=role_ids,
        record_scope=previous.roles_snapshot.get("record_scope"),
    )
    await db.commit()
    try:
        if token is None:
            return _invitation_payload(invitation)
        await message_sender.send(
            destination=invitation.recipient_email,
            template="STAFF_INVITATION",
            secret=token,
            challenge_id=invitation.id,
        )
    except AppError:
        if settings.environment != "development":
            raise
    return _invitation_payload(invitation, token)


@router.get("/admin/staff", response_model=list[StaffResponse])
async def list_staff(db: db_dependency, actor: StaffReader) -> list[dict]:
    del actor
    rows = list(
        (
            await db.scalars(
                select(User).where(User.account_type.in_(["OWNER", "STAFF"])).order_by(User.id)
            )
        ).all()
    )
    return [await _staff_payload(db, row) for row in rows]


@router.patch("/admin/staff/{user_id}", response_model=StaffResponse)
async def update_staff(
    user_id: UUID, body: StaffUpdate, db: db_dependency, actor: StaffManager
) -> dict:
    target = await db.scalar(select(User).where(User.id == user_id).with_for_update())
    if target is None or target.account_type not in {"OWNER", "STAFF"}:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Staff account was not found.", 404)
    if target.version != body.expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The staff account has changed.",
            409,
            current_version=target.version,
        )
    await staff.assert_owner_state_change_allowed(db, target=target, new_state=body.state)
    if body.role_ids is not None:
        roles = await staff.assert_roles_grantable(
            db,
            actor=actor,
            role_ids=body.role_ids,
            record_scope=body.record_scope,
        )
        now = utcnow()
        await db.execute(
            update(UserRole)
            .where(UserRole.user_id == target.id, UserRole.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        for role in roles:
            db.add(
                UserRole(
                    user_id=target.id,
                    role_id=role.id,
                    record_scope=body.record_scope,
                    granted_by=actor.id,
                )
            )
    if body.state is not None:
        target.state = body.state
    await staff.invalidate_user_sessions(db, target)
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="staff.update",
        object_type="user",
        object_id=target.id,
        after_diff={"state": target.state},
    )
    await db.commit()
    return await _staff_payload(db, target)


@router.post("/admin/ownership-transfers", response_model=StaffResponse)
async def ownership_transfer(
    body: OwnershipTransfer,
    request: Request,
    db: db_dependency,
    actor: StaffManager,
) -> dict:
    await _require_fresh_mfa(request, db, actor)
    _, target = await staff.transfer_ownership(db, actor=actor, target_id=body.target_user_id)
    await db.commit()
    return await _staff_payload(db, target)


@router.post("/me/contact-changes", response_model=ContactChangeResponse)
async def change_contact(
    body: ContactChangeRequest,
    db: db_dependency,
    user: user_dependency,
) -> dict:
    customer = await db.scalar(
        select(Customer).where(Customer.registered_user_id == user.id).with_for_update()
    )
    if customer is None:
        raise AppError(ErrorCode.PERMISSION_DENIED, "Customer access is required.", 403)
    await staff.change_customer_contact(
        db,
        user=user,
        customer=customer,
        contact_type=body.contact_type,
        proof_id=body.verification_proof_id,
        expected_version=body.expected_version,
    )
    await db.commit()
    return {"id": customer.id, "state": customer.state, "version": customer.version}


@router.post(
    "/me/recovery-requests", response_model=IntakeResponse, status_code=status.HTTP_202_ACCEPTED
)
async def recovery_request(body: RecoveryIntake, db: db_dependency) -> dict:
    row = await staff.create_recovery_request(
        db,
        email=str(body.email) if body.email else None,
        phone=body.phone,
        evidence_description=body.evidence_description,
    )
    await db.commit()
    return {"id": row.id, "state": row.state, "expires_at": row.expires_at}


@router.post(
    "/me/deletion-requests", response_model=IntakeResponse, status_code=status.HTTP_202_ACCEPTED
)
async def deletion_request(body: DeletionRequest, db: db_dependency, user: user_dependency) -> dict:
    customer = await db.scalar(select(Customer).where(Customer.registered_user_id == user.id))
    if customer is None:
        raise AppError(ErrorCode.PERMISSION_DENIED, "Customer access is required.", 403)
    existing = await db.scalar(
        select(PrivacyRequest).where(
            PrivacyRequest.subject_type == "CUSTOMER",
            PrivacyRequest.subject_id == customer.id,
            PrivacyRequest.request_type == "ERASURE",
            PrivacyRequest.state.in_(["PENDING", "VERIFYING", "PROCESSING", "BLOCKED"]),
        )
    )
    if existing is None:
        existing = PrivacyRequest(
            request_type="ERASURE",
            subject_type="CUSTOMER",
            subject_id=customer.id,
            verification_state="AUTHENTICATED",
            verification_evidence_ref=str(user.id),
            due_at=utcnow() + timedelta(days=30),
            state="PENDING",
            completion_summary=body.reason,
        )
        db.add(existing)
    await db.commit()
    return {"id": existing.id, "state": existing.state, "due_at": existing.due_at}
