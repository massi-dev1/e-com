"""Configuration registry validation tests."""

import pytest

from app.config import settings
from app.errors import AppError, ErrorCode
from app.services.configuration import validate_configuration_payload


def test_unknown_configuration_family_is_rejected_outside_tests(monkeypatch) -> None:
    monkeypatch.setattr(settings, "environment", "development")
    with pytest.raises(AppError) as error:
        validate_configuration_payload(
            family="ARBITRARY_RUNTIME_CODE",
            schema_version="1",
            payload={"enabled": True},
        )
    assert error.value.code == ErrorCode.VALIDATION_ERROR


def test_cart_hold_ttl_uses_contract_range() -> None:
    with pytest.raises(AppError) as error:
        validate_configuration_payload(
            family="CART",
            schema_version="1",
            payload={"hold_ttl_minutes": 60},
        )
    assert error.value.field_errors == [
        {"path": "payload.hold_ttl_minutes", "code": "OUT_OF_RANGE"}
    ]


def test_approved_external_gate_requires_evidence() -> None:
    with pytest.raises(AppError) as error:
        validate_configuration_payload(
            family="EXTERNAL_GATES",
            schema_version="1",
            payload={"EXT-03": {"state": "APPROVED"}},
        )
    assert error.value.field_errors == [
        {"path": "payload.EXT-03.evidence_ref", "code": "EVIDENCE_REQUIRED"}
    ]
