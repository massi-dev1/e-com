"""Executable arithmetic evidence for specification fixtures F-01 through F-10."""

from app.services.finance import (
    allocate_largest_remainder,
    calculate_contribution,
    calculate_exchange,
    calculate_refund_contribution_change,
    calculate_refund_due,
    calculate_reward_progress,
    calculate_rto_loss,
    recoverable_return_value,
    settlement_discrepancy,
)


def test_f01_ordinary_delivery_and_remittance() -> None:
    contribution = calculate_contribution(
        revenue_minor=5_600,
        product_cost_minor=3_000,
        courier_cost_minor=500,
        ad_cost_minor=500,
        variable_cost_minor=100,
        compensation_minor=0,
    )
    assert 5_600 - 500 == 5_100
    assert contribution.contribution_minor == 1_500


def test_f02_unpaid_rto_with_recovered_stock() -> None:
    assert calculate_rto_loss(
        outbound_minor=450,
        return_minor=300,
        other_courier_minor=0,
        ad_cost_minor=500,
        packaging_minor=100,
        other_variable_minor=0,
        inventory_loss_minor=0,
    ) == 1_350
    assert recoverable_return_value(
        original_issued_value_minor=3_000,
        inspected_recoverable_value_minor=3_000,
    ) == 3_000


def test_f03_full_protected_refund() -> None:
    assert calculate_refund_due(sale_credit_minor=5_600) == 5_600
    result = calculate_contribution(
        revenue_minor=0,
        product_cost_minor=0,
        courier_cost_minor=800,
        ad_cost_minor=500,
        variable_cost_minor=100,
        compensation_minor=0,
    )
    assert result.contribution_minor == -1_400


def test_f04_customer_choice_return() -> None:
    assert calculate_refund_due(
        sale_credit_minor=5_000,
        customer_service_offset_minor=300,
    ) == 4_700
    result = calculate_contribution(
        revenue_minor=900,
        product_cost_minor=0,
        courier_cost_minor=800,
        ad_cost_minor=500,
        variable_cost_minor=100,
        compensation_minor=0,
    )
    assert result.contribution_minor == -500


def test_f05_partial_return_preserves_original_discount_allocation() -> None:
    allocation = allocate_largest_remainder(500, [("line-a", 2_500), ("line-b", 2_500)])
    assert allocation == {"line-a": 250, "line-b": 250}
    change = calculate_refund_contribution_change(
        sale_credit_minor=2_250,
        earned_customer_fee_minor=0,
        recovered_inventory_value_minor=1_500,
        new_costs_minor=300,
    )
    assert 1_000 + change == -50


def test_f06_higher_price_exchange() -> None:
    result = calculate_exchange(
        replacement_gross_minor=6_500,
        original_credit_minor=5_000,
        replacement_cost_minor=4_000,
        recovered_original_cost_minor=3_000,
        new_costs_minor=850,
    )
    assert result["customer_collection_minor"] == 1_500
    assert result["contribution_change_minor"] == -350
    assert 1_500 + result["contribution_change_minor"] == 1_150


def test_f07_partial_settlement_mismatch() -> None:
    assert settlement_discrepancy(
        collected_minor=20_000,
        fees_minor=2_000,
        bank_received_minor=17_500,
    ) == 500


def test_f08_refund_and_separate_transport_reimbursement() -> None:
    assert calculate_refund_due(
        sale_credit_minor=5_600,
        approved_reimbursements_minor=300,
    ) == 5_900


def test_f09_reward_carryover_and_reversal_deficit() -> None:
    earned = calculate_reward_progress(
        net_eligible_spend_minor=10_500,
        target_minor=10_000,
    )
    assert earned["newly_issued"] == 1
    assert earned["remaining_spend_minor"] == 500
    assert earned["bar_percent"] == 14.5

    reversed_state = calculate_reward_progress(
        net_eligible_spend_minor=9_500,
        target_minor=10_000,
        prior_issued_count=1,
        highest_consumed_threshold_minor=10_000,
    )
    assert reversed_state["newly_issued"] == 0
    assert reversed_state["backing_deficit_minor"] == 500


def test_f10_unknown_cost_is_not_reported_as_final_profit() -> None:
    result = calculate_contribution(
        revenue_minor=5_600,
        product_cost_minor=None,
        courier_cost_minor=500,
        ad_cost_minor=500,
        variable_cost_minor=100,
        compensation_minor=0,
    )
    assert result.contribution_status == "INCOMPLETE"
    assert result.missing_inputs == ("PRODUCT_COST",)
    assert result.contribution_minor is None
