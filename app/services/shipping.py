"""Versioned geography imports and shipping configuration helpers."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError, ErrorCode
from app.models.orders_shipping import Commune, GeographyVersion, Wilaya


def read_geography_document(path: Path) -> dict:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("geography file must be valid UTF-8 JSON") from exc
    required = {"source", "version_code", "valid_from", "wilayas"}
    if not isinstance(document, dict) or not required.issubset(document):
        raise ValueError("geography document is missing required fields")
    if not isinstance(document["wilayas"], list) or not document["wilayas"]:
        raise ValueError("geography document must contain wilayas")
    seen_wilaya: set[str] = set()
    seen_commune: set[str] = set()
    for wilaya in document["wilayas"]:
        if not {"stable_id", "official_code", "name_ar", "name_fr", "communes"}.issubset(wilaya):
            raise ValueError("wilaya entry is incomplete")
        if wilaya["official_code"] in seen_wilaya:
            raise ValueError("duplicate wilaya official code")
        seen_wilaya.add(wilaya["official_code"])
        for commune in wilaya["communes"]:
            if not {"stable_id", "official_code", "name_ar", "name_fr"}.issubset(commune):
                raise ValueError("commune entry is incomplete")
            if commune["official_code"] in seen_commune:
                raise ValueError("duplicate commune official code")
            seen_commune.add(commune["official_code"])
    return document


def _datetime(value: str | None) -> datetime | None:
    if value is None:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("geography timestamps must include a timezone")
    return parsed


async def import_geography(db: AsyncSession, document: dict) -> GeographyVersion:
    existing = await db.scalar(
        select(GeographyVersion).where(
            GeographyVersion.source == document["source"],
            GeographyVersion.version_code == document["version_code"],
        )
    )
    if existing is not None:
        return existing
    version = GeographyVersion(
        source=str(document["source"]),
        version_code=str(document["version_code"]),
        valid_from=_datetime(document["valid_from"]),
        valid_to=_datetime(document.get("valid_to")),
        published_at=_datetime(document.get("published_at")),
    )
    if version.valid_from is None:
        raise ValueError("valid_from is required")
    db.add(version)
    await db.flush()
    for item in document["wilayas"]:
        wilaya = Wilaya(
            geography_version_id=version.id,
            stable_id=str(item["stable_id"]),
            official_code=str(item["official_code"]),
            name_ar=str(item["name_ar"]),
            name_fr=str(item["name_fr"]),
            valid_from=_datetime(item.get("valid_from")),
            valid_to=_datetime(item.get("valid_to")),
        )
        db.add(wilaya)
        await db.flush()
        for child in item["communes"]:
            db.add(
                Commune(
                    geography_version_id=version.id,
                    wilaya_id=wilaya.id,
                    stable_id=str(child["stable_id"]),
                    official_code=str(child["official_code"]),
                    name_ar=str(child["name_ar"]),
                    name_fr=str(child["name_fr"]),
                    valid_from=_datetime(child.get("valid_from")),
                    valid_to=_datetime(child.get("valid_to")),
                )
            )
    await db.flush()
    return version


async def assert_local_area(db: AsyncSession, *, area_id, geography_version_id=None) -> None:
    commune = await db.scalar(select(Commune).where(Commune.id == area_id))
    wilaya = await db.scalar(select(Wilaya).where(Wilaya.id == area_id))
    row = commune or wilaya
    if row is None or (
        geography_version_id is not None and row.geography_version_id != geography_version_id
    ):
        raise AppError(ErrorCode.VALIDATION_ERROR, "Local geography area is invalid.", 422)
