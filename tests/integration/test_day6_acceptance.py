"""PostgreSQL acceptance evidence for Day 6 engagement and reporting."""

from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common import utcnow
from app.config import settings
from app.errors import AppError, ErrorCode
from app.integrations.storage import private_object_storage
from app.main import app
from app.models.catalog_inventory import (
    Category,
    Product,
    StockBalance,
    StockLocation,
    Variant,
)
from app.models.engagement import (
    Document,
    MarketingEvent,
    ProductSuggestion,
)
from app.models.finance import Expense
from app.models.governance import JobRun, OutboxEvent
from app.models.identity import Customer, User
from app.models.orders_shipping import CourierAccount, Order, Shipment
from app.services import documents, engagement, finance, reporting
from tests.integration.test_day4_acceptance import _checkout_graph, _submit


async def _engagement_graph(db: AsyncSession) -> dict:
    user = User(
        email=f"day6-{uuid4()}@example.test",
        account_type="CUSTOMER",
        state="ACTIVE",
        security_version=1,
    )
    category = Category(status="ACTIVE", label_ar="اختبار", label_fr="Test")
    location = StockLocation(code=f"D6-{uuid4()}", state="ACTIVE", is_default=False)
    db.add_all([user, category, location])
    await db.flush()
    customer = Customer(registered_user_id=user.id, preferred_locale="ar", state="ACTIVE")
    product = Product(category_id=category.id, status="ACTIVE")
    db.add_all([customer, product])
    await db.flush()
    variant = Variant(
        product_id=product.id,
        sku=f"D6-{uuid4()}",
        option_values={"size": str(uuid4())},
        status="ACTIVE",
    )
    db.add(variant)
    await db.flush()
    balance = StockBalance(
        variant_id=variant.id,
        location_id=location.id,
        sellable_on_hand=0,
        quarantine=0,
        cart_held=0,
        order_allocated=0,
        in_transit=0,
        valuation_state="UNKNOWN",
    )
    db.add(balance)
    await db.flush()
    return {
        "user": user,
        "customer": customer,
        "product": product,
        "variant": variant,
        "balance": balance,
    }


@pytest.mark.asyncio
async def test_at_079_restock_is_one_shot_and_resubscription_is_explicit(
    db_session: AsyncSession,
) -> None:
    graph = await _engagement_graph(db_session)
    subscription = await engagement.set_restock_subscription(
        db_session,
        customer_id=graph["customer"].id,
        variant_id=graph["variant"].id,
        active=True,
    )
    graph["balance"].sellable_on_hand = 1
    first = await engagement.queue_restock_notifications(
        db_session, variant_id=graph["variant"].id, source_event_id=uuid4()
    )
    duplicate = await engagement.queue_restock_notifications(
        db_session, variant_id=graph["variant"].id, source_event_id=uuid4()
    )
    assert len(first) == 1
    assert duplicate == []

    await engagement.deliver_notification_intent(db_session, intent_id=first[0].id)
    assert subscription.state == "NOTIFIED"
    assert subscription.provider_accepted_at is not None
    await engagement.record_notification_delivery_failure(
        db_session, intent_id=first[0].id, error_code="LATER_PROVIDER_FAILURE"
    )
    assert subscription.state == "NOTIFIED"
    assert subscription.notification_state == "DELIVERY_FAILED"

    graph["balance"].sellable_on_hand = 0
    await engagement.set_restock_subscription(
        db_session,
        customer_id=graph["customer"].id,
        variant_id=graph["variant"].id,
        active=True,
    )
    graph["balance"].sellable_on_hand = 1
    resubscribed = await engagement.queue_restock_notifications(
        db_session, variant_id=graph["variant"].id, source_event_id=uuid4()
    )
    assert len(resubscribed) == 1
    assert resubscribed[0].id != first[0].id


@pytest.mark.asyncio
async def test_engagement_consent_suggestion_wishlist_and_encrypted_push_lifecycles(
    db_session: AsyncSession,
) -> None:
    graph = await _engagement_graph(db_session)
    liked = await engagement.set_wishlist(
        db_session,
        customer_id=graph["customer"].id,
        product_id=graph["product"].id,
        active=True,
    )
    replay = await engagement.set_wishlist(
        db_session,
        customer_id=graph["customer"].id,
        product_id=graph["product"].id,
        active=True,
    )
    assert replay.id == liked.id
    removed = await engagement.set_wishlist(
        db_session,
        customer_id=graph["customer"].id,
        product_id=graph["product"].id,
        active=False,
    )
    assert removed.state == "REMOVED"

    suggestion = await engagement.create_suggestion(
        db_session,
        subject="Please add this product",
        media_refs=["private-media:test"],
        customer_id=graph["customer"].id,
        guest_session_id=None,
    )
    assert await db_session.get(ProductSuggestion, suggestion.id) is suggestion
    assert suggestion.status == "SUBMITTED"

    await engagement.record_consent(
        db_session,
        subject_type="CUSTOMER",
        subject_id=graph["customer"].id,
        session_id=None,
        purpose="MARKETING",
        action="GRANT",
        document_version="v1",
        evidence_ref="grant",
    )
    revoked = await engagement.record_consent(
        db_session,
        subject_type="CUSTOMER",
        subject_id=graph["customer"].id,
        session_id=None,
        purpose="MARKETING",
        action="REVOKE",
        document_version="v1",
        evidence_ref="revoke",
    )
    assert (
        await engagement.current_consent(
            db_session,
            subject_type="CUSTOMER",
            subject_id=graph["customer"].id,
            purpose="MARKETING",
        )
        is revoked
    )

    endpoint = "https://push.example.test/subscription/secret"
    push = await engagement.register_push_subscription(
        db_session,
        customer_id=graph["customer"].id,
        endpoint=endpoint,
        keys={"p256dh": "key", "auth": "auth"},
    )
    same = await engagement.register_push_subscription(
        db_session,
        customer_id=graph["customer"].id,
        endpoint=endpoint,
        keys={"p256dh": "key-2", "auth": "auth-2"},
    )
    assert same.id == push.id
    assert endpoint not in same.encrypted_endpoint
    assert same.endpoint_hash


@pytest.mark.asyncio
async def test_at_080_087_marketing_quota_and_redis_do_not_consume_authentication_capacity(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph = await _engagement_graph(db_session)

    def unavailable_redis():
        raise ConnectionError("redis unavailable")

    monkeypatch.setattr("app.redis_client.get_redis", unavailable_redis)
    recipient = graph["customer"].id
    first = await engagement.create_notification_intent(
        db_session,
        recipient_type="CUSTOMER",
        recipient_id=recipient,
        channel="EMAIL",
        purpose="PROMOTION",
        source_event_type="ANNOUNCEMENT",
        source_event_id=uuid4(),
        locale="xx",
        template_version="marketing-v1",
        quota_class="MARKETING",
        consent_purpose="MARKETING",
        daily_quota=1,
    )
    flooded = await engagement.create_notification_intent(
        db_session,
        recipient_type="CUSTOMER",
        recipient_id=recipient,
        channel="EMAIL",
        purpose="PROMOTION",
        source_event_type="ANNOUNCEMENT",
        source_event_id=uuid4(),
        locale="ar",
        template_version="marketing-v1",
        quota_class="MARKETING",
        consent_purpose="MARKETING",
        daily_quota=1,
    )
    authentication = await engagement.create_notification_intent(
        db_session,
        recipient_type="CUSTOMER",
        recipient_id=recipient,
        channel="SMS",
        purpose="OTP",
        source_event_type="OTP_REQUESTED",
        source_event_id=uuid4(),
        locale="fr",
        template_version="otp-v1",
        quota_class="AUTHENTICATION",
        daily_quota=1,
    )
    assert first.state == "QUEUED"
    assert first.locale == "fr"
    assert flooded.state == "SUPPRESSED"
    assert authentication.state == "QUEUED"


@pytest.mark.asyncio
async def test_at_081_082_pdf_failure_is_visible_and_capability_is_unforgeable(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph = await _checkout_graph(db_session, quantity=1)
    checkout = await _submit(db_session, graph)
    document = await db_session.scalar(
        select(Document).where(Document.order_id == checkout["order_id"])
    )
    document.locale = "ar"
    document.snapshot = {**document.snapshot, "label": "<script>unsafe()</script>"}
    html = documents.build_document_html(document)
    assert "dir='rtl'" in html
    assert "<script>" not in html
    assert "&lt;script&gt;" in html
    monkeypatch.setattr(settings, "storage_mode", "disabled")
    with pytest.raises(AppError) as failed:
        await documents.render_document(db_session, document_id=document.id)
    assert failed.value.code == ErrorCode.DEPENDENCY_UNAVAILABLE
    assert await db_session.get(Order, checkout["order_id"]) is not None
    job = await db_session.scalar(select(JobRun).where(JobRun.subject_id == document.id))
    assert job.state == "FAILED"

    monkeypatch.setattr(settings, "storage_mode", "test")
    private_object_storage().clear()
    rendered = await documents.render_document(db_session, document_id=document.id)
    assert rendered.checksum
    access, raw = await documents.create_download_access(
        db_session,
        document=rendered,
        requester_user=graph["user"],
        source_grant=None,
    )
    with pytest.raises(AppError) as forged:
        await documents.download_document(
            db_session,
            access_id=access.id,
            token=raw + "forged",
            requester_user=graph["user"],
        )
    assert forged.value.code == ErrorCode.RESOURCE_NOT_FOUND
    downloaded = await documents.download_document(
        db_session,
        access_id=access.id,
        token=raw,
        requester_user=graph["user"],
    )
    assert downloaded.startswith(b"%PDF")


@pytest.mark.asyncio
async def test_at_083_purchase_identity_is_shared_and_delivery_is_distinct(
    db_session: AsyncSession,
) -> None:
    graph = await _checkout_graph(db_session, quantity=1)
    consent = await engagement.record_consent(
        db_session,
        subject_type="CUSTOMER",
        subject_id=graph["customer"].id,
        session_id=None,
        purpose="MARKETING",
        action="GRANT",
        document_version="marketing-v1",
        evidence_ref="test-consent",
    )
    identity = f"quote:{graph['quote'].id}"
    browser = await engagement.create_marketing_event(
        db_session,
        event_name="Purchase",
        event_id=identity,
        subject_type="CUSTOMER",
        subject_id=graph["customer"].id,
        quote_id=graph["quote"].id,
        order_id=None,
        source="BROWSER",
        consent_ref=str(consent.id),
        payload={"source": "browser"},
    )
    checkout = await _submit(db_session, graph)
    purchase = await db_session.scalar(
        select(MarketingEvent).where(
            MarketingEvent.event_name == "Purchase", MarketingEvent.event_id == identity
        )
    )
    assert purchase.id == browser.id
    assert str(purchase.order_id) == checkout["order_id"]
    assert purchase.source == "BROWSER+SERVER"
    assert (
        await db_session.scalar(
            select(func.count())
            .select_from(MarketingEvent)
            .where(MarketingEvent.event_name == "Purchase", MarketingEvent.event_id == identity)
        )
        == 1
    )

    delivered = await engagement.create_marketing_event(
        db_session,
        event_name="OrderDelivered",
        event_id=f"order:{checkout['order_id']}",
        subject_type="CUSTOMER",
        subject_id=graph["customer"].id,
        quote_id=graph["quote"].id,
        order_id=checkout["order_id"],
        source="SERVER",
        consent_ref=str(consent.id),
    )
    assert delivered.event_name == "OrderDelivered"
    assert delivered.event_id != identity


@pytest.mark.asyncio
async def test_at_084_085_meta_rechecks_consent_and_labels_only_acceptance(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph = await _engagement_graph(db_session)
    grant = await engagement.record_consent(
        db_session,
        subject_type="CUSTOMER",
        subject_id=graph["customer"].id,
        session_id=None,
        purpose="MARKETING",
        action="GRANT",
        document_version="v1",
        evidence_ref="grant",
    )
    withdrawn = await engagement.create_marketing_event(
        db_session,
        event_name="PageView",
        event_id=f"page-{uuid4()}",
        subject_type="CUSTOMER",
        subject_id=graph["customer"].id,
        quote_id=None,
        order_id=None,
        source="BROWSER",
        consent_ref=str(grant.id),
    )
    await engagement.record_consent(
        db_session,
        subject_type="CUSTOMER",
        subject_id=graph["customer"].id,
        session_id=None,
        purpose="MARKETING",
        action="REVOKE",
        document_version="v1",
        evidence_ref="withdrawal",
    )
    monkeypatch.setattr(settings, "meta_mode", "test")
    await engagement.deliver_marketing_event(db_session, marketing_event_id=withdrawn.id)
    assert withdrawn.state == "SUPPRESSED"
    assert withdrawn.suppressed_reason == "CONSENT_WITHDRAWN"

    second_grant = await engagement.record_consent(
        db_session,
        subject_type="CUSTOMER",
        subject_id=graph["customer"].id,
        session_id=None,
        purpose="MARKETING",
        action="GRANT",
        document_version="v2",
        evidence_ref="grant-2",
    )
    accepted = await engagement.create_marketing_event(
        db_session,
        event_name="ViewContent",
        event_id=f"view-{uuid4()}",
        subject_type="CUSTOMER",
        subject_id=graph["customer"].id,
        quote_id=None,
        order_id=None,
        source="BROWSER",
        consent_ref=str(second_grant.id),
    )
    await engagement.deliver_marketing_event(db_session, marketing_event_id=accepted.id)
    assert accepted.state == "ACCEPTED"
    assert accepted.provider_result == "ACCEPTED"
    assert "deduplicated" not in accepted.provider_result.lower()
    assert "optimized" not in accepted.provider_result.lower()


@pytest.mark.asyncio
async def test_at_086_088_export_outbox_formula_safety_and_download_reauthorization(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    requester = User(
        email=f"export-{uuid4()}@example.test",
        account_type="STAFF",
        state="ACTIVE",
        security_version=1,
    )
    expense = Expense(
        category='=HYPERLINK("https://bad.invalid")',
        amount_minor=100,
        tax_minor=0,
        currency="DZD",
        effective_at=utcnow(),
        actual_state="ACTUAL",
    )
    db_session.add_all([requester, expense])
    await db_session.flush()
    export, _ = await reporting.create_export(
        db_session,
        requester=requester,
        export_type="FINANCE",
        filters={},
        idempotency_key=f"export-{uuid4()}",
    )
    assert (
        await db_session.scalar(
            select(func.count())
            .select_from(OutboxEvent)
            .where(
                OutboxEvent.aggregate_id == export.id,
                OutboxEvent.event_type == "export.requested",
            )
        )
        == 1
    )
    monkeypatch.setattr(settings, "storage_mode", "test")
    private_object_storage().clear()
    await reporting.process_export(db_session, export_id=export.id)
    content = await private_object_storage().get(export.object_ref)
    assert b"'=HYPERLINK" in content

    access, raw = await reporting.create_export_download(
        db_session, export=export, requester=requester
    )
    requester.security_version += 1
    await db_session.flush()
    with pytest.raises(AppError) as revoked:
        await reporting.download_export(
            db_session, access_id=access.id, token=raw, requester=requester
        )
    assert revoked.value.code == ErrorCode.RESOURCE_NOT_FOUND


@pytest.mark.asyncio
async def test_fixed_reports_and_versioned_expense_allocation(
    db_session: AsyncSession,
) -> None:
    graph = await _checkout_graph(db_session, quantity=1)
    checkout = await _submit(db_session, graph)
    expense = Expense(
        category="PACKAGING",
        amount_minor=100,
        tax_minor=0,
        currency="DZD",
        effective_at=utcnow(),
        actual_state="ACTUAL",
    )
    db_session.add(expense)
    await db_session.flush()
    allocation = await finance.allocate_cost_source(
        db_session,
        source_type="EXPENSE",
        source_id=expense.id,
        expected_version=expense.version,
        allocations=[{"order_id": UUID(checkout["order_id"]), "amount_minor": 100}],
        method="DIRECT",
    )
    assert allocation["allocated_minor"] == 100
    assert allocation["allocation_version"] == 1

    report = await reporting.build_report(
        db_session,
        report_type="summary",
        start=utcnow() - timedelta(days=1),
        end=utcnow() + timedelta(days=1),
        currency="DZD",
    )
    assert report["basis"]
    assert report["currency"] == "DZD"
    assert report["freshness_at"]
    assert report["source_revision"]
    assert report["coverage"]
    assert report["completeness"] in {"COMPLETE", "INCOMPLETE"}
    assert "contribution_minor" in report["metrics"]
    assert "operating_profit_minor" in report["metrics"]


@pytest.mark.asyncio
async def test_collection_confirmation_requires_payment_evidence_and_is_idempotent(
    db_session: AsyncSession,
) -> None:
    graph = await _checkout_graph(db_session, quantity=1)
    checkout = await _submit(db_session, graph)
    order = await db_session.get(Order, UUID(checkout["order_id"]))
    assert (
        await db_session.scalar(
            select(func.count())
            .select_from(Document)
            .where(
                Document.order_id == order.id,
                Document.type == "COLLECTION_CONFIRMATION",
            )
        )
        == 0
    )
    account = CourierAccount(
        adapter_type="manual",
        adapter_version="manual-v1",
        capabilities={},
        enabled=True,
        verified_at=utcnow(),
    )
    db_session.add(account)
    await db_session.flush()
    shipment = Shipment(
        order_id=order.id,
        direction="OUTBOUND",
        courier_account_id=account.id,
        external_ref=f"D6-COL-{uuid4()}",
        booking_state="BOOKED",
        physical_state="DELIVERED",
        cod_request_minor=order.grand_total_minor,
        currency=order.currency,
    )
    db_session.add(shipment)
    await db_session.flush()
    first = await finance.record_cod_collection(
        db_session,
        shipment_id=shipment.id,
        courier_account_id=account.id,
        amount_minor=order.grand_total_minor,
        currency=order.currency,
        collected_at=utcnow(),
        provider_ref=f"collection-{uuid4()}",
        evidence_ref="signed-manifest",
    )
    replay = await finance.record_cod_collection(
        db_session,
        shipment_id=shipment.id,
        courier_account_id=account.id,
        amount_minor=order.grand_total_minor,
        currency=order.currency,
        collected_at=utcnow(),
        provider_ref=first.provider_ref,
        evidence_ref="signed-manifest",
    )
    assert replay.id == first.id
    confirmation = await db_session.scalar(
        select(Document).where(
            Document.order_id == order.id,
            Document.type == "COLLECTION_CONFIRMATION",
        )
    )
    assert confirmation is not None
    assert confirmation.snapshot["source_id"] == str(first.id)
    assert (
        await db_session.scalar(
            select(func.count())
            .select_from(Document)
            .where(
                Document.order_id == order.id,
                Document.type == "COLLECTION_CONFIRMATION",
            )
        )
        == 1
    )


def test_day6_openapi_route_matrix() -> None:
    paths = app.openapi()["paths"]
    required = {
        "/api/v1/me/wishlist/{product_id}": {"put", "delete"},
        "/api/v1/me/restock-subscriptions/{variant_id}": {"put", "delete"},
        "/api/v1/suggestions": {"post"},
        "/api/v1/me/suggestions": {"get"},
        "/api/v1/me/notifications": {"get"},
        "/api/v1/me/notifications/{notification_id}/read": {"post"},
        "/api/v1/me/push-subscriptions": {"post"},
        "/api/v1/me/push-subscriptions/{subscription_id}": {"delete"},
        "/api/v1/consents": {"post"},
        "/api/v1/me/consents": {"get"},
        "/api/v1/marketing/browser-events": {"post"},
        "/api/v1/documents/{document_id}": {"get"},
        "/api/v1/documents/{document_id}/download-links": {"post"},
        "/api/v1/admin/ad-spend": {"get", "post"},
        "/api/v1/admin/cost-allocations": {"post"},
        "/api/v1/admin/reports/{report_type}": {"get"},
        "/api/v1/admin/work-queues/{queue_type}": {"get"},
        "/api/v1/admin/suggestions/{suggestion_id}": {"get", "patch"},
        "/api/v1/admin/announcements": {"post"},
        "/api/v1/admin/integration-events": {"get"},
        "/api/v1/admin/integration-events/{event_id}/retry": {"post"},
        "/api/v1/admin/exports": {"post"},
        "/api/v1/admin/jobs/{job_id}": {"get"},
    }
    for path, methods in required.items():
        assert path in paths
        assert methods <= set(paths[path])
