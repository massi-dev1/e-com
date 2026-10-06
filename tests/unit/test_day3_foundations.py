from pathlib import Path

import pytest

from app.integrations.couriers import TestCourierAdapter as CourierTestAdapter
from app.security import seal_secret, unseal_secret
from app.services.checkout import largest_remainder
from app.services.returns import resolve_return_precedence
from app.services.shipping import read_geography_document


def test_largest_remainder_is_exact_and_stable() -> None:
    allocation = largest_remainder(2, [("b", 1), ("a", 1), ("c", 1)])
    assert allocation == {"b": 1, "a": 1, "c": 0}
    assert sum(allocation.values()) == 2


def test_credential_sealing_round_trip_and_tamper_rejection() -> None:
    sealed = seal_secret("deployment-secret", '{"token":"private"}')
    assert "private" not in sealed
    assert unseal_secret("deployment-secret", sealed) == '{"token":"private"}'
    with pytest.raises(ValueError):
        unseal_secret("wrong-secret", sealed)


def test_geography_fixture_is_validated_without_production_assumptions() -> None:
    path = Path(__file__).parents[1] / "fixtures" / "geography_test.json"
    document = read_geography_document(path)
    assert document["source"] == "TEST_FIXTURE_NOT_FOR_PRODUCTION"
    assert len(document["wilayas"]) == 1


def test_return_decision_uses_legal_policy_goodwill_precedence() -> None:
    result = resolve_return_precedence(
        legal_remedy={"eligible": True, "remedy": "REFUND"},
        merchant_policy={"eligible": True, "remedy": "EXCHANGE"},
        approved_goodwill={"approved": True},
    )
    assert result.basis == "LEGAL"
    assert result.terms["remedy"] == "REFUND"


@pytest.mark.asyncio
async def test_test_courier_is_deterministic_and_not_live() -> None:
    adapter = CourierTestAdapter()
    assert (await adapter.validate_credentials())["mode"] == "test"
    assert adapter.capabilities().create is False
    assert (await adapter.quote({"request_key": "quote-1"}))["request_key"] == "quote-1"
