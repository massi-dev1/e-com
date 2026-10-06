"""Return eligibility, review, receipt, inspection, and resolution."""

from dataclasses import dataclass

from sqlalchemy import func, select

from app.models.orders_shipping import OrderLine
from app.models.returns import ReturnCase, ReturnItem


@dataclass(frozen=True)
class ReturnDecision:
    eligible: bool
    basis: str
    terms: dict


def resolve_return_precedence(
    *,
    legal_remedy: dict | None,
    merchant_policy: dict | None,
    approved_goodwill: dict | None,
) -> ReturnDecision:
    """Apply legal remedy, then merchant policy, then explicit goodwill."""
    if legal_remedy and legal_remedy.get("eligible") is True:
        return ReturnDecision(True, "LEGAL", legal_remedy)
    if merchant_policy and merchant_policy.get("eligible") is True:
        return ReturnDecision(True, "MERCHANT_POLICY", merchant_policy)
    if approved_goodwill and approved_goodwill.get("approved") is True:
        return ReturnDecision(True, "GOODWILL", approved_goodwill)
    return ReturnDecision(False, "NONE", {})


async def reserve_return_quantity(
    session,
    *,
    return_case_id,
    order_line_id,
    requested_qty: int,
):
    if requested_qty <= 0:
        raise ValueError("return quantity must be positive")
    case = await session.scalar(
        select(ReturnCase).where(ReturnCase.id == return_case_id).with_for_update()
    )
    line = await session.scalar(
        select(OrderLine).where(OrderLine.id == order_line_id).with_for_update()
    )
    if case is None or line is None or line.order_id != case.order_id:
        raise ValueError("return case and order line do not match")
    already_reserved = await session.scalar(
        select(func.coalesce(func.sum(ReturnItem.requested_qty), 0))
        .join(ReturnCase, ReturnCase.id == ReturnItem.return_case_id)
        .where(
            ReturnItem.order_line_id == line.id,
            ReturnCase.status.not_in(["REJECTED", "WITHDRAWN"]),
        )
    )
    if int(already_reserved or 0) + requested_qty > line.quantity:
        raise ValueError("return quantity exceeds remaining line eligibility")
    item = ReturnItem(
        return_case_id=case.id,
        order_line_id=line.id,
        requested_qty=requested_qty,
        approved_qty=0,
        dispatched_qty=0,
        received_qty=0,
        inspected_qty=0,
        credited_qty=0,
    )
    session.add(item)
    await session.flush()
    return item
