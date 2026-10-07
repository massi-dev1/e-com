"""Thin Celery task wrappers that call application services."""

import asyncio
from uuid import UUID

from app.database import SessionLocal, dispose_engine
from app.services.fulfillment import process_booking, process_cancellation
from app.services.inventory import expire_reservations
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
