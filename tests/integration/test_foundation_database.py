import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError
from app.events import EventEnvelope, enqueue_event
from app.idempotency import (
    ClaimDisposition,
    claim_idempotency,
    complete_idempotency,
    request_hash,
)
from app.outbox_dispatcher import claim_outbox_batch


@pytest.mark.asyncio
async def test_idempotency_result_and_outbox_share_the_callers_transaction(
    db_session: AsyncSession,
) -> None:
    fingerprint = request_hash({"cart_id": "cart-1"})
    claim = await claim_idempotency(
        db_session,
        scope="test-user",
        route="POST /api/v1/checkout",
        key=str(uuid.uuid4()),
        fingerprint=fingerprint,
    )
    assert claim.disposition is ClaimDisposition.ACQUIRED

    result_id = uuid.uuid4()
    complete_idempotency(
        claim.record,
        response_status=201,
        response_body_ref=None,
        business_result_type="order",
        business_result_id=result_id,
    )
    event = enqueue_event(
        db_session,
        EventEnvelope(
            event_type="order.accepted",
            aggregate_type="order",
            aggregate_id=result_id,
            payload={"order_id": str(result_id)},
        ),
    )
    await db_session.flush()

    assert claim.record.state == "COMPLETED"
    assert event.publish_state == "PENDING"

    replay = await claim_idempotency(
        db_session,
        scope="test-user",
        route="POST /api/v1/checkout",
        key=claim.record.idempotency_key,
        fingerprint=fingerprint,
    )
    assert replay.disposition is ClaimDisposition.REPLAY
    assert replay.record.business_result_id == result_id

    with pytest.raises(AppError):
        await claim_idempotency(
            db_session,
            scope="test-user",
            route="POST /api/v1/checkout",
            key=claim.record.idempotency_key,
            fingerprint=request_hash({"cart_id": "different-cart"}),
        )

    lease_id, claimed_events = await claim_outbox_batch(db_session)
    assert claimed_events == [event]
    assert event.publish_lease_id == lease_id
    assert event.publish_state == "PROCESSING"
