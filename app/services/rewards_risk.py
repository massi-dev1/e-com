"""Rewards, coupons, reversals, milestones, risk incidents, and restrictions."""

from datetime import timedelta
from uuid import UUID

from sqlalchemy import func, select

from app.common import utcnow
from app.errors import AppError, ErrorCode
from app.events import EventEnvelope, enqueue_event, record_audit_event
from app.models.engagement import (
    Coupon,
    RewardAccount,
    RewardEntry,
    RiskCase,
    RiskEvent,
)
from app.models.finance import StoreCreditEntry
from app.models.identity import Customer, CustomerContact
from app.models.orders_shipping import OrderLine, ShipmentItem


async def reward_payload(db, customer_id: UUID) -> dict:
    account = await db.scalar(select(RewardAccount).where(RewardAccount.customer_id == customer_id))
    if account is None:
        return {
            "pending_minor": 0,
            "earned_minor": 0,
            "remaining_qualifying_spend_minor": 0,
            "backing_deficit_minor": 0,
            "milestone_sequence": 0,
            "entries": [],
        }
    entries = list(
        (
            await db.scalars(
                select(RewardEntry)
                .where(RewardEntry.reward_account_id == account.id)
                .order_by(RewardEntry.occurred_at, RewardEntry.id)
            )
        ).all()
    )
    return {
        "pending_minor": max(
            0,
            sum(row.qualifying_spend_minor for row in entries if row.state == "PENDING")
            - sum(
                row.qualifying_spend_minor
                for row in entries
                if row.state == "APPLIED" and row.entry_type == "DELIVERY_EARNED"
            ),
        ),
        "earned_minor": sum(
            row.qualifying_spend_minor
            for row in entries
            if row.state == "APPLIED" and row.entry_type == "DELIVERY_EARNED"
        ),
        "remaining_qualifying_spend_minor": account.remaining_qualifying_spend_minor,
        "backing_deficit_minor": account.backing_deficit_minor,
        "milestone_sequence": account.milestone_sequence,
        "entries": [
            {
                "id": str(row.id),
                "type": row.entry_type,
                "amount_minor": row.qualifying_spend_minor,
                "state": row.state,
                "occurred_at": row.occurred_at,
            }
            for row in entries
        ],
    }


async def coupon_payload(db, customer_id: UUID) -> dict:
    rows = list(
        (
            await db.scalars(
                select(Coupon).where(Coupon.customer_id == customer_id).order_by(Coupon.created_at)
            )
        ).all()
    )
    return {
        "items": [
            {
                "id": str(row.id),
                "state": row.state,
                "value_type": row.value_type,
                "value_minor": row.value_minor,
                "rate": str(row.rate) if row.rate is not None else None,
                "currency": row.currency,
                "expires_at": row.expires_at,
                "milestone_identity": row.milestone_identity,
            }
            for row in rows
        ]
    }


async def store_credit_payload(db, customer_id: UUID) -> dict:
    rows = list(
        (
            await db.scalars(
                select(StoreCreditEntry)
                .where(StoreCreditEntry.customer_id == customer_id)
                .order_by(StoreCreditEntry.occurred_at, StoreCreditEntry.id)
            )
        ).all()
    )
    currencies = {row.currency for row in rows}
    if len(currencies) > 1:
        raise AppError("MULTI_CURRENCY_BALANCE", "Store credit currencies cannot be combined.", 409)
    return {
        "currency": next(iter(currencies), "DZD"),
        "balance_minor": sum(row.signed_amount_minor for row in rows),
        "entries": [
            {
                "id": str(row.id),
                "amount_minor": row.signed_amount_minor,
                "source_type": row.source_type,
                "source_id": str(row.source_id) if row.source_id else None,
                "occurred_at": row.occurred_at,
            }
            for row in rows
        ],
    }


async def consume_store_credit(
    db,
    *,
    customer_id: UUID,
    amount_minor: int,
    currency: str,
    source_type: str,
    source_id: UUID,
    business_key: str,
) -> StoreCreditEntry:
    """Consume agreed store credit once while locking the customer balance."""
    if amount_minor <= 0:
        raise AppError(ErrorCode.VALIDATION_ERROR, "Store-credit amount must be positive.", 422)
    await db.scalar(select(Customer).where(Customer.id == customer_id).with_for_update())
    existing = await db.scalar(
        select(StoreCreditEntry).where(StoreCreditEntry.business_key == business_key)
    )
    if existing is not None:
        return existing
    balance = int(
        await db.scalar(
            select(func.coalesce(func.sum(StoreCreditEntry.signed_amount_minor), 0)).where(
                StoreCreditEntry.customer_id == customer_id,
                StoreCreditEntry.currency == currency.upper(),
            )
        )
        or 0
    )
    if balance < amount_minor:
        raise AppError("STORE_CREDIT_INSUFFICIENT", "Store-credit balance is insufficient.", 409)
    entry = StoreCreditEntry(
        occurred_at=utcnow(),
        customer_id=customer_id,
        source_type=source_type,
        source_id=source_id,
        business_key=business_key,
        signed_amount_minor=-amount_minor,
        currency=currency.upper(),
    )
    db.add(entry)
    await db.flush()
    return entry


async def activate_delivered_rewards(
    db,
    *,
    customer_id: UUID,
    order_id: UUID,
    delivered_line_quantities: dict[UUID, int],
    source_key: str,
    reward_policy: dict | None,
) -> None:
    account = await db.scalar(
        select(RewardAccount).where(RewardAccount.customer_id == customer_id).with_for_update()
    )
    if account is None:
        return
    pending = list(
        (
            await db.scalars(
                select(RewardEntry)
                .where(
                    RewardEntry.reward_account_id == account.id,
                    RewardEntry.order_id == order_id,
                    RewardEntry.order_line_id.in_(delivered_line_quantities),
                    RewardEntry.state == "PENDING",
                )
                .order_by(RewardEntry.order_line_id)
            )
        ).all()
    )
    earned = 0
    for row in pending:
        line = await db.get(OrderLine, row.order_line_id)
        if line is None:
            continue
        delivered_qty = int(
            await db.scalar(
                select(func.coalesce(func.sum(ShipmentItem.delivered_qty), 0)).where(
                    ShipmentItem.order_line_id == row.order_line_id
                )
            )
            or 0
        )
        eligible = row.qualifying_spend_minor * min(delivered_qty, line.quantity) // line.quantity
        already_earned = int(
            await db.scalar(
                select(func.coalesce(func.sum(RewardEntry.qualifying_spend_minor), 0)).where(
                    RewardEntry.reward_account_id == account.id,
                    RewardEntry.order_id == order_id,
                    RewardEntry.order_line_id == row.order_line_id,
                    RewardEntry.entry_type == "DELIVERY_EARNED",
                    RewardEntry.state == "APPLIED",
                )
            )
            or 0
        )
        delta = eligible - already_earned
        if delta <= 0:
            continue
        key = f"{source_key}:reward:{row.id}"
        exists = await db.scalar(select(RewardEntry.id).where(RewardEntry.business_key == key))
        if exists:
            continue
        if delivered_qty >= line.quantity:
            row.state = "EARNED"
        earned += delta
        db.add(
            RewardEntry(
                occurred_at=utcnow(),
                reward_account_id=account.id,
                order_id=order_id,
                order_line_id=row.order_line_id,
                entry_type="DELIVERY_EARNED",
                qualifying_spend_minor=delta,
                policy_version_id=row.policy_version_id,
                state="APPLIED",
                business_key=key,
            )
        )
    if not earned:
        return
    account.remaining_qualifying_spend_minor += earned
    if account.backing_deficit_minor:
        offset = min(account.backing_deficit_minor, account.remaining_qualifying_spend_minor)
        account.backing_deficit_minor -= offset
        account.remaining_qualifying_spend_minor -= offset
    policy = reward_policy or {}
    target = int(policy.get("target_minor") or 0)
    if target <= 0:
        await db.flush()
        return
    while account.remaining_qualifying_spend_minor >= target:
        account.remaining_qualifying_spend_minor -= target
        account.milestone_sequence += 1
        milestone = f"customer:{customer_id}:milestone:{account.milestone_sequence}"
        coupon = Coupon(
            customer_id=customer_id,
            milestone_identity=milestone,
            value_type=policy.get("value_type", "FIXED"),
            value_minor=policy.get("value_minor"),
            rate=policy.get("rate"),
            cap_minor=policy.get("cap_minor"),
            currency=policy.get("currency", "DZD"),
            minimum_basket_minor=policy.get("minimum_basket_minor"),
            expires_at=(
                utcnow() + timedelta(days=int(policy["expiry_days"]))
                if policy.get("expiry_days")
                else None
            ),
            state="ACTIVE",
        )
        db.add(coupon)
    await db.flush()


async def reverse_rewards_for_credit(
    db,
    *,
    customer_id: UUID,
    order_id: UUID,
    return_case_id: UUID,
    credited_minor: int,
) -> None:
    account = await db.scalar(
        select(RewardAccount).where(RewardAccount.customer_id == customer_id).with_for_update()
    )
    if account is None or credited_minor <= 0:
        return
    key = f"return:{return_case_id}:reward-reversal"
    if await db.scalar(select(RewardEntry.id).where(RewardEntry.business_key == key)):
        return
    account.remaining_qualifying_spend_minor -= credited_minor
    if account.remaining_qualifying_spend_minor < 0:
        account.backing_deficit_minor += -account.remaining_qualifying_spend_minor
        account.remaining_qualifying_spend_minor = 0
        coupons = list(
            (
                await db.scalars(
                    select(Coupon)
                    .where(Coupon.customer_id == customer_id, Coupon.state == "ACTIVE")
                    .order_by(Coupon.created_at.desc())
                )
            ).all()
        )
        for coupon in coupons:
            coupon.state = "SUSPENDED"
    db.add(
        RewardEntry(
            occurred_at=utcnow(),
            reward_account_id=account.id,
            order_id=order_id,
            return_case_id=return_case_id,
            entry_type="RETURN_CREDIT_REVERSAL",
            qualifying_spend_minor=-credited_minor,
            state="APPLIED",
            business_key=key,
        )
    )
    await db.flush()


async def record_refusal_signal(
    db,
    *,
    customer_id: UUID,
    order_id: UUID,
    shipment_id: UUID,
    evidence_ref: str | None,
) -> RiskCase:
    identity = f"shipment:{shipment_id}:refusal"
    existing = await db.scalar(
        select(RiskCase).where(
            RiskCase.customer_id == customer_id, RiskCase.evidence_ref == identity
        )
    )
    if existing:
        return existing
    case = RiskCase(
        customer_id=customer_id,
        evidence_ref=identity,
        reason="UNREVIEWED_REFUSAL",
        severity="SIGNAL",
        state="OPEN",
    )
    db.add(case)
    await db.flush()
    db.add(
        RiskEvent(
            occurred_at=utcnow(),
            risk_case_id=case.id,
            order_id=order_id,
            shipment_id=shipment_id,
            reason="UNREVIEWED_REFUSAL",
            evidence_ref=evidence_ref,
            is_countable=False,
        )
    )
    await db.flush()
    return case


async def decide_risk_case(db, *, case_id: UUID, body, actor_user_id: UUID) -> RiskCase:
    case = await db.scalar(select(RiskCase).where(RiskCase.id == case_id).with_for_update())
    if case is None:
        raise AppError(ErrorCode.RESOURCE_NOT_FOUND, "Risk case was not found.", 404)
    if case.version != body.expected_version:
        raise AppError(
            ErrorCode.VERSION_CONFLICT,
            "The risk case has changed.",
            409,
            current_version=case.version,
        )
    events = list(
        (
            await db.scalars(
                select(RiskEvent).where(RiskEvent.risk_case_id == case.id).order_by(RiskEvent.id)
            )
        ).all()
    )
    if body.decision in {"WARN", "REQUIRE_CALL", "REQUIRE_PREPAYMENT", "RESTRICT"}:
        for event in events:
            if event.reason == "UNREVIEWED_REFUSAL":
                event.is_countable = True
        case.state = "RESOLVED"
    else:
        for event in events:
            if event.is_countable:
                db.add(
                    RiskEvent(
                        occurred_at=utcnow(),
                        risk_case_id=case.id,
                        order_id=event.order_id,
                        shipment_id=event.shipment_id,
                        reason="FALSE_POSITIVE_CORRECTION",
                        evidence_ref=body.evidence_ref,
                        is_countable=False,
                        actor_user_id=actor_user_id,
                        correction_of_id=event.id,
                    )
                )
                event.is_countable = False
        case.state = "DISMISSED"
    case.decision = body.decision
    case.reason = body.reason
    case.reviewer_user_id = actor_user_id
    case.reviewed_at = utcnow()
    case.expires_at = body.expires_at
    customer = await db.get(Customer, case.customer_id, with_for_update=True)
    if customer:
        await db.flush()
        validated = int(
            await db.scalar(
                select(func.count(RiskEvent.id))
                .join(RiskCase, RiskCase.id == RiskEvent.risk_case_id)
                .where(
                    RiskCase.customer_id == customer.id,
                    RiskEvent.is_countable.is_(True),
                    RiskEvent.occurred_at >= utcnow() - timedelta(days=180),
                )
            )
            or 0
        )
        restrict = body.decision in {"REQUIRE_PREPAYMENT", "RESTRICT"} or validated >= 2
        customer.state = "RESTRICTED" if restrict else "ACTIVE"
    record_audit_event(
        db,
        actor_type="USER",
        actor_user_id=actor_user_id,
        action="risk.decide",
        object_type="risk_case",
        object_id=case.id,
        after_diff={"decision": body.decision, "state": case.state},
        reason=body.reason,
    )
    enqueue_event(
        db,
        EventEnvelope(
            event_type="risk.case_decided",
            aggregate_type="risk_case",
            aggregate_id=case.id,
            aggregate_version=case.version,
            payload={"decision": body.decision},
        ),
    )
    await db.flush()
    return case


async def customer_admin_payload(db, customer: Customer, *, show_phone: bool) -> dict:
    contacts = list(
        (
            await db.scalars(
                select(CustomerContact).where(
                    CustomerContact.customer_id == customer.id,
                    CustomerContact.valid_to.is_(None),
                )
            )
        ).all()
    )
    contact_map = {row.type: row.normalized_value for row in contacts}
    phone = contact_map.get("PHONE")
    if phone and not show_phone:
        phone = f"***{phone[-4:]}"
    from app.models.returns import ReturnCase

    returns_total = int(
        await db.scalar(
            select(func.count(ReturnCase.id)).where(ReturnCase.customer_id == customer.id)
        )
        or 0
    )
    open_risk = await db.scalar(
        select(RiskCase)
        .where(RiskCase.customer_id == customer.id, RiskCase.state.in_(["OPEN", "UNDER_REVIEW"]))
        .order_by(RiskCase.created_at.desc())
    )
    return {
        "id": customer.id,
        "state": customer.state,
        "preferred_locale": customer.preferred_locale,
        "phone": phone,
        "email": contact_map.get("EMAIL"),
        "neutral_return_history": {"case_count": returns_total},
        "risk_warning": (
            {"case_id": str(open_risk.id), "severity": open_risk.severity} if open_risk else None
        ),
        "version": customer.version,
    }
