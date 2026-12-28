import sys
from pathlib import Path

import pytest


BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from services.payroll_service import (  # noqa: E402
    calculate_salary_breakdown,
    validate_gratuity_threshold,
    validate_statutory_percentage,
)


def test_enabled_statutory_items_reconcile_to_attendance_earned_gross():
    result = calculate_salary_breakdown(
        10_000,
        {
            "pf_enabled": 1,
            "esi_enabled": 1,
            "gratuity_enabled": 1,
            "tenure_years": 5,
        },
    )

    assert result["components"] == {
        "basic": 5000.0,
        "hra": 2000.0,
        "conveyance": 0.0,
        "special_allowance": 3000.0,
    }
    assert sum(result["components"].values()) == result["gross"] == 10_000
    assert result["deductions"]["pf"] == 600
    assert result["deductions"]["esi"] == 75
    assert result["provisions"]["gratuity"] == 240.5
    assert result["net_before_advances"] == 9325


def test_fixed_salary_mix_is_prorated_and_never_replaces_daily_wage_earnings():
    result = calculate_salary_breakdown(
        3_000,
        {
            "basic_salary": 15_000,
            "hra": 6_000,
            "conveyance": 3_000,
            "special_allowance": 6_000,
            "pf_enabled": 1,
        },
    )

    assert result["components"] == {
        "basic": 1500.0,
        "hra": 600.0,
        "conveyance": 300.0,
        "special_allowance": 600.0,
    }
    assert result["gross"] == 3_000
    assert result["deductions"]["pf"] == 180


def test_pf_cap_esi_ceiling_and_gratuity_threshold_are_applied_independently():
    result = calculate_salary_breakdown(
        30_000,
        {
            "basic_salary": 30_000,
            "pf_enabled": 1,
            "esi_enabled": 1,
            "gratuity_enabled": 1,
            "tenure_years": 4.99,
        },
    )

    assert result["deductions"]["pf"] == 3000
    assert result["deductions"]["esi"] == 0
    assert result["provisions"]["gratuity"] == 0


@pytest.mark.parametrize("value", [-1, 100.01, "bad", "NaN", "Infinity"])
def test_invalid_statutory_percentages_are_rejected(value):
    with pytest.raises(ValueError):
        validate_statutory_percentage(value, "pf_percentage", 12)


@pytest.mark.parametrize("value", [-1, 101, 2.5, "bad"])
def test_invalid_gratuity_thresholds_are_rejected(value):
    with pytest.raises(ValueError):
        validate_gratuity_threshold(value)

