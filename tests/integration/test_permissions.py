"""Integration tests for role-based permission and ownership enforcement."""

from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import require, require_ownership, require_record_scope
from app.errors import AppError, ErrorCode
from app.models.identity import (
	Customer,
	Role,
	RolePermission,
	User,
	UserRole,
)
from app.models.identity import Permission as PermissionModel
from app.permissions import Permission


async def _create_permission_graph(
	db_session: AsyncSession,
	*,
	role_state: str = "ACTIVE",
	grant_permission: bool = True,
	revoked: bool = False,
	record_scope: dict | None = None,
) -> tuple[User, Role]:
	"""Build a unique user -> assignment -> role -> permission graph.

	The schema intentionally doesn't seed default staff roles. Each test
	creates only the grant graph it needs, so authorization is verified against
	real PostgreSQL rows rather than a mocked query result.
	"""
	user = User(
		email=f"permission.{uuid4()}@example.test",
		password_hash=None,
		account_type="STAFF",
		state="ACTIVE",
		security_version=1,
	)
	role = Role(
		name=f"test-role-{uuid4()}",
		state=role_state,
	)
	permission = PermissionModel(key=Permission.CATALOG_WRITE.value)
	db_session.add_all([user, role, permission])
	await db_session.flush()

	assignment = UserRole(
		user_id=user.id,
		role_id=role.id,
		revoked_at=None,
		record_scope=record_scope,
	)
	db_session.add(assignment)
	if revoked:
		# A revoked assignment stays as history but must not grant authority.
		assignment.revoked_at = user.created_at

	if grant_permission:
		db_session.add(
			RolePermission(
				role_id=role.id,
				permission_id=permission.id,
			)
		)

	await db_session.flush()
	return user, role


@pytest.mark.asyncio
async def test_require_allows_user_with_active_role_permission(
	db_session: AsyncSession,
) -> None:
	"""A matching active role grant returns the authenticated user."""
	user, _ = await _create_permission_graph(db_session)

	authorized_user = await require(Permission.CATALOG_WRITE)(user, db_session)

	assert authorized_user.id == user.id


@pytest.mark.asyncio
@pytest.mark.parametrize(
	("role_state", "grant_permission", "revoked"),
	[
		("ACTIVE", False, False),
		("ACTIVE", True, True),
		("DISABLED", True, False),
	],
	ids=["missing-grant", "revoked-assignment", "disabled-role"],
)
async def test_require_denies_missing_or_inactive_grants(
	db_session: AsyncSession,
	role_state: str,
	grant_permission: bool,
	revoked: bool,
) -> None:
	"""Missing permission edges, revoked assignments, and disabled roles deny."""
	user, _ = await _create_permission_graph(
		db_session,
		role_state=role_state,
		grant_permission=grant_permission,
		revoked=revoked,
	)

	# Denials use one stable forbidden response so callers do not learn which
	# part of the role graph is missing or inactive.
	with pytest.raises(AppError) as denied:
		await require(Permission.CATALOG_WRITE)(user, db_session)

	assert denied.value.code == ErrorCode.PERMISSION_DENIED
	assert denied.value.http_status == 403


@pytest.mark.asyncio
async def test_ownership_check_allows_owner_and_hides_other_customers(
	db_session: AsyncSession,
) -> None:
	"""Own resources pass; another customer's resource looks not found."""
	owner = Customer(state="ACTIVE")
	another_customer = Customer(state="ACTIVE")
	db_session.add_all([owner, another_customer])
	await db_session.flush()

	# The owner can access a resource bound to their customer identity.
	require_ownership(owner.id, owner)

	# Return 404, not forbidden, so the API doesn't disclose that a different
	# customer's resource exists.
	with pytest.raises(AppError) as denied:
		require_ownership(owner.id, another_customer)

	assert denied.value.code == ErrorCode.RESOURCE_NOT_FOUND
	assert denied.value.http_status == 404


@pytest.mark.asyncio
async def test_record_scope_allows_named_record_and_denies_another(
	db_session: AsyncSession,
) -> None:
	allowed_id = uuid4()
	user, _ = await _create_permission_graph(
		db_session,
		record_scope={"location_ids": [str(allowed_id)]},
	)
	with pytest.raises(AppError):
		await require(Permission.CATALOG_WRITE)(user, db_session)
	assert (
		await require(Permission.CATALOG_WRITE, allow_scoped=True)(user, db_session)
	).id == user.id

	await require_record_scope(
		db_session,
		user=user,
		permission=Permission.CATALOG_WRITE,
		scope_key="location_ids",
		record_id=allowed_id,
	)
	with pytest.raises(AppError) as denied:
		await require_record_scope(
			db_session,
			user=user,
			permission=Permission.CATALOG_WRITE,
			scope_key="location_ids",
			record_id=uuid4(),
		)
	assert denied.value.code == ErrorCode.PERMISSION_DENIED
