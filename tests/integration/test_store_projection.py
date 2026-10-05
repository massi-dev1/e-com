"""Public store projection exposes only published customer-facing state."""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.common import utcnow
from app.models.configuration import BusinessProfile, ConfigurationVersion, PolicyVersion
from app.routes.store import get_store


@pytest.mark.asyncio
async def test_store_projection_returns_identity_capabilities_and_default_policy(
    db_session: AsyncSession,
) -> None:
    now = utcnow()
    db_session.add_all(
        [
            BusinessProfile(
                legal_name="Example Legal Name",
                display_name="Example Store",
                support_email="support@example.test",
                privacy_email="privacy@example.test",
                address_snapshot={"city": "Algiers"},
                currency="DZD",
                timezone="Africa/Algiers",
                lifecycle_state="ACTIVE",
            ),
            ConfigurationVersion(
                family="STORE",
                revision=1,
                schema_version="1",
                payload={
                    "default_locale": "ar",
                    "timezone": "Africa/Algiers",
                    "supported_locales": ["ar", "fr"],
                    "capabilities": {"guest_checkout": True},
                },
                status="PUBLISHED",
                effective_at=now,
            ),
            ConfigurationVersion(
                family="DELIVERY",
                revision=1,
                schema_version="1",
                payload={"methods": ["HOME_DELIVERY"]},
                status="PUBLISHED",
                effective_at=now,
            ),
            PolicyVersion(
                kind="TERMS",
                terms={"title": "Terms"},
                status="PUBLISHED",
                effective_at=now,
            ),
        ]
    )
    await db_session.flush()

    store = await get_store(db_session)

    assert store.display_name == "Example Store"
    assert store.supported_locales == ["ar", "fr"]
    assert store.capabilities == {
        "guest_checkout": True,
        "checkout_enabled": True,
        "delivery_methods": ["HOME_DELIVERY"],
    }
    assert [(policy.kind, policy.terms) for policy in store.policies] == [
        ("TERMS", {"title": "Terms"})
    ]
