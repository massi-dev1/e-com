"""Consent-gated Meta contract; live delivery waits for EXT-05 and EXT-08."""

from dataclasses import dataclass
from typing import Any, Protocol

from app.config import settings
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


class TestMetaAdapter:
    """Deterministic adapter used to prove identity and retry behavior.

    Acceptance only means the provider accepted the request. It never claims
    that Meta deduplicated or optimized an event.
    """

    def capabilities(self) -> dict[str, bool]:
        return {"send_events": True}

    async def validate_credentials(self) -> dict[str, str]:
        return {"mode": "test", "status": "valid"}

    async def send_event(
        self,
        *,
        event_id: str,
        event_name: str,
        payload: dict[str, Any],
        consent_evidence_ref: str,
    ) -> MetaDeliveryResult:
        del payload, consent_evidence_ref
        return MetaDeliveryResult(
            event_id=event_id,
            accepted=True,
            provider_reference=f"test-meta:{event_name}:{event_id}",
        )


def meta_adapter() -> MetaAdapter:
    if settings.meta_mode in {"test", "manual"}:
        return TestMetaAdapter()
    # Live mode remains unavailable until EXT-05 and EXT-08 are approved.
    return DisabledMetaAdapter()
