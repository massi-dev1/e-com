"""Consent-gated Meta contract; live delivery waits for EXT-05 and EXT-08."""

from dataclasses import dataclass
from typing import Any, Protocol

from app.errors import AppError, ErrorCode


@dataclass(frozen=True)
class MetaDeliveryResult:
    event_id: str
    accepted: bool
    provider_reference: str | None = None


class MetaAdapter(Protocol):
    def capabilities(self) -> dict[str, bool]: ...

    async def validate_credentials(self) -> dict[str, str]: ...

    async def send_event(
        self,
        *,
        event_id: str,
        event_name: str,
        payload: dict[str, Any],
        consent_evidence_ref: str,
    ) -> MetaDeliveryResult: ...


class DisabledMetaAdapter:
    def capabilities(self) -> dict[str, bool]:
        return {"send_events": False}

    async def validate_credentials(self) -> dict[str, str]:
        return {"mode": "disabled"}

    async def send_event(
        self,
        *,
        event_id: str,
        event_name: str,
        payload: dict[str, Any],
        consent_evidence_ref: str,
    ) -> MetaDeliveryResult:
        del event_id, event_name, payload, consent_evidence_ref
        raise AppError(
            ErrorCode.DEPENDENCY_UNAVAILABLE,
            "Meta event delivery is not configured.",
            503,
        )
