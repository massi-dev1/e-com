"""Authentication and account lifecycle routes."""

from uuid import UUID, uuid4

from fastapi import APIRouter, Request, Response, status
from sqlalchemy import select

from app.common import utcnow
from app.config import settings
from app.dependencies import db_dependency, get_current_user, user_dependency
from app.errors import AppError, ErrorCode
from app.integrations.messaging import message_sender
from app.models.catalog_inventory import Cart, CheckoutQuote
from app.models.identity import Customer, GuestSession
from app.schemas.auth import (
    LoginRequest,
    MessageResponse,
    MFAChallengeResponse,
    MFAVerifyRequest,
    OTPChallengeResponse,
    OTPProofResponse,
    OTPRequest,
    OTPVerifyRequest,
    PasswordResetComplete,
    PasswordResetRequest,
    RegisterRequest,
    UserResponse,
)
from app.security import (
    generate_csrf_token,
    hash_token,
    protected_context_hash,
    session_cookie_options,
)
from app.services import identity

router = APIRouter(prefix="/auth", tags=["authentication"])


def _verification_session(request: Request, response: Response) -> UUID:
    raw = request.cookies.get(settings.verification_session_cookie_name)
    try:
        session_id = UUID(raw) if raw else uuid4()
    except ValueError:
        session_id = uuid4()
    response.set_cookie(
        settings.verification_session_cookie_name,
        str(session_id),
        max_age=3600,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/api/v1/auth",
    )
    return session_id


def _request_ip_hash(request: Request) -> str | None:
    if request.client is None:
        return None
    return protected_context_hash(
        settings.session_secret.get_secret_value(),
        "otp-ip",
        request.client.host,
    )


def _set_authenticated_cookies(response: Response, token: str) -> None:
    response.set_cookie(
        settings.session_cookie_name,
        token,
        max_age=settings.session_ttl_hours * 3600,
        **session_cookie_options(secure=settings.cookie_secure),
    )
    csrf_token = generate_csrf_token()
    response.set_cookie(
        settings.csrf_cookie_name,
        csrf_token,
        max_age=settings.session_ttl_hours * 3600,
        httponly=False,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )
    response.headers["X-CSRF-Token"] = csrf_token


def _development_message_code(challenge_id: UUID) -> str | None:
    """Expose manual/test delivery only in a local development environment."""
    if settings.environment != "development" or settings.messaging_mode not in {
        "manual",
        "test",
    }:
        return None
    return next(
        (
            message.secret
            for message in reversed(message_sender.messages)
            if message.challenge_id == challenge_id
        ),
        None,
    )


def _user_response(user, customer: Customer | None) -> UserResponse:
    return UserResponse(
        id=user.id,
        email=user.email,
        account_type=user.account_type,
        customer_id=customer.id if customer else None,
        preferred_locale=customer.preferred_locale if customer else None,
    )


@router.post(
    "/otp/request",
    response_model=OTPChallengeResponse,
    response_model_exclude_none=True,
    status_code=status.HTTP_201_CREATED,
)
async def request_otp(
    body: OTPRequest,
    request: Request,
    response: Response,
    db: db_dependency,
) -> OTPChallengeResponse:
    verification_session_id = _verification_session(request, response)
    current_user = None
    session_token = request.cookies.get(settings.session_cookie_name)
    if session_token:
        current_user = await get_current_user(request, db, session_token)
    bound_subject_type = "USER" if current_user else None
    bound_subject_id = current_user.id if current_user else None
    if body.purpose == "CHECKOUT":
        if body.checkout_id is None or body.channel != "SMS":
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Checkout verification requires a checkout ID and SMS.",
                422,
            )
        quote = await db.get(CheckoutQuote, body.checkout_id)
        cart = await db.get(Cart, quote.cart_id) if quote else None
        if (
            quote is None
            or cart is None
            or quote.expires_at <= utcnow()
            or cart.state != "ACTIVE"
            or quote.cart_version != cart.version
        ):
            raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Checkout was not found.", 404)
        owned = False
        if current_user is not None:
            customer_id = await db.scalar(
                select(Customer.id).where(Customer.registered_user_id == current_user.id)
            )
            owned = customer_id is not None and cart.customer_id == customer_id
        else:
            guest_token = request.cookies.get(settings.guest_session_cookie_name)
            guest = await db.scalar(
                select(GuestSession).where(
                    GuestSession.token_hash == hash_token(guest_token or ""),
                    GuestSession.revoked_at.is_(None),
                    GuestSession.expires_at > utcnow(),
                )
            )
            owned = guest is not None and cart.guest_session_id == guest.id
            if owned:
                bound_subject_type = "GUEST_SESSION"
                bound_subject_id = guest.id
        if not owned:
            raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Checkout was not found.", 404)
    elif body.checkout_id is not None:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "checkout_id is only valid for checkout verification.",
            422,
        )
    challenge = await identity.request_otp(
        db,
        purpose=body.purpose,
        channel=body.channel,
        destination=body.destination,
        sender=message_sender,
        bound_session_id=verification_session_id,
        bound_subject_type=bound_subject_type,
        bound_subject_id=bound_subject_id,
        bound_checkout_id=body.checkout_id,
        request_ip_hash=_request_ip_hash(request),
    )
    return OTPChallengeResponse(
        challenge_id=challenge.id,
        expires_at=challenge.expires_at,
        development_code=_development_message_code(challenge.id),
    )


@router.post("/otp/verify", response_model=OTPProofResponse)
async def verify_otp(
    body: OTPVerifyRequest,
    request: Request,
    db: db_dependency,
) -> OTPProofResponse:
    raw_session_id = request.cookies.get(settings.verification_session_cookie_name)
    try:
        verification_session_id = UUID(raw_session_id) if raw_session_id else None
    except ValueError:
        verification_session_id = None
    proof = await identity.verify_otp(
        db,
        challenge_id=body.challenge_id,
        code=body.code,
        bound_session_id=verification_session_id,
    )
    return OTPProofResponse(
        proof_id=proof.id,
        purpose=proof.purpose,
        expires_at=proof.expires_at,
    )


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
)
async def register(
    body: RegisterRequest,
    request: Request,
    db: db_dependency,
) -> UserResponse:
    raw_session_id = request.cookies.get(settings.verification_session_cookie_name)
    try:
        verification_session_id = UUID(raw_session_id) if raw_session_id else None
    except ValueError:
        verification_session_id = None
    if verification_session_id is None:
        raise AppError(ErrorCode.OTP_INVALID, "Verification proof is invalid.", 400)
    user, customer = await identity.register_customer(
        db,
        body,
        bound_session_id=verification_session_id,
    )
    return _user_response(user, customer)


@router.post(
    "/login",
    response_model=UserResponse | MFAChallengeResponse,
    response_model_exclude_none=True,
)
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    db: db_dependency,
) -> UserResponse | MFAChallengeResponse:
    try:
        user, customer, token = await identity.login(
            db,
            email=str(body.email),
            password=body.password,
        )
    except AppError as exc:
        if exc.code != ErrorCode.MFA_REQUIRED:
            raise
        verification_session_id = _verification_session(request, response)
        challenge = await identity.request_staff_login_mfa(
            db,
            email=str(body.email),
            password=body.password,
            sender=message_sender,
            bound_session_id=verification_session_id,
            request_ip_hash=_request_ip_hash(request),
        )
        return MFAChallengeResponse(
            challenge_id=challenge.id,
            expires_at=challenge.expires_at,
            development_code=_development_message_code(challenge.id),
        )
    _set_authenticated_cookies(response, token)
    return _user_response(user, customer)


@router.post("/mfa/verify", response_model=UserResponse)
async def verify_mfa(
    body: MFAVerifyRequest,
    request: Request,
    response: Response,
    db: db_dependency,
) -> UserResponse:
    raw_session_id = request.cookies.get(settings.verification_session_cookie_name)
    try:
        verification_session_id = UUID(raw_session_id) if raw_session_id else None
    except ValueError:
        verification_session_id = None
    if verification_session_id is None:
        raise AppError(ErrorCode.OTP_INVALID, "The verification code is invalid.", 400)
    user, token = await identity.complete_staff_login_mfa(
        db,
        challenge_id=body.challenge_id,
        code=body.code,
        bound_session_id=verification_session_id,
    )
    _set_authenticated_cookies(response, token)
    return _user_response(user, None)

@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    request: Request,
    response: Response,
    db: db_dependency,
    user: user_dependency,
) -> None:
    del user
    await identity.logout(
        db,
        request.cookies.get(settings.session_cookie_name),
    )
    response.delete_cookie(
        settings.session_cookie_name,
        path="/",
        secure=settings.cookie_secure,
        httponly=True,
        samesite="lax",
    )
    response.delete_cookie(
        settings.csrf_cookie_name,
        path="/",
        secure=settings.cookie_secure,
        samesite="lax",
    )

@router.post(
    "/password-reset/request",
    response_model=MessageResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def password_reset_request(
    body: PasswordResetRequest,
    db: db_dependency,
) -> MessageResponse:
    await identity.request_password_reset(
        db,
        email=str(body.email),
        sender=message_sender,
    )
    return MessageResponse(
        message="If the account exists, reset instructions were sent."
    )


@router.post(
    "/password-reset/complete",
    response_model=MessageResponse,
)
async def password_reset_complete(
    body: PasswordResetComplete,
    db: db_dependency,
) -> MessageResponse:
    await identity.complete_password_reset(
        db,
        challenge_id=body.challenge_id,
        token=body.token,
        new_password=body.new_password,
    )
    return MessageResponse(message="Password reset completed.")
