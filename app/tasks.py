"""Thin Celery task wrappers that call application services."""

import asyncio
from uuid import UUID

from app.database import SessionLocal, dispose_engine
from app.services.documents import render_document
from app.services.engagement import (
    deliver_marketing_event,
    deliver_notification_intent,
    process_announcement,
)
from app.services.fulfillment import process_booking, process_cancellation
from app.services.inventory import expire_reservations
from app.services.reporting import process_export
from app.worker import celery_app


async def _expire_reservation_batch(max_balances: int) -> int:
    async with SessionLocal() as session:
        count = await expire_reservations(session, max_balances=max_balances)
        await session.commit()
    await dispose_engine()
    return count


@celery_app.task(name="commerce.expire_reservations")
def expire_reservations_task(max_balances: int = 100) -> int:
    return asyncio.run(_expire_reservation_batch(max_balances))


async def _process_courier_operation(operation_id: str, operation_type: str) -> dict:
    try:
        async with SessionLocal() as session:
            if operation_type == "CREATE_SHIPMENT":
                shipment, operation = await process_booking(
                    session, operation_id=UUID(operation_id)
                )
            elif operation_type == "CANCEL_SHIPMENT":
                shipment, operation = await process_cancellation(
                    session, operation_id=UUID(operation_id)
                )
            else:
                raise ValueError("unsupported courier operation type")
            await session.commit()
            return {
                "shipment_id": str(shipment.id),
                "operation_id": str(operation.id),
                "state": operation.state,
            }
    finally:
        await dispose_engine()


@celery_app.task(name="commerce.process_courier_operation")
def process_courier_operation_task(operation_id: str, operation_type: str) -> dict:
    return asyncio.run(_process_courier_operation(operation_id, operation_type))


async def _run_day6_job(kind: str, subject_id: str) -> dict:
    try:
        async with SessionLocal() as session:
            identifier = UUID(subject_id)
            if kind == "NOTIFICATION":
                row = await deliver_notification_intent(session, intent_id=identifier)
            elif kind == "MARKETING":
                row = await deliver_marketing_event(session, marketing_event_id=identifier)
            elif kind == "DOCUMENT_PDF":
                row = await render_document(session, document_id=identifier)
            elif kind == "CSV_EXPORT":
                row = await process_export(session, export_id=identifier)
            elif kind == "ANNOUNCEMENT":
                count = await process_announcement(session, announcement_id=identifier)
                await session.commit()
                return {"id": subject_id, "state": "SUCCEEDED", "recipient_count": count}
            else:
                raise ValueError("unsupported Day 6 job type")
            await session.commit()
            return {"id": str(row.id), "state": getattr(row, "state", "SUCCEEDED")}
    finally:
        await dispose_engine()


@celery_app.task(name="commerce.process_day6_job")
def process_day6_job_task(kind: str, subject_id: str) -> dict:
    return asyncio.run(_run_day6_job(kind, subject_id))
