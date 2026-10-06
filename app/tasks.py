"""Thin Celery task wrappers that call application services."""

import asyncio

from app.database import SessionLocal, dispose_engine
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
