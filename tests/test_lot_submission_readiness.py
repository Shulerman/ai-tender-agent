from datetime import date, datetime, timezone
from decimal import Decimal
from app.commercial.service import assess_lot_submission_readiness


def test_assess_lot_submission_readiness_ready_and_blocked():
    ref_dt = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
    ref_d = date(2026, 12, 5)
    items = [
        {
            "line_id": "1",
            "name": "Кабель ВВГнг 3x2.5",
            "quantity": 10,
            "offers": [
                {"supplier": "ОптСнаб", "price": "100.00", "valid_until": "2026-12-20"},
                {"supplier": "Резерв", "price": "110.00", "valid_until": "2026-12-01"},
            ],
        }
    ]

    ready = assess_lot_submission_readiness(
        items=items,
        deadline_at="2026-12-10T10:00:00Z",
        margin_percent="20",
        reference_date=ref_d,
        reference_time=ref_dt,
    )
    assert ready["ready_to_submit"] is True
    assert ready["blockers"] == []
    assert ready["expired_offers_count"] == 1
    assert ready["quote_summary"]["quote_total"] == Decimal("1200.00")

    blocked = assess_lot_submission_readiness(
        items=items,
        deadline_at="2026-12-05T08:00:00Z",
        margin_percent="20",
        reference_date=ref_d,
        reference_time=ref_dt,
    )
    assert blocked["ready_to_submit"] is False
    assert "deadline_overdue" in blocked["blockers"]
