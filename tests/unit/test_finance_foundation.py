import uuid

import pytest

from app.services.finance import (
    JournalLineDraft,
    calculate_contribution,
    calculate_refund_due,
    calculate_rto_loss,
    recoverable_return_value,
    settlement_discrepancy,
    total_product_issue_cost_minor,
    validate_journal_lines,
)


def _line(*, debit: int = 0, credit: int = 0, currency: str = "DZD") -> JournalLineDraft:
    return JournalLineDraft(
        account_id=uuid.uuid4(),
        debit_minor=debit,
        credit_minor=credit,
        currency=currency,
    )


def test_balanced_journal_is_accepted() -> None:
    currency = validate_journal_lines([_line(debit=1000), _line(credit=1000)])
    assert currency == "DZD"


@pytest.mark.parametrize(
    "lines",
    [
        [],
        [_line(debit=1000), _line(credit=900)],
        [_line(debit=1000, credit=1000), _line(credit=1000)],
        [_line(debit=1000), _line(credit=1000, currency="EUR")],
    ],
)
def test_invalid_journal_is_rejected(lines: list[JournalLineDraft]) -> None:
    with pytest.raises(ValueError):
        validate_journal_lines(lines)


def test_boolean_is_not_a_money_amount() -> None:
    with pytest.raises(TypeError):
        validate_journal_lines([_line(debit=True), _line(credit=1)])


def test_f01_actual_contribution_calculates_from_known_components() -> None:
    result = calculate_contribution(
        revenue_minor=5600,
        product_cost_minor=3000,
        courier_cost_minor=500,
        ad_cost_minor=500,
        variable_cost_minor=100,
        compensation_minor=0,
    )

    assert result.contribution_status == "COMPLETE"
    assert result.missing_inputs == ()
    assert result.contribution_minor == 1500
    assert result.provisional_contribution_minor == 1500


def test_f10_missing_product_cost_is_not_reported_as_final_contribution() -> None:
    result = calculate_contribution(
        revenue_minor=5600,
        product_cost_minor=None,
        courier_cost_minor=0,
        ad_cost_minor=0,
        variable_cost_minor=0,
        compensation_minor=0,
    )

    assert result.as_dict() == {
        "contribution_status": "INCOMPLETE",
        "missing_inputs": ["PRODUCT_COST"],
        "contribution_minor": None,
        "provisional_contribution_minor": 5600,
    }


def test_product_issue_cost_total_preserves_unknown_lines() -> None:
    assert total_product_issue_cost_minor([1200, 1800]) == 3000
    assert total_product_issue_cost_minor([1200, None]) is None


def test_f02_rto_loss_excludes_recovered_inventory_value() -> None:
    loss = calculate_rto_loss(
        outbound_minor=450,
        return_minor=300,
        other_courier_minor=0,
        ad_cost_minor=500,
        packaging_minor=100,
        other_variable_minor=0,
        inventory_loss_minor=0,
    )
    assert loss == 1350
    assert (
        recoverable_return_value(
            original_issued_value_minor=3000,
            inspected_recoverable_value_minor=3000,
        )
        == 3000
    )


def test_f07_settlement_discrepancy_is_signed_expected_net_less_received() -> None:
    assert (
        settlement_discrepancy(
            collected_minor=20_000,
            fees_minor=2_000,
            bank_received_minor=17_500,
        )
        == 500
    )


def test_f08_reimbursement_is_separate_from_sale_credit_offsets() -> None:
    assert (
        calculate_refund_due(
            sale_credit_minor=5600,
            approved_reimbursements_minor=300,
        )
        == 5900
    )


@pytest.mark.parametrize("amount", [True, 1.5, -1])
def test_contribution_rejects_invalid_money_inputs(amount: int | float) -> None:
    with pytest.raises((TypeError, ValueError)):
        calculate_contribution(
            revenue_minor=5600,
            product_cost_minor=amount,  # type: ignore[arg-type]
            courier_cost_minor=0,
            ad_cost_minor=0,
            variable_cost_minor=0,
            compensation_minor=0,
        )
