import io
import json
import uuid

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app import main as main_module
from app.database import SessionLocal
from app.commercial.models import SupplierDB


@pytest.fixture
def db():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


@pytest.fixture
def client(db):
    def override_get_db():
        yield db

    main_module.app.dependency_overrides[main_module.get_db] = override_get_db
    try:
        with TestClient(main_module.app) as test_client:
            yield test_client
    finally:
        main_module.app.dependency_overrides.pop(main_module.get_db, None)


def build_price_list(rows):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Прайс"
    sheet.append(["Артикул", "Наименование", "Цена", "Валюта", "Ед. изм."])
    for row in rows:
        sheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def test_import_error_rows_are_listed_with_reasons(client, db, tmp_path, monkeypatch):
    supplier = SupplierDB(name=f"Ошибки импорта {uuid.uuid4().hex}")
    db.add(supplier)
    db.commit()
    db.refresh(supplier)
    monkeypatch.setattr(main_module, "COMMERCIAL_PRICE_LISTS_DIR", tmp_path)

    content = build_price_list([
        ["ERR-001", "Товар с неверной ценой", "неизвестно", "RUB", "шт."],
        ["ERR-002", None, 100, "RUB", "шт."],
    ])

    response = client.post(
        "/commercial/imports/excel",
        data={
            "supplier_id": str(supplier.id),
            "column_mapping": json.dumps(
                {"article_number": 1, "name": 2, "price": 3, "currency": 4, "unit": 5}
            ),
            "header_row": "1",
            "sheet_name": "Прайс",
        },
        files={"file": (
            "errors.xlsx",
            content,
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )},
    )
    assert response.status_code == 200, response.text
    import_id = response.json()["result"]["import_id"]

    listing = client.get(f"/commercial/imports/{import_id}/errors")
    assert listing.status_code == 200
    body = listing.json()
    assert body["count"] == 2
    assert [item["source_row"] for item in body["rows"]] == [2, 3]
    assert body["rows"][0]["article_number"] == "ERR-001"
    assert "Некорректное числовое значение" in body["rows"][0]["error"]
    assert "Не указано название товара" in body["rows"][1]["error"]


def test_import_errors_endpoint_returns_404_for_unknown_import(client):
    response = client.get("/commercial/imports/999999999/errors")
    assert response.status_code == 404
