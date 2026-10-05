"""Public store identity, policy, and capability projection."""

from fastapi import APIRouter
from sqlalchemy import select

from app.dependencies import db_dependency
from app.errors import AppError, ErrorCode
from app.models.configuration import BusinessProfile, ConfigurationVersion, PolicyVersion
from app.schemas.store import PublicStorePolicy, PublicStoreResponse

router = APIRouter(tags=["store"])


@router.get("/store", response_model=PublicStoreResponse)
async def get_store(db: db_dependency) -> PublicStoreResponse:
    profile = await db.scalar(
        select(BusinessProfile).where(
            BusinessProfile.lifecycle_state.in_(["ACTIVE", "CHECKOUT_PAUSED"])
        )
    )
    if profile is None:
        raise AppError(
            ErrorCode.SETTINGS_INCOMPLETE,
            "The store is not active.",
            503,
            retryable=True,
        )
    configurations = list(
        (
            await db.scalars(
                select(ConfigurationVersion).where(
                    ConfigurationVersion.status == "PUBLISHED",
                    ConfigurationVersion.family.in_(["STORE", "DELIVERY"]),
                )
            )
        ).all()
    )
    payloads = {item.family: item.payload for item in configurations}
    store_payload = payloads.get("STORE", {})
    configured_locales = store_payload.get("supported_locales", ["ar", "fr"])
    supported_locales = [
        locale for locale in configured_locales if locale in {"ar", "fr"}
    ] or ["ar", "fr"]
    policies = list(
        (
            await db.scalars(
                select(PolicyVersion)
                .where(
                    PolicyVersion.status == "PUBLISHED",
                    PolicyVersion.product_id.is_(None),
                    PolicyVersion.category_id.is_(None),
                    PolicyVersion.variant_id.is_(None),
                )
                .order_by(PolicyVersion.kind)
            )
        ).all()
    )
    capabilities = dict(store_payload.get("capabilities", {}))
    capabilities["checkout_enabled"] = profile.lifecycle_state == "ACTIVE"
    capabilities["delivery_methods"] = payloads.get("DELIVERY", {}).get("methods", [])
    return PublicStoreResponse(
        display_name=profile.display_name,
        support_email=profile.support_email,
        support_phone=profile.support_phone,
        privacy_email=profile.privacy_email,
        address=profile.address_snapshot,
        currency=profile.currency,
        timezone=profile.timezone,
        supported_locales=supported_locales,
        capabilities=capabilities,
        policies=[
            PublicStorePolicy(
                id=policy.id,
                kind=policy.kind,
                terms=policy.terms,
                effective_at=policy.effective_at,
            )
            for policy in policies
            if policy.effective_at is not None
        ],
    )
