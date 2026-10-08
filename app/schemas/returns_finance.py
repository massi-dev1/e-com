"""Day 5 return, after-sales, settlement, reward, and risk API schemas."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ReturnLineRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    order_line_id: UUID
    quantity: int = Field(ge=1)


class ReturnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    case_type: Literal["DELIVERED_RETURN", "RTO_COMPLAINT", "DEFECT_CLAIM"]
    reason: str = Field(min_length=2, max_length=100)
    reason_detail: str | None = Field(default=None, max_length=2000)
    requested_remedy: str = Field(min_length=2, max_length=100)
    lines: list[ReturnLineRequest] = Field(min_length=1, max_length=100)
    evidence_refs: list[str] = Field(default_factory=list, max_length=20)
    expected_order_version: int = Field(ge=1)


class ReturnCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)
    reason: str | None = Field(default=None, max_length=1000)


class ReturnReview(ReturnCommand):
    decision: Literal["ALLOW", "DENY_COMMERCIAL_POLICY", "MANUAL_REVIEW"]
    approved_quantities: dict[UUID, int] = Field(default_factory=dict)
    decision_basis: Literal["LEGAL", "MERCHANT_POLICY", "GOODWILL", "NONE"]
    evidence_ref: str | None = Field(default=None, max_length=500)
    instructions: dict = Field(default_factory=dict)
    deadline: datetime | None = None


class ReturnHandover(ReturnCommand):
    parcel_ref: str = Field(min_length=2, max_length=200)
    quantities: dict[UUID, int]
    evidence_ref: str = Field(min_length=2, max_length=500)
    handed_over_at: datetime


class ReturnReceive(ReturnCommand):
    quantities: dict[UUID, int]
    parcel_ref: str = Field(min_length=2, max_length=200)
    evidence_ref: str = Field(min_length=2, max_length=500)
    received_at: datetime


class InspectionLine(BaseModel):
    model_config = ConfigDict(extra="forbid")
    return_item_id: UUID
    condition: str = Field(min_length=2, max_length=100)
    disposition: Literal["SELLABLE", "DAMAGED_REWORK", "MISSING", "DISPUTED"]
    quantity: int = Field(ge=1)
    recoverable_cost_minor: int | None = Field(default=None, ge=0)
    evidence_ref: str | None = Field(default=None, max_length=500)


class ReturnInspect(ReturnCommand):
    inspections: list[InspectionLine] = Field(min_length=1, max_length=200)
    inspected_at: datetime


class ReturnResolve(ReturnCommand):
    resolution: Literal["REFUND", "REPAIR", "REPLACEMENT", "EXCHANGE", "GOODWILL", "REJECTED"]
    evidence_ref: str | None = Field(default=None, max_length=500)
    notes: str | None = Field(default=None, max_length=2000)


class ReturnResponse(BaseModel):
    id: UUID
    order_id: UUID
    customer_id: UUID
    case_type: str
    reason: str
    requested_remedy: str | None
    status: str
    decision_basis: str | None
    deadline: datetime | None
    authorization: dict | None
    resolution: dict | None
    items: list[dict]
    version: int


class ReturnPage(BaseModel):
    items: list[ReturnResponse]
    next_cursor: str | None = None


class ExchangeQuoteRequest(ReturnCommand):
    replacement_variant_id: UUID
    quantity: int = Field(ge=1)
    customer_charge_minor: int = Field(default=0, ge=0)
    expires_at: datetime


class ExchangeCreate(ReturnCommand):
    quote_id: UUID
    accepted_by_customer_evidence: str = Field(min_length=2, max_length=500)


class RepairCreate(ReturnCommand):
    provider_name: str | None = Field(default=None, max_length=200)
    provider_ref: str | None = Field(default=None, max_length=200)
    promised_at: datetime | None = None
    cost_minor: int | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    communication_ref: str = Field(min_length=2, max_length=500)


class AfterSalesResponse(BaseModel):
    id: UUID
    return_case_id: UUID
    status: str
    details: dict
    version: int


class RefundPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    return_case_id: UUID
    sale_credit_minor: int = Field(ge=0)
    refundable_delivery_minor: int = Field(default=0, ge=0)
    tax_credit_minor: int = Field(default=0, ge=0)
    permitted_deduction_minor: int = Field(default=0, ge=0)
    unpaid_charge_credit_minor: int = Field(default=0, ge=0)
    exchange_credit_minor: int = Field(default=0, ge=0)
    transport_reimbursement_minor: int = Field(default=0, ge=0)
    goodwill_minor: int = Field(default=0, ge=0)
    currency: str = Field(default="DZD", min_length=3, max_length=3)


class RefundPreviewResponse(BaseModel):
    id: UUID
    return_case_id: UUID | None
    calculation: dict
    total_minor: int
    currency: str
    expires_at: datetime | None


class RefundObligationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    refund_preview_id: UUID
    component: Literal["SALE_REFUND", "TRANSPORT_REIMBURSEMENT", "GOODWILL"]
    amount_minor: int = Field(ge=1)
    due_at: datetime | None = None


class RefundCommand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)
    reason: str = Field(min_length=2, max_length=1000)


class RefundExecute(RefundCommand):
    method: Literal["BANK_TRANSFER", "CASH_PICKUP", "STORE_CREDIT", "MANUAL"]
    amount_minor: int = Field(ge=1)
    verified_destination_ref: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def destination_required(self) -> "RefundExecute":
        if self.method in {"BANK_TRANSFER", "CASH_PICKUP"} and not self.verified_destination_ref:
            raise ValueError("a verified refund destination is required")
        return self


class RefundOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)
    outcome: Literal["SUCCEEDED", "FAILED", "UNKNOWN_OUTCOME"]
    external_ref: str | None = Field(default=None, max_length=300)
    evidence_ref: str | None = Field(default=None, max_length=500)
    completed_at: datetime | None = None


class RefundResponse(BaseModel):
    id: UUID
    customer_id: UUID
    return_case_id: UUID | None
    source_type: str | None
    approved_minor: int
    reserved_minor: int
    currency: str
    state: str
    due_at: datetime | None
    version: int


class PaymentAllocationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    order_id: UUID
    amount_minor: int = Field(ge=1)
    charge_ref: str | None = Field(default=None, max_length=200)


class ManualPaymentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    customer_id: UUID
    order_id: UUID | None = None
    method: str = Field(min_length=2, max_length=100)
    amount_minor: int = Field(ge=1)
    currency: str = Field(default="DZD", min_length=3, max_length=3)
    received_at: datetime
    provider: str | None = Field(default=None, max_length=100)
    provider_account_ref: str | None = Field(default=None, max_length=200)
    external_ref: str = Field(min_length=2, max_length=300)
    evidence_ref: str = Field(min_length=2, max_length=500)
    allocations: list[PaymentAllocationInput] = Field(default_factory=list, max_length=100)


class CodCollectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shipment_id: UUID
    courier_account_id: UUID
    amount_minor: int = Field(ge=1)
    currency: str = Field(default="DZD", min_length=3, max_length=3)
    collected_at: datetime
    provider_ref: str = Field(min_length=2, max_length=300)
    evidence_ref: str = Field(min_length=2, max_length=500)


class CourierChargeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    courier_account_id: UUID
    shipment_id: UUID | None = None
    fee_type: str = Field(min_length=2, max_length=100)
    amount_minor: int = Field(ge=0)
    tax_minor: int = Field(default=0, ge=0)
    currency: str = Field(default="DZD", min_length=3, max_length=3)
    source_ref: str = Field(min_length=2, max_length=300)
    effective_at: datetime
    kind: Literal["CHARGE", "CREDIT"] = "CHARGE"


class SettlementLineInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    component_type: Literal["COLLECTION", "FEE", "FEE_CREDIT", "ADJUSTMENT"]
    component_ref: str | None = Field(default=None, max_length=300)
    signed_amount_minor: int
    currency: str = Field(default="DZD", min_length=3, max_length=3)


class SettlementImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    courier_account_id: UUID
    statement_ref: str | None = Field(default=None, max_length=300)
    statement_hash: str = Field(min_length=16, max_length=128)
    format_version: str = Field(min_length=1, max_length=50)
    period_start: datetime
    period_end: datetime
    lines: list[SettlementLineInput] = Field(min_length=1, max_length=5000)


class SettlementMatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    settlement_line_id: UUID
    target_type: Literal["COD_COLLECTION", "COURIER_CHARGE", "REMITTANCE", "ADJUSTMENT"]
    target_id: UUID
    amount_minor: int = Field(ge=1)


class SettlementReconcileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)
    matches: list[SettlementMatchInput] = Field(default_factory=list, max_length=5000)
    bank_received_minor: int = Field(default=0, ge=0)
    discrepancy_reason: str | None = Field(default=None, max_length=1000)
    evidence_ref: str | None = Field(default=None, max_length=500)


class SettlementResponse(BaseModel):
    id: UUID
    courier_account_id: UUID
    statement_hash: str
    state: str
    lines: list[dict]
    discrepancies: list[dict]
    version: int


class RemittanceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    courier_account_id: UUID
    amount_minor: int = Field(ge=1)
    currency: str = Field(default="DZD", min_length=3, max_length=3)
    external_ref: str = Field(min_length=2, max_length=300)
    bank_ref: str | None = Field(default=None, max_length=300)
    received_at: datetime
    settlement_batch_id: UUID | None = None


class FinanceAdjustmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    effective_at: datetime
    reason: str = Field(min_length=3, max_length=1000)
    evidence_ref: str = Field(min_length=2, max_length=500)
    lines: list[dict] = Field(min_length=2, max_length=100)


class PeriodCloseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)
    source_revision: str = Field(min_length=2, max_length=200)


class RiskDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)
    decision: Literal["CLEAR", "WARN", "REQUIRE_CALL", "REQUIRE_PREPAYMENT", "RESTRICT"]
    reason: str = Field(min_length=3, max_length=1000)
    evidence_ref: str = Field(min_length=2, max_length=500)
    expires_at: datetime | None = None


class CustomerAdminResponse(BaseModel):
    id: UUID
    state: str
    preferred_locale: str | None
    phone: str | None
    email: str | None
    neutral_return_history: dict
    risk_warning: dict | None
    version: int


class CustomerPage(BaseModel):
    items: list[CustomerAdminResponse]
    next_cursor: str | None = None


class RewardResponse(BaseModel):
    pending_minor: int
    earned_minor: int
    remaining_qualifying_spend_minor: int
    backing_deficit_minor: int
    milestone_sequence: int
    entries: list[dict]


class CouponListResponse(BaseModel):
    items: list[dict]


class StoreCreditResponse(BaseModel):
    currency: str
    balance_minor: int
    entries: list[dict]
