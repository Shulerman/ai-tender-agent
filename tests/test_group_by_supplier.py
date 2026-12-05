from decimal import Decimal
from app.commercial.service import group_lot_lines_by_supplier


def test_group_lot_lines_by_supplier_aggregates_totals():
    items = [
        {
            "line_id": "1",
            "name": "Позиция А",
            "quantity": 10,
            "offers": [
                {"supplier": "Поставщик 1", "price": "100.00"},
                {"supplier": "Поставщик 2", "price": "120.00"},
            ],
        },
        {
            "line_id": "2",
            "name": "Позиция Б",
            "quantity": 2,
            "offers": [
                {"supplier": "Поставщик 1", "price": "300.00"},
                {"supplier": "Поставщик 2", "price": "250.00"},
            ],
        },
    ]

    grouped = group_lot_lines_by_supplier(items, margin_percent="20")
    assert len(grouped) == 2
    assert grouped[0]["supplier"] == "Поставщик 1"
    assert grouped[0]["lines_count"] == 1
    assert grouped[0]["cost_total"] == Decimal("1000.00")
    assert grouped[0]["quote_total"] == Decimal("1200.00")
    assert grouped[1]["supplier"] == "Поставщик 2"
    assert grouped[1]["lines_count"] == 1
    assert grouped[1]["cost_total"] == Decimal("500.00")
    assert grouped[1]["quote_total"] == Decimal("600.00")
