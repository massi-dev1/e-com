"""Atomic checkout and order lifecycle services for Day 4."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections import defaultdict
from datetime import UTC, timedelta
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common import utcnow
from app.config import settings
from app.errors import AppError, ErrorCode
from app.events import EventEnvelope, enqueue_event, record_audit_event
from app.models.catalog_inventory import (
    Cart,
    CartLine,
    CheckoutQuote,
    OrderAllocation,
    PriceVersion,
    Product,
    ProductTranslation,
    Reservation,
    StockBalance,
    Variant,
)
from app.models.configuration import BusinessProfile, ConfigurationVersion, PolicyVersion
from app.models.engagement import (
    Coupon,
    CouponRedemption,
    Document,
    DocumentSequence,
    RewardAccount,
    RewardEntry,
    RiskCase,
    RiskEvent,
)
from app.models.identity import (
    ConsentRecord,
    Customer,
    CustomerContact,
    GuestSession,
    VerificationChallenge,
    VerificationProof,
)
from app.models.orders_shipping import (
    Commune,
    DeliveryRate,
    Order,
    OrderAccessGrant,
    OrderAmendment,
    OrderCancellationRequest,
    OrderEvent,
    OrderLine,
    PackingItem,
    PackingRecord,
    PickupPoint,
    ServiceabilityRule,
    Shipment,
    TrackingAccess,
    Wilaya,
)
from app.schemas.orders import AmendmentRequest, CheckoutRequest
from app.security import generate_token, hash_token
from app.services import engagement, idempotency, staff
from app.services.checkout import largest_remainder


def _quote_canonical(quote: CheckoutQuote) -> dict:
    return {
        "cart_id": str(quote.cart_id),
        "cart_version": quote.cart_version,
        "line_snapshot": quote.line_snapshot,
        "delivery_snapshot": quote.delivery_snapshot,
        "request_snapshot": quote.request_snapshot,
        "rate_versions": quote.rate_versions,
        "policy_versions": quote.policy_versions,
        "configuration_versions": quote.configuration_versions,
        "items_total_minor": quote.items_total_minor,
        "delivery_total_minor": quote.delivery_total_minor,
        "courier_estimate_minor": quote.courier_estimate_minor,
        "tax_total_minor": quote.tax_total_minor,
        "discount_total_minor": quote.discount_total_minor,
        "grand_total_minor": quote.grand_total_minor,
        "currency": quote.currency,
        "expires_at": quote.expires_at.astimezone(UTC).isoformat(),
    }


def _assert_quote_signature(quote: CheckoutQuote) -> None:
    encoded = json.dumps(_quote_canonical(quote), sort_keys=True, separators=(",", ":")).encode()
    expected_hash = hashlib.sha256(encoded).hexdigest()
    expected_signature = hmac.new(
        settings.session_secret.get_secret_value().encode(), encoded, hashlib.sha256
    ).hexdigest()
    if quote.quote_hash != expected_hash or not hmac.compare_digest(
        quote.signature, expected_signature
    ):
        raise AppError("QUOTE_INVALID", "The quote could not be verified.", 409)


async def _next_order_number(db: AsyncSession) -> str:
    now = utcnow()
    period = str(now.year)
    await db.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"order-number:{period}", 0)))
    )
    sequence = await db.scalar(
        select(DocumentSequence)
        .where(
            DocumentSequence.document_type == "ORDER",
            DocumentSequence.profile_scope.is_(None),
            DocumentSequence.period_scope == period,
        )
        .with_for_update()
    )
    if sequence is None:
        sequence = DocumentSequence(
            document_type="ORDER",
            profile_scope=None,
            period_scope=period,
            next_sequence=1,
            state="ACTIVE",
        )
        db.add(sequence)
        await db.flush()
    value = sequence.next_sequence
    sequence.next_sequence += 1
    return f"ORD-{period}-{value:08d}"


async def _active_contacts(db: AsyncSession, customer_id: UUID) -> dict[str, str]:
    contacts = list(
        (
            await db.scalars(
                select(CustomerContact).where(
                    CustomerContact.customer_id == customer_id,
                    CustomerContact.valid_to.is_(None),
                )
            )
        ).all()
    )
    return {contact.type: contact.normalized_value for contact in contacts}


async def _validate_checkout_proof(
    db: AsyncSession,
    *,
    proof_id: UUID | None,
    quote_id: UUID,
    user_id: UUID,
    phone: str,
    required: bool,
) -> VerificationProof | None:
    if proof_id is None:
        if required:
            raise AppError("OTP_REQUIRED", "Fresh phone verification is required.", 403)
        return None
    row = (
        await db.execute(
            select(VerificationProof, VerificationChallenge)
            .join(
                VerificationChallenge,
                VerificationChallenge.id == VerificationProof.challenge_id,
            )
            .where(VerificationProof.id == proof_id)
            .with_for_update()
        )
    ).one_or_none()
    now = utcnow()
    if row is None:
        raise AppError(ErrorCode.OTP_INVALID, "Checkout proof is invalid.", 400)
    proof, challenge = row
    if (
        proof.purpose != "CHECKOUT"
        or proof.expires_at <= now
        or proof.consumed_at is not None
        or proof.bound_checkout_id != quote_id
        or proof.bound_subject_type != "USER"
        or proof.bound_subject_id != user_id
        or challenge.phone != phone
    ):
        raise AppError(ErrorCode.OTP_INVALID, "Checkout proof is invalid.", 400)
    return proof


async def _validate_quote_versions(db: AsyncSession, quote: CheckoutQuote) -> None:
    now = utcnow()
    items = quote.line_snapshot.get("items", [])
    for item in items:
        variant = await db.scalar(
            select(Variant)
            .join(Product, Product.id == Variant.product_id)
            .where(
                Variant.id == UUID(item["variant_id"]),
                Variant.status == "ACTIVE",
                Product.status == "ACTIVE",
            )
        )
        active_prices = list(
            (
                await db.scalars(
                    select(PriceVersion).where(
                        PriceVersion.variant_id == UUID(item["variant_id"]),
                        PriceVersion.valid_from <= now,
                        or_(PriceVersion.valid_to.is_(None), PriceVersion.valid_to > now),
                    )
                )
            ).all()
        )
        if (
            variant is None
            or len(active_prices) != 1
            or str(active_prices[0].id) != item["price_version_id"]
            or active_prices[0].customer_amount_minor != item["unit_price_minor"]
        ):
            raise AppError(
                "QUOTE_CHANGED",
                "Catalog or pricing changed; create a new quote.",
                409,
            )
    versions = quote.rate_versions or {}
    service = versions.get("serviceability")
    customer_rate = versions.get("customer")
    courier_rate = versions.get("courier")
    if not service or not customer_rate:
        raise AppError("QUOTE_CHANGED", "Shipping configuration changed.", 409)
    rule = await db.get(ServiceabilityRule, UUID(service["id"]))
    rate = await db.get(DeliveryRate, UUID(customer_rate["id"]))
    courier = await db.get(DeliveryRate, UUID(courier_rate["id"])) if courier_rate else None
    if (
        rule is None
        or rule.state != "PUBLISHED"
        or rule.version != service["version"]
        or rule.effective_from > now
        or (rule.effective_to is not None and rule.effective_to <= now)
        or rate is None
        or rate.state != "PUBLISHED"
        or rate.version != customer_rate["version"]
        or rate.effective_from > now
        or (rate.effective_to is not None and rate.effective_to <= now)
        or (
            courier_rate
            and (
                courier is None
                or courier.state != "PUBLISHED"
                or courier.version != courier_rate["version"]
                or courier.effective_from > now
                or (courier.effective_to is not None and courier.effective_to <= now)
            )
        )
    ):
        raise AppError("QUOTE_CHANGED", "Shipping configuration changed.", 409)
    for policy_id in (quote.policy_versions or {}).values():
        policy = await db.get(PolicyVersion, UUID(policy_id))
        if policy is None or policy.status != "PUBLISHED" or policy.effective_at > now:
            raise AppError("QUOTE_CHANGED", "A checkout policy changed.", 409)
    tax_id = (quote.configuration_versions or {}).get("tax")
    if tax_id:
        tax = await db.get(ConfigurationVersion, UUID(tax_id))
        if tax is None or tax.status != "PUBLISHED" or tax.effective_at > now:
            raise AppError("QUOTE_CHANGED", "Tax configuration changed.", 409)


async def _destination_snapshot(
    db: AsyncSession, *, body: CheckoutRequest, quote: CheckoutQuote
) -> dict:
    delivery = quote.delivery_snapshot
    commune_id = UUID(delivery["destination_commune_id"])
    method = delivery["delivery_method"]
    commune = await db.scalar(
        select(Commune).where(
            Commune.id == commune_id,
            or_(Commune.valid_to.is_(None), Commune.valid_to > utcnow()),
        )
    )
    if commune is None:
        raise AppError("SHIPPING_UNAVAILABLE", "Destination commune is unsupported.", 422)
    wilaya = await db.get(Wilaya, commune.wilaya_id)
    if wilaya is None:
        raise AppError("SHIPPING_UNAVAILABLE", "Destination wilaya is unsupported.", 422)
    if method == "HOME":
        if body.address is None or body.pickup_point_id is not None:
            raise AppError(ErrorCode.VALIDATION_ERROR, "A home address is required.", 422)
        if body.address.commune_id != commune.id or body.address.wilaya_id != wilaya.id:
            raise AppError(
                "SHIPPING_UNAVAILABLE",
                "Address geography does not match the quote.",
                422,
            )
        return {
            **body.address.model_dump(mode="json"),
            "commune_code": commune.official_code,
            "commune_name_ar": commune.name_ar,
            "commune_name_fr": commune.name_fr,
            "wilaya_code": wilaya.official_code,
            "wilaya_name_ar": wilaya.name_ar,
            "wilaya_name_fr": wilaya.name_fr,
            "delivery_method": method,
        }
    if method == "PICKUP":
        if body.pickup_point_id is None or body.address is not None:
            raise AppError(ErrorCode.VALIDATION_ERROR, "A pickup point is required.", 422)
        pickup = await db.scalar(
            select(PickupPoint).where(
                PickupPoint.id == body.pickup_point_id,
                PickupPoint.enabled.is_(True),
            )
        )
        area_refs = {str(commune.id), commune.stable_id, commune.official_code}
        if pickup is None or pickup.area_ref not in area_refs:
            raise AppError("SHIPPING_UNAVAILABLE", "Pickup point does not match the quote.", 422)
        return {
            "delivery_method": method,
            "pickup_point_id": str(pickup.id),
            "external_code": pickup.external_code,
            "label_ar": pickup.label_ar,
            "label_fr": pickup.label_fr,
            "address": pickup.address,
            "commune_id": str(commune.id),
            "wilaya_id": str(wilaya.id),
        }
    raise AppError("SHIPPING_UNAVAILABLE", "Delivery method is unsupported.", 422)


async def _risk_snapshot(db: AsyncSession, customer: Customer) -> dict:
    count = await db.scalar(
        select(func.count(RiskEvent.id)).where(
            RiskEvent.is_countable.is_(True),
            RiskEvent.occurred_at >= utcnow() - timedelta(days=180),
            RiskEvent.risk_case_id.in_(
                select(RiskCase.id).where(RiskCase.customer_id == customer.id)
            ),
        )
    )
    refusal_count = int(count or 0)
    pending = customer.state in {"RESTRICTED", "SUSPENDED"} or refusal_count >= 2
    return {
        "validated_failure_count_180d": refusal_count,
        "customer_state": customer.state,
        "decision": "PENDING_REVIEW" if pending else "CLEAR",
        "basis": "RSK-02/RSK-06",
    }


async def _allocate_checkout_stock(
    db: AsyncSession,
    *,
    cart: Cart,
    quote: CheckoutQuote,
    order_lines: dict[UUID, OrderLine],
    review_deadline,
) -> None:
    now = utcnow()
    cart_line_ids = [UUID(item["line_id"]) for item in quote.line_snapshot["items"]]
    cart_lines = list(
        (
            await db.scalars(
                select(CartLine).where(
                    CartLine.id.in_(cart_line_ids),
                    CartLine.cart_id == cart.id,
                    CartLine.state == "ACTIVE",
                )
            )
        ).all()
    )
    if {line.id for line in cart_lines} != set(cart_line_ids):
        raise AppError("QUOTE_CHANGED", "Cart lines changed; create a new quote.", 409)
    variant_ids = sorted({line.variant_id for line in cart_lines}, key=str)
    balances = list(
        (
            await db.scalars(
                select(StockBalance)
                .where(StockBalance.variant_id.in_(variant_ids))
                .order_by(StockBalance.variant_id, StockBalance.location_id)
                .with_for_update()
            )
        ).all()
    )
    balances_by_key = {(row.variant_id, row.location_id): row for row in balances}
    expired = list(
        (
            await db.scalars(
                select(Reservation)
                .where(
                    Reservation.variant_id.in_(variant_ids),
                    Reservation.state == "ACTIVE",
                    Reservation.expires_at <= now,
                )
                .order_by(Reservation.variant_id, Reservation.location_id, Reservation.id)
                .with_for_update()
            )
        ).all()
    )
    for reservation in expired:
        balance = balances_by_key[(reservation.variant_id, reservation.location_id)]
        if balance.cart_held < reservation.quantity:
            raise RuntimeError("reservation balance invariant violated")
        balance.cart_held -= reservation.quantity
        reservation.state = "EXPIRED"
    active_reservations = list(
        (
            await db.scalars(
                select(Reservation)
                .where(
                    Reservation.cart_line_id.in_(cart_line_ids),
                    Reservation.state == "ACTIVE",
                    Reservation.expires_at > now,
                )
                .order_by(Reservation.variant_id, Reservation.location_id, Reservation.id)
                .with_for_update()
            )
        ).all()
    )
    reservations_by_line: dict[UUID, list[Reservation]] = defaultdict(list)
    for reservation in active_reservations:
        reservations_by_line[reservation.cart_line_id].append(reservation)
    for cart_line in sorted(cart_lines, key=lambda row: str(row.id)):
        order_line = order_lines[cart_line.id]
        needed = cart_line.quantity
        allocations: dict[UUID, int] = defaultdict(int)
        estimated_cost = 0
        cost_known = True
        for reservation in reservations_by_line[cart_line.id]:
            if reservation.quantity > needed:
                raise RuntimeError("reservation exceeds cart line quantity")
            balance = balances_by_key[(reservation.variant_id, reservation.location_id)]
            balance.cart_held -= reservation.quantity
            balance.order_allocated += reservation.quantity
            reservation.state = "CONVERTED"
            reservation.converted_order_line_id = order_line.id
            allocations[reservation.location_id] += reservation.quantity
            if balance.sellable_value_minor is None or balance.sellable_on_hand <= 0:
                cost_known = False
            else:
                estimated_cost += (
                    balance.sellable_value_minor * reservation.quantity // balance.sellable_on_hand
                )
            needed -= reservation.quantity
        if needed:
            candidates = [row for row in balances if row.variant_id == cart_line.variant_id]
            for balance in candidates:
                available = balance.sellable_on_hand - balance.cart_held - balance.order_allocated
                take = min(needed, available)
                if take <= 0:
                    continue
                balance.order_allocated += take
                allocations[balance.location_id] += take
                if balance.sellable_value_minor is None or balance.sellable_on_hand <= 0:
                    cost_known = False
                else:
                    estimated_cost += (
                        balance.sellable_value_minor * take // balance.sellable_on_hand
                    )
                needed -= take
                if needed == 0:
                    break
        if needed:
            raise AppError(
                "STOCK_CHANGED",
                "Some held items are no longer available.",
                409,
                field_errors=[{"path": str(cart_line.variant_id), "code": "INSUFFICIENT_STOCK"}],
            )
        for location_id, quantity in allocations.items():
            db.add(
                OrderAllocation(
                    order_line_id=order_line.id,
                    variant_id=cart_line.variant_id,
                    location_id=location_id,
                    quantity=quantity,
                    state="ACTIVE",
                    deadline=review_deadline,
                )
            )
        order_line.estimated_cost_minor = estimated_cost if cost_known else None
        order_line.cost_state = "ESTIMATED" if cost_known else "UNKNOWN"


async def submit_checkout(
    db: AsyncSession,
    *,
    body: CheckoutRequest,
    idempotency_key: str,
    customer_id: UUID | None,
    user_id: UUID | None,
    guest_session_id: UUID | None,
) -> dict:
    if (customer_id is None) == (guest_session_id is None):
        raise AppError(ErrorCode.AUTH_REQUIRED, "Customer or guest access is required.", 401)
    scope = f"customer:{customer_id}" if customer_id else f"guest:{guest_session_id}"
    claim = await idempotency.claim(
        db,
        scope=scope,
        route="POST /api/v1/checkouts",
        key=idempotency_key,
        payload=body.model_dump(mode="json"),
    )
    if claim.replay is not None:
        return claim.replay
    profile = await db.scalar(
        select(BusinessProfile).where(BusinessProfile.lifecycle_state != "ARCHIVED")
    )
    if profile is None or profile.lifecycle_state != "ACTIVE":
        raise AppError(
            ErrorCode.SETTINGS_INCOMPLETE,
            "Checkout is not active for this installation.",
            409,
        )
    quote = await db.scalar(
        select(CheckoutQuote).where(CheckoutQuote.id == body.quote_id).with_for_update()
    )
    cart = await db.scalar(select(Cart).where(Cart.id == body.cart_id).with_for_update())
    now = utcnow()
    if quote is None or cart is None or quote.cart_id != cart.id:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Checkout was not found.", 404)
    if cart.state != "ACTIVE" or cart.version != body.expected_cart_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The cart has changed.",
            409,
            current_version=cart.version,
        )
    if quote.cart_version != cart.version or quote.expires_at <= now:
        raise AppError("QUOTE_EXPIRED", "The quote expired or the cart changed.", 409)
    if cart.customer_id != customer_id or cart.guest_session_id != guest_session_id:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Checkout was not found.", 404)
    if await db.scalar(select(Order.id).where(Order.accepted_quote_id == quote.id)):
        raise AppError("QUOTE_ALREADY_ACCEPTED", "The quote was already accepted.", 409)
    _assert_quote_signature(quote)
    await _validate_quote_versions(db, quote)
    accepted_terms = str(body.accepted_terms_version)
    if accepted_terms not in set((quote.policy_versions or {}).values()):
        raise AppError("TERMS_CHANGED", "Accepted terms do not match the quote.", 409)
    terms = await db.get(PolicyVersion, body.accepted_terms_version)
    if terms is None or terms.status != "PUBLISHED":
        raise AppError("TERMS_CHANGED", "Accepted terms are no longer published.", 409)
    address_snapshot = await _destination_snapshot(db, body=body, quote=quote)

    proof = None
    guest = None
    if guest_session_id is not None:
        if body.verification_proof_id is None:
            raise AppError("OTP_REQUIRED", "Guest checkout requires fresh verification.", 403)
        guest = await db.scalar(
            select(GuestSession).where(GuestSession.id == guest_session_id).with_for_update()
        )
        if guest is None:
            raise AppError(ErrorCode.AUTH_REQUIRED, "Guest session is invalid.", 401)
        customer = await staff.bind_guest_verified_phone(
            db,
            guest_session_id=guest_session_id,
            proof_id=body.verification_proof_id,
            checkout_id=quote.id,
            consume_proof=False,
        )
        proof = await db.get(VerificationProof, body.verification_proof_id)
        contacts = await _active_contacts(db, customer.id)
    else:
        customer = await db.scalar(
            select(Customer)
            .where(Customer.id == customer_id, Customer.registered_user_id == user_id)
            .with_for_update()
        )
        if customer is None or customer.state in {"SUSPENDED", "ANONYMIZED", "DELETION_REQUESTED"}:
            raise AppError(ErrorCode.PERMISSION_DENIED, "Customer checkout is unavailable.", 403)
        contacts = await _active_contacts(db, customer.id)
        phone = contacts.get("PHONE")
        if not phone:
            raise AppError(ErrorCode.SETTINGS_INCOMPLETE, "A verified phone is required.", 409)
        latest = await db.scalar(
            select(Order)
            .where(Order.customer_id == customer.id)
            .order_by(Order.placed_at.desc(), Order.id.desc())
            .limit(1)
        )
        risk_count = await db.scalar(
            select(func.count(RiskEvent.id))
            .join(RiskCase, RiskCase.id == RiskEvent.risk_case_id)
            .where(
                RiskCase.customer_id == customer.id,
                RiskEvent.is_countable.is_(True),
                RiskEvent.occurred_at >= now - timedelta(days=180),
            )
        )
        changed_phone = latest is not None and latest.contact_snapshot.get("phone") != phone
        fresh_required = latest is None or changed_phone or int(risk_count or 0) >= 2
        proof = await _validate_checkout_proof(
            db,
            proof_id=body.verification_proof_id,
            quote_id=quote.id,
            user_id=user_id,
            phone=phone,
            required=fresh_required,
        )

    risk = await _risk_snapshot(db, customer)
    decision = "PENDING_REVIEW" if risk["decision"] == "PENDING_REVIEW" else "CONFIRMED"
    order = Order(
        order_number=await _next_order_number(db),
        customer_id=customer.id,
        contact_snapshot={
            "phone": contacts.get("PHONE"),
            "email": contacts.get("EMAIL"),
        },
        address_snapshot=address_snapshot,
        decision_state=decision,
        fulfillment_projection="UNFULFILLED",
        collection_state="UNPAID",
        reconciliation_state="NOT_DUE",
        currency=quote.currency,
        items_total_minor=quote.items_total_minor,
        delivery_total_minor=quote.delivery_total_minor,
        tax_total_minor=quote.tax_total_minor,
        discount_total_minor=quote.discount_total_minor,
        grand_total_minor=quote.grand_total_minor,
        accepted_quote_id=quote.id,
        placed_at=now,
        confirmed_at=now if decision == "CONFIRMED" else None,
        policy_snapshot={"versions": quote.policy_versions, "terms": terms.terms},
        terms_snapshot={"accepted_version": accepted_terms, "terms": terms.terms},
        delivery_snapshot=quote.delivery_snapshot,
        risk_snapshot=risk,
    )
    db.add(order)
    await db.flush()

    locale = customer.preferred_locale or "ar"
    order_lines_by_cart_line: dict[UUID, OrderLine] = {}
    tax_allocations = largest_remainder(
        quote.tax_total_minor,
        [(item["line_id"], item["line_total_minor"]) for item in quote.line_snapshot["items"]],
    )
    for item in quote.line_snapshot["items"]:
        variant = await db.get(Variant, UUID(item["variant_id"]))
        translation = await db.scalar(
            select(ProductTranslation).where(
                ProductTranslation.product_id == variant.product_id,
                ProductTranslation.locale == locale,
            )
        )
        line = OrderLine(
            order_id=order.id,
            variant_id=variant.id,
            sku_snapshot=variant.sku,
            title_snapshot=translation.title if translation else variant.sku,
            options_snapshot=variant.option_values,
            quantity=item["quantity"],
            unit_price_minor=item["unit_price_minor"],
            discount_allocation_minor=item["discount_minor"],
            tax_minor=tax_allocations[item["line_id"]],
            net_amount_minor=item["line_total_minor"],
            gross_amount_minor=item["line_total_minor"] + tax_allocations[item["line_id"]],
            cost_state="UNKNOWN",
        )
        db.add(line)
        await db.flush()
        order_lines_by_cart_line[UUID(item["line_id"])] = line

    review_deadline = (
        now + timedelta(hours=settings.review_allocation_ttl_hours)
        if decision == "PENDING_REVIEW"
        else None
    )
    await _allocate_checkout_stock(
        db,
        cart=cart,
        quote=quote,
        order_lines=order_lines_by_cart_line,
        review_deadline=review_deadline,
    )

    coupon_id = quote.line_snapshot.get("coupon_id")
    if coupon_id:
        coupon = await db.scalar(
            select(Coupon).where(Coupon.id == UUID(coupon_id)).with_for_update()
        )
        if coupon is None or coupon.state != "ACTIVE":
            raise AppError("COUPON_CHANGED", "The coupon is no longer available.", 409)
        coupon.state = "REDEEMED"
        db.add(
            CouponRedemption(
                coupon_id=coupon.id,
                order_id=order.id,
                discount_allocation={
                    item["line_id"]: item["discount_minor"] for item in quote.line_snapshot["items"]
                },
                state="CONSUMED",
            )
        )

    if user_id is not None:
        reward = await db.scalar(
            select(RewardAccount).where(RewardAccount.customer_id == customer.id).with_for_update()
        )
        if reward is None:
            reward = RewardAccount(customer_id=customer.id)
            db.add(reward)
            await db.flush()
        for line in order_lines_by_cart_line.values():
            db.add(
                RewardEntry(
                    occurred_at=now,
                    reward_account_id=reward.id,
                    order_id=order.id,
                    order_line_id=line.id,
                    entry_type="PENDING_CHECKOUT",
                    qualifying_spend_minor=line.net_amount_minor,
                    state="PENDING",
                    business_key=f"checkout:{order.id}:line:{line.id}",
                )
            )

    if proof is not None:
        proof.consumed_at = now
        proof.consumed_purpose = "CHECKOUT"
        proof.consumed_order_id = order.id
    for consent in body.consents:
        db.add(
            ConsentRecord(
                occurred_at=now,
                subject_type="CUSTOMER",
                subject_id=customer.id,
                session_id=guest_session_id,
                purpose=consent.purpose,
                document_version=consent.document_version,
                action=consent.action,
                evidence_ref=str(order.id),
            )
        )
    cart.state = "CONVERTED"

    access_token = None
    if guest_session_id is not None:
        access_token = generate_token()
        db.add(
            OrderAccessGrant(
                order_id=order.id,
                guest_session_id=guest_session_id,
                token_hash=hash_token(access_token),
                scopes=[
                    "order.read",
                    "order.cancel",
                    "tracking.exchange",
                    "return.create",
                    "return.read",
                    "return.handover",
                    "document.read",
                    "document.download",
                ],
                expires_at=now + timedelta(days=settings.order_access_ttl_days),
            )
        )
    document = Document(
        type="ORDER_CONFIRMATION",
        issued_number=f"CONF-{order.order_number}",
        order_id=order.id,
        template_version="day4-v1",
        snapshot={
            "label": "ORDER CONFIRMATION — NOT PAID",
            "order_number": order.order_number,
            "totals": {
                "items_minor": order.items_total_minor,
                "delivery_minor": order.delivery_total_minor,
                "tax_minor": order.tax_total_minor,
                "discount_minor": order.discount_total_minor,
                "grand_total_minor": order.grand_total_minor,
                "currency": order.currency,
            },
            "policy_versions": quote.policy_versions,
        },
        status="ISSUED",
        issued_at=now,
    )
    db.add(document)
    marketing_consent = await engagement.current_consent(
        db, subject_type="CUSTOMER", subject_id=customer.id, purpose="MARKETING"
    )
    await engagement.create_marketing_event(
        db,
        event_name="Purchase",
        event_id=f"quote:{quote.id}",
        subject_type="CUSTOMER",
        subject_id=customer.id,
        quote_id=quote.id,
        order_id=order.id,
        source="SERVER",
        consent_ref=(str(marketing_consent.id) if marketing_consent
                     and marketing_consent.action == "GRANT" else None),
        payload={"currency": order.currency, "value_minor": order.grand_total_minor},
    )
    db.add_all(
        [
            OrderEvent(
                occurred_at=now,
                order_id=order.id,
                event_type="ORDER_PLACED",
                actor_user_id=user_id,
                payload={"decision_state": decision},
                business_key=f"order:{order.id}:placed",
            ),
            OrderEvent(
                occurred_at=now,
                order_id=order.id,
                event_type="ORDER_CONFIRMED" if decision == "CONFIRMED" else "REVIEW_REQUIRED",
                actor_user_id=user_id,
                payload={"risk": risk},
                business_key=f"order:{order.id}:decision:{decision}",
            ),
        ]
    )
    record_audit_event(
        db,
        actor_type="USER" if user_id else "GUEST",
        actor_user_id=user_id,
        action="checkout.accept",
        object_type="order",
        object_id=order.id,
        after_diff={"decision_state": decision, "quote_id": str(quote.id)},
    )
    enqueue_event(
        db,
        EventEnvelope(
            event_type="order.accepted",
            aggregate_type="order",
            aggregate_id=order.id,
            aggregate_version=order.version,
            payload={"order_id": str(order.id), "decision_state": decision},
        ),
    )
    await db.flush()
    response = {
        "order_id": str(order.id),
        "order_number": order.order_number,
        "decision_state": order.decision_state,
        "fulfillment_state": order.fulfillment_projection,
        "collection_state": order.collection_state,
        "reconciliation_state": order.reconciliation_state,
        "items_total_minor": order.items_total_minor,
        "delivery_total_minor": order.delivery_total_minor,
        "tax_total_minor": order.tax_total_minor,
        "discount_total_minor": order.discount_total_minor,
        "grand_total_minor": order.grand_total_minor,
        "currency": order.currency,
        "document_id": str(document.id),
        "order_access_token": access_token,
        "version": order.version,
    }
    idempotency.complete(
        claim.record,
        response_status=201,
        response=response,
        result_type="ORDER",
        result_id=order.id,
    )
    await db.flush()
    return response


async def order_access_grant(
    db: AsyncSession, *, order_id: UUID, raw_token: str, required_scope: str
) -> OrderAccessGrant:
    grant = await db.scalar(
        select(OrderAccessGrant).where(
            OrderAccessGrant.order_id == order_id,
            OrderAccessGrant.token_hash == hash_token(raw_token),
            OrderAccessGrant.revoked_at.is_(None),
            OrderAccessGrant.expires_at > utcnow(),
        )
    )
    if grant is None or required_scope not in grant.scopes:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Order was not found.", 404)
    return grant


async def create_tracking_access(
    db: AsyncSession,
    *,
    order_id: UUID,
    customer_id: UUID | None,
    access_token: str | None,
) -> TrackingAccess:
    order = await db.get(Order, order_id)
    if order is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Order was not found.", 404)
    grant = None
    if customer_id is not None:
        if order.customer_id != customer_id:
            raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Order was not found.", 404)
    elif access_token:
        grant = await order_access_grant(
            db,
            order_id=order_id,
            raw_token=access_token,
            required_scope="tracking.exchange",
        )
    else:
        raise AppError(ErrorCode.AUTH_REQUIRED, "Order access is required.", 401)
    row = TrackingAccess(
        order_id=order.id,
        source_grant_id=grant.id if grant else None,
        expires_at=utcnow() + timedelta(hours=settings.tracking_access_ttl_hours),
    )
    db.add(row)
    await db.flush()
    return row


async def tracking_payload(db: AsyncSession, access_id: UUID) -> dict:
    access = await db.scalar(
        select(TrackingAccess).where(
            TrackingAccess.id == access_id,
            TrackingAccess.revoked_at.is_(None),
            TrackingAccess.expires_at > utcnow(),
        )
    )
    if access is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Tracking access was not found.", 404)
    order = await db.get(Order, access.order_id)
    shipments = list(
        (await db.scalars(select(Shipment).where(Shipment.order_id == order.id))).all()
    )
    payload_shipments = []
    last_refreshed = None
    from app.models.orders_shipping import ShipmentEvent

    for shipment in shipments:
        events = list(
            (
                await db.scalars(
                    select(ShipmentEvent)
                    .where(ShipmentEvent.shipment_id == shipment.id)
                    .order_by(ShipmentEvent.occurred_at, ShipmentEvent.id)
                )
            ).all()
        )
        if shipment.last_tracking_at and (
            last_refreshed is None or shipment.last_tracking_at > last_refreshed
        ):
            last_refreshed = shipment.last_tracking_at
        payload_shipments.append(
            {
                "shipment_id": str(shipment.id),
                "physical_state": shipment.physical_state,
                "tracking_code": shipment.provider_tracking_id,
                "last_refreshed_at": shipment.last_tracking_at,
                "timeline": [
                    {
                        "status": event.normalized_status or "MAPPING_REVIEW",
                        "occurred_at": event.occurred_at,
                    }
                    for event in events
                ],
                "next_step": (
                    "Contact support" if shipment.physical_state in {"LOST", "DAMAGED"} else None
                ),
            }
        )
    return {
        "order_number": order.order_number,
        "fulfillment_state": order.fulfillment_projection,
        "shipments": payload_shipments,
        "last_refreshed_at": last_refreshed,
    }


async def request_cancellation(
    db: AsyncSession,
    *,
    order_id: UUID,
    expected_version: int,
    requested_lines: list[dict],
    reason: str,
    requester_user_id: UUID | None,
    grant: OrderAccessGrant | None,
    actor_user_id: UUID | None = None,
) -> OrderCancellationRequest:
    order = await db.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if order is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Order was not found.", 404)
    if order.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The order has changed.",
            409,
            current_version=order.version,
        )
    lines = list((await db.scalars(select(OrderLine).where(OrderLine.order_id == order.id))).all())
    previous_requests = list(
        (
            await db.scalars(
                select(OrderCancellationRequest).where(
                    OrderCancellationRequest.order_id == order.id,
                    OrderCancellationRequest.state == "COMPLETED",
                )
            )
        ).all()
    )
    previously_cancelled: dict[UUID, int] = defaultdict(int)
    for previous in previous_requests:
        for item in previous.requested_lines:
            previously_cancelled[UUID(item["order_line_id"])] += int(item["quantity"])
    wanted = requested_lines or [
        {
            "order_line_id": str(line.id),
            "quantity": line.quantity - previously_cancelled.get(line.id, 0),
        }
        for line in lines
        if line.quantity - previously_cancelled.get(line.id, 0) > 0
    ]
    if not wanted:
        raise AppError("ORDER_STATE_CONFLICT", "No cancellable quantity remains.", 409)
    line_by_id = {str(line.id): line for line in lines}
    if any(
        str(item["order_line_id"]) not in line_by_id
        or item["quantity"]
        > line_by_id[str(item["order_line_id"])].quantity
        - previously_cancelled.get(UUID(str(item["order_line_id"])), 0)
        for item in wanted
    ):
        raise AppError(ErrorCode.VALIDATION_ERROR, "Cancellation quantities are invalid.", 422)
    packed = await db.scalar(
        select(func.coalesce(func.sum(PackingItem.quantity), 0))
        .join(PackingRecord, PackingRecord.id == PackingItem.packing_record_id)
        .where(PackingRecord.order_id == order.id, PackingRecord.state == "ACTIVE")
    )
    state = "EXCEPTION" if int(packed or 0) > 0 else "COMPLETED"
    row = OrderCancellationRequest(
        order_id=order.id,
        requester_user_id=requester_user_id,
        access_grant_id=grant.id if grant else None,
        requested_lines=wanted,
        reason=reason,
        state=state,
        requested_at=utcnow(),
        decided_at=utcnow() if state == "COMPLETED" else None,
        actor_user_id=actor_user_id,
    )
    db.add(row)
    order.updated_at = utcnow()
    await db.flush()
    if state == "COMPLETED":
        requested_by_line = {UUID(item["order_line_id"]): item["quantity"] for item in wanted}
        allocations = list(
            (
                await db.scalars(
                    select(OrderAllocation)
                    .where(
                        OrderAllocation.order_line_id.in_(requested_by_line),
                        OrderAllocation.state == "ACTIVE",
                    )
                    .order_by(OrderAllocation.variant_id, OrderAllocation.location_id)
                    .with_for_update()
                )
            ).all()
        )
        remaining = requested_by_line.copy()
        for allocation in allocations:
            cancel_qty = min(remaining[allocation.order_line_id], allocation.quantity)
            if cancel_qty <= 0:
                continue
            balance = await db.scalar(
                select(StockBalance)
                .where(
                    StockBalance.variant_id == allocation.variant_id,
                    StockBalance.location_id == allocation.location_id,
                )
                .with_for_update()
            )
            if balance is None or balance.order_allocated < cancel_qty:
                raise RuntimeError("allocation balance invariant violated")
            balance.order_allocated -= cancel_qty
            if cancel_qty == allocation.quantity:
                allocation.state = "CANCELLED"
            else:
                allocation.quantity -= cancel_qty
            remaining[allocation.order_line_id] -= cancel_qty
        if any(remaining.values()):
            raise AppError(
                "ORDER_STATE_CONFLICT",
                "Requested quantities are no longer cancellable.",
                409,
            )
        full = all(
            previously_cancelled.get(line.id, 0) + requested_by_line.get(line.id, 0)
            == line.quantity
            for line in lines
        )
        if full:
            order.decision_state = "CANCELLED"
            order.cancelled_at = utcnow()
            redemption = await db.scalar(
                select(CouponRedemption)
                .where(
                    CouponRedemption.order_id == order.id,
                    CouponRedemption.state == "CONSUMED",
                )
                .with_for_update()
            )
            if redemption:
                coupon = await db.get(Coupon, redemption.coupon_id, with_for_update=True)
                redemption.state = "RESTORED"
                redemption.restoration_ref = str(row.id)
                coupon.state = "ACTIVE"
            pending_rewards = list(
                (
                    await db.scalars(
                        select(RewardEntry).where(
                            RewardEntry.order_id == order.id,
                            RewardEntry.state == "PENDING",
                        )
                    )
                ).all()
            )
            for reward in pending_rewards:
                reward.state = "CANCELLED"
                db.add(
                    RewardEntry(
                        occurred_at=utcnow(),
                        reward_account_id=reward.reward_account_id,
                        order_id=order.id,
                        order_line_id=reward.order_line_id,
                        entry_type="CHECKOUT_CANCELLED",
                        qualifying_spend_minor=-reward.qualifying_spend_minor,
                        state="APPLIED",
                        business_key=f"cancel:{row.id}:reward:{reward.id}",
                    )
                )
        booked = list(
            (
                await db.scalars(
                    select(Shipment).where(
                        Shipment.order_id == order.id,
                        Shipment.booking_state.in_(["QUEUED", "SUBMITTING", "BOOKED"]),
                    )
                )
            ).all()
        )
        for shipment in booked:
            shipment.booking_state = "CANCEL_REQUESTED"
    event_type = "ORDER_CANCELLATION_EXCEPTION" if state == "EXCEPTION" else "ORDER_CANCELLED"
    db.add(
        OrderEvent(
            occurred_at=utcnow(),
            order_id=order.id,
            event_type=event_type,
            actor_user_id=actor_user_id or requester_user_id,
            payload={"request_id": str(row.id), "lines": wanted},
            business_key=f"order:{order.id}:cancellation:{row.id}",
        )
    )
    record_audit_event(
        db,
        actor_type="USER" if requester_user_id or actor_user_id else "GUEST",
        actor_user_id=actor_user_id or requester_user_id,
        action="order.cancellation.request",
        object_type="order",
        object_id=order.id,
        after_diff={"state": state},
        reason=reason,
    )
    enqueue_event(
        db,
        EventEnvelope(
            event_type="order.cancellation_requested",
            aggregate_type="order",
            aggregate_id=order.id,
            aggregate_version=order.version,
            payload={"request_id": str(row.id), "state": state},
        ),
    )
    await db.flush()
    return row


async def pack_order(
    db: AsyncSession,
    *,
    order_id: UUID,
    expected_version: int,
    location_id: UUID,
    lines: list[dict],
    actor_user_id: UUID,
    evidence_ref: str | None,
) -> PackingRecord:
    order = await db.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if order is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Order was not found.", 404)
    if order.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The order has changed.",
            409,
            current_version=order.version,
        )
    if order.decision_state != "CONFIRMED" or order.cancelled_at is not None:
        raise AppError("ORDER_STATE_CONFLICT", "Only confirmed orders can be packed.", 409)
    order_lines = {
        line.id: line
        for line in (
            await db.scalars(select(OrderLine).where(OrderLine.order_id == order.id))
        ).all()
    }
    packed_rows = (
        await db.execute(
            select(PackingItem.order_line_id, func.sum(PackingItem.quantity))
            .join(PackingRecord, PackingRecord.id == PackingItem.packing_record_id)
            .where(PackingRecord.order_id == order.id, PackingRecord.state == "ACTIVE")
            .group_by(PackingItem.order_line_id)
        )
    ).all()
    packed = {line_id: int(quantity) for line_id, quantity in packed_rows}
    cancellation_rows = list(
        (
            await db.scalars(
                select(OrderCancellationRequest).where(
                    OrderCancellationRequest.order_id == order.id,
                    OrderCancellationRequest.state == "COMPLETED",
                )
            )
        ).all()
    )
    cancelled: dict[UUID, int] = defaultdict(int)
    for cancellation in cancellation_rows:
        for item in cancellation.requested_lines:
            cancelled[UUID(item["order_line_id"])] += int(item["quantity"])
    if len({item["order_line_id"] for item in lines}) != len(lines):
        raise AppError(ErrorCode.VALIDATION_ERROR, "Packing lines must be unique.", 422)
    for item in lines:
        line = order_lines.get(item["order_line_id"])
        remaining_quantity = line.quantity - cancelled.get(line.id, 0) if line else 0
        if line is None or packed.get(line.id, 0) + item["quantity"] > remaining_quantity:
            raise AppError("ORDER_STATE_CONFLICT", "Packing exceeds the remaining quantity.", 409)
        allocated = await db.scalar(
            select(func.coalesce(func.sum(OrderAllocation.quantity), 0)).where(
                OrderAllocation.order_line_id == line.id,
                OrderAllocation.location_id == location_id,
                OrderAllocation.state == "ACTIVE",
            )
        )
        if int(allocated or 0) < packed.get(line.id, 0) + item["quantity"]:
            raise AppError("STOCK_RECHECK_REQUIRED", "Packing stock is not allocated.", 409)
    record = PackingRecord(
        order_id=order.id,
        location_id=location_id,
        actor_user_id=actor_user_id,
        evidence_ref=evidence_ref,
        packed_at=utcnow(),
        state="ACTIVE",
    )
    db.add(record)
    await db.flush()
    for item in lines:
        db.add(
            PackingItem(
                packing_record_id=record.id,
                order_line_id=item["order_line_id"],
                quantity=item["quantity"],
            )
        )
        packed[item["order_line_id"]] = packed.get(item["order_line_id"], 0) + item["quantity"]
    order.fulfillment_projection = (
        "PACKED"
        if all(packed.get(line.id, 0) == line.quantity for line in order_lines.values())
        else "PARTIALLY_PACKED"
    )
    event_lines = [
        {"order_line_id": str(item["order_line_id"]), "quantity": item["quantity"]}
        for item in lines
    ]
    db.add(
        OrderEvent(
            occurred_at=utcnow(),
            order_id=order.id,
            event_type="ORDER_PACKED",
            actor_user_id=actor_user_id,
            payload={"packing_record_id": str(record.id), "lines": event_lines},
            business_key=f"order:{order.id}:packing:{record.id}",
        )
    )
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor_user_id,
        action="order.pack",
        object_type="order",
        object_id=order.id,
        after_diff={"packing_record_id": str(record.id)},
    )
    await db.flush()
    return record


async def transition_order(
    db: AsyncSession,
    *,
    order_id: UUID,
    expected_version: int,
    command: str,
    reason: str,
    actor_user_id: UUID,
) -> Order:
    order = await db.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if order is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Order was not found.", 404)
    if order.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The order has changed.",
            409,
            current_version=order.version,
        )
    if command == "hold":
        if order.decision_state not in {"PLACED", "CONFIRMED"}:
            raise AppError("ORDER_STATE_CONFLICT", "The order cannot be held.", 409)
        order.decision_state = "PENDING_REVIEW"
    elif command in {"confirm", "release"}:
        if order.decision_state not in {"PLACED", "PENDING_REVIEW", "STOCK_RECHECK_REQUIRED"}:
            raise AppError("ORDER_STATE_CONFLICT", "The order cannot be confirmed.", 409)
        allocations = list(
            (
                await db.scalars(
                    select(OrderAllocation)
                    .join(OrderLine, OrderLine.id == OrderAllocation.order_line_id)
                    .where(OrderLine.order_id == order.id, OrderAllocation.state == "ACTIVE")
                    .with_for_update()
                )
            ).all()
        )
        if any(item.deadline is not None and item.deadline <= utcnow() for item in allocations):
            for item in allocations:
                if item.deadline is not None and item.deadline <= utcnow():
                    balance = await db.scalar(
                        select(StockBalance)
                        .where(
                            StockBalance.variant_id == item.variant_id,
                            StockBalance.location_id == item.location_id,
                        )
                        .with_for_update()
                    )
                    balance.order_allocated -= item.quantity
                    item.state = "RELEASED"
            lines = list(
                (
                    await db.scalars(
                        select(OrderLine)
                        .where(OrderLine.order_id == order.id)
                        .order_by(OrderLine.variant_id, OrderLine.id)
                    )
                ).all()
            )
            variant_ids = sorted({line.variant_id for line in lines if line.variant_id}, key=str)
            balances = list(
                (
                    await db.scalars(
                        select(StockBalance)
                        .where(StockBalance.variant_id.in_(variant_ids))
                        .order_by(StockBalance.variant_id, StockBalance.location_id)
                        .with_for_update()
                    )
                ).all()
            )
            active = [item for item in allocations if item.state == "ACTIVE"]
            by_line: dict[UUID, list[OrderAllocation]] = defaultdict(list)
            for item in active:
                by_line[item.order_line_id].append(item)
            stock_missing = False
            for line in lines:
                needed = line.quantity - sum(item.quantity for item in by_line[line.id])
                for balance in balances:
                    if balance.variant_id != line.variant_id or needed <= 0:
                        continue
                    available = (
                        balance.sellable_on_hand - balance.cart_held - balance.order_allocated
                    )
                    take = min(needed, available)
                    if take <= 0:
                        continue
                    existing = next(
                        (
                            item
                            for item in by_line[line.id]
                            if item.location_id == balance.location_id
                        ),
                        None,
                    )
                    balance.order_allocated += take
                    if existing:
                        existing.quantity += take
                        existing.deadline = None
                    else:
                        existing = OrderAllocation(
                            order_line_id=line.id,
                            variant_id=line.variant_id,
                            location_id=balance.location_id,
                            quantity=take,
                            state="ACTIVE",
                            deadline=None,
                        )
                        db.add(existing)
                        by_line[line.id].append(existing)
                    needed -= take
                stock_missing = stock_missing or needed > 0
            order.decision_state = "STOCK_RECHECK_REQUIRED" if stock_missing else "CONFIRMED"
            if not stock_missing:
                order.confirmed_at = utcnow()
        else:
            order.decision_state = "CONFIRMED"
            order.confirmed_at = utcnow()
            for item in allocations:
                item.deadline = None
    else:
        raise ValueError("unknown order transition")
    db.add(
        OrderEvent(
            occurred_at=utcnow(),
            order_id=order.id,
            event_type=f"ORDER_{command.upper()}",
            actor_user_id=actor_user_id,
            payload={"reason": reason, "decision_state": order.decision_state},
            business_key=f"order:{order.id}:{command}:{order.version + 1}",
        )
    )
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor_user_id,
        action=f"order.{command}",
        object_type="order",
        object_id=order.id,
        after_diff={"decision_state": order.decision_state},
        reason=reason,
    )
    await db.flush()
    return order


async def _resize_order_allocations(
    db: AsyncSession,
    *,
    current_lines: dict[UUID, OrderLine],
    target_quantities: dict[UUID, int],
) -> None:
    """Resize active allocations under deterministic stock locks."""
    line_ids = list(current_lines)
    variant_ids = sorted(
        {line.variant_id for line in current_lines.values() if line.variant_id}, key=str
    )
    allocations = list(
        (
            await db.scalars(
                select(OrderAllocation)
                .where(
                    OrderAllocation.order_line_id.in_(line_ids),
                    OrderAllocation.state == "ACTIVE",
                )
                .order_by(OrderAllocation.variant_id, OrderAllocation.location_id)
                .with_for_update()
            )
        ).all()
    )
    balances = list(
        (
            await db.scalars(
                select(StockBalance)
                .where(StockBalance.variant_id.in_(variant_ids))
                .order_by(StockBalance.variant_id, StockBalance.location_id)
                .with_for_update()
            )
        ).all()
    )
    balance_by_key = {(row.variant_id, row.location_id): row for row in balances}
    by_line: dict[UUID, list[OrderAllocation]] = defaultdict(list)
    for allocation in allocations:
        by_line[allocation.order_line_id].append(allocation)

    for line in sorted(current_lines.values(), key=lambda row: str(row.variant_id)):
        line_allocations = by_line[line.id]
        allocated = sum(item.quantity for item in line_allocations)
        if allocated != line.quantity:
            raise AppError(
                "STOCK_RECHECK_REQUIRED",
                "The order allocation must be corrected before amendment.",
                409,
            )
        delta = target_quantities[line.id] - allocated
        if delta < 0:
            to_release = -delta
            for allocation in reversed(line_allocations):
                released = min(to_release, allocation.quantity)
                balance = balance_by_key[(allocation.variant_id, allocation.location_id)]
                balance.order_allocated -= released
                if released == allocation.quantity:
                    allocation.state = "RELEASED"
                else:
                    allocation.quantity -= released
                to_release -= released
                if to_release == 0:
                    break
        elif delta > 0:
            existing_by_location = {
                item.location_id: item for item in line_allocations if item.state == "ACTIVE"
            }
            for balance in balances:
                if balance.variant_id != line.variant_id:
                    continue
                available = balance.sellable_on_hand - balance.cart_held - balance.order_allocated
                take = min(delta, available)
                if take <= 0:
                    continue
                balance.order_allocated += take
                existing = existing_by_location.get(balance.location_id)
                if existing:
                    existing.quantity += take
                else:
                    new_allocation = OrderAllocation(
                        order_line_id=line.id,
                        variant_id=line.variant_id,
                        location_id=balance.location_id,
                        quantity=take,
                        state="ACTIVE",
                    )
                    db.add(new_allocation)
                    existing_by_location[balance.location_id] = new_allocation
                delta -= take
                if delta == 0:
                    break
            if delta:
                raise AppError(
                    ErrorCode.INSUFFICIENT_STOCK,
                    "The amended quantity is not available.",
                    409,
                )


async def amend_order(
    db: AsyncSession,
    *,
    order_id: UUID,
    body: AmendmentRequest,
    actor_user_id: UUID,
) -> Order:
    order = await db.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if order is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Order was not found.", 404)
    if order.version != body.expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The order has changed.",
            409,
            current_version=order.version,
        )
    packed = await db.scalar(
        select(func.coalesce(func.sum(PackingItem.quantity), 0))
        .join(PackingRecord, PackingRecord.id == PackingItem.packing_record_id)
        .where(PackingRecord.order_id == order.id, PackingRecord.state == "ACTIVE")
    )
    if int(packed or 0) > 0 or order.decision_state == "CANCELLED":
        raise AppError("ORDER_STATE_CONFLICT", "Packed or cancelled orders cannot be amended.", 409)
    cancellation_count = await db.scalar(
        select(func.count(OrderCancellationRequest.id)).where(
            OrderCancellationRequest.order_id == order.id,
            OrderCancellationRequest.state.in_(["COMPLETED", "EXCEPTION"]),
        )
    )
    if int(cancellation_count or 0):
        raise AppError(
            "ORDER_STATE_CONFLICT",
            "An order with cancellation activity cannot be amended.",
            409,
        )
    current_lines = {
        line.id: line
        for line in (
            await db.scalars(select(OrderLine).where(OrderLine.order_id == order.id))
        ).all()
    }
    if set(current_lines) != {item.order_line_id for item in body.lines}:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Every current order line must be included in the amendment.",
            422,
        )
    await _resize_order_allocations(
        db,
        current_lines=current_lines,
        target_quantities={item.order_line_id: item.quantity for item in body.lines},
    )
    before = {
        "lines": {str(line.id): line.quantity for line in current_lines.values()},
        "grand_total_minor": order.grand_total_minor,
        "address": order.address_snapshot,
    }
    new_items_total = 0
    new_discount = 0
    line_weights = []
    now = utcnow()
    for change in sorted(
        body.lines, key=lambda item: str(current_lines[item.order_line_id].variant_id)
    ):
        line = current_lines[change.order_line_id]
        price = await db.scalar(
            select(PriceVersion).where(
                PriceVersion.variant_id == line.variant_id,
                PriceVersion.valid_from <= now,
                or_(PriceVersion.valid_to.is_(None), PriceVersion.valid_to > now),
            )
        )
        variant = await db.get(Variant, line.variant_id)
        if price is None or variant is None or variant.status != "ACTIVE":
            raise AppError("QUOTE_CHANGED", "An amended line is no longer saleable.", 409)
        old_gross = line.unit_price_minor * line.quantity
        old_discount = line.discount_allocation_minor
        new_gross = price.customer_amount_minor * change.quantity
        proportional_discount = old_discount * new_gross // old_gross if old_gross else 0
        line.quantity = change.quantity
        line.unit_price_minor = price.customer_amount_minor
        line.discount_allocation_minor = proportional_discount
        line.net_amount_minor = new_gross - proportional_discount
        new_items_total += new_gross
        new_discount += proportional_discount
        line_weights.append((str(line.id), line.net_amount_minor))
    accepted_quote = await db.get(CheckoutQuote, order.accepted_quote_id)
    tax_config_id = (accepted_quote.configuration_versions or {}).get("tax")
    tax_config = await db.get(ConfigurationVersion, UUID(tax_config_id)) if tax_config_id else None
    tax_rate = Decimal(str((tax_config.payload if tax_config else {}).get("rate", "0")))
    new_tax = int(
        (Decimal(new_items_total - new_discount) * tax_rate).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )
    )
    tax_parts = largest_remainder(new_tax, line_weights)
    for line in current_lines.values():
        line.tax_minor = tax_parts[str(line.id)]
        line.gross_amount_minor = line.net_amount_minor + line.tax_minor
    new_total = new_items_total - new_discount + new_tax + order.delivery_total_minor
    if new_total > order.grand_total_minor and not body.customer_acceptance_evidence:
        raise AppError(
            "CUSTOMER_ACCEPTANCE_REQUIRED",
            "An increased customer obligation requires acceptance evidence.",
            409,
        )
    if body.address is not None:
        if str(body.address.commune_id) != str(order.address_snapshot.get("commune_id")):
            raise AppError(
                "NEW_QUOTE_REQUIRED",
                "Changing delivery geography requires a new customer quote.",
                409,
            )
        order.address_snapshot = {
            **order.address_snapshot,
            **body.address.model_dump(mode="json"),
        }
    order.items_total_minor = new_items_total
    order.discount_total_minor = new_discount
    order.tax_total_minor = new_tax
    order.grand_total_minor = new_total
    amendment = OrderAmendment(
        occurred_at=now,
        order_id=order.id,
        previous_version=order.version,
        new_version=order.version + 1,
        changes={
            "before": before,
            "after": {
                "lines": {str(line.id): line.quantity for line in current_lines.values()},
                "grand_total_minor": new_total,
                "address": order.address_snapshot,
            },
        },
        customer_acceptance_evidence=body.customer_acceptance_evidence,
        actor_user_id=actor_user_id,
        reason=body.reason,
    )
    db.add(amendment)
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor_user_id,
        action="order.amend",
        object_type="order",
        object_id=order.id,
        after_diff={"amendment_id": str(amendment.id), "grand_total_minor": new_total},
        reason=body.reason,
    )
    await db.flush()
    return order
