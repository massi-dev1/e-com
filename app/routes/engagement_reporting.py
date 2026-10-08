"""Day 6 engagement, documents, reporting, exports, and integration operations."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from sqlalchemy import select

from app.common import utcnow
from app.config import settings
from app.dependencies import db_dependency, get_current_user, require
from app.errors import AppError, ErrorCode
from app.events import record_audit_event
from app.models.engagement import (
    Document,
    InAppNotification,
    ProductSuggestion,
    PushSubscription,
)
from app.models.finance import AdSpend
from app.models.governance import ExportJob, HandlerExecution, JobRun
from app.models.identity import Customer, GuestSession, Role, RolePermission, User, UserRole
from app.models.identity import Permission as PermissionModel
from app.permissions import Permission
from app.schemas.engagement import (
    AdSpendCreate,
    AnnouncementCreate,
    BrowserMarketingEventCreate,
    ConsentCommand,
    ConsentResponse,
    CostAllocationCreate,
    DocumentResponse,
    DownloadLinkResponse,
    ExportCreate,
    JobResponse,
    NotificationResponse,
    PushSubscriptionCreate,
    PushSubscriptionResponse,
    ReportEnvelope,
    SuggestionCreate,
    SuggestionModerate,
    SuggestionResponse,
)
from app.security import hash_token
from app.services import documents, engagement, finance, idempotency, reporting

router = APIRouter(tags=["engagement and reporting"])

SuggestionManager = Annotated[User, Depends(require(Permission.SUGGESTIONS_MANAGE))]
NotificationSender = Annotated[User, Depends(require(Permission.NOTIFICATIONS_SEND))]
MarketingReader = Annotated[User, Depends(require(Permission.MARKETING_READ))]
MarketingManager = Annotated[User, Depends(require(Permission.MARKETING_CONFIGURE))]
FinanceReader = Annotated[User, Depends(require(Permission.FINANCE_READ))]
CostWriter = Annotated[User, Depends(require(Permission.COSTS_WRITE))]
FinanceExporter = Annotated[User, Depends(require(Permission.FINANCE_EXPORT))]
IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=255)]


async def _identity(
    request: Request, db
) -> tuple[Customer | None, User | None, GuestSession | None]:
    token = request.cookies.get(settings.session_cookie_name)
    if token:
        user = await get_current_user(request, db, token)
        customer = await db.scalar(
            select(Customer).where(
                Customer.registered_user_id == user.id,
                Customer.state.not_in(["ANONYMIZED", "DELETION_REQUESTED"]),
            )
        )
        return customer, user, None
    guest_token = request.cookies.get(settings.guest_session_cookie_name)
    if guest_token:
        guest = await db.scalar(
            select(GuestSession).where(
                GuestSession.token_hash == hash_token(guest_token),
                GuestSession.revoked_at.is_(None),
                GuestSession.expires_at > utcnow(),
            )
        )
        if guest is not None:
            return None, None, guest
    raise AppError(ErrorCode.AUTH_REQUIRED, "Customer or guest access is required.", 401)


async def _customer(request: Request, db) -> tuple[Customer, User]:
    customer, user, _ = await _identity(request, db)
    if customer is None or user is None:
        raise AppError(ErrorCode.PERMISSION_DENIED, "Registered customer access is required.", 403)
    return customer, user


def _suggestion(row: ProductSuggestion) -> dict:
    return {
        "id": row.id,
        "subject": row.subject,
        "media_refs": row.media_refs or [],
        "status": row.status,
        "response": row.response,
        "linked_product_id": row.linked_product_id,
        "version": row.version,
        "created_at": row.created_at,
    }


async def _has_permission(db, user: User, permission: Permission) -> bool:
    return bool(
        await db.scalar(
            select(PermissionModel.id)
            .join(RolePermission, RolePermission.permission_id == PermissionModel.id)
            .join(Role, Role.id == RolePermission.role_id)
            .join(UserRole, UserRole.role_id == Role.id)
            .where(
                UserRole.user_id == user.id,
                UserRole.revoked_at.is_(None),
                Role.state == "ACTIVE",
                PermissionModel.key == permission.value,
            )
            .limit(1)
        )
    )


@router.put("/me/wishlist/{product_id}")
async def like_product(product_id: UUID, request: Request, db: db_dependency) -> dict:
    customer, _ = await _customer(request, db)
    row = await engagement.set_wishlist(
        db, customer_id=customer.id, product_id=product_id, active=True
    )
    await db.commit()
    return {"id": row.id, "product_id": row.product_id, "state": row.state, "version": row.version}


@router.delete("/me/wishlist/{product_id}")
async def unlike_product(product_id: UUID, request: Request, db: db_dependency) -> dict:
    customer, _ = await _customer(request, db)
    row = await engagement.set_wishlist(
        db, customer_id=customer.id, product_id=product_id, active=False
    )
    await db.commit()
    return {"id": row.id, "product_id": row.product_id, "state": row.state, "version": row.version}


@router.put("/me/restock-subscriptions/{variant_id}")
async def subscribe_restock(variant_id: UUID, request: Request, db: db_dependency) -> dict:
    customer, _ = await _customer(request, db)
    row = await engagement.set_restock_subscription(
        db, customer_id=customer.id, variant_id=variant_id, active=True
    )
    await db.commit()
    return {"id": row.id, "variant_id": row.variant_id, "state": row.state, "version": row.version}


@router.delete("/me/restock-subscriptions/{variant_id}")
async def unsubscribe_restock(variant_id: UUID, request: Request, db: db_dependency) -> dict:
    customer, _ = await _customer(request, db)
    row = await engagement.set_restock_subscription(
        db, customer_id=customer.id, variant_id=variant_id, active=False
    )
    await db.commit()
    return {"id": row.id, "variant_id": row.variant_id, "state": row.state, "version": row.version}


@router.post("/suggestions", response_model=SuggestionResponse, status_code=201)
async def submit_suggestion(body: SuggestionCreate, request: Request, db: db_dependency) -> dict:
    customer, _, guest = await _identity(request, db)
    row = await engagement.create_suggestion(
        db,
        subject=body.subject,
        media_refs=body.media_refs,
        customer_id=customer.id if customer else None,
        guest_session_id=guest.id if guest else None,
    )
    await db.commit()
    return _suggestion(row)


@router.get("/me/suggestions")
async def my_suggestions(request: Request, db: db_dependency) -> dict:
    customer, _, guest = await _identity(request, db)
    condition = (
        ProductSuggestion.customer_id == customer.id
        if customer
        else ProductSuggestion.session_id == guest.id
    )
    rows = list(
        (
            await db.scalars(
                select(ProductSuggestion)
                .where(condition)
                .order_by(ProductSuggestion.created_at.desc())
            )
        ).all()
    )
    return {"items": [_suggestion(row) for row in rows]}


@router.post("/consents", response_model=ConsentResponse, status_code=201)
async def consent(body: ConsentCommand, request: Request, db: db_dependency) -> dict:
    customer, _, guest = await _identity(request, db)
    subject_type = "CUSTOMER" if customer else "GUEST_SESSION"
    subject_id = customer.id if customer else guest.id
    row = await engagement.record_consent(
        db,
        subject_type=subject_type,
        subject_id=subject_id,
        session_id=guest.id if guest else None,
        purpose=body.purpose,
        action=body.action,
        document_version=body.document_version,
        evidence_ref=str(request.state.request_id),
    )
    await db.commit()
    return {
        "id": row.id,
        "purpose": row.purpose,
        "action": row.action,
        "document_version": row.document_version,
        "evidence_ref": row.evidence_ref,
        "occurred_at": row.occurred_at,
        "current": row.action == "GRANT",
    }


@router.get("/me/consents")
async def my_consents(request: Request, db: db_dependency) -> dict:
    customer, _, guest = await _identity(request, db)
    subject_type = "CUSTOMER" if customer else "GUEST_SESSION"
    subject_id = customer.id if customer else guest.id
    items = []
    for purpose in ("TERMS", "PRIVACY", "MARKETING", "ANALYTICS"):
        row = await engagement.current_consent(
            db, subject_type=subject_type, subject_id=subject_id, purpose=purpose
        )
        if row:
            items.append(
                {
                    "id": row.id,
                    "purpose": row.purpose,
                    "action": row.action,
                    "document_version": row.document_version,
                    "evidence_ref": row.evidence_ref,
                    "occurred_at": row.occurred_at,
                    "current": row.action == "GRANT",
                }
            )
    return {"items": items}


@router.get("/me/notifications")
async def my_notifications(request: Request, db: db_dependency) -> dict:
    customer, _ = await _customer(request, db)
    rows = list(
        (
            await db.scalars(
                select(InAppNotification)
                .where(
                    InAppNotification.customer_id == customer.id,
                    (
                        InAppNotification.expires_at.is_(None)
                        | (InAppNotification.expires_at > utcnow())
                    ),
                )
                .order_by(InAppNotification.created_at.desc())
            )
        ).all()
    )
    return {
        "items": [
            {
                "id": row.id,
                "payload": row.payload,
                "reference_url": row.reference_url,
                "read_at": row.read_at,
                "created_at": row.created_at,
                "version": row.version,
            }
            for row in rows
        ]
    }


@router.post("/me/notifications/{notification_id}/read", response_model=NotificationResponse)
async def read_notification(notification_id: UUID, request: Request, db: db_dependency) -> dict:
    customer, _ = await _customer(request, db)
    row = await db.scalar(
        select(InAppNotification)
        .where(
            InAppNotification.id == notification_id,
            InAppNotification.customer_id == customer.id,
        )
        .with_for_update()
    )
    if row is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Notification was not found.", 404)
    row.read_at = row.read_at or utcnow()
    await db.commit()
    return {
        "id": row.id,
        "payload": row.payload,
        "reference_url": row.reference_url,
        "read_at": row.read_at,
        "created_at": row.created_at,
        "version": row.version,
    }


@router.post("/me/push-subscriptions", response_model=PushSubscriptionResponse, status_code=201)
async def add_push(body: PushSubscriptionCreate, request: Request, db: db_dependency) -> dict:
    customer, _ = await _customer(request, db)
    row = await engagement.register_push_subscription(
        db,
        customer_id=customer.id,
        endpoint=str(body.endpoint),
        keys={"p256dh": body.p256dh, "auth": body.auth},
    )
    await db.commit()
    return {"id": row.id, "state": row.state, "version": row.version}


@router.delete("/me/push-subscriptions/{subscription_id}", response_model=PushSubscriptionResponse)
async def revoke_push(subscription_id: UUID, request: Request, db: db_dependency) -> dict:
    customer, _ = await _customer(request, db)
    row = await db.scalar(
        select(PushSubscription)
        .where(
            PushSubscription.id == subscription_id,
            PushSubscription.customer_id == customer.id,
        )
        .with_for_update()
    )
    if row is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Push subscription was not found.", 404)
    row.state = "REVOKED"
    row.revoked_at = utcnow()
    await db.commit()
    return {"id": row.id, "state": row.state, "version": row.version}


@router.post("/marketing/browser-events", status_code=202)
async def browser_event(
    body: BrowserMarketingEventCreate, request: Request, db: db_dependency
) -> dict:
    customer, _, guest = await _identity(request, db)
    subject_type = "CUSTOMER" if customer else "GUEST_SESSION"
    subject_id = customer.id if customer else guest.id
    if body.event_name == "Purchase" and (
        body.quote_id is None or body.event_id != f"quote:{body.quote_id}"
    ):
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Purchase must use the server-issued quote event identity.",
            422,
        )
    consent_ref = (
        body.consent_evidence_ref
        if await engagement.has_consent(
            db, subject_type=subject_type, subject_id=subject_id, purpose="MARKETING"
        )
        else None
    )
    row = await engagement.create_marketing_event(
        db,
        event_name=body.event_name,
        event_id=body.event_id,
        subject_type=subject_type,
        subject_id=subject_id,
        quote_id=body.quote_id,
        order_id=None,
        source="BROWSER",
        consent_ref=consent_ref,
        payload=body.properties,
    )
    await db.commit()
    return {"id": row.id, "event_id": row.event_id, "state": row.state}


@router.get("/admin/suggestions")
async def list_suggestions(db: db_dependency, actor: SuggestionManager) -> dict:
    del actor
    rows = list(
        (
            await db.scalars(
                select(ProductSuggestion).order_by(ProductSuggestion.created_at.desc())
            )
        ).all()
    )
    return {"items": [_suggestion(row) for row in rows]}


@router.get("/admin/suggestions/{suggestion_id}", response_model=SuggestionResponse)
async def get_suggestion(suggestion_id: UUID, db: db_dependency, actor: SuggestionManager) -> dict:
    del actor
    row = await db.get(ProductSuggestion, suggestion_id)
    if row is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Suggestion was not found.", 404)
    return _suggestion(row)


@router.patch("/admin/suggestions/{suggestion_id}", response_model=SuggestionResponse)
async def patch_suggestion(
    suggestion_id: UUID, body: SuggestionModerate, db: db_dependency, actor: SuggestionManager
) -> dict:
    row = await engagement.moderate_suggestion(
        db,
        suggestion_id=suggestion_id,
        expected_version=body.expected_version,
        status=body.status,
        response=body.response,
        linked_product_id=body.linked_product_id,
        actor_user_id=actor.id,
    )
    await db.commit()
    return _suggestion(row)


@router.post("/admin/announcements", status_code=202)
async def announcement(
    body: AnnouncementCreate, db: db_dependency, actor: NotificationSender
) -> dict:
    announcement_id = await engagement.queue_announcement(
        db, actor_user_id=actor.id, **body.model_dump()
    )
    await db.commit()
    return {"id": announcement_id, "state": "QUEUED"}


@router.get("/documents/{document_id}", response_model=DocumentResponse)
async def get_document(
    document_id: UUID,
    request: Request,
    db: db_dependency,
    order_token: str | None = Header(default=None, alias="X-Order-Access-Token"),
) -> dict:
    document = await db.get(Document, document_id)
    if document is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Document was not found.", 404)
    customer = user = None
    staff_authorized = False
    session_token = request.cookies.get(settings.session_cookie_name)
    if session_token:
        user = await get_current_user(request, db, session_token)
        customer = await db.scalar(select(Customer).where(Customer.registered_user_id == user.id))
        staff_authorized = user.account_type in {"OWNER", "STAFF"} and await _has_permission(
            db, user, Permission.ORDERS_READ
        )
    await documents.authorize_document(
        db,
        document=document,
        customer_id=customer.id if customer else None,
        order_access_token=order_token,
        staff_authorized=staff_authorized,
    )
    return {
        "id": document.id,
        "type": document.type,
        "issued_number": document.issued_number,
        "order_id": document.order_id,
        "status": document.status,
        "locale": document.locale,
        "checksum": document.checksum,
        "issued_at": document.issued_at,
        "version": document.version,
    }


@router.post("/documents/{document_id}/download-links", response_model=DownloadLinkResponse)
async def document_link(
    document_id: UUID,
    request: Request,
    db: db_dependency,
    order_token: str | None = Header(default=None, alias="X-Order-Access-Token"),
) -> dict:
    document = await db.get(Document, document_id)
    if document is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Document was not found.", 404)
    customer = user = None
    staff_authorized = False
    session_token = request.cookies.get(settings.session_cookie_name)
    if session_token:
        user = await get_current_user(request, db, session_token)
        customer = await db.scalar(select(Customer).where(Customer.registered_user_id == user.id))
        staff_authorized = user.account_type in {"OWNER", "STAFF"} and await _has_permission(
            db, user, Permission.ORDERS_READ
        )
    grant = await documents.authorize_document(
        db,
        document=document,
        customer_id=customer.id if customer else None,
        order_access_token=order_token,
        staff_authorized=staff_authorized,
    )
    access, raw = await documents.create_download_access(
        db, document=document, requester_user=user, source_grant=grant
    )
    await db.commit()
    return {
        "access_id": access.id,
        "token": raw,
        "expires_at": access.expires_at,
        "download_path": f"/api/v1/downloads/documents/{access.id}",
    }


@router.get("/downloads/documents/{access_id}")
async def document_download(
    access_id: UUID, token: str, request: Request, db: db_dependency
) -> Response:
    user = None
    session_token = request.cookies.get(settings.session_cookie_name)
    if session_token:
        user = await get_current_user(request, db, session_token)
    content = await documents.download_document(
        db, access_id=access_id, token=token, requester_user=user
    )
    await db.commit()
    return Response(content, media_type="application/pdf")


@router.get("/admin/ad-spend")
async def list_ad_spend(db: db_dependency, actor: FinanceReader) -> dict:
    del actor
    rows = list((await db.scalars(select(AdSpend).order_by(AdSpend.period_start.desc()))).all())
    return {
        "items": [
            {
                "id": row.id,
                "source": row.source,
                "campaign_ref": row.campaign_ref,
                "period_start": row.period_start,
                "period_end": row.period_end,
                "amount_minor": row.amount_minor,
                "currency": row.currency,
                "import_ref": row.import_ref,
                "evidence_ref": row.evidence_ref,
                "version": row.version,
            }
            for row in rows
        ]
    }


@router.post("/admin/ad-spend", status_code=201)
async def create_ad_spend(
    body: AdSpendCreate,
    db: db_dependency,
    actor: CostWriter,
    idempotency_key: IdempotencyKey,
) -> dict:
    claim = await idempotency.claim(
        db,
        scope=f"staff:{actor.id}",
        route="POST /admin/ad-spend",
        key=idempotency_key,
        payload=body.model_dump(mode="json"),
    )
    if claim.replay is not None:
        return claim.replay
    row = AdSpend(**body.model_dump(exclude={"currency"}), currency=body.currency.upper())
    db.add(row)
    await db.flush()
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="finance.ad_spend.record",
        object_type="ad_spend",
        object_id=row.id,
        after_diff={"amount_minor": row.amount_minor, "currency": row.currency},
    )
    response = {"id": row.id, "version": row.version}
    idempotency.complete(
        claim.record,
        response_status=201,
        response=response,
        result_type="ad_spend",
        result_id=row.id,
    )
    await db.commit()
    return response


@router.post("/admin/cost-allocations", status_code=201)
async def allocate_cost(
    body: CostAllocationCreate,
    db: db_dependency,
    actor: CostWriter,
    idempotency_key: IdempotencyKey,
) -> dict:
    claim = await idempotency.claim(
        db,
        scope=f"staff:{actor.id}",
        route="POST /admin/cost-allocations",
        key=idempotency_key,
        payload=body.model_dump(mode="json"),
    )
    if claim.replay is not None:
        return claim.replay
    result = await finance.allocate_cost_source(
        db,
        source_type=body.source_type,
        source_id=body.source_id,
        expected_version=body.expected_version,
        allocations=[item.model_dump() for item in body.allocations],
        method=body.method,
    )
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="finance.cost.allocate",
        object_type=body.source_type.lower(),
        object_id=body.source_id,
        after_diff=result,
    )
    idempotency.complete(
        claim.record,
        response_status=201,
        response=result,
        result_type="cost_allocation",
        result_id=body.source_id,
    )
    await db.commit()
    return result


@router.get("/admin/reports/{report_type}", response_model=ReportEnvelope)
async def report(
    report_type: str,
    db: db_dependency,
    actor: FinanceReader,
    start: datetime,
    end: datetime,
    currency: str = Query(default="DZD", pattern="^[A-Za-z]{3}$"),
) -> dict:
    del actor
    return await reporting.build_report(
        db, report_type=report_type, start=start, end=end, currency=currency
    )


@router.get("/admin/integration-events")
async def integration_events(
    db: db_dependency,
    actor: MarketingReader,
    state: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
) -> dict:
    del actor
    query = select(HandlerExecution).order_by(HandlerExecution.created_at.desc()).limit(limit)
    if state:
        query = query.where(HandlerExecution.state == state.upper())
    rows = list((await db.scalars(query)).all())
    return {
        "items": [
            {
                "id": row.id,
                "handler_name": row.handler_name,
                "state": row.state,
                "attempts": row.attempts,
                "error": row.error,
                "next_attempt_at": row.next_attempt_at,
            }
            for row in rows
        ]
    }


@router.post("/admin/integration-events/{event_id}/retry")
async def retry_integration_event(
    event_id: UUID, db: db_dependency, actor: MarketingManager
) -> dict:
    row = await db.scalar(
        select(HandlerExecution)
        .where(
            HandlerExecution.id == event_id,
            HandlerExecution.state.in_(["FAILED", "DEAD_LETTER"]),
        )
        .with_for_update()
    )
    if row is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Integration event was not found.", 404)
    row.state = "PENDING"
    row.next_attempt_at = utcnow()
    row.error = None
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="integration.retry",
        object_type="handler_execution",
        object_id=row.id,
    )
    await db.commit()
    return {"id": row.id, "state": row.state}


@router.post("/admin/exports", response_model=JobResponse, status_code=202)
async def create_export(
    body: ExportCreate,
    db: db_dependency,
    actor: FinanceExporter,
    idempotency_key: IdempotencyKey,
) -> dict:
    export, job = await reporting.create_export(
        db,
        requester=actor,
        export_type=body.export_type,
        filters=body.filters,
        idempotency_key=idempotency_key,
    )
    await db.commit()
    return {
        "id": job.id,
        "job_type": job.job_type,
        "state": job.state,
        "progress": job.progress,
        "result": str(export.id),
        "error": job.error,
        "finished_at": job.finished_at,
    }


@router.get("/admin/jobs/{job_id}", response_model=JobResponse)
async def get_job(job_id: UUID, db: db_dependency, actor: FinanceExporter) -> dict:
    row = await db.get(JobRun, job_id)
    if row is None or row.authorization_user_id != actor.id:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Job was not found.", 404)
    return {
        "id": row.id,
        "job_type": row.job_type,
        "state": row.state,
        "progress": row.progress,
        "result": row.result,
        "error": row.error,
        "finished_at": row.finished_at,
    }


@router.post("/admin/exports/{export_id}/download-links", response_model=DownloadLinkResponse)
async def export_link(export_id: UUID, db: db_dependency, actor: FinanceExporter) -> dict:
    export = await db.get(ExportJob, export_id)
    if export is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Export was not found.", 404)
    access, raw = await reporting.create_export_download(db, export=export, requester=actor)
    await db.commit()
    return {
        "access_id": access.id,
        "token": raw,
        "expires_at": access.expires_at,
        "download_path": f"/api/v1/downloads/exports/{access.id}",
    }


@router.get("/downloads/exports/{access_id}")
async def export_download(
    access_id: UUID, token: str, request: Request, db: db_dependency
) -> Response:
    session_token = request.cookies.get(settings.session_cookie_name)
    if not session_token:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Download was not found.", 404)
    user = await get_current_user(request, db, session_token)
    content = await reporting.download_export(db, access_id=access_id, token=token, requester=user)
    await db.commit()
    return Response(content, media_type="text/csv")
