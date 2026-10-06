from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common import utcnow
from app.errors import AppError, ErrorCode
from app.models.catalog_inventory import (
    Cart,
    Category,
    CheckoutQuote,
    PriceVersion,
    Product,
    StockBalance,
    StockLocation,
    Variant,
)
from app.models.identity import (
    Customer,
    Permission,
    Role,
    RolePermission,
    StaffInvitation,
    User,
    UserRole,
)
from app.models.orders_shipping import (
    Commune,
    DeliveryRate,
    GeographyVersion,
    Order,
    ServiceabilityRule,
    Wilaya,
)
from app.services import checkout, staff


async def _cart_graph(db: AsyncSession, *, stock: int = 3):
    category = Category(status="ACTIVE", label_ar="فئة", label_fr="Catégorie")
    db.add(category)
    await db.flush()
    product = Product(category_id=category.id, status="ACTIVE")
    customer = Customer(state="ACTIVE")
    location = StockLocation(code=f"D3-{uuid4()}", state="ACTIVE", is_default=False)
    db.add_all([product, customer, location])
    await db.flush()
    variant = Variant(
        product_id=product.id,
        sku=f"D3-{uuid4()}",
        option_values={},
        status="ACTIVE",
        weight_grams=500,
    )
    db.add(variant)
    await db.flush()
    balance = StockBalance(
        variant_id=variant.id,
        location_id=location.id,
        sellable_on_hand=stock,
        cart_held=0,
        order_allocated=0,
        quarantine=0,
        in_transit=0,
    )
    cart = Cart(customer_id=customer.id, state="ACTIVE")
    db.add_all([balance, cart])
    await db.flush()
    return customer, variant, balance, cart


@pytest.mark.asyncio
async def test_cart_line_holds_are_versioned_and_delete_releases_stock(
    db_session: AsyncSession,
) -> None:
    customer, variant, balance, cart = await _cart_graph(db_session)
    updated = await checkout.set_cart_line(
        db_session,
        cart_id=cart.id,
        variant_id=variant.id,
        quantity=2,
        expected_version=cart.version,
        customer_id=customer.id,
        guest_session_id=None,
    )
    assert balance.cart_held == 2
    first_version = updated.version

    same = await checkout.set_cart_line(
        db_session,
        cart_id=cart.id,
        variant_id=variant.id,
        quantity=2,
        expected_version=first_version,
        customer_id=customer.id,
        guest_session_id=None,
    )
    assert same.version == first_version

    deleted = await checkout.delete_cart_line(
        db_session,
        cart_id=cart.id,
        variant_id=variant.id,
        expected_version=first_version,
        customer_id=customer.id,
        guest_session_id=None,
    )
    assert deleted.version > first_version
    assert balance.cart_held == 0
    assert (await checkout.cart_payload(db_session, deleted))["lines"] == []


@pytest.mark.asyncio
async def test_stale_cart_version_is_rejected(db_session: AsyncSession) -> None:
    customer, variant, _, cart = await _cart_graph(db_session)
    await checkout.set_cart_line(
        db_session,
        cart_id=cart.id,
        variant_id=variant.id,
        quantity=1,
        expected_version=cart.version,
        customer_id=customer.id,
        guest_session_id=None,
    )
    with pytest.raises(AppError) as conflict:
        await checkout.set_cart_line(
            db_session,
            cart_id=cart.id,
            variant_id=variant.id,
            quantity=2,
            expected_version=1,
            customer_id=customer.id,
            guest_session_id=None,
        )
    assert conflict.value.code == ErrorCode.VERSION_CONFLICT


@pytest.mark.asyncio
async def test_quote_is_immutable_and_has_no_order_side_effect(
    db_session: AsyncSession,
) -> None:
    customer, variant, _, cart = await _cart_graph(db_session)
    now = utcnow()
    db_session.add(
        PriceVersion(
            variant_id=variant.id,
            customer_amount_minor=2_000,
            currency="DZD",
            tax_profile_id=uuid4(),
            valid_from=now - timedelta(days=1),
        )
    )
    geography = GeographyVersion(
        source=f"test-{uuid4()}",
        version_code="v1",
        valid_from=now - timedelta(days=1),
        published_at=now - timedelta(days=1),
    )
    db_session.add(geography)
    await db_session.flush()
    wilaya = Wilaya(
        geography_version_id=geography.id,
        stable_id=f"w-{uuid4()}",
        official_code=f"W-{uuid4()}",
        name_ar="ولاية",
        name_fr="Wilaya",
    )
    db_session.add(wilaya)
    await db_session.flush()
    commune = Commune(
        geography_version_id=geography.id,
        wilaya_id=wilaya.id,
        stable_id=f"c-{uuid4()}",
        official_code=f"C-{uuid4()}",
        name_ar="بلدية",
        name_fr="Commune",
    )
    db_session.add(commune)
    await db_session.flush()
    db_session.add_all(
        [
            ServiceabilityRule(
                destination_area_id=commune.id,
                delivery_method="HOME",
                cod_supported=True,
                state="PUBLISHED",
                effective_from=now - timedelta(hours=1),
            ),
            DeliveryRate(
                kind="CUSTOMER",
                destination_area_id=commune.id,
                delivery_method="HOME",
                base_amount_minor=500,
                extra_weight_amount_minor=0,
                cod_amount_minor=0,
                insurance_amount_minor=0,
                currency="DZD",
                effective_from=now - timedelta(hours=1),
                state="PUBLISHED",
                is_fallback=False,
            ),
        ]
    )
    await db_session.flush()
    updated = await checkout.set_cart_line(
        db_session,
        cart_id=cart.id,
        variant_id=variant.id,
        quantity=1,
        expected_version=cart.version,
        customer_id=customer.id,
        guest_session_id=None,
    )
    quote = await checkout.create_quote(
        db_session,
        cart_id=cart.id,
        expected_version=updated.version,
        destination_commune_id=commune.id,
        delivery_method="HOME",
        coupon_id=None,
        cod=True,
        customer_id=customer.id,
        guest_session_id=None,
    )
    assert quote.grand_total_minor == 2_500
    assert quote.signature
    assert quote.line_snapshot["items"][0]["price_version_id"]
    assert await db_session.scalar(select(func.count()).select_from(Order)) == 0
    assert await db_session.scalar(select(func.count()).select_from(CheckoutQuote)) >= 1


@pytest.mark.asyncio
async def test_delegated_staff_cannot_grant_excess_record_scope(
    db_session: AsyncSession,
) -> None:
    permission = Permission(key=f"test.permission.{uuid4()}")
    role = Role(
        name=f"delegated-{uuid4()}", state="ACTIVE", grantable_scope={"location_ids": ["a"]}
    )
    actor = User(
        email=f"delegated.{uuid4()}@example.test",
        account_type="STAFF",
        state="ACTIVE",
        security_version=1,
    )
    db_session.add_all([permission, role, actor])
    await db_session.flush()
    db_session.add_all(
        [
            RolePermission(role_id=role.id, permission_id=permission.id),
            UserRole(
                user_id=actor.id,
                role_id=role.id,
                record_scope={"location_ids": ["a"]},
            ),
        ]
    )
    await db_session.flush()
    with pytest.raises(AppError) as denied:
        await staff.assert_roles_grantable(
            db_session,
            actor=actor,
            role_ids=[role.id],
            record_scope={"location_ids": ["b"]},
        )
    assert denied.value.code == ErrorCode.PERMISSION_DENIED


@pytest.mark.asyncio
async def test_invitation_preview_does_not_consume_and_expiry_is_rejected(
    db_session: AsyncSession,
) -> None:
    inviter = User(
        email=f"inviter.{uuid4()}@example.test",
        account_type="OWNER",
        state="ACTIVE",
        security_version=1,
    )
    db_session.add(inviter)
    await db_session.flush()
    invitation = StaffInvitation(
        recipient_email=f"invite.{uuid4()}@example.test",
        roles_snapshot={"roles": []},
        token_hash="placeholder",
        expires_at=utcnow() + timedelta(hours=1),
        inviter_user_id=inviter.id,
        status="PENDING",
    )
    from app.security import hash_token

    invitation.token_hash = hash_token("safe-preview-token")
    db_session.add(invitation)
    await db_session.flush()
    preview = await staff.invitation_by_token(db_session, "safe-preview-token")
    assert preview.status == "PENDING"
    assert preview.accepted_user_id is None
    invitation.expires_at = utcnow() - timedelta(seconds=1)
    with pytest.raises(AppError) as expired:
        await staff.invitation_by_token(db_session, "safe-preview-token")
    assert expired.value.code == "INVITATION_EXPIRED"


@pytest.mark.asyncio
async def test_session_revision_changes_when_staff_is_revoked(db_session: AsyncSession) -> None:
    user = User(
        email=f"revoked.{uuid4()}@example.test",
        account_type="STAFF",
        state="ACTIVE",
        security_version=1,
    )
    db_session.add(user)
    await db_session.flush()
    await staff.invalidate_user_sessions(db_session, user)
    assert user.security_version == 2
    assert await db_session.scalar(select(User.security_version).where(User.id == user.id)) == 2
