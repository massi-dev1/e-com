"""Customer/guest cart and immutable checkout quote routes."""

from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from fastapi import APIRouter, Request, status
from sqlalchemy import select

from app.common import utcnow
from app.config import settings
from app.dependencies import db_dependency, get_current_user
from app.errors import AppError, ErrorCode
from app.models.catalog_inventory import Cart
from app.models.identity import Customer, GuestSession
from app.schemas.cart_checkout import (
    CartCreate,
    CartLineDelete,
    CartLineWrite,
    CartMergeRequest,
    CartMergeResponse,
    CartResponse,
    QuoteRequest,
    QuoteResponse,
)
from app.security import hash_token
from app.services import checkout

router = APIRouter(tags=["cart and checkout"])


@dataclass(frozen=True)
class CartOwner:
    customer_id: UUID | None = None
    guest_session_id: UUID | None = None


async def _cart_owner(request: Request, db) -> CartOwner:
    customer_id = None
    session_token = request.cookies.get(settings.session_cookie_name)
    if session_token:
        user = await get_current_user(request, db, session_token)
        customer = await db.scalar(
            select(Customer).where(
                Customer.registered_user_id == user.id,
                Customer.state.not_in(["ANONYMIZED", "DELETION_REQUESTED"]),
            )
        )
        if customer is None:
            raise AppError(ErrorCode.PERMISSION_DENIED, "Customer access is required.", 403)
        customer_id = customer.id
    guest_id = None
    guest_token = request.cookies.get(settings.guest_session_cookie_name)
    if guest_token:
        guest = await db.scalar(
            select(GuestSession).where(GuestSession.token_hash == hash_token(guest_token))
        )
        now = utcnow()
        if guest and guest.revoked_at is None and guest.expires_at > now:
            guest_id = guest.id
    if customer_id is None and guest_id is None:
        raise AppError(ErrorCode.AUTH_REQUIRED, "A customer or guest session is required.", 401)
    return CartOwner(customer_id=customer_id, guest_session_id=guest_id)


async def _owner_for_cart(db, cart_id: UUID, identity: CartOwner) -> CartOwner:
    cart = await db.get(Cart, cart_id)
    if cart is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Cart was not found.", 404)
    if identity.customer_id is not None and cart.customer_id == identity.customer_id:
        return CartOwner(customer_id=identity.customer_id)
    if identity.guest_session_id is not None and cart.guest_session_id == identity.guest_session_id:
        return CartOwner(guest_session_id=identity.guest_session_id)
    raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Cart was not found.", 404)


def _quote_payload(quote) -> dict:
    return {
        "id": quote.id,
        "cart_id": quote.cart_id,
        "cart_version": quote.cart_version,
        "lines": quote.line_snapshot.get("items", []),
        "items_total_minor": quote.items_total_minor,
        "delivery_total_minor": quote.delivery_total_minor,
        "courier_estimate_minor": quote.courier_estimate_minor,
        "tax_total_minor": quote.tax_total_minor,
        "discount_total_minor": quote.discount_total_minor,
        "grand_total_minor": quote.grand_total_minor,
        "currency": quote.currency,
        "delivery": quote.delivery_snapshot,
        "rate_versions": quote.rate_versions,
        "policy_versions": quote.policy_versions,
        "configuration_versions": quote.configuration_versions,
        "expires_at": quote.expires_at,
        "quote_hash": quote.quote_hash,
        "signature": quote.signature,
    }


@router.post("/carts", response_model=CartResponse, status_code=status.HTTP_201_CREATED)
async def create_cart(request: Request, db: db_dependency, body: CartCreate | None = None) -> dict:
    del body
    owner = await _cart_owner(request, db)
    cart = Cart(
        customer_id=owner.customer_id,
        guest_session_id=(None if owner.customer_id is not None else owner.guest_session_id),
        state="ACTIVE",
        expires_at=utcnow() + timedelta(hours=settings.guest_session_ttl_hours),
    )
    db.add(cart)
    await db.commit()
    return await checkout.cart_payload(db, cart)


@router.get("/carts/{cart_id}", response_model=CartResponse)
async def get_cart(cart_id: UUID, request: Request, db: db_dependency) -> dict:
    owner = await _cart_owner(request, db)
    owner = await _owner_for_cart(db, cart_id, owner)
    cart = await checkout.owned_cart(
        db,
        cart_id=cart_id,
        customer_id=owner.customer_id,
        guest_session_id=owner.guest_session_id,
    )
    return await checkout.cart_payload(db, cart)


@router.put("/carts/{cart_id}/lines/{variant_id}", response_model=CartResponse)
async def put_cart_line(
    cart_id: UUID,
    variant_id: UUID,
    body: CartLineWrite,
    request: Request,
    db: db_dependency,
) -> dict:
    owner = await _cart_owner(request, db)
    owner = await _owner_for_cart(db, cart_id, owner)
    cart = await checkout.set_cart_line(
        db,
        cart_id=cart_id,
        variant_id=variant_id,
        quantity=body.quantity,
        expected_version=body.expected_version,
        customer_id=owner.customer_id,
        guest_session_id=owner.guest_session_id,
    )
    await db.commit()
    return await checkout.cart_payload(db, cart)


@router.delete("/carts/{cart_id}/lines/{variant_id}", response_model=CartResponse)
async def remove_cart_line(
    cart_id: UUID,
    variant_id: UUID,
    body: CartLineDelete,
    request: Request,
    db: db_dependency,
) -> dict:
    owner = await _cart_owner(request, db)
    owner = await _owner_for_cart(db, cart_id, owner)
    cart = await checkout.delete_cart_line(
        db,
        cart_id=cart_id,
        variant_id=variant_id,
        expected_version=body.expected_version,
        customer_id=owner.customer_id,
        guest_session_id=owner.guest_session_id,
    )
    await db.commit()
    return await checkout.cart_payload(db, cart)


@router.post("/carts/{cart_id}/merge", response_model=CartMergeResponse)
async def merge_cart(
    cart_id: UUID,
    body: CartMergeRequest,
    request: Request,
    db: db_dependency,
) -> dict:
    owner = await _cart_owner(request, db)
    target_owner = await _owner_for_cart(db, cart_id, owner)
    source_owner = await _owner_for_cart(db, body.source_cart_id, owner)
    cart, conflicts = await checkout.merge_carts(
        db,
        target_cart_id=cart_id,
        source_cart_id=body.source_cart_id,
        expected_version=body.expected_version,
        source_expected_version=body.source_expected_version,
        target_customer_id=target_owner.customer_id,
        target_guest_session_id=target_owner.guest_session_id,
        source_customer_id=source_owner.customer_id,
        source_guest_session_id=source_owner.guest_session_id,
    )
    await db.commit()
    return {"cart": await checkout.cart_payload(db, cart), "conflicts": conflicts}


@router.post("/carts/{cart_id}/quote", response_model=QuoteResponse)
async def quote_cart(
    cart_id: UUID,
    body: QuoteRequest,
    request: Request,
    db: db_dependency,
) -> dict:
    owner = await _cart_owner(request, db)
    owner = await _owner_for_cart(db, cart_id, owner)
    quote = await checkout.create_quote(
        db,
        cart_id=cart_id,
        expected_version=body.expected_version,
        destination_commune_id=body.destination_commune_id,
        delivery_method=body.delivery_method,
        coupon_id=body.coupon_id,
        cod=body.cod,
        customer_id=owner.customer_id,
        guest_session_id=owner.guest_session_id,
    )
    await db.commit()
    return _quote_payload(quote)
