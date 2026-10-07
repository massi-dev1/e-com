"""PostgreSQL acceptance evidence for the Day 4 order and shipment contract."""

import asyncio
import hashlib
import hmac
import json
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.common import utcnow
from app.database import SessionLocal, engine
from app.errors import AppError, ErrorCode
from app.integrations.couriers import CourierResult, TestCourierAdapter
from app.models.catalog_inventory import (
    Cart,
    CartLine,
    Category,
    InventoryMovement,
    OrderAllocation,
    PriceVersion,
    Product,
    Reservation,
    StockBalance,
    StockLocation,
    Variant,
)
from app.models.configuration import BusinessProfile, PolicyVersion
from app.models.engagement import Coupon, CouponRedemption, Document
from app.models.governance import IdempotencyRecord, OutboxEvent
from app.models.identity import (
    Customer,
    CustomerContact,
    GuestSession,
    User,
    VerificationChallenge,
    VerificationProof,
)
from app.models.orders_shipping import (
    Commune,
    CourierAccount,
    DeliveryRate,
    GeographyVersion,
    Order,
    OrderAccessGrant,
    OrderLine,
    PackingItem,
    ServiceabilityRule,
    Shipment,
    ShipmentEvent,
    Wilaya,
)
from app.schemas.orders import AddressInput, CheckoutRequest
from app.security import hash_token
from app.services import checkout, fulfillment, inventory, orders, provider_inbox


async def _truncate_test_tables() -> None:
    from app.models.base import Base

    names = ", ".join(f'"{name}"' for name in Base.metadata.tables)
    async with engine.begin() as connection:
        await connection.execute(text(f"TRUNCATE TABLE {names} CASCADE"))


@pytest_asyncio.fixture
async def isolated_committed_database(migrated_test_database: None):
    del migrated_test_database
    await _truncate_test_tables()
    try:
        yield
    finally:
        await _truncate_test_tables()


async def _checkout_graph(
    db: AsyncSession,
    *,
    quantity: int = 2,
    guest_checkout: bool = False,
    coupon_id: UUID | None = None,
) -> dict:
    now = utcnow()
    profile = await db.scalar(
        select(BusinessProfile).where(BusinessProfile.lifecycle_state != "ARCHIVED")
    )
    if profile is None:
        profile = BusinessProfile(
            legal_name="Day 4 Test Merchant",
            display_name="Day 4 Test Merchant",
            currency="DZD",
            lifecycle_state="ACTIVE",
        )
        db.add(profile)
    else:
        profile.lifecycle_state = "ACTIVE"
    user = User(
        email=f"customer.{uuid4()}@example.test",
        password_hash="not-used",
        account_type="CUSTOMER",
        state="ACTIVE",
        security_version=1,
    )
    db.add(user)
    await db.flush()
    customer = Customer(registered_user_id=user.id, preferred_locale="fr", state="ACTIVE")
    db.add(customer)
    await db.flush()
    phone = f"+213555{uuid4().int % 1_000_000:06d}"
    db.add(
        CustomerContact(
            customer_id=customer.id,
            type="PHONE",
            normalized_value=phone,
            verified_at=now,
            valid_from=now,
        )
    )
    category = Category(status="ACTIVE", label_ar="اختبار", label_fr="Test")
    location = StockLocation(code=f"D4-{uuid4()}", state="ACTIVE", is_default=False)
    db.add_all([category, location])
    await db.flush()
    product = Product(category_id=category.id, status="ACTIVE")
    db.add(product)
    await db.flush()
    variant = Variant(
        product_id=product.id,
        sku=f"D4-{uuid4()}",
        option_values={},
        status="ACTIVE",
        weight_grams=250,
    )
    db.add(variant)
    await db.flush()
    balance = StockBalance(
        variant_id=variant.id,
        location_id=location.id,
        sellable_on_hand=10,
        sellable_value_minor=10_000,
        cart_held=0,
        order_allocated=0,
        quarantine=0,
        in_transit=0,
        currency="DZD",
    )
    price = PriceVersion(
        variant_id=variant.id,
        customer_amount_minor=2_000,
        currency="DZD",
        tax_profile_id=uuid4(),
        valid_from=now - timedelta(days=1),
    )
    geography = GeographyVersion(
        source=f"day4-{uuid4()}",
        version_code=f"v-{uuid4()}",
        valid_from=now - timedelta(days=1),
        published_at=now - timedelta(days=1),
    )
    db.add_all([balance, price, geography])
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
        cod_supported=True,
        state="PUBLISHED",
        effective_from=now - timedelta(hours=1),
    )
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
        effective_to=now + timedelta(hours=1),
        state="PUBLISHED",
        is_fallback=False,
    )
    terms = PolicyVersion(
        kind=f"CHECKOUT_TERMS_{uuid4()}",
        terms={"version": "test", "refunds": "Day 5"},
        status="PUBLISHED",
        effective_at=now - timedelta(hours=1),
    )
    guest = None
    if guest_checkout:
        guest = GuestSession(
            token_hash=hash_token(f"guest-{uuid4()}"),
            expires_at=now + timedelta(hours=1),
            last_seen_at=now,
        )
        db.add(guest)
        await db.flush()
    cart = Cart(
        customer_id=None if guest else customer.id,
        guest_session_id=guest.id if guest else None,
        state="ACTIVE",
    )
    db.add_all([rule, rate, terms, cart])
    await db.flush()
    cart = await checkout.set_cart_line(
        db,
        cart_id=cart.id,
        variant_id=variant.id,
        quantity=quantity,
        expected_version=cart.version,
        customer_id=None if guest else customer.id,
        guest_session_id=guest.id if guest else None,
    )
    quote = await checkout.create_quote(
        db,
        cart_id=cart.id,
        expected_version=cart.version,
        destination_commune_id=commune.id,
        delivery_method="HOME",
        coupon_id=coupon_id,
        cod=True,
        customer_id=None if guest else customer.id,
        guest_session_id=guest.id if guest else None,
    )
    challenge = VerificationChallenge(
        purpose="CHECKOUT",
        phone=phone,
        bound_subject_type="GUEST_SESSION" if guest else "USER",
        bound_subject_id=guest.id if guest else user.id,
        bound_session_id=guest.id if guest else None,
        bound_checkout_id=quote.id,
        verifier="test",
        attempts=0,
        request_count=1,
        expires_at=now + timedelta(minutes=5),
    )
    db.add(challenge)
    await db.flush()
    proof = VerificationProof(
        challenge_id=challenge.id,
        purpose="CHECKOUT",
        bound_subject_type="GUEST_SESSION" if guest else "USER",
        bound_subject_id=guest.id if guest else user.id,
        bound_session_id=guest.id if guest else None,
        bound_checkout_id=quote.id,
        expires_at=challenge.expires_at,
    )
    db.add(proof)
    await db.flush()
    body = CheckoutRequest(
        cart_id=cart.id,
        expected_cart_version=cart.version,
        quote_id=quote.id,
        verification_proof_id=proof.id,
        address=AddressInput(
            wilaya_id=wilaya.id,
            commune_id=commune.id,
            address_line1="10 Test Street",
            recipient_name="Test Customer",
            recipient_phone=phone,
        ),
        accepted_terms_version=terms.id,
    )
    return {
        "user": user,
        "customer": customer,
        "guest": guest,
        "variant": variant,
        "location": location,
        "balance": balance,
        "rate": rate,
        "cart": cart,
        "quote": quote,
        "proof": proof,
        "body": body,
    }


async def _submit(db: AsyncSession, graph: dict, *, key: str | None = None) -> dict:
    return await orders.submit_checkout(
        db,
        body=graph["body"],
        idempotency_key=key or f"checkout-{uuid4()}",
        customer_id=graph["customer"].id,
        user_id=graph["user"].id,
        guest_session_id=None,
    )


@pytest.mark.asyncio
async def test_at_002_020_026_checkout_snapshot_stock_and_replay(
    db_session: AsyncSession,
) -> None:
    graph = await _checkout_graph(db_session)
    key = f"checkout-{uuid4()}"
    response = await _submit(db_session, graph, key=key)
    replay = await _submit(db_session, graph, key=key)
    assert replay == response
    order = await db_session.get(Order, response["order_id"])
    graph["rate"].base_amount_minor = 9_999
    assert order.delivery_total_minor == 500
    assert graph["balance"].cart_held == 0
    assert graph["balance"].order_allocated == 2
    assert graph["balance"].sellable_on_hand == 10
    assert graph["proof"].consumed_order_id == order.id
    assert await db_session.scalar(select(func.count()).select_from(Order)) >= 1
    assert (
        await db_session.scalar(
            select(func.count()).select_from(IdempotencyRecord).where(
                IdempotencyRecord.idempotency_key == key
            )
        )
        == 1
    )
    document = await db_session.scalar(select(Document).where(Document.order_id == order.id))
    assert document.snapshot["label"] == "ORDER CONFIRMATION — NOT PAID"


@pytest.mark.asyncio
async def test_at_027_same_key_changed_payload_conflicts(db_session: AsyncSession) -> None:
    graph = await _checkout_graph(db_session)
    key = f"checkout-{uuid4()}"
    await _submit(db_session, graph, key=key)
    changed = graph["body"].model_copy(
        update={
            "address": graph["body"].address.model_copy(
                update={"address_line1": "11 Different Street"}
            )
        }
    )
    with pytest.raises(AppError) as conflict:
        await orders.submit_checkout(
            db_session,
            body=changed,
            idempotency_key=key,
            customer_id=graph["customer"].id,
            user_id=graph["user"].id,
            guest_session_id=None,
        )
    assert conflict.value.code == ErrorCode.IDEMPOTENCY_CONFLICT


@pytest.mark.asyncio
async def test_at_025_single_use_coupon_checkout_race_is_atomic(
    isolated_committed_database: None,
) -> None:
    del isolated_committed_database
    async with SessionLocal() as setup:
        coupon = Coupon(
            customer_id=None,
            value_type="FIXED",
            value_minor=100,
            rate=None,
            currency="DZD",
            state="ACTIVE",
        )
        setup.add(coupon)
        await setup.flush()
        graphs = [
            await _checkout_graph(setup, quantity=1, coupon_id=coupon.id)
            for _ in range(2)
        ]
        attempts = [
            {
                "body": graph["body"],
                "customer": graph["customer"].id,
                "user": graph["user"].id,
                "quote": graph["quote"].id,
            }
            for graph in graphs
        ]
        coupon_id = coupon.id
        await setup.commit()

    barrier = asyncio.Barrier(2)

    async def submit(attempt: dict) -> str:
        async with SessionLocal() as session:
            await barrier.wait()
            try:
                await orders.submit_checkout(
                    session,
                    body=attempt["body"],
                    idempotency_key=f"coupon-race-{uuid4()}",
                    customer_id=attempt["customer"],
                    user_id=attempt["user"],
                    guest_session_id=None,
                )
                await session.commit()
                return "accepted"
            except AppError as exc:
                await session.rollback()
                return f"rejected:{exc.code}"

    outcomes = await asyncio.gather(*(submit(attempt) for attempt in attempts))
    assert outcomes.count("accepted") == 1, outcomes
    assert len([item for item in outcomes if item.startswith("rejected:")]) == 1
    async with SessionLocal() as verify:
        order_count = await verify.scalar(
            select(func.count()).select_from(Order).where(
                Order.accepted_quote_id.in_([attempt["quote"] for attempt in attempts])
            )
        )
        redemption_count = await verify.scalar(
            select(func.count()).select_from(CouponRedemption).where(
                CouponRedemption.coupon_id == coupon_id,
                CouponRedemption.state == "CONSUMED",
            )
        )
        assert order_count == 1
        assert redemption_count == 1


@pytest.mark.asyncio
async def test_at_024_quote_change_rolls_back_checkout_effects(
    db_session: AsyncSession,
) -> None:
    graph = await _checkout_graph(db_session)
    graph["variant"].status = "ARCHIVED"
    before_outbox = await db_session.scalar(select(func.count()).select_from(OutboxEvent))
    with pytest.raises(AppError) as changed:
        await _submit(db_session, graph)
    assert changed.value.code == "QUOTE_CHANGED"
    assert (
        await db_session.scalar(
            select(func.count()).select_from(Order).where(
                Order.accepted_quote_id == graph["quote"].id
            )
        )
        == 0
    )
    assert graph["proof"].consumed_at is None
    assert graph["balance"].cart_held == 2
    assert graph["balance"].order_allocated == 0
    assert await db_session.scalar(select(func.count()).select_from(OutboxEvent)) == before_outbox


@pytest.mark.asyncio
async def test_at_021_022_expired_hold_is_revalidated_at_checkout(
    isolated_committed_database: None,
) -> None:
    del isolated_committed_database
    async with SessionLocal() as setup:
        graph = await _checkout_graph(setup, quantity=1)
        graph["balance"].sellable_on_hand = 1
        reservation = await setup.scalar(
            select(Reservation).where(Reservation.cart_line_id.in_(
                select(CartLine.id).where(CartLine.cart_id == graph["cart"].id)
            ))
        )
        reservation.expires_at = utcnow() - timedelta(seconds=1)
        attempt = {
            "body": graph["body"],
            "customer": graph["customer"].id,
            "user": graph["user"].id,
            "variant": graph["variant"].id,
            "quote": graph["quote"].id,
        }
        await setup.commit()

    async with SessionLocal() as competitor:
        await inventory.expire_reservations(competitor, max_balances=100)
        competing_cart = Cart(customer_id=attempt["customer"], state="ACTIVE")
        competitor.add(competing_cart)
        await competitor.flush()
        await checkout.set_cart_line(
            competitor,
            cart_id=competing_cart.id,
            variant_id=attempt["variant"],
            quantity=1,
            expected_version=competing_cart.version,
            customer_id=attempt["customer"],
            guest_session_id=None,
        )
        await competitor.commit()

    async with SessionLocal() as checkout_session:
        with pytest.raises(AppError) as changed:
            await orders.submit_checkout(
                checkout_session,
                body=attempt["body"],
                idempotency_key=f"expired-stock-{uuid4()}",
                customer_id=attempt["customer"],
                user_id=attempt["user"],
                guest_session_id=None,
            )
        assert changed.value.code == "STOCK_CHANGED"
        await checkout_session.rollback()
    async with SessionLocal() as verify:
        assert (
            await verify.scalar(
                select(func.count()).select_from(Order).where(
                    Order.accepted_quote_id == attempt["quote"]
                )
            )
            == 0
        )


@pytest.mark.asyncio
async def test_at_016_guest_capability_is_hashed_and_order_scoped(
    db_session: AsyncSession,
) -> None:
    graph = await _checkout_graph(db_session, quantity=1)
    response = await _submit(db_session, graph)
    guest = GuestSession(
        token_hash=hash_token(f"guest-{uuid4()}"),
        expires_at=utcnow() + timedelta(hours=1),
        last_seen_at=utcnow(),
    )
    db_session.add(guest)
    await db_session.flush()
    raw = f"capability-{uuid4()}-{uuid4()}"
    grant = OrderAccessGrant(
        order_id=UUID(response["order_id"]),
        guest_session_id=guest.id,
        token_hash=hash_token(raw),
        scopes=["order.read", "tracking.exchange"],
        expires_at=utcnow() + timedelta(hours=1),
    )
    db_session.add(grant)
    await db_session.flush()
    assert raw not in grant.token_hash
    found = await orders.order_access_grant(
        db_session,
        order_id=UUID(response["order_id"]),
        raw_token=raw,
        required_scope="order.read",
    )
    assert found.id == grant.id
    with pytest.raises(AppError) as hidden:
        await orders.order_access_grant(
            db_session,
            order_id=uuid4(),
            raw_token=raw,
            required_scope="order.read",
        )
    assert hidden.value.http_status == 404


@pytest.mark.asyncio
async def test_guest_checkout_requires_quote_bound_proof_and_returns_one_raw_capability(
    db_session: AsyncSession,
) -> None:
    graph = await _checkout_graph(db_session, quantity=1, guest_checkout=True)
    guest = graph["guest"]
    proof = graph["proof"]
    response = await orders.submit_checkout(
        db_session,
        body=graph["body"],
        idempotency_key=f"guest-checkout-{uuid4()}",
        customer_id=None,
        user_id=None,
        guest_session_id=guest.id,
    )
    token = response["order_access_token"]
    assert token
    assert proof.consumed_purpose == "CHECKOUT"
    assert guest.customer_id is not None
    grant = await db_session.scalar(
        select(OrderAccessGrant).where(OrderAccessGrant.order_id == response["order_id"])
    )
    assert grant.token_hash == hash_token(token)
    assert token not in grant.token_hash


@pytest.mark.asyncio
async def test_at_043_cancel_then_pack_cannot_exceed_remaining(
    db_session: AsyncSession,
) -> None:
    graph = await _checkout_graph(db_session)
    response = await _submit(db_session, graph)
    order = await db_session.get(Order, response["order_id"])
    line = await db_session.scalar(select(OrderLine).where(OrderLine.order_id == order.id))
    cancellation = await orders.request_cancellation(
        db_session,
        order_id=order.id,
        expected_version=order.version,
        requested_lines=[{"order_line_id": str(line.id), "quantity": 1}],
        reason="Customer changed quantity",
        requester_user_id=graph["user"].id,
        grant=None,
    )
    assert cancellation.state == "COMPLETED"
    with pytest.raises(AppError) as conflict:
        await orders.pack_order(
            db_session,
            order_id=order.id,
            expected_version=order.version,
            location_id=graph["location"].id,
            lines=[{"order_line_id": line.id, "quantity": 2}],
            actor_user_id=graph["user"].id,
            evidence_ref=None,
        )
    assert conflict.value.code == "ORDER_STATE_CONFLICT"


@pytest.mark.asyncio
async def test_at_043_pack_cancel_race_uses_independent_postgres_sessions(
    isolated_committed_database: None,
) -> None:
    del isolated_committed_database
    async with SessionLocal() as setup:
        graph = await _checkout_graph(setup, quantity=1)
        response = await _submit(setup, graph)
        order = await setup.get(Order, response["order_id"])
        line = await setup.scalar(select(OrderLine).where(OrderLine.order_id == order.id))
        ids = {
            "order": order.id,
            "line": line.id,
            "location": graph["location"].id,
            "actor": graph["user"].id,
            "version": order.version,
        }
        await setup.commit()

    barrier = asyncio.Barrier(2)

    async def pack() -> str:
        async with SessionLocal() as session:
            await barrier.wait()
            try:
                await orders.pack_order(
                    session,
                    order_id=ids["order"],
                    expected_version=ids["version"],
                    location_id=ids["location"],
                    lines=[{"order_line_id": ids["line"], "quantity": 1}],
                    actor_user_id=ids["actor"],
                    evidence_ref="race-pack",
                )
                await session.commit()
                return "packed"
            except AppError:
                await session.rollback()
                return "conflict"

    async def cancel() -> str:
        async with SessionLocal() as session:
            await barrier.wait()
            try:
                await orders.request_cancellation(
                    session,
                    order_id=ids["order"],
                    expected_version=ids["version"],
                    requested_lines=[
                        {"order_line_id": str(ids["line"]), "quantity": 1}
                    ],
                    reason="Concurrent customer cancellation",
                    requester_user_id=ids["actor"],
                    grant=None,
                )
                await session.commit()
                return "cancelled"
            except AppError:
                await session.rollback()
                return "conflict"

    outcomes = await asyncio.gather(pack(), cancel())
    assert outcomes.count("conflict") == 1
    async with SessionLocal() as verify:
        packed = await verify.scalar(
            select(func.coalesce(func.sum(PackingItem.quantity), 0)).where(
                PackingItem.order_line_id == ids["line"]
            )
        )
        allocated = await verify.scalar(
            select(func.coalesce(func.sum(OrderAllocation.quantity), 0)).where(
                OrderAllocation.order_line_id == ids["line"],
                OrderAllocation.state == "ACTIVE",
            )
        )
        assert (int(packed or 0), int(allocated or 0)) in {(1, 1), (0, 0)}


@pytest.mark.asyncio
async def test_at_032_handover_consumes_allocation_once(db_session: AsyncSession) -> None:
    graph = await _checkout_graph(db_session, quantity=1)
    response = await _submit(db_session, graph)
    order = await db_session.get(Order, response["order_id"])
    line = await db_session.scalar(select(OrderLine).where(OrderLine.order_id == order.id))
    await orders.pack_order(
        db_session,
        order_id=order.id,
        expected_version=order.version,
        location_id=graph["location"].id,
        lines=[{"order_line_id": line.id, "quantity": 1}],
        actor_user_id=graph["user"].id,
        evidence_ref="packed",
    )
    account = CourierAccount(
        adapter_type="manual",
        adapter_version="manual-v1",
        capabilities={},
        enabled=True,
        verified_at=utcnow(),
    )
    db_session.add(account)
    await db_session.flush()
    shipment, _ = await fulfillment.create_shipment(
        db_session,
        order_id=order.id,
        expected_version=order.version,
        courier_account_id=account.id,
        delivery_method="HOME",
        location_id=graph["location"].id,
        lines=[{"order_line_id": line.id, "quantity": 1}],
        weight_grams=250,
        dimensions=None,
        cod_amount_minor=order.grand_total_minor,
        actor_user_id=graph["user"].id,
    )
    await fulfillment.handover_shipment(
        db_session,
        shipment_id=shipment.id,
        expected_version=shipment.version,
        evidence_ref="manual dispatch docket",
        actor_user_id=graph["user"].id,
    )
    assert graph["balance"].sellable_on_hand == 9
    assert graph["balance"].order_allocated == 0
    assert graph["balance"].in_transit == 1
    assert (
        await db_session.scalar(
            select(func.count()).select_from(InventoryMovement).where(
                InventoryMovement.source_id == shipment.id
            )
        )
        == 1
    )
    with pytest.raises(AppError):
        await fulfillment.handover_shipment(
            db_session,
            shipment_id=shipment.id,
            expected_version=shipment.version,
            evidence_ref="repeat",
            actor_user_id=graph["user"].id,
        )


@pytest.mark.asyncio
async def test_at_032_handover_race_has_one_inventory_movement(
    isolated_committed_database: None,
) -> None:
    del isolated_committed_database
    async with SessionLocal() as setup:
        graph = await _checkout_graph(setup, quantity=1)
        response = await _submit(setup, graph)
        order = await setup.get(Order, response["order_id"])
        line = await setup.scalar(select(OrderLine).where(OrderLine.order_id == order.id))
        await orders.pack_order(
            setup,
            order_id=order.id,
            expected_version=order.version,
            location_id=graph["location"].id,
            lines=[{"order_line_id": line.id, "quantity": 1}],
            actor_user_id=graph["user"].id,
            evidence_ref="packed",
        )
        account = CourierAccount(
            adapter_type="manual",
            adapter_version="manual-v1",
            capabilities={},
            enabled=True,
            verified_at=utcnow(),
        )
        setup.add(account)
        await setup.flush()
        shipment, _ = await fulfillment.create_shipment(
            setup,
            order_id=order.id,
            expected_version=order.version,
            courier_account_id=account.id,
            delivery_method="HOME",
            location_id=graph["location"].id,
            lines=[{"order_line_id": line.id, "quantity": 1}],
            weight_grams=250,
            dimensions=None,
            cod_amount_minor=order.grand_total_minor,
            actor_user_id=graph["user"].id,
        )
        ids = {
            "shipment": shipment.id,
            "version": shipment.version,
            "actor": graph["user"].id,
        }
        await setup.commit()

    barrier = asyncio.Barrier(2)

    async def handover() -> str:
        async with SessionLocal() as session:
            await barrier.wait()
            try:
                await fulfillment.handover_shipment(
                    session,
                    shipment_id=ids["shipment"],
                    expected_version=ids["version"],
                    evidence_ref="manual dispatch docket",
                    actor_user_id=ids["actor"],
                )
                await session.commit()
                return "handed_over"
            except AppError:
                await session.rollback()
                return "conflict"

    outcomes = await asyncio.gather(handover(), handover())
    assert sorted(outcomes) == ["conflict", "handed_over"]
    async with SessionLocal() as verify:
        movement_count = await verify.scalar(
            select(func.count()).select_from(InventoryMovement).where(
                InventoryMovement.source_id == ids["shipment"]
            )
        )
        assert movement_count == 1


@pytest.mark.asyncio
async def test_at_036_uncertain_booking_reconciles_original_reference(
    db_session: AsyncSession,
) -> None:
    graph = await _checkout_graph(db_session, quantity=1)
    response = await _submit(db_session, graph)
    order = await db_session.get(Order, response["order_id"])
    line = await db_session.scalar(select(OrderLine).where(OrderLine.order_id == order.id))
    await orders.pack_order(
        db_session,
        order_id=order.id,
        expected_version=order.version,
        location_id=graph["location"].id,
        lines=[{"order_line_id": line.id, "quantity": 1}],
        actor_user_id=graph["user"].id,
        evidence_ref=None,
    )
    account = CourierAccount(
        adapter_type="test",
        adapter_version="test-v1",
        capabilities={"create": True, "lookup": True},
        enabled=True,
        verified_at=utcnow(),
    )
    db_session.add(account)
    await db_session.flush()
    shipment, operation = await fulfillment.create_shipment(
        db_session,
        order_id=order.id,
        expected_version=order.version,
        courier_account_id=account.id,
        delivery_method="HOME",
        location_id=graph["location"].id,
        lines=[{"order_line_id": line.id, "quantity": 1}],
        weight_grams=250,
        dimensions=None,
        cod_amount_minor=order.grand_total_minor,
        actor_user_id=graph["user"].id,
    )

    class TimeoutAfterCreate(TestCourierAdapter):
        async def create_shipment(self, command, operation_key):
            await super().create_shipment(command, operation_key)
            raise TimeoutError("response lost")

    shipment, operation = await fulfillment.process_booking(
        db_session, operation_id=operation.id, adapter_override=TimeoutAfterCreate()
    )
    assert shipment.booking_state == "UNCERTAIN"
    assert operation.state == "UNCERTAIN"
    shipment, operation = await fulfillment.reconcile_operation(
        db_session, shipment_id=shipment.id, expected_version=shipment.version
    )
    assert shipment.booking_state == "BOOKED"
    assert operation.state == "SUCCEEDED"
    assert operation.local_ref == shipment.external_ref


@pytest.mark.asyncio
async def test_at_039_041_webhook_unknown_and_late_events_do_not_regress(
    db_session: AsyncSession,
) -> None:
    graph = await _checkout_graph(db_session, quantity=1)
    response = await _submit(db_session, graph)
    order = await db_session.get(Order, response["order_id"])
    account = CourierAccount(
        adapter_type="test",
        adapter_version="mapping-v1",
        capabilities={"webhook": True},
        enabled=True,
        verified_at=utcnow(),
    )
    db_session.add(account)
    await db_session.flush()
    shipment = Shipment(
        order_id=order.id,
        direction="OUTBOUND",
        courier_account_id=account.id,
        external_ref=f"SHP-{uuid4().hex}",
        booking_state="BOOKED",
        physical_state="IN_TRANSIT",
        currency="DZD",
    )
    db_session.add(shipment)
    await db_session.flush()
    delivered_at = utcnow()
    await fulfillment.apply_tracking_result(
        db_session,
        account=account,
        result=CourierResult(shipment.external_ref, "DELIVERED", delivered_at, {}),
        event_key="delivered",
        raw_ref="raw-delivered",
    )
    await fulfillment.apply_tracking_result(
        db_session,
        account=account,
        result=CourierResult(
            shipment.external_ref,
            "IN_TRANSIT",
            delivered_at - timedelta(minutes=5),
            {},
        ),
        event_key="late-transit",
        raw_ref="raw-late",
    )
    unknown = await fulfillment.apply_tracking_result(
        db_session,
        account=account,
        result=CourierResult(shipment.external_ref, "ALIEN_STATUS", utcnow(), {}),
        event_key="unknown",
        raw_ref="raw-unknown",
    )
    assert shipment.physical_state == "DELIVERED"
    assert unknown.normalized_status is None
    assert unknown.processing_state == "MAPPING_REVIEW"
    assert (
        await db_session.scalar(
            select(func.count()).select_from(ShipmentEvent).where(
                ShipmentEvent.shipment_id == shipment.id
            )
        )
        == 3
    )


def test_webhook_signature_fixture_is_deterministic() -> None:
    raw = json.dumps({"event_id": "evt-1"}, separators=(",", ":")).encode()
    signature = hmac.new(b"secret", raw, hashlib.sha256).hexdigest()
    assert hmac.compare_digest(
        signature, hmac.new(b"secret", raw, hashlib.sha256).hexdigest()
    )


@pytest.mark.asyncio
async def test_at_038_040_webhook_authentication_and_deduplication(
    db_session: AsyncSession,
) -> None:
    bad_raw = b'{"event_id":"bad"}'
    rejected, created = await provider_inbox.ingest_provider_event(
        db_session,
        provider="test",
        account_ref="account-1",
        external_event_key="bad",
        payload={"event_id": "bad"},
        raw_body=bad_raw,
        supplied_signature="forged",
        signing_secret="secret",
    )
    assert created is True
    assert rejected.authentication_state == "REJECTED"
    assert rejected.payload is None

    raw = b'{"event_id":"good"}'
    signature = hmac.new(b"secret", raw, hashlib.sha256).hexdigest()
    accepted, created = await provider_inbox.ingest_provider_event(
        db_session,
        provider="test",
        account_ref="account-1",
        external_event_key="good",
        payload={"event_id": "good"},
        raw_body=raw,
        supplied_signature=signature,
        signing_secret="secret",
    )
    duplicate, duplicate_created = await provider_inbox.ingest_provider_event(
        db_session,
        provider="test",
        account_ref="account-1",
        external_event_key="good",
        payload={"event_id": "good"},
        raw_body=raw,
        supplied_signature=signature,
        signing_secret="secret",
    )
    assert accepted.authentication_state == "AUTHENTICATED"
    assert created is True
    assert duplicate_created is False
    assert duplicate.id == accepted.id


def test_day4_openapi_route_matrix_and_checkout_otp_binding() -> None:
    from app.main import app

    schema = app.openapi()
    paths = schema["paths"]
    required = {
        ("post", "/api/v1/checkouts"),
        ("get", "/api/v1/me/orders"),
        ("get", "/api/v1/me/orders/{order_id}"),
        ("post", "/api/v1/orders/{order_id}/cancel-requests"),
        ("post", "/api/v1/tracking/access"),
        ("get", "/api/v1/tracking/{access_id}"),
        ("get", "/api/v1/admin/orders"),
        ("get", "/api/v1/admin/orders/{order_id}"),
        ("post", "/api/v1/admin/orders/{order_id}/confirm"),
        ("post", "/api/v1/admin/orders/{order_id}/hold"),
        ("post", "/api/v1/admin/orders/{order_id}/release"),
        ("post", "/api/v1/admin/orders/{order_id}/pack"),
        ("post", "/api/v1/admin/orders/{order_id}/cancel"),
        ("post", "/api/v1/admin/orders/{order_id}/amendments"),
        ("post", "/api/v1/admin/orders/{order_id}/shipments"),
        ("post", "/api/v1/admin/shipments/{shipment_id}/handover"),
        ("post", "/api/v1/admin/shipments/{shipment_id}/cancel"),
        ("post", "/api/v1/admin/shipments/{shipment_id}/reconcile-operation"),
        ("post", "/api/v1/integrations/{provider}/{account_id}/webhooks"),
    }
    assert all(method in paths[path] for method, path in required)
    assert "checkout_id" in schema["components"]["schemas"]["OTPRequest"]["properties"]
