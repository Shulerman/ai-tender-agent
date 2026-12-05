from decimal import Decimal

from app.commercial.service import build_lot_benefit_summary, calculate_lot_net_benefit


def test_build_lot_benefit_summary_structure_and_net_benefit():
    items = [
        {
            "line_id": "1",
            "name": "Cable VVGng",
            "quantity": 10,
            "offers": [],
        }
    ]
    summary = build_lot_benefit_summary(items=items, margin_percent="15")
    assert summary["lines_count"] == 1
    assert summary["savings_amount"] == Decimal("0.00")
    assert summary["margin_amount"] == Decimal("0.00")
    assert summary["net_benefit"] == calculate_lot_net_benefit(
        summary["savings_amount"], summary["margin_amount"]
    )
