from decimal import Decimal
import pytest

from app.commercial.calculator import calculate_lot_net_benefit


def test_calculate_lot_net_benefit_normal():
    assert calculate_lot_net_benefit("1250.456", "340.104") == Decimal("1590.56")


def test_calculate_lot_net_benefit_zero_and_negative():
    assert calculate_lot_net_benefit(0, "0.00") == Decimal("0.00")
    assert calculate_lot_net_benefit("-50.00", "120.50") == Decimal("70.50")


def test_calculate_lot_net_benefit_invalid_value():
    with pytest.raises(ValueError):
        calculate_lot_net_benefit("not-a-number", "10.00")
