"""Authenticated, deduplicated provider inbox intake."""

import hashlib
import hmac

from app.events import record_inbox_event


async def ingest_provider_event(
    session,
    *,
    provider: str,
    account_ref: str | None,
    external_event_key: str,
    payload: dict,
    raw_body: bytes,
    supplied_signature: str,
    signing_secret: str,
):
    expected = hmac.new(signing_secret.encode(), raw_body, hashlib.sha256).hexdigest()
    authenticated = bool(signing_secret) and hmac.compare_digest(
        expected, supplied_signature
    )
    # Rejected payloads are quarantined by reference; untrusted parsed fields
    # are not made available to business handlers.
    return await record_inbox_event(
        session,
        provider=provider,
        account_ref=account_ref,
        external_event_key=external_event_key,
        payload=payload if authenticated else None,
        raw_ref=hashlib.sha256(raw_body).hexdigest(),
        authentication_state="AUTHENTICATED" if authenticated else "REJECTED",
    )
