"""Immutable document rendering and protected download capabilities."""

from __future__ import annotations

import hashlib
import html
import uuid
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common import utcnow
from app.config import settings
from app.errors import AppError, ErrorCode
from app.integrations.pdf import TestPdfRenderer, WeasyPrintRenderer
from app.integrations.storage import private_object_storage
from app.models.engagement import Document, DocumentSequence
from app.models.governance import DownloadAccess, JobRun
from app.models.identity import User
from app.models.orders_shipping import Order, OrderAccessGrant
from app.security import generate_token, hash_token

FISCAL_DOCUMENT_TYPES = {"INVOICE", "FISCAL_CREDIT_NOTE"}


async def authorize_document(
    session: AsyncSession,
    *,
    document: Document,
    customer_id: uuid.UUID | None,
    order_access_token: str | None,
    staff_authorized: bool,
) -> OrderAccessGrant | None:
    if document.order_id is None:
        if staff_authorized:
            return None
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Document was not found.", 404)
    order = await session.get(Order, document.order_id)
    if order is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Document was not found.", 404)
    if staff_authorized or (customer_id is not None and order.customer_id == customer_id):
        return None
    if order_access_token:
        grant = await session.scalar(
            select(OrderAccessGrant).where(
                OrderAccessGrant.order_id == order.id,
                OrderAccessGrant.token_hash == hash_token(order_access_token),
                OrderAccessGrant.revoked_at.is_(None),
                OrderAccessGrant.expires_at > utcnow(),
            )
        )
        if grant is not None and "document.read" in grant.scopes:
            return grant
    raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Document was not found.", 404)


def build_document_html(document: Document) -> str:
    snapshot = document.snapshot or {}
    locale = document.locale if document.locale in {"ar", "fr"} else "fr"
    direction = "rtl" if locale == "ar" else "ltr"
    title = html.escape(str(snapshot.get("label") or document.type))
    number = html.escape(str(document.issued_number or ""))
    rows = []
    for key, value in sorted((snapshot.get("totals") or {}).items()):
        rows.append(f"<tr><th>{html.escape(str(key))}</th><td>{html.escape(str(value))}</td></tr>")
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<style>@page{size:A4;margin:18mm}"
        "body{font-family:'Noto Sans Arabic','Noto Sans',sans-serif}"
        "table{border-collapse:collapse;width:100%}th,td{padding:4px;border:1px solid #bbb}</style>"
        f"</head><body lang='{locale}' dir='{direction}'><h1>{title}</h1>"
        f"<p>{number}</p><table>{''.join(rows)}</table></body></html>"
    )


async def render_document(session: AsyncSession, *, document_id: uuid.UUID) -> Document:
    document = await session.scalar(
        select(Document).where(Document.id == document_id).with_for_update()
    )
    if document is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Document was not found.", 404)
    if document.type in FISCAL_DOCUMENT_TYPES:
        raise AppError(
            ErrorCode.SETTINGS_INCOMPLETE,
            "Fiscal documents require the approved EXT-03 fiscal profile.",
            409,
        )
    if document.object_key and document.checksum:
        return document
    job = await session.scalar(
        select(JobRun).where(
            JobRun.job_type == "DOCUMENT_PDF",
            JobRun.business_key == f"document:{document.id}:pdf:{document.template_version}",
        )
    )
    if job is None:
        job = JobRun(
            job_type="DOCUMENT_PDF",
            subject_type="DOCUMENT",
            subject_id=document.id,
            business_key=f"document:{document.id}:pdf:{document.template_version}",
            state="PROCESSING",
            progress={"completed": 0, "total": 1},
            started_at=utcnow(),
        )
        session.add(job)
        await session.flush()
    document.job_id = job.id
    try:
        renderer = (
            TestPdfRenderer()
            if settings.environment == "test" or settings.storage_mode == "test"
            else WeasyPrintRenderer()
        )
        pdf = renderer.render_html(build_document_html(document))
        checksum = hashlib.sha256(pdf).hexdigest()
        object_key = f"documents/{document.id}/{checksum}.pdf"
        await private_object_storage().put(object_key, pdf, content_type="application/pdf")
        document.object_key = object_key
        document.checksum = checksum
        job.state = "SUCCEEDED"
        job.progress = {"completed": 1, "total": 1}
        job.result = object_key
        job.finished_at = utcnow()
    except Exception as exc:
        job.state = "FAILED"
        job.error = str(exc)[:4000]
        job.finished_at = utcnow()
        await session.flush()
        raise
    await session.flush()
    return document


async def next_document_number(
    session: AsyncSession, *, document_type: str, period_scope: str
) -> str:
    sequence = await session.scalar(
        select(DocumentSequence)
        .where(
            DocumentSequence.document_type == document_type,
            DocumentSequence.profile_scope.is_(None),
            DocumentSequence.period_scope == period_scope,
        )
        .with_for_update()
    )
    if sequence is None:
        sequence = DocumentSequence(
            document_type=document_type,
            period_scope=period_scope,
            next_sequence=1,
            state="ACTIVE",
        )
        session.add(sequence)
        await session.flush()
    value = sequence.next_sequence
    sequence.next_sequence += 1
    return f"{document_type}-{period_scope}-{value:08d}"


async def issue_collection_confirmation(
    session: AsyncSession,
    *,
    order: Order,
    source_type: str,
    source_id: uuid.UUID,
    amount_minor: int,
    evidence_ref: str,
) -> Document:
    existing = await session.scalar(
        select(Document).where(
            Document.type == "COLLECTION_CONFIRMATION",
            Document.snapshot["source_id"].astext == str(source_id),
        )
    )
    if existing is not None:
        return existing
    period_scope = utcnow().strftime("%Y")
    number = await next_document_number(
        session, document_type="COLLECTION_CONFIRMATION", period_scope=period_scope
    )
    row = Document(
        type="COLLECTION_CONFIRMATION",
        issued_number=number,
        order_id=order.id,
        template_version="collection-v1",
        locale="fr",
        snapshot={
            "label": "COLLECTION CONFIRMATION",
            "source_type": source_type,
            "source_id": str(source_id),
            "evidence_ref": evidence_ref,
            "totals": {"collected_minor": amount_minor, "currency": order.currency},
        },
        status="ISSUED",
        issued_at=utcnow(),
    )
    session.add(row)
    await session.flush()
    return row


async def create_download_access(
    session: AsyncSession,
    *,
    document: Document,
    requester_user: User | None,
    source_grant: OrderAccessGrant | None,
) -> tuple[DownloadAccess, str]:
    if not document.object_key:
        await render_document(session, document_id=document.id)
    raw_token = generate_token()
    row = DownloadAccess(
        document_id=document.id,
        token_hash=hash_token(raw_token),
        requester_user_id=requester_user.id if requester_user else None,
        source_order_grant_id=source_grant.id if source_grant else None,
        authorization_security_version=(
            requester_user.security_version if requester_user else None
        ),
        expires_at=utcnow() + timedelta(minutes=15),
    )
    session.add(row)
    await session.flush()
    return row, raw_token


async def download_document(
    session: AsyncSession,
    *,
    access_id: uuid.UUID,
    token: str,
    requester_user: User | None,
) -> bytes:
    access = await session.scalar(
        select(DownloadAccess)
        .where(
            DownloadAccess.id == access_id,
            DownloadAccess.token_hash == hash_token(token),
            DownloadAccess.document_id.is_not(None),
        )
        .with_for_update()
    )
    now = utcnow()
    if access is None or access.revoked_at is not None or access.expires_at <= now:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Download was not found.", 404)
    if access.requester_user_id is not None:
        if requester_user is None or requester_user.id != access.requester_user_id:
            raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Download was not found.", 404)
        if requester_user.security_version != access.authorization_security_version:
            raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Download was not found.", 404)
    elif access.source_order_grant_id is not None:
        grant = await session.get(OrderAccessGrant, access.source_order_grant_id)
        if grant is None or grant.revoked_at is not None or grant.expires_at <= now:
            raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Download was not found.", 404)
    else:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Download was not found.", 404)
    document = await session.get(Document, access.document_id)
    if document is None or not document.object_key:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Download was not found.", 404)
    access.last_used_at = now
    return await private_object_storage().get(document.object_key)
