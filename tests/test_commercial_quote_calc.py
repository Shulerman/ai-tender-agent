from decimal import Decimal
from app.commercial.service import calculate_best_commercial_quote


def test_calculate_best_commercial_quote_selects_cheapest_and_computes_margin():
    items = [
        {
            "line_id": "L-1",
            "name": "Диск отрезной 125x1.0",
            "quantity": 10,
            "offers": [
                {"supplier": "Поставщик Б", "price": "55.00"},
                {"supplier": "Поставщик А", "price": "48.50"},
            ],
        },
        {
            "line_id": "L-2",
            "name": "Перчатки нитриловые",
            "quantity": 5,
            "offers": [
                {"supplier": "Поставщик В", "price": "120.00"},
            ],
        },
    ]

    result = calculate_best_commercial_quote(items, margin_percent=20)
    assert result["has_missing_offers"] is False
    assert result["lines"][0]["supplier"] == "Поставщик А"
    assert result["cost_total"] == Decimal("1085.00")
    assert result["quote_total"] == Decimal("1302.00")
    assert result["profit_total"] == Decimal("217.00")


def test_calculate_best_commercial_quote_flags_missing_offer():
    items = [
        {"line_id": "L-1", "name": "Позиция без КП", "quantity": 2, "offers": []},
    ]
    result = calculate_best_commercial_quote(items, margin_percent=10)
    assert result["has_missing_offers"] is True
    assert result["quote_total"] == Decimal("0.00")
