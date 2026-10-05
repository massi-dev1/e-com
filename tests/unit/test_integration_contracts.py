"""Contract checks for supported external-integration interfaces."""

from uuid import uuid4

import pytest

from app.config import settings
from app.errors import AppError, ErrorCode
from app.integrations.couriers import ManualCourierAdapter
from app.integrations.messaging import TestMessageSender as MessageFake
from app.integrations.meta import DisabledMetaAdapter
from app.integrations.pdf import PdfRenderer
from app.integrations.pdf import TestPdfRenderer as PdfFake
from app.integrations.storage import (
    PrivateObjectStorage,
)
from app.integrations.storage import (
    TestPrivateObjectStorage as StorageFake,
)


async def _assert_private_storage_contract(storage: PrivateObjectStorage) -> None:
    object_key = f"contract-tests/{uuid4()}"
    content = b"private test content"

    await storage.put(object_key, content, content_type="application/octet-stream")
    assert await storage.get(object_key) == content

    await storage.delete(object_key)
    with pytest.raises(AppError) as error:
        await storage.get(object_key)
    assert error.value.code == ErrorCode.RESOURCE_NOT_FOUND
    assert error.value.http_status == 404


def _assert_pdf_renderer_contract(renderer: PdfRenderer) -> None:
    first = renderer.render_html("<p>controlled test input</p>")
    second = renderer.render_html("<p>different input</p>")

    assert first.startswith(b"%PDF-")
    assert first.endswith(b"%%EOF\n")
    assert first == second
    xref_offset = int(first.rsplit(b"startxref\n", maxsplit=1)[1].splitlines()[0])
    assert first[xref_offset : xref_offset + 4] == b"xref"


@pytest.mark.asyncio
async def test_private_storage_adapter_satisfies_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "storage_mode", "test")
    storage = StorageFake()

    await _assert_private_storage_contract(storage)


@pytest.mark.asyncio
async def test_private_storage_adapter_rejects_disabled_and_live_modes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = StorageFake()
    for mode in ("disabled", "live"):
        monkeypatch.setattr(settings, "storage_mode", mode)
        with pytest.raises(AppError) as error:
            await storage.put("private/object", b"secret", content_type="text/plain")
        assert error.value.code == ErrorCode.DEPENDENCY_UNAVAILABLE
        assert error.value.http_status == 503


def test_pdf_test_adapter_satisfies_renderer_contract() -> None:
    _assert_pdf_renderer_contract(PdfFake())


@pytest.mark.asyncio
async def test_message_sender_contract_is_test_mode_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sender = MessageFake()
    challenge_id = uuid4()
    arguments = {
        "destination": "+2135550100",
        "template": "otp",
        "secret": "123456",
        "challenge_id": challenge_id,
    }

    monkeypatch.setattr(settings, "messaging_mode", "test")
    await sender.send(**arguments)
    assert sender.messages[-1].destination == arguments["destination"]
    assert sender.messages[-1].template == arguments["template"]
    assert sender.messages[-1].secret == arguments["secret"]
    assert sender.messages[-1].challenge_id == challenge_id

    for mode in ("disabled", "live"):
        monkeypatch.setattr(settings, "messaging_mode", mode)
        with pytest.raises(AppError) as error:
            await sender.send(**arguments)
        assert error.value.code == ErrorCode.DEPENDENCY_UNAVAILABLE
        assert error.value.http_status == 503


@pytest.mark.asyncio
async def test_manual_courier_advertises_and_enforces_capability_gaps() -> None:
    adapter = ManualCourierAdapter()
    assert not any(vars(adapter.capabilities()).values())
    assert await adapter.validate_credentials() == {
        "mode": "manual",
        "account": "manual",
    }
    with pytest.raises(AppError) as error:
        await adapter.create_shipment({}, "operation-1")
    assert error.value.code == ErrorCode.DEPENDENCY_UNAVAILABLE


@pytest.mark.asyncio
async def test_disabled_meta_adapter_never_accepts_events() -> None:
    adapter = DisabledMetaAdapter()
    assert adapter.capabilities() == {"send_events": False}
    with pytest.raises(AppError) as error:
        await adapter.send_event(
            event_id="event-1",
            event_name="Purchase",
            payload={},
            consent_evidence_ref="consent-1",
        )
    assert error.value.code == ErrorCode.DEPENDENCY_UNAVAILABLE
