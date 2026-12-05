import uuid
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app import main as main_module
from app.database import SessionLocal
from app.commercial.models import PriceListImportDB, SupplierDB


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


def test_supplier_import_history_is_newest_first(client, db):
    supplier = SupplierDB(name=f"История импортов {uuid.uuid4().hex}")
    db.add(supplier)
    db.commit()
    db.refresh(supplier)

    older = PriceListImportDB(
        supplier_id=supplier.id,
        file_name="older.xlsx",
        header_row=1,
        status="Завершён",
        total_rows=2,
        imported_rows=2,
        error_rows=0,
        created_at=datetime(2026, 1, 1, 10, 0),
    )
    newer = PriceListImportDB(
        supplier_id=supplier.id,
        file_name="newer.xlsx",
        header_row=1,
        status="Завершён с ошибками",
        total_rows=3,
        imported_rows=2,
        error_rows=1,
        created_at=datetime(2026, 1, 2, 10, 0),
    )
    db.add_all([older, newer])
    db.commit()

    response = client.get(f"/commercial/suppliers/{supplier.id}/imports")

    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 2
    assert [item["file_name"] for item in body["imports"]] == [
        "newer.xlsx",
        "older.xlsx",
    ]
    assert body["imports"][0]["error_rows"] == 1
    assert body["imports"][0]["status"] == "Завершён с ошибками"


def test_supplier_import_history_returns_404_for_unknown_supplier(client):
    response = client.get("/commercial/suppliers/999999999/imports")
    assert response.status_code == 404
