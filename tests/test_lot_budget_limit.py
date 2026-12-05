from decimal import Decimal
import pytest

from app.commercial.calculator import check_lot_budget_limit


def test_within_budget():
    res = check_lot_budget_limit("85000.00", "100000.00")
    assert res["within_budget"] is True
    assert res["remaining_budget"] == Decimal("15000.00")
    assert res["overrun_amount"] == Decimal("0.00")


def test_over_budget():
    res = check_lot_budget_limit("112500.50", "100000.00")
    assert res["within_budget"] is False
    assert res["remaining_budget"] == Decimal("-12500.50")
    assert res["overrun_amount"] == Decimal("12500.50")


def test_invalid_budget_value():
    with pytest.raises(ValueError):
        check_lot_budget_limit("bad", "1000.00")
