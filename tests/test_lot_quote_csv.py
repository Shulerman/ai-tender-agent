import csv
import io
from app.commercial.service import format_lot_quote_rows_csv


def test_format_lot_quote_rows_csv_produces_valid_rows():
    items = [
        {
            "line_id": "10",
            "name": "Кабель 4x16",
            "quantity": 5,
            "offers": [
                {"supplier": "СнабСервис", "price": "200.00"},
                {"supplier": "Альфа", "price": "240.00"},
            ],
        }
    ]

    csv_text = format_lot_quote_rows_csv(items, margin_percent="10", delimiter=";")
    parsed = list(csv.reader(io.StringIO(csv_text), delimiter=";"))
    assert len(parsed) == 2
    assert parsed[0][0] == "line_id"
    assert parsed[1][1] == "Кабель 4x16"
    assert parsed[1][3] == "СнабСервис"
    assert parsed[1][5] == "1000.00"
    assert parsed[1][6] == "1100.00"
    assert parsed[1][7] == "100.00"
    assert parsed[1][8] == "200.00"
    assert parsed[1][9] == "0"
