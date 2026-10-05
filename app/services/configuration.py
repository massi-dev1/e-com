"""Configuration validation, publication, snapshots, and activation."""

from copy import deepcopy
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.exc import StaleDataError

from app.common import utcnow
from app.config import settings
from app.errors import AppError, ErrorCode
from app.events import record_audit_event
from app.models.catalog_inventory import PriceVersion, Product, StockBalance, Variant
from app.models.configuration import (
    BusinessProfile,
    ConfigurationVersion,
    PolicyVersion,
    VerifiedDomain,
)
from app.models.finance import Expense, JournalEntry
from app.models.identity import MfaFactor, User
from app.models.orders_shipping import CourierAccount, GeographyVersion

CONFIGURATION_FAMILIES = {
    "STORE",
    "CATALOG",
    "CART",
    "PRICES",
    "TAX",
    "DELIVERY",
    "RETURNS",
    "EXCHANGES",
    "REWARDS",
    "RISK",
    "STAFF",
    "NOTIFICATIONS",
    "REPORTING",
    "PRIVACY",
    "LEGAL_PROTECTIONS",
    "EXTERNAL_GATES",
}
EXTERNAL_GATE_STATES = {"PENDING", "APPROVED", "REJECTED", "EXPIRED"}
EXTERNAL_GATE_IDS = {f"EXT-{number:02d}" for number in range(1, 10)}
POLICY_KINDS = {"TERMS", "RETURN", "DELIVERY", "PRIVACY", "WARRANTY"}


def _validate_json_value(value: object, *, path: str = "payload", depth: int = 0) -> None:
    if depth > 12:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Configuration payload is nested too deeply.",
            422,
            field_errors=[{"path": path, "code": "MAX_DEPTH_EXCEEDED"}],
        )
    if value is None or isinstance(value, (str, int, float, bool)):
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _validate_json_value(item, path=f"{path}.{index}", depth=depth + 1)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or not key.strip():
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    "Configuration keys must be non-empty strings.",
                    422,
                    field_errors=[{"path": path, "code": "INVALID_KEY"}],
                )
            _validate_json_value(item, path=f"{path}.{key}", depth=depth + 1)
        return
    raise AppError(
        ErrorCode.VALIDATION_ERROR,
        "Configuration payload contains an unsupported value.",
        422,
        field_errors=[{"path": path, "code": "INVALID_JSON_VALUE"}],
    )


def validate_configuration_payload(
    *, family: str, schema_version: str, payload: dict
) -> None:
    """Validate registered configuration families without inventing merchant values."""
    family = family.upper()
    if family not in CONFIGURATION_FAMILIES and settings.environment != "test":
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Configuration family is not registered.",
            422,
            field_errors=[{"path": "family", "code": "UNKNOWN_CONFIGURATION_FAMILY"}],
        )
    if schema_version != "1":
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Configuration schema version is not supported.",
            422,
            field_errors=[{"path": "schema_version", "code": "UNSUPPORTED_VERSION"}],
        )
    if not isinstance(payload, dict) or not payload:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Configuration payload must be a non-empty object.",
            422,
            field_errors=[{"path": "payload", "code": "NON_EMPTY_OBJECT_REQUIRED"}],
        )
    _validate_json_value(payload)

    errors: list[dict[str, str]] = []
    if family == "CART" and "hold_ttl_minutes" in payload:
        ttl = payload["hold_ttl_minutes"]
        if isinstance(ttl, bool) or not isinstance(ttl, int) or not 15 <= ttl <= 30:
            errors.append({"path": "payload.hold_ttl_minutes", "code": "OUT_OF_RANGE"})
    if family == "STORE":
        if payload.get("default_locale") not in {"ar", "fr"}:
            errors.append({"path": "payload.default_locale", "code": "INVALID_LOCALE"})
        if payload.get("timezone") != "Africa/Algiers":
            errors.append({"path": "payload.timezone", "code": "INVALID_TIMEZONE"})
    if family == "PRICES":
        currency = payload.get("currency")
        if not isinstance(currency, str) or len(currency) != 3 or not currency.isalpha():
            errors.append({"path": "payload.currency", "code": "INVALID_CURRENCY"})
    if family == "TAX" and not isinstance(payload.get("profiles"), (dict, list)):
        errors.append({"path": "payload.profiles", "code": "REQUIRED"})
    if family == "PRIVACY":
        for key in ("purposes", "retention"):
            if not payload.get(key):
                errors.append({"path": f"payload.{key}", "code": "REQUIRED"})
    if family == "DELIVERY" and not payload.get("methods"):
        errors.append({"path": "payload.methods", "code": "REQUIRED"})
    if family == "EXTERNAL_GATES":
        for gate_id, evidence in payload.items():
            if gate_id not in EXTERNAL_GATE_IDS or not isinstance(evidence, dict):
                errors.append({"path": f"payload.{gate_id}", "code": "INVALID_GATE"})
                continue
            if evidence.get("state") not in EXTERNAL_GATE_STATES:
                errors.append({"path": f"payload.{gate_id}.state", "code": "INVALID_STATE"})
            if evidence.get("state") == "APPROVED" and not evidence.get("evidence_ref"):
                errors.append(
                    {"path": f"payload.{gate_id}.evidence_ref", "code": "EVIDENCE_REQUIRED"}
                )
    if errors:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Configuration payload does not match its registered schema.",
            422,
            field_errors=errors,
        )


async def create_configuration_draft(
    db: AsyncSession,
    *,
    family: str,
    schema_version: str,
    payload: dict,
    author_user_id: UUID | None = None,
    change_reason: str | None = None,
) -> ConfigurationVersion:
    family = family.strip().upper()
    if not family.strip() or not schema_version.strip():
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Configuration family and schema version are required.",
            422,
        )

    validate_configuration_payload(
        family=family,
        schema_version=schema_version.strip(),
        payload=payload,
    )
    await db.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(family, 0)))
    )
    revision = await db.scalar(
        select(func.coalesce(func.max(ConfigurationVersion.revision), 0)).where(
            ConfigurationVersion.family == family
        )
    )
    configuration = ConfigurationVersion(
        family=family,
        revision=(revision or 0) + 1,
        schema_version=schema_version.strip(),
        payload=deepcopy(payload),
        status="DRAFT",
        author_user_id=author_user_id,
        change_reason=change_reason,
    )
    db.add(configuration)
    await db.flush()
    return configuration


async def update_configuration_draft(
    db: AsyncSession,
    *,
    configuration_id: UUID,
    expected_version: int,
    payload: dict,
    schema_version: str | None = None,
    change_reason: str | None = None,
) -> ConfigurationVersion:
    configuration = await db.scalar(
        select(ConfigurationVersion)
        .where(ConfigurationVersion.id == configuration_id)
        .with_for_update()
    )
    if configuration is None:
        raise AppError(
            ErrorCode.RESOURCE_NOT_FOUND,
            "Configuration was not found.",
            404,
        )
    if configuration.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The configuration has changed.",
            409,
            current_version=configuration.version,
        )
    if configuration.status != "DRAFT":
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Only draft configuration can be edited.",
            409,
        )
    if schema_version is not None and not schema_version.strip():
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Schema version is required.",
            422,
        )
    next_schema_version = (
        schema_version.strip() if schema_version is not None else configuration.schema_version
    )
    validate_configuration_payload(
        family=configuration.family,
        schema_version=next_schema_version,
        payload=payload,
    )
    configuration.payload = deepcopy(payload)
    if schema_version is not None:
        configuration.schema_version = next_schema_version
    if change_reason is not None:
        configuration.change_reason = change_reason
    await db.flush()
    return configuration


async def validate_configuration(
    db: AsyncSession,
    *,
    configuration_id: UUID,
    expected_version: int,
) -> ConfigurationVersion:
    configuration = await db.scalar(
        select(ConfigurationVersion)
        .where(ConfigurationVersion.id == configuration_id)
        .with_for_update()
    )
    if configuration is None:
        raise AppError(
            ErrorCode.RESOURCE_NOT_FOUND,
            "Configuration was not found.",
            404,
        )
    if configuration.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The configuration has changed.",
            409,
            current_version=configuration.version,
        )
    if configuration.status != "DRAFT":
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Only draft configuration can be validated.",
            409,
        )
    if not configuration.family.strip() or not configuration.schema_version.strip():
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Configuration family and schema version are required.",
            422,
        )
    validate_configuration_payload(
        family=configuration.family,
        schema_version=configuration.schema_version,
        payload=configuration.payload,
    )

    configuration.status = "VALIDATED"
    await db.flush()
    return configuration


async def create_policy_draft(
    db: AsyncSession,
    *,
    kind: str,
    terms: dict,
    product_id: UUID | None = None,
    category_id: UUID | None = None,
    variant_id: UUID | None = None,
    author_user_id: UUID | None = None,
) -> PolicyVersion:
    kind = kind.strip().upper()
    if not kind.strip():
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Policy kind is required.",
            422,
        )
    if kind not in POLICY_KINDS and settings.environment != "test":
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Policy kind is not registered.",
            422,
            field_errors=[{"path": "kind", "code": "UNKNOWN_POLICY_KIND"}],
        )
    if not isinstance(terms, dict) or not terms:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Policy terms must be a non-empty object.",
            422,
            field_errors=[{"path": "terms", "code": "NON_EMPTY_OBJECT_REQUIRED"}],
        )
    _validate_json_value(terms, path="terms")
    if sum(value is not None for value in (product_id, category_id, variant_id)) > 1:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "A policy can have at most one scope.",
            422,
        )
    policy = PolicyVersion(
        kind=kind,
        terms=deepcopy(terms),
        product_id=product_id,
        category_id=category_id,
        variant_id=variant_id,
        author_user_id=author_user_id,
        status="DRAFT",
    )
    db.add(policy)
    await db.flush()
    return policy


async def update_policy_draft(
    db: AsyncSession,
    *,
    policy_id: UUID,
    expected_version: int,
    terms: dict,
) -> PolicyVersion:
    if not isinstance(terms, dict) or not terms:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Policy terms must be a non-empty object.",
            422,
        )
    _validate_json_value(terms, path="terms")
    policy = await db.scalar(
        select(PolicyVersion).where(PolicyVersion.id == policy_id).with_for_update()
    )
    if policy is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Policy was not found.", 404)
    if policy.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The policy has changed.",
            409,
            current_version=policy.version,
        )
    if policy.status != "DRAFT":
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Only draft policy can be edited.",
            409,
        )
    policy.terms = deepcopy(terms)
    await db.flush()
    return policy


async def validate_policy(
    db: AsyncSession,
    *,
    policy_id: UUID,
    expected_version: int,
) -> PolicyVersion:
    policy = await db.scalar(
        select(PolicyVersion).where(PolicyVersion.id == policy_id).with_for_update()
    )
    if policy is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Policy was not found.", 404)
    if policy.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The policy has changed.",
            409,
            current_version=policy.version,
        )
    if policy.status != "DRAFT":
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Only draft policy can be validated.",
            409,
        )
    if not isinstance(policy.terms, dict):
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Policy terms must be an object.",
            422,
            field_errors=[{"path": "terms", "code": "OBJECT_REQUIRED"}],
        )
    if not policy.terms:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Policy terms must be a non-empty object.",
            422,
        )
    _validate_json_value(policy.terms, path="terms")
    await validate_policy_against_legal_profile(db, policy)
    policy.status = "VALIDATED"
    await db.flush()
    return policy


async def publish_configuration(
    db: AsyncSession,
    *,
    configuration_id: UUID,
    expected_version: int,
    actor_user_id: UUID | None = None,
) -> ConfigurationVersion:
    configuration = await db.scalar(
        select(ConfigurationVersion)
        .where(ConfigurationVersion.id == configuration_id)
        .with_for_update()
    )

    if configuration is None:
        raise AppError(
            ErrorCode.RESOURCE_NOT_FOUND,
            "Configuration was not found.",
            404,
        )

    if configuration.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The configuration has changed.",
            409,
            current_version=configuration.version,
        )

    if configuration.status != "VALIDATED":
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Only validated configuration can be published.",
            409,
        )

    validate_configuration_payload(
        family=configuration.family,
        schema_version=configuration.schema_version,
        payload=configuration.payload,
    )
    await db.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(configuration.family, 0)))
    )

    currently_published = (
        await db.scalars(
            select(ConfigurationVersion)
            .where(
                ConfigurationVersion.family == configuration.family,
                ConfigurationVersion.status == "PUBLISHED",
                ConfigurationVersion.id != configuration.id,
            )
            .with_for_update()
        )
    ).all()

    for previous in currently_published:
        previous.status = "SUPERSEDED"
    if currently_published:
        # Retire the previous row before the partial unique index sees the
        # replacement promotion statement.
        await db.flush()

    configuration.status = "PUBLISHED"
    configuration.effective_at = utcnow()
    if actor_user_id is not None:
        record_audit_event(
            db,
            actor_type="USER",
            actor_user_id=actor_user_id,
            action="configuration.publish",
            object_type="configuration",
            object_id=configuration.id,
            after_diff={
                "family": configuration.family,
                "revision": configuration.revision,
                "status": configuration.status,
            },
        )

    try:
        await db.commit()
    except (IntegrityError, StaleDataError) as exc:
        await db.rollback()
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The configuration has changed.",
            409,
        ) from exc

    await db.refresh(configuration)
    return configuration


async def publish_policy(
    db: AsyncSession,
    *,
    policy_id: UUID,
    expected_version: int,
    actor_user_id: UUID | None = None,
) -> PolicyVersion:
    policy = await db.scalar(
        select(PolicyVersion).where(PolicyVersion.id == policy_id).with_for_update()
    )
    if policy is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Policy was not found.", 404)
    if policy.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The policy has changed.",
            409,
            current_version=policy.version,
        )
    if policy.status != "VALIDATED":
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Only validated policy can be published.",
            409,
        )

    await validate_policy_against_legal_profile(db, policy)
    scope_lock = ":".join(
        [
            policy.kind,
            str(policy.product_id or ""),
            str(policy.category_id or ""),
            str(policy.variant_id or ""),
        ]
    )
    await db.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(scope_lock, 0)))
    )
    previous_versions = (
        await db.scalars(
            select(PolicyVersion)
            .where(
                PolicyVersion.kind == policy.kind,
                PolicyVersion.product_id == policy.product_id,
                PolicyVersion.category_id == policy.category_id,
                PolicyVersion.variant_id == policy.variant_id,
                PolicyVersion.status == "PUBLISHED",
                PolicyVersion.id != policy.id,
            )
            .with_for_update()
        )
    ).all()
    for previous in previous_versions:
        previous.status = "SUPERSEDED"
    if previous_versions:
        await db.flush()

    policy.status = "PUBLISHED"
    policy.effective_at = utcnow()
    if actor_user_id is not None:
        record_audit_event(
            db,
            actor_type="USER",
            actor_user_id=actor_user_id,
            action="policy.publish",
            object_type="policy",
            object_id=policy.id,
            after_diff={"kind": policy.kind, "status": policy.status},
        )
    try:
        await db.commit()
    except (IntegrityError, StaleDataError) as exc:
        await db.rollback()
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The policy has changed.",
            409,
        ) from exc
    await db.refresh(policy)
    return policy


async def configuration_snapshot(db: AsyncSession) -> dict:
    configurations = (
        await db.scalars(
            select(ConfigurationVersion).where(ConfigurationVersion.status == "PUBLISHED")
        )
    ).all()
    policies = (
        await db.scalars(select(PolicyVersion).where(PolicyVersion.status == "PUBLISHED"))
    ).all()

    # deepcopy prevents later ORM changes from altering accepted snapshots.
    return deepcopy(
        {
            "configurations": {
                item.family: {
                    "id": str(item.id),
                    "revision": item.revision,
                    "schema_version": item.schema_version,
                    "payload": item.payload,
                    "effective_at": item.effective_at.isoformat(),
                }
                for item in configurations
            },
            "policies": [
                {
                    "id": str(item.id),
                    "kind": item.kind,
                    "terms": item.terms,
                    "product_id": str(item.product_id) if item.product_id else None,
                    "category_id": str(item.category_id) if item.category_id else None,
                    "variant_id": str(item.variant_id) if item.variant_id else None,
                    "effective_at": item.effective_at.isoformat(),
                }
                for item in policies
            ],
        }
    )


async def list_configurations(
    db: AsyncSession,
    *,
    family: str | None = None,
) -> list[ConfigurationVersion]:
    statement = select(ConfigurationVersion).order_by(
        ConfigurationVersion.family,
        ConfigurationVersion.revision.desc(),
    )
    if family is not None:
        statement = statement.where(ConfigurationVersion.family == family.strip().upper())
    return list((await db.scalars(statement)).all())


async def resolve_policy(
    db: AsyncSession,
    *,
    kind: str,
    variant_id: UUID | None = None,
    product_id: UUID | None = None,
    category_id: UUID | None = None,
    at: datetime | None = None,
) -> tuple[PolicyVersion, str] | None:
    """Resolve the highest-specificity published policy and expose its source."""
    at = at or utcnow()
    candidates = list(
        (
            await db.scalars(
                select(PolicyVersion).where(
                    PolicyVersion.kind == kind,
                    PolicyVersion.status == "PUBLISHED",
                    PolicyVersion.effective_at <= at,
                )
            )
        ).all()
    )
    ranked: list[tuple[int, str, PolicyVersion]] = []
    for policy in candidates:
        if policy.variant_id is not None and policy.variant_id == variant_id:
            ranked.append((4, "VARIANT", policy))
        elif policy.product_id is not None and policy.product_id == product_id:
            ranked.append((3, "PRODUCT", policy))
        elif policy.category_id is not None and policy.category_id == category_id:
            ranked.append((2, "CATEGORY", policy))
        elif (
            policy.variant_id is None
            and policy.product_id is None
            and policy.category_id is None
        ):
            ranked.append((1, "STORE", policy))
    if not ranked:
        return None
    best_rank = max(item[0] for item in ranked)
    matches = [item for item in ranked if item[0] == best_rank]
    if len(matches) != 1:
        raise AppError(
            ErrorCode.POLICY_CONFLICT,
            "More than one equally specific policy applies.",
            409,
        )
    _, source, policy = matches[0]
    return policy, source


async def create_business_profile(
    db: AsyncSession,
    *,
    legal_name: str,
    display_name: str,
    legal_form: str | None,
    registration_id: str | None,
    tax_id: str | None,
    support_email: str,
    support_phone: str | None,
    privacy_email: str,
    address_snapshot: dict,
    currency: str,
    timezone: str,
    actor_user_id: UUID | None = None,
) -> BusinessProfile:
    await db.execute(select(func.pg_advisory_xact_lock(0x42555349)))
    if await db.scalar(
        select(BusinessProfile.id).where(BusinessProfile.lifecycle_state != "ARCHIVED")
    ):
        raise AppError(ErrorCode.VERSION_CONFLICT, "A current business profile exists.", 409)
    if not address_snapshot:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "A legal business address is required.",
            422,
            field_errors=[{"path": "address_snapshot", "code": "REQUIRED"}],
        )
    profile = BusinessProfile(
        legal_name=legal_name.strip(),
        display_name=display_name.strip(),
        legal_form=legal_form,
        registration_id=registration_id,
        tax_id=tax_id,
        support_email=support_email.lower(),
        support_phone=support_phone,
        privacy_email=privacy_email.lower(),
        address_snapshot=deepcopy(address_snapshot),
        currency=currency.upper(),
        timezone=timezone,
        lifecycle_state="SETUP",
    )
    db.add(profile)
    await db.flush()
    if actor_user_id is not None:
        record_audit_event(
            db,
            actor_type="USER",
            actor_user_id=actor_user_id,
            action="business.create",
            object_type="business_profile",
            object_id=profile.id,
            after_diff={"lifecycle_state": "SETUP", "currency": profile.currency},
        )
    return profile


async def update_business_profile(
    db: AsyncSession,
    *,
    profile_id: UUID,
    expected_version: int,
    values: dict,
    actor_user_id: UUID | None = None,
) -> BusinessProfile:
    profile = await db.scalar(
        select(BusinessProfile).where(BusinessProfile.id == profile_id).with_for_update()
    )
    if profile is None or profile.lifecycle_state == "ARCHIVED":
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Business was not found.", 404)
    if profile.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The business profile has changed.",
            409,
            current_version=profile.version,
        )
    next_currency = str(values["currency"]).upper()
    if next_currency != profile.currency:
        has_financial_activity = (
            await db.scalar(select(JournalEntry.id).limit(1)) is not None
            or await db.scalar(select(Expense.id).limit(1)) is not None
        )
        if has_financial_activity:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Currency cannot change after financial activity exists.",
                409,
                field_errors=[{"path": "currency", "code": "IMMUTABLE"}],
            )
    before = {
        "legal_name": profile.legal_name,
        "display_name": profile.display_name,
        "currency": profile.currency,
    }
    for field in (
        "legal_name",
        "display_name",
        "legal_form",
        "registration_id",
        "tax_id",
        "support_email",
        "support_phone",
        "privacy_email",
        "address_snapshot",
        "timezone",
    ):
        setattr(profile, field, deepcopy(values[field]))
    profile.currency = next_currency
    if actor_user_id is not None:
        record_audit_event(
            db,
            actor_type="USER",
            actor_user_id=actor_user_id,
            action="business.update",
            object_type="business_profile",
            object_id=profile.id,
            before_diff=before,
            after_diff={
                "legal_name": profile.legal_name,
                "display_name": profile.display_name,
                "currency": profile.currency,
            },
        )
    await db.flush()
    return profile


async def validate_policy_against_legal_profile(
    db: AsyncSession,
    policy: PolicyVersion,
) -> None:
    legal_profile = await db.scalar(
        select(ConfigurationVersion)
        .where(
            ConfigurationVersion.family == "LEGAL_PROTECTIONS",
            ConfigurationVersion.status == "PUBLISHED",
        )
        .order_by(ConfigurationVersion.revision.desc())
    )

    if legal_profile is None:
        return

    protected = legal_profile.payload.get(policy.kind, {})
    conflicts = [
        key
        for key, protected_value in protected.items()
        if key in policy.terms and policy.terms[key] != protected_value
    ]

    if conflicts:
        raise AppError(
            ErrorCode.POLICY_CONFLICT,
            "The policy conflicts with the protected legal profile.",
            422,
            field_errors=[{"path": f"terms.{key}", "code": "PROTECTED_VALUE"} for key in conflicts],
        )


async def activation_missing_settings(db: AsyncSession) -> list[str]:
    missing: list[str] = []

    owner_with_mfa = await db.scalar(
        select(User.id)
        .join(MfaFactor, MfaFactor.user_id == User.id)
        .where(
            User.account_type == "OWNER",
            User.state == "ACTIVE",
            MfaFactor.verified_at.is_not(None),
            MfaFactor.disabled_at.is_(None),
        )
        .limit(1)
    )
    if owner_with_mfa is None:
        missing.append("OWNER_WITH_MFA")

    profile = await db.scalar(
        select(BusinessProfile).where(BusinessProfile.lifecycle_state != "ARCHIVED")
    )
    if (
        profile is None
        or not profile.legal_name
        or not profile.display_name
        or not profile.support_email
        or not profile.privacy_email
        or not profile.address_snapshot
    ):
        missing.append("LEGAL_PROFILE")

    verified_domain = await db.scalar(
        select(VerifiedDomain.id)
        .where(
            VerifiedDomain.verification_state == "VERIFIED",
            VerifiedDomain.disabled_at.is_(None),
        )
        .limit(1)
    )
    if verified_domain is None:
        missing.append("VERIFIED_FRONTEND_DOMAIN")

    published_configurations = list(
        (
            await db.scalars(
                select(ConfigurationVersion).where(
                    ConfigurationVersion.status == "PUBLISHED"
                )
            )
        ).all()
    )
    published_families = {item.family for item in published_configurations}
    for family in ("PRICES", "TAX", "PRIVACY", "DELIVERY"):
        if family not in published_families:
            missing.append(f"{family}_CONFIGURATION")
            continue
        item = next(row for row in published_configurations if row.family == family)
        try:
            validate_configuration_payload(
                family=item.family,
                schema_version=item.schema_version,
                payload=item.payload,
            )
        except AppError:
            missing.append(f"{family}_CONFIGURATION_INVALID")

    published_policy_kinds = set(
        (
            await db.scalars(select(PolicyVersion.kind).where(PolicyVersion.status == "PUBLISHED"))
        ).all()
    )
    for kind in ("TERMS", "RETURN"):
        if kind not in published_policy_kinds:
            missing.append(f"{kind}_POLICY")

    gate_configuration = await db.scalar(
        select(ConfigurationVersion).where(
            ConfigurationVersion.family == "EXTERNAL_GATES",
            ConfigurationVersion.status == "PUBLISHED",
        )
    )
    gate_payload = gate_configuration.payload if gate_configuration is not None else {}
    required_gates = {"EXT-03", "EXT-04", "EXT-05", "EXT-09"}
    if settings.courier_mode in {"sandbox", "live"}:
        required_gates.add("EXT-01")
    if settings.messaging_mode in {"sandbox", "live"}:
        required_gates.add("EXT-02")
    if settings.meta_mode == "live":
        required_gates.update({"EXT-05", "EXT-08"})
    for gate_id in sorted(required_gates):
        evidence = gate_payload.get(gate_id, {})
        if not isinstance(evidence, dict) or evidence.get("state") != "APPROVED":
            missing.append(f"{gate_id}_GATE")

    geography = await db.scalar(
        select(GeographyVersion.id).where(GeographyVersion.published_at.is_not(None)).limit(1)
    )
    if geography is None:
        missing.append("SERVICEABILITY")

    now = utcnow()
    stock = await db.scalar(
        select(StockBalance.id)
        .join(Variant, Variant.id == StockBalance.variant_id)
        .join(Product, Product.id == Variant.product_id)
        .join(PriceVersion, PriceVersion.variant_id == Variant.id)
        .where(
            Product.status == "ACTIVE",
            Variant.status == "ACTIVE",
            StockBalance.sellable_on_hand
            - StockBalance.cart_held
            - StockBalance.order_allocated
            > 0,
            PriceVersion.valid_from <= now,
            or_(PriceVersion.valid_to.is_(None), PriceVersion.valid_to > now),
        )
        .limit(1)
    )
    if stock is None:
        missing.append("STOCK")

    fulfillment = await db.scalar(
        select(CourierAccount.id)
        .where(
            CourierAccount.enabled.is_(True),
            CourierAccount.verified_at.is_not(None),
        )
        .limit(1)
    )
    if fulfillment is None:
        missing.append("VERIFIED_FULFILLMENT_METHOD")

    return missing


async def activate_store(
    db: AsyncSession,
    *,
    profile_id: UUID,
    expected_version: int,
    actor_user_id: UUID | None = None,
) -> BusinessProfile:
    profile = await db.scalar(
        select(BusinessProfile).where(BusinessProfile.id == profile_id).with_for_update()
    )

    if profile is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Business was not found.", 404)

    if profile.version != expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The business profile has changed.",
            409,
            current_version=profile.version,
        )

    missing = await activation_missing_settings(db)
    if missing:
        raise AppError(
            ErrorCode.SETTINGS_INCOMPLETE,
            "The store cannot be activated.",
            422,
            field_errors=[{"path": item, "code": "REQUIRED_SETTING_MISSING"} for item in missing],
        )

    profile.lifecycle_state = "ACTIVE"
    if actor_user_id is not None:
        record_audit_event(
            db,
            actor_type="USER",
            actor_user_id=actor_user_id,
            action="business.activate",
            object_type="business_profile",
            object_id=profile.id,
            after_diff={"lifecycle_state": profile.lifecycle_state},
        )
    await db.commit()
    await db.refresh(profile)
    return profile
