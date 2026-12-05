from datetime import date
from app.commercial.service import classify_offer_expiration


def test_classify_offer_expiration_states():
    ref = date(2026, 12, 5)

    expired = classify_offer_expiration(date(2026, 12, 4), reference_date=ref)
    assert expired["status"] == "expired"
    assert expired["days_remaining"] == -1
    assert expired["is_usable"] is False

    soon = classify_offer_expiration("2026-12-10", reference_date=ref, warn_within_days=7)
    assert soon["status"] == "expiring_soon"
    assert soon["days_remaining"] == 5
    assert soon["is_usable"] is True

    valid = classify_offer_expiration(date(2026, 12, 25), reference_date=ref, warn_within_days=7)
    assert valid["status"] == "valid"
    assert valid["days_remaining"] == 20
    assert valid["is_usable"] is True

    no_exp = classify_offer_expiration(None, reference_date=ref)
    assert no_exp["status"] == "no_expiration"
    assert no_exp["days_remaining"] is None
    assert no_exp["is_usable"] is True
