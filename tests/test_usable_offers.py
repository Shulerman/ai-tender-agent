from datetime import date
from decimal import Decimal
from app.commercial.service import filter_usable_supplier_offers


def test_filter_usable_supplier_offers_excludes_expired_and_sorts_by_price():
    ref = date(2026, 12, 5)
    offers = [
        {"supplier": "СтарыйПрайс", "price": "80.00", "valid_until": "2026-12-01"},
        {"supplier": "ДорогойСвежий", "price": "150.00", "valid_until": "2026-12-25"},
        {"supplier": "Оптимальный", "price": "115.00", "valid_until": "2026-12-10"},
    ]

    res = filter_usable_supplier_offers(offers, reference_date=ref, exclude_expired=True)
    assert len(res["usable_offers"]) == 2
    assert len(res["excluded_offers"]) == 1
    assert res["excluded_offers"][0]["supplier"] == "СтарыйПрайс"
    assert res["excluded_offers"][0]["exclusion_reason"] == "expired_offer"
    assert res["best_offer"]["supplier"] == "Оптимальный"
    assert res["best_offer"]["price"] == Decimal("115.00")
    assert res["best_offer"]["expiration"]["status"] == "expiring_soon"
