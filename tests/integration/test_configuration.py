"""Integration tests for versioned configuration publication and snapshots."""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common import utcnow
from app.database import SessionLocal
from app.errors import AppError, ErrorCode
from app.models.configuration import (
    BusinessProfile,
    ConfigurationVersion,
)
from app.services.configuration import (
    activate_store,
    configuration_snapshot,
    create_configuration_draft,
    create_policy_draft,
    publish_configuration,
    publish_policy,
    update_configuration_draft,
    validate_configuration,
    validate_policy,
)


def _validated_configuration(
    *,
    family: str,
    revision: int = 1,
    payload: dict | None = None,
) -> ConfigurationVersion:
    """Build a valid-to-publish row without relying on missing draft APIs."""
    return ConfigurationVersion(
        family=family,
        revision=revision,
        schema_version="1",
        payload=payload or {"currency": "DZD", "enabled": True},
        status="VALIDATED",
    )


@pytest.mark.asyncio
async def test_publish_supersedes_but_preserves_previous_revision(
    db_session: AsyncSession,
) -> None:
    """Publishing a later revision changes old status, not old data history."""
    family = f"TEST_{uuid4().hex}"
    first = _validated_configuration(family=family)
    db_session.add(first)
    await db_session.flush()

    # Version 1 is the expected version from MutableMixin; publication records
    # an effective time and advances the optimistic-lock version.
    published_first = await publish_configuration(
        db_session,
        configuration_id=first.id,
        expected_version=first.version,
    )
    assert published_first.status == "PUBLISHED"
    assert published_first.effective_at is not None
    assert published_first.version > 1

    second = _validated_configuration(
        family=family,
        revision=2,
        payload={"currency": "DZD", "enabled": False},
    )
    db_session.add(second)
    await db_session.flush()
    published_second = await publish_configuration(
        db_session,
        configuration_id=second.id,
        expected_version=second.version,
    )

    # The previous row is no longer current, but remains queryable as history.
    assert published_second.status == "PUBLISHED"
    stored_revisions = list(
        (
            await db_session.scalars(
                select(ConfigurationVersion)
                .where(ConfigurationVersion.family == family)
                .order_by(ConfigurationVersion.revision)
            )
        ).all()
    )
    assert [(row.revision, row.status) for row in stored_revisions] == [
        (1, "SUPERSEDED"),
        (2, "PUBLISHED"),
    ]


@pytest.mark.asyncio
async def test_publish_rejects_stale_expected_version(
    db_session: AsyncSession,
) -> None:
    """A caller with an out-of-date version cannot publish a draft."""
    configuration = _validated_configuration(family=f"TEST_{uuid4().hex}")
    db_session.add(configuration)
    await db_session.flush()

    with pytest.raises(AppError) as conflict:
        await publish_configuration(
            db_session,
            configuration_id=configuration.id,
            expected_version=configuration.version + 1,
        )

    assert conflict.value.code == ErrorCode.VERSION_CONFLICT
    assert conflict.value.http_status == 409
    assert conflict.value.current_version == configuration.version
    await db_session.refresh(configuration)
    assert configuration.status == "VALIDATED"


@pytest.mark.asyncio
async def test_at001_activation_reports_named_missing_settings(
    db_session: AsyncSession,
) -> None:
    profile = BusinessProfile(
        legal_name="Test merchant",
        display_name="Test store",
        support_email="support@example.test",
        privacy_email="privacy@example.test",
        address_snapshot={"city": "Alger"},
        currency="DZD",
        lifecycle_state="SETUP",
    )
    db_session.add(profile)
    await db_session.flush()

    with pytest.raises(AppError) as blocked:
        await activate_store(
            db_session,
            profile_id=profile.id,
            expected_version=profile.version,
        )

    missing = {error["path"] for error in blocked.value.field_errors}
    assert blocked.value.code == ErrorCode.SETTINGS_INCOMPLETE
    assert {
        "OWNER_WITH_MFA",
        "PRICES_CONFIGURATION",
        "TAX_CONFIGURATION",
        "PRIVACY_CONFIGURATION",
        "DELIVERY_CONFIGURATION",
        "TERMS_POLICY",
        "RETURN_POLICY",
        "SERVICEABILITY",
        "VERIFIED_FULFILLMENT_METHOD",
    } <= missing
    await db_session.refresh(profile)
    assert profile.lifecycle_state == "SETUP"


@pytest.mark.asyncio
async def test_at003_policy_validation_rejects_protected_conflict(
    db_session: AsyncSession,
) -> None:
    protections = ConfigurationVersion(
        family="LEGAL_PROTECTIONS",
        revision=1,
        schema_version="1",
        payload={"RETURN": {"refund_cap_minor": 5000}},
        status="PUBLISHED",
        effective_at=utcnow(),
    )
    db_session.add(protections)
    await db_session.flush()

    policy = await create_policy_draft(
        db_session,
        kind="RETURN",
        terms={"refund_cap_minor": 1000},
    )
    with pytest.raises(AppError) as conflict:
        await validate_policy(
            db_session,
            policy_id=policy.id,
            expected_version=policy.version,
        )

    assert conflict.value.code == ErrorCode.POLICY_CONFLICT
    assert conflict.value.field_errors == [
        {"path": "terms.refund_cap_minor", "code": "PROTECTED_VALUE"}
    ]
    await db_session.refresh(policy)
    assert policy.status == "DRAFT"


@pytest.mark.asyncio
async def test_at002_published_change_does_not_mutate_captured_snapshot(
    db_session: AsyncSession,
) -> None:
    family = f"DELIVERY_{uuid4().hex}"
    original = ConfigurationVersion(
        family=family,
        revision=1,
        schema_version="1",
        payload={"customer_charge_minor": 500},
        status="PUBLISHED",
        effective_at=utcnow(),
    )
    db_session.add(original)
    await db_session.flush()
    accepted_snapshot = await configuration_snapshot(db_session)

    replacement = ConfigurationVersion(
        family=family,
        revision=2,
        schema_version="1",
        payload={"customer_charge_minor": 700},
        status="VALIDATED",
    )
    db_session.add(replacement)
    await db_session.flush()
    await publish_configuration(
        db_session,
        configuration_id=replacement.id,
        expected_version=replacement.version,
    )

    latest_snapshot = await configuration_snapshot(db_session)
    assert accepted_snapshot["configurations"][family]["payload"]["customer_charge_minor"] == 500
    assert latest_snapshot["configurations"][family]["payload"]["customer_charge_minor"] == 700


@pytest.mark.asyncio
async def test_configuration_draft_validate_publish_lifecycle(
    db_session: AsyncSession,
) -> None:
    draft = await create_configuration_draft(
        db_session,
        family=f"TEST_{uuid4().hex}",
        schema_version="1",
        payload={"enabled": True},
        change_reason="Initial configuration",
    )
    draft = await update_configuration_draft(
        db_session,
        configuration_id=draft.id,
        expected_version=draft.version,
        payload={"enabled": True, "revision_note": "Reviewed"},
    )
    validated = await validate_configuration(
        db_session,
        configuration_id=draft.id,
        expected_version=draft.version,
    )
    assert validated.status == "VALIDATED"

    published = await publish_configuration(
        db_session,
        configuration_id=validated.id,
        expected_version=validated.version,
    )
    assert published.status == "PUBLISHED"
    assert published.effective_at is not None


@pytest.mark.asyncio
async def test_policy_validate_publish_lifecycle(
    db_session: AsyncSession,
) -> None:
    policy = await create_policy_draft(
        db_session,
        kind=f"TEST_{uuid4().hex}",
        terms={"enabled": True},
    )
    validated = await validate_policy(
        db_session,
        policy_id=policy.id,
        expected_version=policy.version,
    )
    published = await publish_policy(
        db_session,
        policy_id=validated.id,
        expected_version=validated.version,
    )
    assert published.status == "PUBLISHED"
    assert published.effective_at is not None


@pytest.mark.asyncio
async def test_configuration_snapshot_is_detached_from_persisted_payload(
    db_session: AsyncSession,
) -> None:
    """Editing a returned snapshot cannot mutate the saved configuration."""
    family = f"TEST_{uuid4().hex}"
    configuration = ConfigurationVersion(
        family=family,
        revision=1,
        schema_version="1",
        payload={"currency": "DZD", "nested": {"tax_rate": 19}},
        status="PUBLISHED",
        effective_at=utcnow(),
    )
    db_session.add(configuration)
    await db_session.flush()

    snapshot = await configuration_snapshot(db_session)
    snapshot["configurations"][family]["payload"]["nested"]["tax_rate"] = 0

    # configuration_snapshot deep-copies its result. A second read therefore
    # returns the unchanged database value, suitable for immutable order data.
    fresh_snapshot = await configuration_snapshot(db_session)
    assert fresh_snapshot["configurations"][family]["payload"]["nested"]["tax_rate"] == 19


@pytest.mark.asyncio
async def test_at004_concurrent_publication_allows_only_one_same_version_winner(
    migrated_test_database: None,
) -> None:
    """Two independent sessions racing on one version produce one winner.

    This intentionally does not use ``db_session``: that fixture gives one
    connection with a rollback transaction. Independent sessions exercise the
    PostgreSQL row lock and optimistic version check under a real race.
    """
    family = f"AT004_{uuid4().hex}"
    async with SessionLocal() as setup_session:
        configuration = _validated_configuration(family=family)
        setup_session.add(configuration)
        await setup_session.commit()
        configuration_id = configuration.id
        expected_version = configuration.version

    async def publish_from_independent_session() -> tuple[str, object]:
        """Attempt publication using a newly allocated AsyncSession."""
        async with SessionLocal() as session:
            try:
                published = await publish_configuration(
                    session,
                    configuration_id=configuration_id,
                    expected_version=expected_version,
                )
                return "published", published
            except AppError as exc:
                return "rejected", exc

    try:
        # Both calls carry the same expected version. PostgreSQL serializes the
        # row lock; after the winner commits, the other request must conflict.
        outcomes = await asyncio.gather(
            publish_from_independent_session(),
            publish_from_independent_session(),
        )

        winners = [result for kind, result in outcomes if kind == "published"]
        rejections = [result for kind, result in outcomes if kind == "rejected"]
        assert len(winners) == 1
        assert len(rejections) == 1
        assert isinstance(rejections[0], AppError)
        assert rejections[0].code == ErrorCode.VERSION_CONFLICT
    finally:
        # This test commits independently to expose the race, so explicitly
        # remove its uniquely named fixture row instead of relying on rollback.
        async with SessionLocal() as cleanup_session:
            await cleanup_session.execute(
                delete(ConfigurationVersion).where(ConfigurationVersion.family == family)
            )
            await cleanup_session.commit()
