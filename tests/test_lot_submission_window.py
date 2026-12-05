from datetime import datetime, timezone
from app.commercial.service import evaluate_lot_submission_window


def test_evaluate_lot_submission_window_statuses():
    ref = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)

    overdue = evaluate_lot_submission_window("2026-12-05T10:00:00Z", reference_time=ref)
    assert overdue["status"] == "overdue"
    assert overdue["can_submit"] is False
    assert overdue["hours_remaining"] == -2.0

    urgent = evaluate_lot_submission_window("2026-12-06T06:00:00Z", reference_time=ref, urgent_within_hours=48)
    assert urgent["status"] == "urgent"
    assert urgent["can_submit"] is True
    assert urgent["hours_remaining"] == 18.0

    active = evaluate_lot_submission_window("2026-12-10T12:00:00Z", reference_time=ref, urgent_within_hours=48)
    assert active["status"] == "active"
    assert active["can_submit"] is True
    assert active["hours_remaining"] == 120.0

    no_dl = evaluate_lot_submission_window(None, reference_time=ref)
    assert no_dl["status"] == "no_deadline"
    assert no_dl["can_submit"] is True
    assert no_dl["hours_remaining"] is None
