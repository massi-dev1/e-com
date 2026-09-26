import uuid

import pytest

from app.events import EventEnvelope, enqueue_event
from app.idempotency import request_hash
from app.models.catalog_inventory import StockBalance
from app.services.inventory import available_to_sell


def test_request_hash_is_canonical() -> None:
    assert request_hash({"b": 2, "a": 1}) == request_hash({"a": 1, "b": 2})
    assert request_hash({"a": 1}) != request_hash({"a": 2})


def test_event_is_added_without_committing() -> None:
    class FakeSession:
        def __init__(self) -> None:
            self.added = []

        def add(self, value) -> None:
            self.added.append(value)

    session = FakeSession()
    envelope = EventEnvelope(
        event_type="foundation.tested",
        aggregate_type="test",
        aggregate_id=uuid.uuid4(),
        payload={"safe": True},
    )

    event = enqueue_event(session, envelope)  # type: ignore[arg-type]

    assert session.added == [event]
    assert event.event_id == envelope.event_id
    assert event.publish_state == "PENDING"


def test_available_to_sell_uses_all_reserved_buckets() -> None:
    balance = StockBalance(
        variant_id=uuid.uuid4(),
        location_id=uuid.uuid4(),
        sellable_on_hand=10,
        quarantine=0,
        cart_held=2,
        order_allocated=3,
        in_transit=0,
    )
    assert available_to_sell(balance) == 5


def test_negative_computed_availability_is_an_invariant_failure() -> None:
    balance = StockBalance(
        variant_id=uuid.uuid4(),
        location_id=uuid.uuid4(),
        sellable_on_hand=1,
        quarantine=0,
        cart_held=2,
        order_allocated=0,
        in_transit=0,
    )
    with pytest.raises(RuntimeError):
        available_to_sell(balance)
