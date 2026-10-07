"""Staff delegation, invitations, and ownership transfer transactions."""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.common import utcnow
from app.errors import AppError, ErrorCode
from app.events import record_audit_event
from app.models.identity import (
    Customer,
    CustomerContact,
    GuestSession,
    MfaFactor,
    Permission,
    RecoveryRequest,
    Role,
    RolePermission,
    Session,
    StaffInvitation,
    User,
    UserRole,
    VerificationChallenge,
    VerificationProof,
)
from app.security import generate_token, hash_password, hash_token
from app.services.identity import normalize_email, normalize_phone


async def permission_keys_for_user(db: AsyncSession, user_id: UUID) -> set[str]:
    return set(
        (
            await db.scalars(
                select(Permission.key)
                .join(RolePermission, RolePermission.permission_id == Permission.id)
                .join(Role, Role.id == RolePermission.role_id)
                .join(UserRole, UserRole.role_id == Role.id)
                .where(
                    UserRole.user_id == user_id,
                    UserRole.revoked_at.is_(None),
                    Role.state == "ACTIVE",
                )
            )
        ).all()
    )


async def permission_scopes_for_user(
    db: AsyncSession, user_id: UUID
) -> dict[str, list[dict | None]]:
    rows = (
        await db.execute(
            select(Permission.key, UserRole.record_scope)
            .join(RolePermission, RolePermission.permission_id == Permission.id)
            .join(Role, Role.id == RolePermission.role_id)
            .join(UserRole, UserRole.role_id == Role.id)
            .where(
                UserRole.user_id == user_id,
                UserRole.revoked_at.is_(None),
                Role.state == "ACTIVE",
            )
        )
    ).all()
    result: dict[str, list[dict | None]] = {}
    for key, scope in rows:
        result.setdefault(key, []).append(scope)
    return result


def _scope_is_within(requested: dict | None, available: list[dict | None]) -> bool:
    if any(scope is None or scope.get("all") is True for scope in available):
        return True
    if requested is None or requested.get("all") is True:
        return False
    for key, values in requested.items():
        if key == "all":
            continue
        if not isinstance(values, list):
            return False
        allowed = {
            str(value)
            for scope in available
            if isinstance(scope, dict)
            for value in scope.get(key, [])
        }
        if not {str(value) for value in values}.issubset(allowed):
            return False
    return True


async def assert_permissions_grantable(
    db: AsyncSession,
    *,
    actor: User,
    permission_keys: set[str],
    requested_scope: dict | None,
) -> None:
    available = await permission_scopes_for_user(db, actor.id)
    if any(
        key not in available or not _scope_is_within(requested_scope, available[key])
        for key in permission_keys
    ):
        raise AppError(
            ErrorCode.PERMISSION_DENIED,
            "You cannot grant permissions or record scope that you do not hold.",
            403,
        )


async def role_with_permissions(db: AsyncSession, role_id: UUID, *, lock: bool = False) -> Role:
    query = (
        select(Role)
        .where(Role.id == role_id)
        .options(selectinload(Role.role_permissions).selectinload(RolePermission.permission))
    )
    if lock:
        query = query.with_for_update()
    role = await db.scalar(query)
    if role is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Role was not found.", 404)
    return role


def role_payload(role: Role) -> dict:
    return {
        "id": role.id,
        "name": role.name,
        "description": role.description,
        "state": role.state,
        "permission_keys": sorted(item.permission.key for item in role.role_permissions),
        "grantable_scope": role.grantable_scope,
        "version": role.version,
    }


async def assert_roles_grantable(
    db: AsyncSession,
    *,
    actor: User,
    role_ids: list[UUID],
    record_scope: dict | None = None,
) -> list[Role]:
    roles = [await role_with_permissions(db, role_id) for role_id in sorted(set(role_ids))]
    if len(roles) != len(set(role_ids)) or any(role.state != "ACTIVE" for role in roles):
        raise AppError(ErrorCode.VALIDATION_ERROR, "Every assigned role must be active.", 422)
    requested = {grant.permission.key for role in roles for grant in role.role_permissions}
    await assert_permissions_grantable(
        db,
        actor=actor,
        permission_keys=requested,
        requested_scope=record_scope,
    )
    for role in roles:
        if not _scope_is_within(record_scope, [role.grantable_scope]):
            raise AppError(
                ErrorCode.PERMISSION_DENIED,
                "The requested record scope exceeds the role's grantable scope.",
                403,
            )
    if any(role.name.casefold() == "owner" for role in roles):
        raise AppError(
            ErrorCode.PERMISSION_DENIED,
            "Ownership can only be assigned through ownership transfer.",
            403,
        )
    return roles


async def replace_role_permissions(
    db: AsyncSession, *, role: Role, permission_keys: list[str]
) -> None:
    unique_keys = sorted(set(permission_keys))
    permissions = list(
        (await db.scalars(select(Permission).where(Permission.key.in_(unique_keys)))).all()
    )
    if len(permissions) != len(unique_keys):
        raise AppError(ErrorCode.VALIDATION_ERROR, "A permission key is unknown.", 422)
    existing = {item.permission_id: item for item in role.role_permissions}
    wanted = {item.id for item in permissions}
    for permission_id, grant in existing.items():
        if permission_id not in wanted:
            await db.delete(grant)
    for permission in permissions:
        if permission.id not in existing:
            db.add(RolePermission(role_id=role.id, permission_id=permission.id))
    await db.flush()
    await db.refresh(role, attribute_names=["role_permissions"])


async def create_invitation(
    db: AsyncSession,
    *,
    actor: User,
    email: str,
    role_ids: list[UUID],
    record_scope: dict | None,
) -> tuple[StaffInvitation, str | None]:
    roles = await assert_roles_grantable(
        db,
        actor=actor,
        role_ids=role_ids,
        record_scope=record_scope,
    )
    normalized = normalize_email(email)
    if await db.scalar(
        select(User.id).where(User.email == normalized, User.state != "DEACTIVATED")
    ):
        raise AppError(ErrorCode.ACCOUNT_EXISTS, "An active account already uses this email.", 409)
    now = utcnow()
    snapshot = {
        "roles": [
            {
                "id": str(role.id),
                "name": role.name,
                "permission_keys": sorted(grant.permission.key for grant in role.role_permissions),
            }
            for role in roles
        ],
        "record_scope": record_scope,
    }
    pending = list(
        (
            await db.scalars(
                select(StaffInvitation).where(
                    StaffInvitation.recipient_email == normalized,
                    StaffInvitation.status == "PENDING",
                    StaffInvitation.expires_at > now,
                )
            )
        ).all()
    )
    for existing in pending:
        if existing.roles_snapshot == snapshot:
            return existing, None
    await db.execute(
        update(StaffInvitation)
        .where(
            StaffInvitation.recipient_email == normalized,
            StaffInvitation.status == "PENDING",
        )
        .values(status="REVOKED", revoked_at=now)
    )
    token = generate_token()
    invitation = StaffInvitation(
        recipient_email=normalized,
        roles_snapshot=snapshot,
        token_hash=hash_token(token),
        expires_at=now + timedelta(hours=48),
        inviter_user_id=actor.id,
        status="PENDING",
    )
    db.add(invitation)
    await db.flush()
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="staff.invitation.create",
        object_type="staff_invitation",
        object_id=invitation.id,
        after_diff={"roles": [str(role.id) for role in roles]},
    )
    return invitation, token


async def invitation_by_token(
    db: AsyncSession, token: str, *, lock: bool = False
) -> StaffInvitation:
    query = select(StaffInvitation).where(StaffInvitation.token_hash == hash_token(token))
    if lock:
        query = query.with_for_update()
    invitation = await db.scalar(query)
    now = utcnow()
    if invitation is None or invitation.status != "PENDING":
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Invitation is invalid.", 404)
    if invitation.expires_at <= now:
        if lock:
            invitation.status = "EXPIRED"
        raise AppError("INVITATION_EXPIRED", "Invitation has expired.", 410)
    return invitation


async def accept_invitation(
    db: AsyncSession,
    *,
    token: str,
    password: str,
    phone_proof_id: UUID,
    mfa_type: str,
) -> User:
    invitation = await invitation_by_token(db, token, lock=True)
    proof = await db.scalar(
        select(VerificationProof).where(VerificationProof.id == phone_proof_id).with_for_update()
    )
    now = utcnow()
    if (
        proof is None
        or proof.purpose != "REGISTER_PHONE"
        or proof.expires_at <= now
        or proof.consumed_at is not None
    ):
        raise AppError(ErrorCode.OTP_INVALID, "Phone verification proof is invalid.", 400)
    challenge = await db.scalar(
        select(VerificationChallenge).where(VerificationChallenge.id == proof.challenge_id)
    )
    if challenge is None or not challenge.phone:
        raise AppError(ErrorCode.OTP_INVALID, "Phone verification proof is invalid.", 400)
    if await db.scalar(
        select(User.id).where(
            User.email == invitation.recipient_email,
            User.state != "DEACTIVATED",
        )
    ):
        raise AppError(ErrorCode.ACCOUNT_EXISTS, "An active account already uses this email.", 409)
    user = User(
        email=invitation.recipient_email,
        password_hash=hash_password(password),
        account_type="STAFF",
        state="ACTIVE",
        security_version=1,
    )
    db.add(user)
    await db.flush()
    role_ids = [UUID(item["id"]) for item in invitation.roles_snapshot.get("roles", [])]
    roles = [await role_with_permissions(db, role_id) for role_id in role_ids]
    if len(roles) != len(role_ids) or any(role.state != "ACTIVE" for role in roles):
        raise AppError(ErrorCode.VALIDATION_ERROR, "Invitation roles are no longer active.", 409)
    snapshot_by_id = {
        UUID(item["id"]): set(item.get("permission_keys", []))
        for item in invitation.roles_snapshot.get("roles", [])
    }
    if any(
        {grant.permission.key for grant in role.role_permissions}
        != snapshot_by_id.get(role.id, set())
        for role in roles
    ):
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "Invitation permissions changed; request a new invitation.",
            409,
        )
    for role in roles:
        db.add(
            UserRole(
                user_id=user.id,
                role_id=role.id,
                record_scope=invitation.roles_snapshot.get("record_scope"),
                granted_by=invitation.inviter_user_id,
            )
        )
    db.add(
        MfaFactor(
            user_id=user.id,
            factor_type=mfa_type,
            provider_reference=challenge.phone,
            verified_at=now,
        )
    )
    invitation.status = "ACCEPTED"
    invitation.accepted_user_id = user.id
    proof.consumed_at = now
    proof.consumed_purpose = "STAFF_INVITATION"
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=user.id,
        action="staff.invitation.accept",
        object_type="staff_invitation",
        object_id=invitation.id,
    )
    await db.flush()
    return user


async def invalidate_user_sessions(db: AsyncSession, user: User) -> None:
    now = utcnow()
    user.security_version += 1
    await db.execute(
        update(Session)
        .where(Session.user_id == user.id, Session.revoked_at.is_(None))
        .values(revoked_at=now)
    )


async def assert_owner_state_change_allowed(
    db: AsyncSession, *, target: User, new_state: str | None
) -> None:
    """Reject any operation that would remove the final active owner."""
    if (
        target.account_type != "OWNER"
        or target.state != "ACTIVE"
        or new_state not in {"SUSPENDED", "DEACTIVATED"}
    ):
        return
    await db.execute(select(func.pg_advisory_xact_lock(0x4F574E4552)))
    owner_count = await db.scalar(
        select(func.count())
        .select_from(User)
        .where(User.account_type == "OWNER", User.state == "ACTIVE")
    )
    if (owner_count or 0) <= 1:
        raise AppError("LAST_OWNER", "The last active owner cannot be removed.", 409)


async def change_customer_contact(
    db: AsyncSession,
    *,
    user: User,
    customer: Customer,
    contact_type: str,
    proof_id: UUID,
    expected_version: int,
) -> Customer:
    """Apply a verified contact change while retaining binding history."""
    if customer.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The customer profile has changed.",
            409,
            current_version=customer.version,
        )
    proof = await db.scalar(
        select(VerificationProof).where(VerificationProof.id == proof_id).with_for_update()
    )
    expected_purpose = "REGISTER_PHONE" if contact_type == "PHONE" else "REGISTER_EMAIL"
    now = utcnow()
    if (
        proof is None
        or proof.purpose != expected_purpose
        or proof.expires_at <= now
        or proof.consumed_at is not None
        or proof.bound_subject_type != "USER"
        or proof.bound_subject_id != user.id
    ):
        raise AppError(ErrorCode.OTP_INVALID, "Contact verification proof is invalid.", 400)
    challenge = await db.scalar(
        select(VerificationChallenge).where(VerificationChallenge.id == proof.challenge_id)
    )
    if challenge is None or not challenge.phone:
        raise AppError(ErrorCode.OTP_INVALID, "Contact verification proof is invalid.", 400)
    normalized = (
        normalize_phone(challenge.phone)
        if contact_type == "PHONE"
        else normalize_email(challenge.phone)
    )
    await db.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"contact:{normalized}", 0)))
    )
    conflict = await db.scalar(
        select(CustomerContact.id).where(
            CustomerContact.normalized_value == normalized,
            CustomerContact.type == contact_type,
            CustomerContact.valid_to.is_(None),
            CustomerContact.customer_id != customer.id,
        )
    )
    if conflict is not None:
        raise AppError(ErrorCode.ACCOUNT_EXISTS, "The contact cannot be assigned.", 409)
    if contact_type == "EMAIL":
        email_conflict = await db.scalar(
            select(User.id).where(
                User.email == normalized,
                User.state != "DEACTIVATED",
                User.id != user.id,
            )
        )
        if email_conflict is not None:
            raise AppError(ErrorCode.ACCOUNT_EXISTS, "The contact cannot be assigned.", 409)
    active = list(
        (
            await db.scalars(
                select(CustomerContact)
                .where(
                    CustomerContact.customer_id == customer.id,
                    CustomerContact.type == contact_type,
                    CustomerContact.valid_to.is_(None),
                )
                .with_for_update()
            )
        ).all()
    )
    if any(item.normalized_value == normalized for item in active):
        raise AppError(ErrorCode.VALIDATION_ERROR, "The contact is already current.", 422)
    for item in active:
        item.valid_to = now
    await db.flush()
    db.add(
        CustomerContact(
            customer_id=customer.id,
            type=contact_type,
            normalized_value=normalized,
            verified_at=now,
            valid_from=now,
            binding_evidence_ref=str(proof.id),
        )
    )
    if contact_type == "EMAIL":
        user.email = normalized
    proof.consumed_at = now
    proof.consumed_purpose = "CONTACT_CHANGE"
    customer.version += 1
    await invalidate_user_sessions(db, user)
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=user.id,
        action="customer.contact.change",
        object_type="customer",
        object_id=customer.id,
        after_diff={"contact_type": contact_type},
    )
    await db.flush()
    return customer


async def create_recovery_request(
    db: AsyncSession,
    *,
    email: str | None,
    phone: str | None,
    evidence_description: str,
) -> RecoveryRequest:
    """Create a generic recovery intake without rebinding an identity."""
    if not email and not phone:
        raise AppError(ErrorCode.VALIDATION_ERROR, "Email or phone is required.", 422)
    subject_id = None
    if email:
        subject_id = await db.scalar(
            select(User.id).where(User.email == normalize_email(email))
        )
    elif phone:
        normalized = normalize_phone(phone)
        subject_id = await db.scalar(
            select(Customer.registered_user_id)
            .join(CustomerContact, CustomerContact.customer_id == Customer.id)
            .where(
                CustomerContact.type == "PHONE",
                CustomerContact.normalized_value == normalized,
                CustomerContact.valid_to.is_(None),
            )
        )
    row = RecoveryRequest(
        subject_type="USER",
        subject_id=subject_id or UUID(int=0),
        purpose="LOST_CONTACT_ACCESS",
        state="PENDING",
        evidence_description=evidence_description,
        expires_at=utcnow() + timedelta(days=7),
    )
    db.add(row)
    await db.flush()
    return row


async def bind_guest_verified_phone(
    db: AsyncSession,
    *,
    guest_session_id: UUID,
    proof_id: UUID,
    checkout_id: UUID | None = None,
    consume_proof: bool = True,
) -> Customer:
    """Link a verified guest phone to one stable identity without granting access by identity."""
    guest = await db.scalar(
        select(GuestSession).where(GuestSession.id == guest_session_id).with_for_update()
    )
    proof = await db.scalar(
        select(VerificationProof).where(VerificationProof.id == proof_id).with_for_update()
    )
    now = utcnow()
    subject_matches = proof is not None and (
        (
            proof.bound_subject_type == "GUEST_SESSION"
            and proof.bound_subject_id == guest_session_id
        )
        or proof.bound_session_id == guest_session_id
    )
    if (
        guest is None
        or guest.revoked_at is not None
        or guest.expires_at <= now
        or proof is None
        or proof.purpose != "CHECKOUT"
        or proof.expires_at <= now
        or proof.consumed_at is not None
        or not subject_matches
        or (checkout_id is not None and proof.bound_checkout_id != checkout_id)
    ):
        raise AppError(ErrorCode.OTP_INVALID, "Guest phone proof is invalid.", 400)
    challenge = await db.scalar(
        select(VerificationChallenge).where(VerificationChallenge.id == proof.challenge_id)
    )
    if challenge is None or not challenge.phone:
        raise AppError(ErrorCode.OTP_INVALID, "Guest phone proof is invalid.", 400)
    phone = normalize_phone(challenge.phone)
    await db.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"guest-phone:{phone}", 0)))
    )
    contact = await db.scalar(
        select(CustomerContact).where(
            CustomerContact.type == "PHONE",
            CustomerContact.normalized_value == phone,
            CustomerContact.valid_to.is_(None),
        )
    )
    if contact is None:
        customer = Customer(state="GUEST")
        db.add(customer)
        await db.flush()
        contact = CustomerContact(
            customer_id=customer.id,
            type="PHONE",
            normalized_value=phone,
            verified_at=now,
            valid_from=now,
            binding_evidence_ref=str(proof.id),
        )
        db.add(contact)
    else:
        customer = await db.get(Customer, contact.customer_id)
        if customer is None:
            raise RuntimeError("active contact customer is missing")
    guest.customer_id = customer.id
    if consume_proof:
        proof.consumed_at = now
        proof.consumed_purpose = "GUEST_PHONE_BINDING"
    await db.flush()
    return customer


async def assert_job_authorization(db: AsyncSession, job) -> User:
    """Revalidate the actor revision before privileged queued work executes."""
    if job.authorization_user_id is None or job.authorization_security_version is None:
        raise AppError(ErrorCode.PERMISSION_DENIED, "Queued authorization is missing.", 403)
    user = await db.scalar(select(User).where(User.id == job.authorization_user_id))
    if (
        user is None
        or user.state != "ACTIVE"
        or user.security_version != job.authorization_security_version
    ):
        raise AppError(
            ErrorCode.PERMISSION_DENIED,
            "Queued authorization is no longer valid.",
            403,
        )
    required = (job.progress or {}).get("required_permission")
    if required and required not in await permission_keys_for_user(db, user.id):
        raise AppError(
            ErrorCode.PERMISSION_DENIED,
            "Queued authorization no longer has the required permission.",
            403,
        )
    return user


async def transfer_ownership(
    db: AsyncSession, *, actor: User, target_id: UUID
) -> tuple[User, User]:
    await db.execute(select(func.pg_advisory_xact_lock(0x4F574E4552)))
    sender = await db.scalar(select(User).where(User.id == actor.id).with_for_update())
    target = await db.scalar(select(User).where(User.id == target_id).with_for_update())
    if sender is None or sender.account_type != "OWNER" or sender.state != "ACTIVE":
        raise AppError(ErrorCode.PERMISSION_DENIED, "Active ownership is required.", 403)
    if target is None or target.account_type != "STAFF" or target.state != "ACTIVE":
        raise AppError(ErrorCode.VALIDATION_ERROR, "Target must be active staff.", 422)
    owner_role = await db.scalar(select(Role).where(func.lower(Role.name) == "owner"))
    if owner_role is None:
        raise RuntimeError("owner role is missing")
    now = utcnow()
    target_owner = await db.scalar(
        select(UserRole).where(
            UserRole.user_id == target.id,
            UserRole.role_id == owner_role.id,
            UserRole.revoked_at.is_(None),
        )
    )
    if target_owner is None:
        db.add(
            UserRole(
                user_id=target.id,
                role_id=owner_role.id,
                record_scope={"all": True},
                granted_by=sender.id,
            )
        )
    sender_owner = await db.scalar(
        select(UserRole).where(
            UserRole.user_id == sender.id,
            UserRole.role_id == owner_role.id,
            UserRole.revoked_at.is_(None),
        )
    )
    if sender_owner is not None:
        sender_owner.revoked_at = now
    target.account_type = "OWNER"
    sender.account_type = "STAFF"
    await invalidate_user_sessions(db, target)
    await invalidate_user_sessions(db, sender)
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=sender.id,
        action="ownership.transfer",
        object_type="user",
        object_id=target.id,
        before_diff={"owner_user_id": str(sender.id)},
        after_diff={"owner_user_id": str(target.id)},
    )
    await db.flush()
    return sender, target
