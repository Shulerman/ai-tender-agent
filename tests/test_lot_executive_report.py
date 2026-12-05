from datetime import date, datetime, timezone
from decimal import Decimal
from app.commercial.service import build_lot_executive_report


def test_build_lot_executive_report_combines_sections():
    ref_dt = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
    ref_d = date(2026, 12, 5)
    items = [
        {
            "line_id": "1",
            "name": "Кабель ВВГнг",
            "quantity": 10,
            "offers": [
                {"supplier": "Поставщик А", "price": "100.00", "valid_until": "2026-12-20"},
                {"supplier": "Поставщик Б", "price": "125.00", "valid_until": "2026-12-20"},
            ],
        }
    ]

    report = build_lot_executive_report(
        items=items,
        deadline_at="2026-12-10T10:00:00Z",
        margin_percent="20",
        reference_date=ref_d,
        reference_time=ref_dt,
    )
    assert report["lines_count"] == 1
    assert report["suppliers_count"] == 1
    assert report["readiness"]["ready_to_submit"] is True
    assert report["savings"]["total_savings"] == Decimal("250.00")
    assert report["suppliers"][0]["supplier"] == "Поставщик А"
    assert report["rows"][0]["quote_total"] == Decimal("1200.00")
