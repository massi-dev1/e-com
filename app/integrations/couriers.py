"""Courier capability contract plus safe manual/test implementations."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from app.errors import AppError, ErrorCode


@dataclass(frozen=True)
class CourierCapabilities:
    rates: bool = False
    create: bool = False
    lookup: bool = False
    label: bool = False
    cancel: bool = False
    tracking_poll: bool = False
    webhook: bool = False
    return_pickup: bool = False
    exchange: bool = False
    collection_report: bool = False
    settlement_report: bool = False
    claims: bool = False


@dataclass(frozen=True)
class CourierResult:
    external_ref: str
    state: str
    occurred_at: datetime
    raw_evidence: dict[str, Any] = field(default_factory=dict)


class CourierAdapter(Protocol):
    """Verified provider semantics; unsupported capabilities stay false."""

    def capabilities(self) -> CourierCapabilities: ...

    async def validate_credentials(self) -> dict[str, str]: ...

    async def list_locations(self) -> list[dict[str, Any]]: ...

    async def quote(self, command: dict[str, Any]) -> dict[str, Any]: ...

    async def create_shipment(
        self, command: dict[str, Any], operation_key: str
    ) -> CourierResult: ...

    async def find_shipment(self, external_ref: str) -> CourierResult | None: ...

    async def get_label(self, external_ref: str) -> bytes: ...

    async def cancel_shipment(self, external_ref: str) -> CourierResult: ...

    async def get_tracking(self, external_ref: str) -> list[CourierResult]: ...

    async def parse_webhook(self, payload: bytes, headers: dict[str, str]) -> CourierResult: ...

    async def request_return(self, command: dict[str, Any]) -> CourierResult: ...

    async def request_exchange(self, command: dict[str, Any]) -> CourierResult: ...

    async def get_collections(self, cursor: str | None = None) -> list[dict[str, Any]]: ...

    async def get_settlements(self, cursor: str | None = None) -> list[dict[str, Any]]: ...

    async def submit_claim(self, command: dict[str, Any]) -> CourierResult: ...


class ManualCourierAdapter:
    """Manual mode advertises no remote capability and never fabricates one."""

    def capabilities(self) -> CourierCapabilities:
        return CourierCapabilities()

    async def validate_credentials(self) -> dict[str, str]:
        return {"mode": "manual", "account": "manual"}

    @staticmethod
    def _unsupported() -> None:
        raise AppError(
            ErrorCode.DEPENDENCY_UNAVAILABLE,
            "This courier capability is not configured.",
            503,
            retryable=False,
        )

    async def list_locations(self) -> list[dict[str, Any]]:
        self._unsupported()

    async def quote(self, command: dict[str, Any]) -> dict[str, Any]:
        self._unsupported()

    async def create_shipment(self, command: dict[str, Any], operation_key: str) -> CourierResult:
        self._unsupported()

    async def find_shipment(self, external_ref: str) -> CourierResult | None:
        self._unsupported()

    async def get_label(self, external_ref: str) -> bytes:
        self._unsupported()

    async def cancel_shipment(self, external_ref: str) -> CourierResult:
        self._unsupported()

    async def get_tracking(self, external_ref: str) -> list[CourierResult]:
        self._unsupported()

    async def parse_webhook(self, payload: bytes, headers: dict[str, str]) -> CourierResult:
        self._unsupported()

    async def request_return(self, command: dict[str, Any]) -> CourierResult:
        self._unsupported()

    async def request_exchange(self, command: dict[str, Any]) -> CourierResult:
        self._unsupported()

    async def get_collections(self, cursor: str | None = None) -> list[dict[str, Any]]:
        self._unsupported()

    async def get_settlements(self, cursor: str | None = None) -> list[dict[str, Any]]:
        self._unsupported()

    async def submit_claim(self, command: dict[str, Any]) -> CourierResult:
        self._unsupported()


class TestCourierAdapter(ManualCourierAdapter):
    """Deterministic adapter used to verify configuration without a live provider."""

    _shipments: dict[str, CourierResult] = {}
    _operations: dict[str, CourierResult] = {}

    def capabilities(self) -> CourierCapabilities:
        return CourierCapabilities(
            rates=True,
            create=True,
            lookup=True,
            cancel=True,
            tracking_poll=True,
            webhook=True,
        )

    async def validate_credentials(self) -> dict[str, str]:
        return {"mode": "test", "account": "verified"}

    async def list_locations(self) -> list[dict[str, Any]]:
        return []

    async def quote(self, command: dict[str, Any]) -> dict[str, Any]:
        return {
            "available": True,
            "request_key": str(command.get("request_key", "test")),
        }

    async def create_shipment(self, command: dict[str, Any], operation_key: str) -> CourierResult:
        existing = self._operations.get(operation_key)
        if existing is not None:
            return existing
        external_ref = str(command["external_ref"])
        result = CourierResult(
            external_ref=external_ref,
            state="BOOKED",
            occurred_at=datetime.now().astimezone(),
            raw_evidence={"mode": "test", "operation_key": operation_key},
        )
        self._operations[operation_key] = result
        self._shipments[external_ref] = result
        return result

    async def find_shipment(self, external_ref: str) -> CourierResult | None:
        return self._shipments.get(external_ref)

    async def cancel_shipment(self, external_ref: str) -> CourierResult:
        if external_ref not in self._shipments:
            self._unsupported()
        result = CourierResult(
            external_ref=external_ref,
            state="CANCELLED",
            occurred_at=datetime.now().astimezone(),
            raw_evidence={"mode": "test"},
        )
        self._shipments[external_ref] = result
        return result

    async def get_tracking(self, external_ref: str) -> list[CourierResult]:
        result = self._shipments.get(external_ref)
        return [result] if result else []

    async def parse_webhook(self, payload: bytes, headers: dict[str, str]) -> CourierResult:
        del headers
        parsed = json.loads(payload)
        return CourierResult(
            external_ref=str(parsed["external_ref"]),
            state=str(parsed["status"]),
            occurred_at=datetime.fromisoformat(parsed["occurred_at"]),
            raw_evidence={
                "event_id": parsed.get("event_id"),
                "line_outcomes": parsed.get("line_outcomes"),
                "evidence_ref": parsed.get("evidence_ref"),
            },
        )


def courier_adapter(adapter_type: str) -> CourierAdapter:
    if adapter_type == "manual":
        return ManualCourierAdapter()
    if adapter_type == "test":
        return TestCourierAdapter()
    raise AppError(
        ErrorCode.DEPENDENCY_UNAVAILABLE,
        "Live courier adapters are disabled until their contract is verified.",
        503,
    )
