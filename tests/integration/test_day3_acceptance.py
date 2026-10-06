"""Direct evidence for the Day 3 acceptance gate."""

import asyncio
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common import utcnow
from app.database import SessionLocal
from app.dependencies import require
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
from app.models.engagement import Coupon, CouponRedemption
from app.models.finance import JournalEntry
from app.models.governance import JobRun
from app.models.identity import (
    Customer,
    CustomerContact,
    GuestSession,
    MfaFactor,
    RecoveryRequest,
    Role,
    RolePermission,
    Session,
    User,
    UserRole,
    VerificationChallenge,
    VerificationProof,
)
from app.models.identity import (
    Permission as PermissionModel,
)
from app.models.orders_shipping import (
    Commune,
    DeliveryRate,
    GeographyVersion,
    Order,
    ServiceabilityRule,
    Wilaya,
)
from app.permissions import Permission
from app.security import hash_token
from app.services import checkout, staff


def _phone() -> str:
    return f"+213555{uuid4().int % 1_000_000:06d}"


async def _proof(
    db: AsyncSession,
    *,
    purpose: str,
    phone: str,
    bound_subject_id=None,
    bound_session_id=None,
) -> VerificationProof:
    challenge = VerificationChallenge(
        purpose=purpose,
        phone=phone,
        bound_subject_type="USER" if bound_subject_id else None,
        bound_subject_id=bound_subject_id,
        bound_session_id=bound_session_id,
        verifier="test-verifier",
        attempts=0,
        request_count=1,
        expires_at=utcnow() + timedelta(minutes=10),
    )
    db.add(challenge)
    await db.flush()
    proof = VerificationProof(
        challenge_id=challenge.id,
        purpose=purpose,
        bound_subject_type="USER" if bound_subject_id else None,
        bound_subject_id=bound_subject_id,
        bound_session_id=bound_session_id,
        expires_at=challenge.expires_at,
    )
    db.add(proof)
    await db.flush()
    return proof


@pytest.mark.asyncio
async def test_at_005_to_007_invitation_acceptance_is_exact_and_one_use(
    db_session: AsyncSession,
) -> None:
    target_permission = PermissionModel(key=f"test.invited.{uuid4()}")
    actor_role = Role(name=f"inviter-{uuid4()}", state="ACTIVE", grantable_scope={"all": True})
    target_role = Role(name=f"staff-{uuid4()}", state="ACTIVE", grantable_scope={"all": True})
    inviter = User(
        email=f"owner.{uuid4()}@example.test",
        account_type="OWNER",
        state="ACTIVE",
        security_version=1,
    )
    db_session.add_all([target_permission, actor_role, target_role, inviter])
    await db_session.flush()
    db_session.add_all(
        [
            RolePermission(role_id=actor_role.id, permission_id=target_permission.id),
            RolePermission(role_id=target_role.id, permission_id=target_permission.id),
            UserRole(user_id=inviter.id, role_id=actor_role.id, record_scope={"all": True}),
        ]
    )
    await db_session.flush()

    invitation, token = await staff.create_invitation(
        db_session,
        actor=inviter,
        email=f"invite.{uuid4()}@example.test",
        role_ids=[target_role.id],
        record_scope={"all": True},
    )
    assert token is not None
    preview = await staff.invitation_by_token(db_session, token)
    assert preview.status == "PENDING"
    assert preview.accepted_user_id is None

    proof = await _proof(db_session, purpose="REGISTER_PHONE", phone=_phone())
    accepted = await staff.accept_invitation(
        db_session,
        token=token,
        password="Correct-Horse-42",
        phone_proof_id=proof.id,
        mfa_type="SMS",
    )
    grants = list(
        (
            await db_session.scalars(
                select(UserRole).where(
                    UserRole.user_id == accepted.id, UserRole.revoked_at.is_(None)
                )
            )
        ).all()
    )
    assert accepted.account_type == "STAFF"
    assert [(grant.role_id, grant.record_scope) for grant in grants] == [
        (target_role.id, {"all": True})
    ]
    assert (
        await db_session.scalar(
            select(func.count()).select_from(MfaFactor).where(MfaFactor.user_id == accepted.id)
        )
        == 1
    )
    assert proof.consumed_purpose == "STAFF_INVITATION"

    with pytest.raises(AppError) as replay:
        await staff.accept_invitation(
            db_session,
            token=token,
            password="Correct-Horse-42",
            phone_proof_id=proof.id,
            mfa_type="SMS",
        )
    assert replay.value.code == ErrorCode.RESOURCE_NOT_FOUND
    assert (
        await db_session.scalar(
            select(func.count()).select_from(User).where(User.email == accepted.email)
        )
        == 1
    )

    revoked, revoked_token = await staff.create_invitation(
        db_session,
        actor=inviter,
        email=f"revoked.{uuid4()}@example.test",
        role_ids=[target_role.id],
        record_scope={"all": True},
    )
    assert revoked_token is not None
    revoked.status = "REVOKED"
    revoked.revoked_at = utcnow()
    with pytest.raises(AppError) as revoked_error:
        await staff.invitation_by_token(db_session, revoked_token)
    assert revoked_error.value.code == ErrorCode.RESOURCE_NOT_FOUND


@pytest.mark.asyncio
async def test_at_009_finance_only_cannot_edit_catalog_or_read_phone(
    db_session: AsyncSession,
) -> None:
    finance_permission = PermissionModel(key=Permission.FINANCE_READ.value)
    role = Role(name=f"finance-{uuid4()}", state="ACTIVE", grantable_scope={"all": True})
    user = User(
        email=f"finance.{uuid4()}@example.test",
        account_type="STAFF",
        state="ACTIVE",
        security_version=1,
    )
    db_session.add_all([finance_permission, role, user])
    await db_session.flush()
    db_session.add_all(
        [
            RolePermission(role_id=role.id, permission_id=finance_permission.id),
            UserRole(user_id=user.id, role_id=role.id, record_scope={"all": True}),
        ]
    )
    await db_session.flush()
    for denied_permission in (Permission.CATALOG_WRITE, Permission.PII_PHONE_READ):
        with pytest.raises(AppError) as denied:
            await require(denied_permission)(user, db_session)
        assert denied.value.code == ErrorCode.PERMISSION_DENIED


@pytest.mark.asyncio
async def test_at_010_revocation_invalidates_sessions_and_queued_authority(
    db_session: AsyncSession,
) -> None:
    permission = PermissionModel(key=Permission.FINANCE_READ.value)
    role = Role(name=f"queued-{uuid4()}", state="ACTIVE", grantable_scope={"all": True})
    user = User(
        email=f"queued.{uuid4()}@example.test",
        account_type="STAFF",
        state="ACTIVE",
        security_version=1,
    )
    db_session.add_all([permission, role, user])
    await db_session.flush()
    db_session.add_all(
        [
            RolePermission(role_id=role.id, permission_id=permission.id),
            UserRole(user_id=user.id, role_id=role.id, record_scope={"all": True}),
        ]
    )
    session = Session(
        user_id=user.id,
        token_hash=hash_token(str(uuid4())),
        last_seen_at=utcnow(),
        absolute_expires_at=utcnow() + timedelta(hours=1),
        security_version=1,
    )
    job = JobRun(
        job_type="acceptance-test",
        business_key=f"job-{uuid4()}",
        state="PENDING",
        progress={"required_permission": Permission.FINANCE_READ.value},
        authorization_user_id=user.id,
        authorization_security_version=1,
    )
    db_session.add_all([session, job])
    await db_session.flush()
    assert await staff.assert_job_authorization(db_session, job) == user

    await staff.invalidate_user_sessions(db_session, user)
    await db_session.flush()
    assert (
        await db_session.scalar(select(Session.revoked_at).where(Session.id == session.id))
        is not None
    )
    assert user.security_version == 2
    with pytest.raises(AppError) as stale_job:
        await staff.assert_job_authorization(db_session, job)
    assert stale_job.value.code == ErrorCode.PERMISSION_DENIED


@pytest.mark.asyncio
async def test_at_011_last_active_owner_cannot_be_removed(db_session: AsyncSession) -> None:
    owner = User(
        email=f"last-owner.{uuid4()}@example.test",
        account_type="OWNER",
        state="ACTIVE",
        security_version=1,
    )
    db_session.add(owner)
    await db_session.flush()
    with pytest.raises(AppError) as denied:
        await staff.assert_owner_state_change_allowed(
            db_session, target=owner, new_state="DEACTIVATED"
        )
    assert denied.value.code == "LAST_OWNER"
    assert owner.state == "ACTIVE"


@pytest.mark.asyncio
async def test_at_012_concurrent_guest_phone_binding_keeps_access_scoped(
    migrated_test_database: None,
) -> None:
    phone = _phone()
    async with SessionLocal() as setup:
        guests = [
            GuestSession(
                token_hash=hash_token(str(uuid4())),
                expires_at=utcnow() + timedelta(hours=1),
                last_seen_at=utcnow(),
            )
            for _ in range(2)
        ]
        setup.add_all(guests)
        await setup.flush()
        carts = [Cart(guest_session_id=guest.id, state="ACTIVE") for guest in guests]
        setup.add_all(carts)
        proofs = [
            await _proof(
                setup,
                purpose="CHECKOUT",
                phone=phone,
                bound_session_id=guest.id,
            )
            for guest in guests
        ]
        await setup.commit()
        guest_ids = [guest.id for guest in guests]
        cart_ids = [cart.id for cart in carts]
        proof_ids = [proof.id for proof in proofs]

    barrier = asyncio.Barrier(2)

    async def bind(guest_id, proof_id):
        async with SessionLocal() as session:
            await barrier.wait()
            customer = await staff.bind_guest_verified_phone(
                session, guest_session_id=guest_id, proof_id=proof_id
            )
            await session.commit()
            return customer.id

    customer_ids = await asyncio.gather(
        bind(guest_ids[0], proof_ids[0]),
        bind(guest_ids[1], proof_ids[1]),
    )
    assert customer_ids[0] == customer_ids[1]
    async with SessionLocal() as verify:
        contacts = await verify.scalar(
            select(func.count())
            .select_from(CustomerContact)
            .where(
                CustomerContact.type == "PHONE",
                CustomerContact.normalized_value == phone,
                CustomerContact.valid_to.is_(None),
            )
        )
        bound_guests = list(
            (await verify.scalars(select(GuestSession).where(GuestSession.id.in_(guest_ids)))).all()
        )
        scoped_carts = list((await verify.scalars(select(Cart).where(Cart.id.in_(cart_ids)))).all())
        assert contacts == 1
        assert {guest.customer_id for guest in bound_guests} == {customer_ids[0]}
        assert {cart.guest_session_id for cart in scoped_carts} == set(guest_ids)


@pytest.mark.asyncio
async def test_at_015_contact_change_revokes_sessions_and_recovery_does_not_rebind(
    db_session: AsyncSession,
) -> None:
    old_phone = _phone()
    new_phone = _phone()
    user = User(
        email=f"contact.{uuid4()}@example.test",
        account_type="CUSTOMER",
        state="ACTIVE",
        security_version=1,
    )
    db_session.add(user)
    await db_session.flush()
    customer = Customer(registered_user_id=user.id, state="ACTIVE", preferred_locale="fr")
    db_session.add(customer)
    await db_session.flush()
    old_contact = CustomerContact(
        customer_id=customer.id,
        type="PHONE",
        normalized_value=old_phone,
        verified_at=utcnow(),
        valid_from=utcnow() - timedelta(days=1),
    )
    active_session = Session(
        user_id=user.id,
        token_hash=hash_token(str(uuid4())),
        last_seen_at=utcnow(),
        absolute_expires_at=utcnow() + timedelta(hours=1),
        security_version=1,
    )
    db_session.add_all([old_contact, active_session])
    proof = await _proof(
        db_session,
        purpose="REGISTER_PHONE",
        phone=new_phone,
        bound_subject_id=user.id,
    )
    original_version = customer.version
    await staff.change_customer_contact(
        db_session,
        user=user,
        customer=customer,
        contact_type="PHONE",
        proof_id=proof.id,
        expected_version=original_version,
    )
    assert old_contact.valid_to is not None
    assert proof.consumed_purpose == "CONTACT_CHANGE"
    assert (
        await db_session.scalar(select(Session.revoked_at).where(Session.id == active_session.id))
        is not None
    )
    assert user.security_version == 2
    assert customer.version > original_version
    active_phone = await db_session.scalar(
        select(CustomerContact.normalized_value).where(
            CustomerContact.customer_id == customer.id,
            CustomerContact.type == "PHONE",
            CustomerContact.valid_to.is_(None),
        )
    )
    assert active_phone == new_phone

    recovery = await staff.create_recovery_request(
        db_session,
        email=None,
        phone=new_phone,
        evidence_description="Lost access to the verified phone and requests review.",
    )
    assert recovery.state == "PENDING"
    assert recovery.subject_id == user.id
    assert (
        await db_session.scalar(
            select(func.count())
            .select_from(RecoveryRequest)
            .where(RecoveryRequest.subject_id == user.id)
        )
        == 1
    )
    assert (
        await db_session.scalar(
            select(func.count())
            .select_from(CustomerContact)
            .where(
                CustomerContact.normalized_value == new_phone, CustomerContact.valid_to.is_(None)
            )
        )
        == 1
    )


async def _quotable_cart(
    db: AsyncSession,
    *,
    publish_rate: bool = True,
    fallback: bool = False,
    service_weight_max: int | None = None,
    cod_supported: bool = True,
):
    now = utcnow()
    category = Category(status="ACTIVE", label_ar="اختبار", label_fr="Test")
    db.add(category)
    await db.flush()
    product = Product(category_id=category.id, status="ACTIVE")
    customer = Customer(state="ACTIVE")
    location = StockLocation(code=f"AT-{uuid4()}", state="ACTIVE", is_default=False)
    db.add_all([product, customer, location])
    await db.flush()
    variant = Variant(
        product_id=product.id,
        sku=f"AT-{uuid4()}",
        option_values={},
        status="ACTIVE",
        weight_grams=500,
    )
    db.add(variant)
    await db.flush()
    db.add_all(
        [
            StockBalance(
                variant_id=variant.id,
                location_id=location.id,
                sellable_on_hand=5,
                cart_held=0,
                order_allocated=0,
                quarantine=0,
                in_transit=0,
            ),
            PriceVersion(
                variant_id=variant.id,
                customer_amount_minor=2_000,
                currency="DZD",
                tax_profile_id=uuid4(),
                valid_from=now - timedelta(days=1),
            ),
        ]
    )
    geography = GeographyVersion(
        source=f"at-{uuid4()}",
        version_code="v1",
        valid_from=now - timedelta(days=1),
        published_at=now - timedelta(days=1),
    )
    db.add(geography)
    await db.flush()
    wilaya = Wilaya(
        geography_version_id=geography.id,
        stable_id=f"w-{uuid4()}",
        official_code=f"W-{uuid4()}",
        name_ar="ولاية",
        name_fr="Wilaya",
    )
    db.add(wilaya)
    await db.flush()
    commune = Commune(
        geography_version_id=geography.id,
        wilaya_id=wilaya.id,
        stable_id=f"c-{uuid4()}",
        official_code=f"C-{uuid4()}",
        name_ar="بلدية",
        name_fr="Commune",
    )
    db.add(commune)
    await db.flush()
    rule = ServiceabilityRule(
        destination_area_id=commune.id,
        delivery_method="HOME",
        weight_max_grams=service_weight_max,
        cod_supported=cod_supported,
        state="PUBLISHED",
        effective_from=now - timedelta(hours=1),
    )
    db.add(rule)
    rate = None
    if publish_rate:
        rate = DeliveryRate(
            kind="CUSTOMER",
            destination_area_id=commune.id,
            delivery_method="HOME",
            base_amount_minor=500,
            extra_weight_amount_minor=0,
            cod_amount_minor=0,
            insurance_amount_minor=0,
            currency="DZD",
            effective_from=now - timedelta(hours=1),
            effective_to=now + timedelta(minutes=10),
            state="PUBLISHED",
            is_fallback=fallback,
            source_ref="published-fallback" if fallback else "published-rate",
        )
        db.add(rate)
    cart = Cart(customer_id=customer.id, state="ACTIVE")
    db.add(cart)
    await db.flush()
    cart = await checkout.set_cart_line(
        db,
        cart_id=cart.id,
        variant_id=variant.id,
        quantity=1,
        expected_version=cart.version,
        customer_id=customer.id,
        guest_session_id=None,
    )
    return customer, variant, cart, commune, rate


@pytest.mark.asyncio
async def test_quote_has_no_order_posting_proof_or_coupon_side_effect(
    db_session: AsyncSession,
) -> None:
    customer, _, cart, commune, _ = await _quotable_cart(db_session)
    coupon = Coupon(
        customer_id=customer.id,
        value_type="FIXED",
        value_minor=100,
        rate=None,
        currency="DZD",
        state="ACTIVE",
    )
    db_session.add(coupon)
    proof = await _proof(db_session, purpose="CHECKOUT", phone=_phone())
    await db_session.flush()
    before = {
        "orders": await db_session.scalar(select(func.count()).select_from(Order)),
        "postings": await db_session.scalar(select(func.count()).select_from(JournalEntry)),
        "redemptions": await db_session.scalar(select(func.count()).select_from(CouponRedemption)),
    }
    quote = await checkout.create_quote(
        db_session,
        cart_id=cart.id,
        expected_version=cart.version,
        destination_commune_id=commune.id,
        delivery_method="HOME",
        coupon_id=coupon.id,
        cod=True,
        customer_id=customer.id,
        guest_session_id=None,
    )
    assert quote.discount_total_minor == 100
    assert await db_session.scalar(select(func.count()).select_from(Order)) == before["orders"]
    assert (
        await db_session.scalar(select(func.count()).select_from(JournalEntry))
        == before["postings"]
    )
    assert (
        await db_session.scalar(select(func.count()).select_from(CouponRedemption))
        == before["redemptions"]
    )
    assert coupon.state == "ACTIVE"
    assert proof.consumed_at is None
    assert proof.consumed_purpose is None


@pytest.mark.asyncio
async def test_at_030_stale_offline_cart_requires_requote(db_session: AsyncSession) -> None:
    customer, variant, cart, commune, _ = await _quotable_cart(db_session)
    original_quote = await checkout.create_quote(
        db_session,
        cart_id=cart.id,
        expected_version=cart.version,
        destination_commune_id=commune.id,
        delivery_method="HOME",
        coupon_id=None,
        cod=True,
        customer_id=customer.id,
        guest_session_id=None,
    )
    quoted_version = cart.version
    await checkout.set_cart_line(
        db_session,
        cart_id=cart.id,
        variant_id=variant.id,
        quantity=2,
        expected_version=cart.version,
        customer_id=customer.id,
        guest_session_id=None,
    )
    with pytest.raises(AppError) as stale:
        await checkout.create_quote(
            db_session,
            cart_id=cart.id,
            expected_version=quoted_version,
            destination_commune_id=commune.id,
            delivery_method="HOME",
            coupon_id=None,
            cod=True,
            customer_id=customer.id,
            guest_session_id=None,
        )
    assert stale.value.code == ErrorCode.VERSION_CONFLICT
    assert original_quote.cart_version == quoted_version
    assert original_quote.line_snapshot["items"][0]["quantity"] == 1


@pytest.mark.asyncio
async def test_at_033_unsupported_shipping_constraints_block_quote(
    db_session: AsyncSession,
) -> None:
    customer, _, cart, commune, _ = await _quotable_cart(db_session, service_weight_max=100)
    with pytest.raises(AppError) as unavailable:
        await checkout.create_quote(
            db_session,
            cart_id=cart.id,
            expected_version=cart.version,
            destination_commune_id=commune.id,
            delivery_method="HOME",
            coupon_id=None,
            cod=True,
            customer_id=customer.id,
            guest_session_id=None,
        )
    assert unavailable.value.code == "SHIPPING_UNAVAILABLE"
    assert "serviceable" in unavailable.value.message


@pytest.mark.asyncio
async def test_at_034_published_fallback_is_identified_and_expiry_bounded(
    db_session: AsyncSession,
) -> None:
    customer, _, cart, commune, fallback_rate = await _quotable_cart(db_session, fallback=True)
    quote = await checkout.create_quote(
        db_session,
        cart_id=cart.id,
        expected_version=cart.version,
        destination_commune_id=commune.id,
        delivery_method="HOME",
        coupon_id=None,
        cod=True,
        customer_id=customer.id,
        guest_session_id=None,
    )
    assert fallback_rate is not None
    assert quote.delivery_snapshot["customer_rate_source"] == "FALLBACK"
    assert quote.delivery_snapshot["customer_rate_id"] == str(fallback_rate.id)
    assert fallback_rate.source_ref == "published-fallback"
    assert quote.expires_at <= fallback_rate.effective_to


@pytest.mark.asyncio
async def test_at_035_missing_rate_blocks_without_creating_quote(
    db_session: AsyncSession,
) -> None:
    customer, _, cart, commune, _ = await _quotable_cart(db_session, publish_rate=False)
    before = await db_session.scalar(select(func.count()).select_from(CheckoutQuote))
    with pytest.raises(AppError) as unavailable:
        await checkout.create_quote(
            db_session,
            cart_id=cart.id,
            expected_version=cart.version,
            destination_commune_id=commune.id,
            delivery_method="HOME",
            coupon_id=None,
            cod=True,
            customer_id=customer.id,
            guest_session_id=None,
        )
    assert unavailable.value.code == "SHIPPING_RATE_UNAVAILABLE"
    assert "No published delivery rate" in unavailable.value.message
    assert await db_session.scalar(select(func.count()).select_from(CheckoutQuote)) == before
