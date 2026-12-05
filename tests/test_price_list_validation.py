from decimal import Decimal
from app.commercial.service import validate_price_list_rows


def test_validate_price_list_rows_separates_valid_and_invalid_rows():
    rows = [
        {"row_number": 2, "sku": "SKU-101", "name": "Болт М10", "price": "12,50", "quantity": "100"},
        {"row_number": 3, "sku": "sku-101", "name": "Болт М10 дубль", "price": "12.50", "quantity": "50"},
        {"row_number": 4, "sku": "SKU-102", "name": "Гайка М10", "price": "-5", "quantity": "10"},
        {"row_number": 5, "sku": "", "name": "", "price": "abc", "quantity": "0"},
    ]

    report = validate_price_list_rows(rows)
    assert report["total_rows"] == 4
    assert report["valid_count"] == 1
    assert report["error_count"] == 3
    assert report["valid_rows"][0]["price"] == Decimal("12.50")
    assert "duplicate_sku" in report["errors"][0]["errors"]
    assert "invalid_price" in report["errors"][1]["errors"]
    assert "missing_sku_and_name" in report["errors"][2]["errors"]
    assert "invalid_price" in report["errors"][2]["errors"]
    assert "invalid_quantity" in report["errors"][2]["errors"]
