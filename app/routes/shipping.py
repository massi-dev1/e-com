"""Public geography plus owner-configured courier and delivery pricing APIs."""

import json
from dataclasses import asdict
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import or_, select

from app.common import utcnow
from app.config import settings
from app.dependencies import db_dependency, require
from app.errors import AppError, ErrorCode
from app.events import record_audit_event
from app.integrations.couriers import courier_adapter
from app.models.identity import User
from app.models.orders_shipping import (
    Commune,
    CourierAccount,
    CourierLocationMapping,
    DeliveryRate,
    GeographyVersion,
    PickupPoint,
    ServiceabilityRule,
    Wilaya,
)
from app.permissions import Permission
from app.schemas.orders_shipping import (
    CommuneResponse,
    CourierAccountCreate,
    CourierAccountResponse,
    CourierAccountUpdate,
    CourierTestResponse,
    LocationMappingResponse,
    LocationMappingUpdate,
    LocationMappingWrite,
    PickupPointResponse,
    ServiceabilityResponse,
    ServiceabilityUpdate,
    ServiceabilityWrite,
    ShippingRateResponse,
    ShippingRateUpdate,
    ShippingRateWrite,
    WilayaResponse,
)
from app.security import seal_secret, unseal_secret
from app.services.shipping import assert_local_area

router = APIRouter(tags=["geography and shipping"])

CourierAdmin = Annotated[User, Depends(require(Permission.COURIERS_CONFIGURE))]
RateAdmin = Annotated[User, Depends(require(Permission.SHIPPING_RATES_WRITE))]


async def _current_geography(db) -> GeographyVersion:
    now = utcnow()
    row = await db.scalar(
        select(GeographyVersion)
        .where(
            GeographyVersion.published_at.is_not(None),
            GeographyVersion.valid_from <= now,
            or_(GeographyVersion.valid_to.is_(None), GeographyVersion.valid_to > now),
        )
        .order_by(GeographyVersion.valid_from.desc(), GeographyVersion.id.desc())
        .limit(1)
    )
    if row is None:
        raise AppError(ErrorCode.SETTINGS_INCOMPLETE, "Published geography is unavailable.", 503)
    return row


def _account_payload(row: CourierAccount) -> dict:
    return {
        "id": row.id,
        "adapter_type": row.adapter_type,
        "adapter_version": row.adapter_version,
        "capabilities": row.capabilities,
        "contract_ref": row.contract_ref,
        "callback_identity": row.callback_identity,
        "enabled": row.enabled,
        "verified_at": row.verified_at,
        "has_credentials": row.encrypted_credentials is not None,
        "version": row.version,
    }


def _rate_payload(row: DeliveryRate) -> dict:
    return {field: getattr(row, field) for field in ShippingRateResponse.model_fields}


def _service_payload(row: ServiceabilityRule) -> dict:
    return {field: getattr(row, field) for field in ServiceabilityResponse.model_fields}


def _mapping_payload(row: CourierLocationMapping) -> dict:
    return {field: getattr(row, field) for field in LocationMappingResponse.model_fields}


@router.get("/locations/wilayas", response_model=list[WilayaResponse])
async def list_wilayas(db: db_dependency) -> list[dict]:
    version = await _current_geography(db)
    rows = list(
        (
            await db.scalars(
                select(Wilaya)
                .where(Wilaya.geography_version_id == version.id)
                .order_by(Wilaya.official_code)
            )
        ).all()
    )
    return [
        {
            "id": row.id,
            "stable_id": row.stable_id,
            "official_code": row.official_code,
            "name_ar": row.name_ar,
            "name_fr": row.name_fr,
            "geography_version": version.version_code,
        }
        for row in rows
    ]


@router.get("/locations/communes", response_model=list[CommuneResponse])
async def list_communes(db: db_dependency, wilaya_id: Annotated[UUID, Query()]) -> list[dict]:
    version = await _current_geography(db)
    wilaya = await db.scalar(
        select(Wilaya).where(Wilaya.id == wilaya_id, Wilaya.geography_version_id == version.id)
    )
    if wilaya is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Wilaya was not found.", 404)
    rows = list(
        (
            await db.scalars(
                select(Commune)
                .where(
                    Commune.geography_version_id == version.id,
                    Commune.wilaya_id == wilaya.id,
                )
                .order_by(Commune.official_code)
            )
        ).all()
    )
    return [
        {
            "id": row.id,
            "wilaya_id": row.wilaya_id,
            "stable_id": row.stable_id,
            "official_code": row.official_code,
            "name_ar": row.name_ar,
            "name_fr": row.name_fr,
            "geography_version": version.version_code,
        }
        for row in rows
    ]


@router.get("/shipping/pickup-points", response_model=list[PickupPointResponse])
async def list_pickup_points(db: db_dependency, area_ref: str | None = None) -> list[PickupPoint]:
    query = (
        select(PickupPoint)
        .join(CourierAccount, CourierAccount.id == PickupPoint.courier_account_id)
        .where(PickupPoint.enabled.is_(True), CourierAccount.enabled.is_(True))
        .order_by(PickupPoint.id)
    )
    if area_ref is not None:
        query = query.where(PickupPoint.area_ref == area_ref)
    return list((await db.scalars(query)).all())


@router.get("/admin/courier-accounts", response_model=list[CourierAccountResponse])
async def list_courier_accounts(db: db_dependency, actor: CourierAdmin) -> list[dict]:
    del actor
    rows = list((await db.scalars(select(CourierAccount).order_by(CourierAccount.id))).all())
    return [_account_payload(row) for row in rows]


@router.post(
    "/admin/courier-accounts",
    response_model=CourierAccountResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_courier_account(
    body: CourierAccountCreate, db: db_dependency, actor: CourierAdmin
) -> dict:
    credentials = (
        seal_secret(
            settings.session_secret.get_secret_value(),
            json.dumps(body.credentials, sort_keys=True, separators=(",", ":")),
        )
        if body.credentials is not None
        else None
    )
    row = CourierAccount(
        adapter_type=body.adapter_type,
        adapter_version=body.adapter_version,
        encrypted_credentials=credentials,
        contract_ref=body.contract_ref,
        callback_identity=body.callback_identity,
        enabled=False,
    )
    db.add(row)
    await db.flush()
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="courier.account.create",
        object_type="courier_account",
        object_id=row.id,
    )
    await db.commit()
    return _account_payload(row)


@router.get("/admin/courier-accounts/{account_id}", response_model=CourierAccountResponse)
async def get_courier_account(account_id: UUID, db: db_dependency, actor: CourierAdmin) -> dict:
    del actor
    row = await db.get(CourierAccount, account_id)
    if row is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Courier account was not found.", 404)
    return _account_payload(row)


@router.patch("/admin/courier-accounts/{account_id}", response_model=CourierAccountResponse)
async def update_courier_account(
    account_id: UUID,
    body: CourierAccountUpdate,
    db: db_dependency,
    actor: CourierAdmin,
) -> dict:
    row = await db.scalar(
        select(CourierAccount).where(CourierAccount.id == account_id).with_for_update()
    )
    if row is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Courier account was not found.", 404)
    if row.version != body.expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "Courier account has changed.",
            409,
            current_version=row.version,
        )
    if body.enabled is True and row.verified_at is None:
        raise AppError(ErrorCode.SETTINGS_INCOMPLETE, "Test this account before enabling it.", 409)
    if body.credentials is not None:
        row.encrypted_credentials = seal_secret(
            settings.session_secret.get_secret_value(),
            json.dumps(body.credentials, sort_keys=True, separators=(",", ":")),
        )
        row.verified_at = None
        row.enabled = False
    for field in ("contract_ref", "callback_identity", "enabled"):
        value = getattr(body, field)
        if value is not None:
            setattr(row, field, value)
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="courier.account.update",
        object_type="courier_account",
        object_id=row.id,
    )
    await db.commit()
    return _account_payload(row)


@router.post("/admin/courier-accounts/{account_id}/test", response_model=CourierTestResponse)
async def test_courier_account(account_id: UUID, db: db_dependency, actor: CourierAdmin) -> dict:
    row = await db.scalar(
        select(CourierAccount).where(CourierAccount.id == account_id).with_for_update()
    )
    if row is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Courier account was not found.", 404)
    if row.encrypted_credentials is not None:
        try:
            json.loads(
                unseal_secret(settings.session_secret.get_secret_value(), row.encrypted_credentials)
            )
        except (ValueError, json.JSONDecodeError) as exc:
            raise AppError(
                ErrorCode.SETTINGS_INCOMPLETE, "Courier credentials cannot be read.", 409
            ) from exc
    adapter = courier_adapter(row.adapter_type)
    details = await adapter.validate_credentials()
    capabilities = asdict(adapter.capabilities())
    row.capabilities = capabilities
    row.verified_at = utcnow()
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="courier.account.test",
        object_type="courier_account",
        object_id=row.id,
        after_diff={"verified": True, "capabilities": capabilities},
    )
    await db.commit()
    return {"verified": True, "capabilities": capabilities, "details": details}


@router.delete("/admin/courier-accounts/{account_id}", status_code=204)
async def disable_courier_account(account_id: UUID, db: db_dependency, actor: CourierAdmin) -> None:
    row = await db.scalar(
        select(CourierAccount).where(CourierAccount.id == account_id).with_for_update()
    )
    if row is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Courier account was not found.", 404)
    row.enabled = False
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="courier.account.disable",
        object_type="courier_account",
        object_id=row.id,
    )
    await db.commit()


@router.get("/admin/shipping-rates", response_model=list[ShippingRateResponse])
async def list_shipping_rates(db: db_dependency, actor: RateAdmin) -> list[dict]:
    del actor
    return [
        _rate_payload(row)
        for row in (await db.scalars(select(DeliveryRate).order_by(DeliveryRate.id))).all()
    ]


@router.post("/admin/shipping-rates", response_model=ShippingRateResponse, status_code=201)
async def create_shipping_rate(
    body: ShippingRateWrite, db: db_dependency, actor: RateAdmin
) -> dict:
    await assert_local_area(db, area_id=body.destination_area_id)
    values = body.model_dump()
    values["currency"] = body.currency.upper()
    row = DeliveryRate(**values)
    db.add(row)
    await db.flush()
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="shipping.rate.create",
        object_type="delivery_rate",
        object_id=row.id,
    )
    await db.commit()
    return _rate_payload(row)


@router.patch("/admin/shipping-rates/{rate_id}", response_model=ShippingRateResponse)
async def update_shipping_rate(
    rate_id: UUID, body: ShippingRateUpdate, db: db_dependency, actor: RateAdmin
) -> dict:
    row = await db.scalar(select(DeliveryRate).where(DeliveryRate.id == rate_id).with_for_update())
    if row is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Shipping rate was not found.", 404)
    if row.version != body.expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "Shipping rate has changed.",
            409,
            current_version=row.version,
        )
    await assert_local_area(db, area_id=body.destination_area_id)
    for field, value in body.model_dump(exclude={"expected_version"}).items():
        setattr(row, field, value.upper() if field == "currency" else value)
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="shipping.rate.update",
        object_type="delivery_rate",
        object_id=row.id,
    )
    await db.commit()
    return _rate_payload(row)


@router.delete("/admin/shipping-rates/{rate_id}", status_code=204)
async def disable_shipping_rate(rate_id: UUID, db: db_dependency, actor: RateAdmin) -> None:
    row = await db.scalar(select(DeliveryRate).where(DeliveryRate.id == rate_id).with_for_update())
    if row is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Shipping rate was not found.", 404)
    row.state = "DISABLED"
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="shipping.rate.disable",
        object_type="delivery_rate",
        object_id=row.id,
    )
    await db.commit()


@router.get("/admin/serviceability", response_model=list[ServiceabilityResponse])
async def list_serviceability(db: db_dependency, actor: RateAdmin) -> list[dict]:
    del actor
    return [
        _service_payload(row)
        for row in (
            await db.scalars(select(ServiceabilityRule).order_by(ServiceabilityRule.id))
        ).all()
    ]


@router.post("/admin/serviceability", response_model=ServiceabilityResponse, status_code=201)
async def create_serviceability(
    body: ServiceabilityWrite, db: db_dependency, actor: RateAdmin
) -> dict:
    await assert_local_area(db, area_id=body.destination_area_id)
    row = ServiceabilityRule(**body.model_dump())
    db.add(row)
    await db.flush()
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="shipping.serviceability.create",
        object_type="serviceability_rule",
        object_id=row.id,
    )
    await db.commit()
    return _service_payload(row)


@router.patch("/admin/serviceability/{rule_id}", response_model=ServiceabilityResponse)
async def update_serviceability(
    rule_id: UUID, body: ServiceabilityUpdate, db: db_dependency, actor: RateAdmin
) -> dict:
    row = await db.scalar(
        select(ServiceabilityRule).where(ServiceabilityRule.id == rule_id).with_for_update()
    )
    if row is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Serviceability rule was not found.", 404)
    if row.version != body.expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "Serviceability rule has changed.",
            409,
            current_version=row.version,
        )
    await assert_local_area(db, area_id=body.destination_area_id)
    for field, value in body.model_dump(exclude={"expected_version"}).items():
        setattr(row, field, value)
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="shipping.serviceability.update",
        object_type="serviceability_rule",
        object_id=row.id,
    )
    await db.commit()
    return _service_payload(row)


@router.delete("/admin/serviceability/{rule_id}", status_code=204)
async def disable_serviceability(rule_id: UUID, db: db_dependency, actor: RateAdmin) -> None:
    row = await db.scalar(
        select(ServiceabilityRule).where(ServiceabilityRule.id == rule_id).with_for_update()
    )
    if row is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Serviceability rule was not found.", 404)
    row.state = "DISABLED"
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="shipping.serviceability.disable",
        object_type="serviceability_rule",
        object_id=row.id,
    )
    await db.commit()


@router.get("/admin/location-mappings", response_model=list[LocationMappingResponse])
async def list_location_mappings(db: db_dependency, actor: CourierAdmin) -> list[dict]:
    del actor
    return [
        _mapping_payload(row)
        for row in (
            await db.scalars(select(CourierLocationMapping).order_by(CourierLocationMapping.id))
        ).all()
    ]


@router.post(
    "/admin/location-mappings", response_model=LocationMappingResponse, status_code=201
)
async def create_location_mapping(
    body: LocationMappingWrite, db: db_dependency, actor: CourierAdmin
) -> dict:
    await assert_local_area(
        db, area_id=body.local_area_id, geography_version_id=body.geography_version_id
    )
    if await db.get(CourierAccount, body.courier_account_id) is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Courier account was not found.", 404)
    row = CourierLocationMapping(**body.model_dump())
    db.add(row)
    await db.flush()
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="courier.mapping.create",
        object_type="courier_location_mapping",
        object_id=row.id,
    )
    await db.commit()
    return _mapping_payload(row)


@router.patch(
    "/admin/location-mappings/{mapping_id}", response_model=LocationMappingResponse
)
async def update_location_mapping(
    mapping_id: UUID, body: LocationMappingUpdate, db: db_dependency, actor: CourierAdmin
) -> dict:
    row = await db.scalar(
        select(CourierLocationMapping)
        .where(CourierLocationMapping.id == mapping_id)
        .with_for_update()
    )
    if row is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Location mapping was not found.", 404)
    if row.version != body.expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "Location mapping has changed.",
            409,
            current_version=row.version,
        )
    await assert_local_area(
        db, area_id=body.local_area_id, geography_version_id=body.geography_version_id
    )
    for field, value in body.model_dump(exclude={"expected_version"}).items():
        setattr(row, field, value)
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="courier.mapping.update",
        object_type="courier_location_mapping",
        object_id=row.id,
    )
    await db.commit()
    return _mapping_payload(row)


@router.delete("/admin/location-mappings/{mapping_id}", status_code=204)
async def retire_location_mapping(mapping_id: UUID, db: db_dependency, actor: CourierAdmin) -> None:
    row = await db.scalar(
        select(CourierLocationMapping)
        .where(CourierLocationMapping.id == mapping_id)
        .with_for_update()
    )
    if row is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Location mapping was not found.", 404)
    row.valid_to = utcnow()
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor.id,
        action="courier.mapping.retire",
        object_type="courier_location_mapping",
        object_id=row.id,
    )
    await db.commit()
