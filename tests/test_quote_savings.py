from decimal import Decimal
from app.commercial.service import calculate_quote_savings


def test_calculate_quote_savings_computes_amount_and_percent():
    items = [
        {
            "line_id": "L-1",
            "name": "Труба ПНД 32",
            "quantity": 10,
            "offers": [
                {"supplier": "S1", "price": "100.00"},
                {"supplier": "S2", "price": "80.00"},
            ],
        },
        {
            "line_id": "L-2",
            "name": "Кран шаровой 1\"",
            "quantity": 5,
            "offers": [
                {"supplier": "S1", "price": "200.00"},
                {"supplier": "S2", "price": "160.00"},
            ],
        },
    ]

    res = calculate_quote_savings(items)
    assert res["worst_total"] == Decimal("2000.00")
    assert res["best_total"] == Decimal("1600.00")
    assert res["total_savings"] == Decimal("400.00")
    assert res["savings_percent"] == Decimal("20.00")
