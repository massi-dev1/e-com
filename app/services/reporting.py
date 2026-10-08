"""Fixed reports, safe CSV exports, and operational work queues."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import uuid
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common import utcnow
from app.errors import AppError, ErrorCode
from app.events import EventEnvelope, enqueue_event
from app.integrations.storage import private_object_storage
from app.models.catalog_inventory import StockBalance
from app.models.finance import AdSpend, CostAllocation, Expense, RefundObligation
from app.models.governance import DownloadAccess, ExportJob, HandlerExecution, JobRun
from app.models.identity import Customer, User
from app.models.orders_shipping import Order, Shipment
from app.models.returns import ReturnCase
from app.security import generate_token, hash_token

REPORT_TYPES = {
    "summary",
    "fulfillment",
    "returns",
    "settlement",
    "contribution",
    "inventory",
    "marketing",
    "operations",
}
EXPORT_TYPES = {"ORDERS", "CUSTOMERS", "FINANCE", "INVENTORY"}


def _ratio(numerator: int, denominator: int) -> Decimal | None:
    return Decimal(numerator) / Decimal(denominator) if denominator else None


async def build_report(
    session: AsyncSession,
    *,
    report_type: str,
    start: datetime,
    end: datetime,
    currency: str,
    filters: dict | None = None,
) -> dict:
    if report_type not in REPORT_TYPES:
        raise AppError(ErrorCode.VALIDATION_ERROR, "Unknown report type.", 422)
    if end <= start:
        raise AppError(ErrorCode.VALIDATION_ERROR, "Report end must be after start.", 422)
    filters = filters or {}
    orders = list(
        (
            await session.scalars(
                select(Order).where(
                    Order.placed_at >= start,
                    Order.placed_at < end,
                    Order.currency == currency.upper(),
                )
            )
        ).all()
    )
    placed_gross = sum(row.grand_total_minor for row in orders)
    delivered = [row for row in orders if row.fulfillment_projection == "DELIVERED"]
    delivered_sales = sum(max(0, row.grand_total_minor - row.tax_total_minor) for row in delivered)
    cancelled = sum(1 for row in orders if row.decision_state == "CANCELLED")
    delivered_by_customer: dict[uuid.UUID, int] = {}
    for row in delivered:
        delivered_by_customer[row.customer_id] = delivered_by_customer.get(row.customer_id, 0) + 1
    metrics: dict = {
        "order_count": len(orders),
        "placed_gross_minor": placed_gross,
        "delivered_sales_minor": delivered_sales,
        "net_revenue_minor": None,
        "average_order_value_minor": (
            sum(row.items_total_minor for row in delivered) // len(delivered) if delivered else None
        ),
        "repeat_purchase_rate": _ratio(
            sum(1 for count in delivered_by_customer.values() if count >= 2),
            len(delivered_by_customer),
        ),
        "cancelled_order_count": cancelled,
        "contribution_minor": None,
        "operating_profit_minor": None,
    }
    completeness = "INCOMPLETE" if report_type == "summary" else "COMPLETE"
    allocation_version = None
    if report_type == "fulfillment":
        shipments = list(
            (
                await session.scalars(
                    select(Shipment).where(Shipment.created_at >= start, Shipment.created_at < end)
                )
            ).all()
        )
        outward = [row for row in shipments if row.direction == "OUTBOUND"]
        shipped = [row for row in outward if row.handed_over_at is not None]
        delivered_parcels = sum(1 for row in shipped if row.physical_state == "DELIVERED")
        rto_parcels = sum(1 for row in shipped if row.physical_state == "RTO_RECEIVED")
        terminal_loss = sum(1 for row in shipped if row.physical_state in {"LOST", "DAMAGED"})
        open_parcels = len(shipped) - delivered_parcels - rto_parcels - terminal_loss
        metrics = {
            "parcel_count": len(outward),
            "shipped_parcel_count": len(shipped),
            "delivered_orders": len(delivered),
            "parcel_delivery_rate": _ratio(delivered_parcels, len(shipped)),
            "parcel_completed_rto_rate": _ratio(rto_parcels, len(shipped)),
            "parcel_open_rate": _ratio(open_parcels, len(shipped)),
            "parcel_terminal_loss_rate": _ratio(terminal_loss, len(shipped)),
            "outcome_conservation_count": (
                delivered_parcels + rto_parcels + open_parcels + terminal_loss
            ),
            "order_complete_delivery_rate": _ratio(len(delivered), len(orders)),
            "open_orders": sum(
                1 for row in orders if row.fulfillment_projection not in {"DELIVERED", "REFUSED"}
            ),
        }
    elif report_type == "returns":
        returns = list(
            (
                await session.scalars(
                    select(ReturnCase).where(
                        ReturnCase.created_at >= start, ReturnCase.created_at < end
                    )
                )
            ).all()
        )
        refunds = list(
            (
                await session.scalars(
                    select(RefundObligation).where(
                        RefundObligation.created_at >= start, RefundObligation.created_at < end
                    )
                )
            ).all()
        )
        metrics = {
            "return_count": len(returns),
            "refund_obligation_count": len(refunds),
            "return_order_rate": _ratio(len({row.order_id for row in returns}), len(orders)),
            "refund_value_minor": sum(row.approved_minor for row in refunds),
        }
    elif report_type == "contribution":
        expense_total = int(
            await session.scalar(
                select(func.coalesce(func.sum(Expense.amount_minor), 0)).where(
                    Expense.effective_at >= start,
                    Expense.effective_at < end,
                    Expense.currency == currency.upper(),
                    Expense.actual_state == "ACTUAL",
                )
            )
            or 0
        )
        ad_total = int(
            await session.scalar(
                select(func.coalesce(func.sum(AdSpend.amount_minor), 0)).where(
                    AdSpend.period_start < end,
                    AdSpend.period_end > start,
                    AdSpend.currency == currency.upper(),
                )
            )
            or 0
        )
        unknown_inventory_costs = int(
            await session.scalar(
                select(func.count())
                .select_from(StockBalance)
                .where(StockBalance.valuation_state != "KNOWN")
            )
            or 0
        )
        completeness = "INCOMPLETE" if unknown_inventory_costs else "COMPLETE"
        allocation_version = int(
            await session.scalar(
                select(func.coalesce(func.max(CostAllocation.allocation_version), 0))
            )
            or 0
        )
        metrics = {
            "delivered_revenue_minor": delivered_sales,
            "evidenced_expense_minor": expense_total,
            "evidenced_ad_spend_minor": ad_total,
            "contribution_minor": (
                delivered_sales - expense_total - ad_total if not unknown_inventory_costs else None
            ),
            "contribution_status": completeness,
            "operating_profit_minor": None,
            "missing_inventory_cost_records": unknown_inventory_costs,
        }
    elif report_type == "inventory":
        metrics = {
            "sellable_on_hand": int(
                await session.scalar(
                    select(func.coalesce(func.sum(StockBalance.sellable_on_hand), 0))
                )
                or 0
            ),
            "cart_held": int(
                await session.scalar(select(func.coalesce(func.sum(StockBalance.cart_held), 0)))
                or 0
            ),
            "order_allocated": int(
                await session.scalar(
                    select(func.coalesce(func.sum(StockBalance.order_allocated), 0))
                )
                or 0
            ),
            "in_transit": int(
                await session.scalar(select(func.coalesce(func.sum(StockBalance.in_transit), 0)))
                or 0
            ),
        }
    elif report_type == "marketing":
        ad_total = int(
            await session.scalar(
                select(func.coalesce(func.sum(AdSpend.amount_minor), 0)).where(
                    AdSpend.period_start < end,
                    AdSpend.period_end > start,
                    AdSpend.currency == currency.upper(),
                )
            )
            or 0
        )
        metrics = {
            "ad_spend_minor": ad_total,
            "delivered_revenue_minor": delivered_sales,
            "roas": _ratio(delivered_sales, ad_total),
        }
    elif report_type == "operations":
        failures = int(
            await session.scalar(
                select(func.count())
                .select_from(HandlerExecution)
                .where(HandlerExecution.state.in_(["FAILED", "DEAD_LETTER"]))
            )
            or 0
        )
        metrics = {"failed_integration_handlers": failures, "order_count": len(orders)}
    elif report_type == "settlement":
        metrics = {
            "paid_order_count": sum(1 for row in orders if row.collection_state == "PAID"),
            "unpaid_order_count": sum(1 for row in orders if row.collection_state == "UNPAID"),
            "reconciled_order_count": sum(
                1 for row in orders if row.reconciliation_state == "RECONCILED"
            ),
        }
    source_material = json.dumps(
        {
            "type": report_type,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "orders": [f"{row.id}:{row.version}" for row in orders],
        },
        sort_keys=True,
    )
    return {
        "report_type": report_type,
        "date_range": {"start": start, "end": end},
        "basis": "placed_at" if report_type == "summary" else "event_and_source_time",
        "currency": currency.upper(),
        "filters": filters,
        "freshness_at": utcnow(),
        "source_revision": hashlib.sha256(source_material.encode()).hexdigest(),
        "coverage": {"orders": len(orders), "from": start.isoformat(), "to": end.isoformat()},
        "allocation_version": allocation_version,
        "completeness": completeness,
        "metrics": metrics,
    }


async def create_export(
    session: AsyncSession,
    *,
    requester: User,
    export_type: str,
    filters: dict,
    idempotency_key: str,
) -> tuple[ExportJob, JobRun]:
    if export_type not in EXPORT_TYPES:
        raise AppError(ErrorCode.VALIDATION_ERROR, "Unknown export type.", 422)
    digest = hashlib.sha256(json.dumps(filters, sort_keys=True, default=str).encode()).hexdigest()
    business_key = f"{requester.id}:{idempotency_key}:{export_type}:{digest}"
    existing = await session.scalar(select(ExportJob).where(ExportJob.business_key == business_key))
    if existing is not None:
        job = await session.scalar(
            select(JobRun).where(JobRun.job_type == "CSV_EXPORT", JobRun.subject_id == existing.id)
        )
        if job is None:
            raise RuntimeError("export exists without its job")
        return existing, job
    export = ExportJob(
        requester_user_id=requester.id,
        export_type=export_type,
        business_key=business_key,
        output_format="CSV",
        filters=filters,
        authorization_scope_snapshot={"security_version": requester.security_version},
        state="PENDING",
        progress={"processed": 0, "total": None},
        expires_at=utcnow() + timedelta(hours=24),
    )
    session.add(export)
    await session.flush()
    job = JobRun(
        job_type="CSV_EXPORT",
        subject_type="EXPORT",
        subject_id=export.id,
        business_key=f"export:{export.id}",
        state="PENDING",
        progress={"processed": 0, "total": None},
        authorization_user_id=requester.id,
        authorization_security_version=requester.security_version,
    )
    session.add(job)
    await session.flush()
    enqueue_event(
        session,
        EventEnvelope(
            event_type="export.requested",
            aggregate_type="export_job",
            aggregate_id=export.id,
            aggregate_version=export.version,
            payload={"job_id": str(job.id), "export_type": export_type},
        ),
    )
    return export, job


def neutralize_csv(value) -> str:
    text = "" if value is None else str(value)
    if text.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


async def process_export(session: AsyncSession, *, export_id: uuid.UUID) -> ExportJob:
    export = await session.scalar(
        select(ExportJob).where(ExportJob.id == export_id).with_for_update()
    )
    if export is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Export was not found.", 404)
    if export.state == "SUCCEEDED":
        return export
    job = await session.scalar(
        select(JobRun)
        .where(JobRun.job_type == "CSV_EXPORT", JobRun.subject_id == export.id)
        .with_for_update()
    )
    if job is None:
        raise RuntimeError("export job is missing")
    export.state = job.state = "PROCESSING"
    job.started_at = job.started_at or utcnow()
    if export.export_type == "ORDERS":
        headers = ["id", "order_number", "placed_at", "state", "amount_minor", "currency"]
        source = list((await session.scalars(select(Order).order_by(Order.id))).all())
        rows = [
            [
                r.id,
                r.order_number,
                r.placed_at.isoformat(),
                r.decision_state,
                r.grand_total_minor,
                r.currency,
            ]
            for r in source
        ]
    elif export.export_type == "CUSTOMERS":
        headers = ["id", "state", "preferred_locale", "created_at"]
        source = list((await session.scalars(select(Customer).order_by(Customer.id))).all())
        rows = [[r.id, r.state, r.preferred_locale, r.created_at.isoformat()] for r in source]
    elif export.export_type == "FINANCE":
        headers = ["id", "category", "amount_minor", "currency", "effective_at"]
        source = list((await session.scalars(select(Expense).order_by(Expense.id))).all())
        rows = [
            [r.id, r.category, r.amount_minor, r.currency, r.effective_at.isoformat()]
            for r in source
        ]
    else:
        headers = ["id", "variant_id", "location_id", "sellable", "held", "allocated"]
        source = list((await session.scalars(select(StockBalance).order_by(StockBalance.id))).all())
        rows = [
            [r.id, r.variant_id, r.location_id, r.sellable_on_hand, r.cart_held, r.order_allocated]
            for r in source
        ]
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(headers)
    errors = []
    for index, row in enumerate(rows, start=1):
        try:
            writer.writerow([neutralize_csv(value) for value in row])
        except Exception as exc:
            errors.append({"row": index, "error": type(exc).__name__})
    content = output.getvalue().encode("utf-8-sig")
    checksum = hashlib.sha256(content).hexdigest()
    object_ref = f"exports/{export.id}/{checksum}.csv"
    await private_object_storage().put(object_ref, content, content_type="text/csv")
    export.state = job.state = "SUCCEEDED"
    export.progress = job.progress = {"processed": len(rows), "total": len(rows)}
    export.errors = errors or None
    export.object_ref = object_ref
    export.checksum = checksum
    job.result = object_ref
    job.finished_at = utcnow()
    await session.flush()
    return export


async def create_export_download(
    session: AsyncSession, *, export: ExportJob, requester: User
) -> tuple[DownloadAccess, str]:
    if export.requester_user_id != requester.id or export.state != "SUCCEEDED":
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Export was not found.", 404)
    raw = generate_token()
    access = DownloadAccess(
        export_job_id=export.id,
        token_hash=hash_token(raw),
        requester_user_id=requester.id,
        authorization_security_version=requester.security_version,
        expires_at=min(export.expires_at or utcnow(), utcnow() + timedelta(minutes=15)),
    )
    session.add(access)
    await session.flush()
    return access, raw


async def download_export(
    session: AsyncSession, *, access_id: uuid.UUID, token: str, requester: User
) -> bytes:
    access = await session.scalar(
        select(DownloadAccess)
        .where(
            DownloadAccess.id == access_id,
            DownloadAccess.token_hash == hash_token(token),
            DownloadAccess.export_job_id.is_not(None),
        )
        .with_for_update()
    )
    now = utcnow()
    if (
        access is None
        or access.revoked_at is not None
        or access.expires_at <= now
        or access.requester_user_id != requester.id
        or access.authorization_security_version != requester.security_version
    ):
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Download was not found.", 404)
    export = await session.get(ExportJob, access.export_job_id)
    if (
        export is None
        or export.expires_at is None
        or export.expires_at <= now
        or not export.object_ref
    ):
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Download was not found.", 404)
    access.last_used_at = now
    return await private_object_storage().get(export.object_ref)
