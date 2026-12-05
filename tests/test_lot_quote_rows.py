from decimal import Decimal
from app.commercial.service import build_lot_quote_rows


def test_build_lot_quote_rows_computes_rows():
    items = [
        {
            "line_id": "1",
            "name": "Автомат 16А",
            "quantity": 4,
            "offers": [
                {"supplier": "Альфа", "price": "500.00"},
                {"supplier": "Бета", "price": "400.00"},
            ],
        },
        {
            "line_id": "2",
            "name": "Кабель-канал",
            "quantity": 10,
            "offers": [],
        },
    ]

    rows = build_lot_quote_rows(items, margin_percent="25")
    assert len(rows) == 2
    assert rows[0]["supplier"] == "Бета"
    assert rows[0]["cost_total"] == Decimal("1600.00")
    assert rows[0]["quote_total"] == Decimal("2000.00")
    assert rows[0]["margin_amount"] == Decimal("400.00")
    assert rows[0]["savings_vs_max"] == Decimal("400.00")
    assert rows[1]["missing_offer"] is True
