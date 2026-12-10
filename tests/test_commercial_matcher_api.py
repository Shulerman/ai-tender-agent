from datetime import datetime, timedelta
import io
import json
import uuid

from openpyxl import Workbook

import pytest
from fastapi.testclient import TestClient

from app import main as main_module
from app.database import SessionLocal, TenderDB
from app.documents.models import (
    TenderDocumentDB,
    TenderAnalysisDB,
    TenderRequirementDB,
)
from app.commercial.models import (
    CommercialAnalysisDB,
    CommercialMatchRunDB,
    CommercialMatchDB,
    CommercialMatchEvidenceVerificationDB,
    ProductDB,
    SupplierDB,
    SupplierOfferDB,
    PriceListImportRowDB,
)
from app.commercial.service import create_commercial_analysis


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


def create_scenario(db, analysis_type="technical_requirements",
                    status="Завершён"):
    suffix = uuid.uuid4().hex
    tender = TenderDB(
        tender_id=f"MATCHER-API-{suffix}",
        title="Тестовый тендер API matcher",
    )
    db.add(tender)
    db.commit()
    db.refresh(tender)

    commercial_analysis = create_commercial_analysis(
        db,
        {"tender_id": tender.tender_id},
    )

    document = TenderDocumentDB(
        document_uuid=str(uuid.uuid4()),
        tender_id=tender.id,
        original_name="matcher_api_test.html",
        file_path="matcher_api_test.html",
        file_hash=None,
        detected_extension=".html",
        size_bytes=100,
    )
    db.add(document)
    db.flush()

    tender_analysis = TenderAnalysisDB(
        document_id=document.id,
        analysis_type=analysis_type,
        status=status,
        result_json={},
    )
    db.add(tender_analysis)
    db.flush()

    requirement = TenderRequirementDB(
        document_id=document.id,
        analysis_id=tender_analysis.id,
        requirement_type="product",
        requirement_text="Тестовое требование: диаметр 10 мм, сталь",
        attributes={
            "name": "Тестовый товар",
            "attributes": [
                {
                    "name": "diameter",
                    "value": 10,
                    "unit": "mm",
                    "operator": "=",
                    "is_required": True,
                    "evidence": [],
                },
                {
                    "name": "material",
                    "value": "steel",
                    "unit": None,
                    "operator": "=",
                    "is_required": True,
                    "evidence": [],
                },
            ],
        },
        evidence_quote="Тестовое требование",
        extraction_status="Проверено",
    )
    db.add(requirement)
    db.commit()
    db.refresh(tender_analysis)
    db.refresh(requirement)

    return tender, commercial_analysis, tender_analysis, requirement


def test_run_matcher_api_returns_run_and_statistics(client, db):
    _, analysis, tender_analysis, _ = create_scenario(db)

    response = client.post(
        f"/commercial/analyses/{analysis.id}/matches/run",
        json={"tender_analysis_id": tender_analysis.id},
    )

    assert response.status_code == 200
    result = response.json()
    assert result["id"] is not None
    assert result["commercial_analysis_id"] == analysis.id
    assert result["tender_analysis_id"] == tender_analysis.id
    assert result["status"] == "Завершён"
    assert isinstance(result["statistics"], dict)
    assert result["statistics"]["requirements_total"] == 1
    assert result["algorithm_version"] == "1.2"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"tender_analysis_id": 1, "unexpected": True},
        {"tender_analysis_id": 0},
        {"tender_analysis_id": -1},
        {"tender_analysis_id": "1"},
        {"tender_analysis_id": True},
        {"tender_analysis_id": None},
    ],
)
def test_run_matcher_api_rejects_invalid_payload(client, db, payload):
    _, analysis, _, _ = create_scenario(db)

    response = client.post(
        f"/commercial/analyses/{analysis.id}/matches/run",
        json=payload,
    )

    assert response.status_code == 422


def test_run_matcher_api_returns_404_for_missing_analyses(client, db):
    _, analysis, _, _ = create_scenario(db)

    missing_commercial = client.post(
        "/commercial/analyses/999999/matches/run",
        json={"tender_analysis_id": 1},
    )
    assert missing_commercial.status_code == 404

    missing_tender_analysis = client.post(
        f"/commercial/analyses/{analysis.id}/matches/run",
        json={"tender_analysis_id": 999999},
    )
    assert missing_tender_analysis.status_code == 404


@pytest.mark.parametrize(
    ("analysis_type", "status", "expected_detail"),
    [
        (
            "other_analysis",
            "Завершён",
            "Выбранный анализ не является техническим анализом",
        ),
        (
            "technical_requirements",
            "Выполняется",
            "Технический анализ ещё не завершён",
        ),
    ],
)
def test_run_matcher_api_rejects_ineligible_tender_analysis(
    client, db, analysis_type, status, expected_detail
):
    _, analysis, tender_analysis, _ = create_scenario(
        db,
        analysis_type=analysis_type,
        status=status,
    )

    response = client.post(
        f"/commercial/analyses/{analysis.id}/matches/run",
        json={"tender_analysis_id": tender_analysis.id},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == expected_detail


def test_matcher_api_returns_history_and_separates_match_types(client, db):
    _, analysis, tender_analysis, _ = create_scenario(db)

    full_product = ProductDB(
        name=f"API полное соответствие {uuid.uuid4().hex}",
        technical_attributes={
            "diameter": {"value": 10, "unit": "mm"},
            "material": "steel",
        },
    )
    analogue_product = ProductDB(
        name=f"API потенциальный аналог {uuid.uuid4().hex}",
        technical_attributes={
            "diameter": {"value": 10, "unit": "mm"},
        },
    )
    db.add_all([full_product, analogue_product])
    db.commit()

    run_ids = []
    for _ in range(2):
        response = client.post(
            f"/commercial/analyses/{analysis.id}/matches/run",
            json={"tender_analysis_id": tender_analysis.id},
        )
        assert response.status_code == 200
        run_ids.append(response.json()["id"])

    history_response = client.get(
        f"/commercial/analyses/{analysis.id}/match-runs"
    )
    assert history_response.status_code == 200

    history = history_response.json()
    assert len(history) == 2
    assert all(item["algorithm_version"] == "1.2" for item in history)
    assert [item["id"] for item in history] == list(reversed(run_ids))

    matches_response = client.get(
        f"/commercial/analyses/{analysis.id}/matches",
        params={"run_id": run_ids[0]},
    )
    assert matches_response.status_code == 200

    result = matches_response.json()
    assert result["analysis_id"] == analysis.id
    assert result["run_id"] == run_ids[0]

    full_ids = {
        item["product"]["id"]
        for item in result["full_matches"]
        if item["product"] is not None
    }
    analogue_ids = {
        item["product"]["id"]
        for item in result["potential_analogues"]
        if item["product"] is not None
    }

    assert full_product.id in full_ids
    assert analogue_product.id in analogue_ids
    assert full_product.id not in analogue_ids
    assert analogue_product.id not in full_ids


def test_matcher_api_returns_empty_results_without_runs(client, db):
    _, analysis, _, _ = create_scenario(db)

    history_response = client.get(
        f"/commercial/analyses/{analysis.id}/match-runs"
    )
    assert history_response.status_code == 200
    assert history_response.json() == []

    matches_response = client.get(
        f"/commercial/analyses/{analysis.id}/matches"
    )
    assert matches_response.status_code == 200
    assert matches_response.json() == {
        "analysis_id": analysis.id,
        "run_id": None,
        "full_matches": [],
        "potential_analogues": [],
    }


def test_matcher_api_rejects_unknown_or_foreign_run_id(client, db):
    _, analysis, tender_analysis, _ = create_scenario(db)
    _, other_analysis, _, _ = create_scenario(db)

    run = CommercialMatchRunDB(
        commercial_analysis_id=other_analysis.id,
        tender_analysis_id=tender_analysis.id,
        status="Завершён",
        algorithm_version="test",
        started_at=datetime.now(),
        completed_at=datetime.now(),
    )
    db.add(run)
    db.commit()
    db.refresh(run)

    unknown = client.get(
        f"/commercial/analyses/{analysis.id}/matches",
        params={"run_id": 999999},
    )
    assert unknown.status_code == 404

    foreign = client.get(
        f"/commercial/analyses/{analysis.id}/matches",
        params={"run_id": run.id},
    )
    assert foreign.status_code == 404


def test_matcher_api_returns_404_for_unknown_analysis(client):
    assert client.get(
        "/commercial/analyses/999999/match-runs"
    ).status_code == 404

    assert client.get(
        "/commercial/analyses/999999/matches"
    ).status_code == 404

def test_compare_offers_api_returns_ranked_offers(client, db):
    _, analysis, _, _ = create_scenario(db)

    product = ProductDB(
        name=f"Тестовый товар сравнения {uuid.uuid4().hex}",
        unit="шт.",
    )
    supplier = SupplierDB(name=f"Тестовый поставщик {uuid.uuid4().hex}")
    db.add_all([product, supplier])
    db.flush()

    match = CommercialMatchDB(
        analysis_id=analysis.id,
        product_id=product.id,
        tender_requirement="10 штук",
        match_status="Полное соответствие",
        estimated_quantity=10,
    )
    db.add(match)
    db.flush()

    offer = SupplierOfferDB(
        supplier_id=supplier.id,
        product_id=product.id,
        price=150,
        unit="шт.",
        available_quantity=100,
        delivery_cost=0,
        received_at=datetime.now(),
        valid_until=datetime.now() + timedelta(days=5),
        source_type="manual",
        verification_status="Не проверено",
    )
    db.add(offer)
    db.commit()
    db.refresh(match)

    response = client.get(
        f"/commercial/analyses/{analysis.id}/matches/{match.id}/offers/compare"
    )

    assert response.status_code == 200
    result = response.json()
    assert result["analysis_id"] == analysis.id
    assert result["match_id"] == match.id
    assert result["product_id"] == product.id
    assert float(result["estimated_quantity"]) == 10
    assert len(result["ranked_offers"]) == 1
    assert result["ranked_offers"][0]["supplier_name"] == supplier.name
    assert result["ranked_offers"][0]["verification_status"] == "Не проверено"
    assert result["ranked_offers"][0]["freshness_status"] == "Не просрочено"
    assert result["ranked_offers"][0]["freshness_warning"] is None
    assert float(result["ranked_offers"][0]["landed_total"]) == 1500
    assert result["unranked_offers"] == []
    assert result["expired_offers"] == []


def test_compare_offers_api_rejects_missing_estimated_quantity(client, db):
    _, analysis, _, _ = create_scenario(db)

    product = ProductDB(
        name=f"Товар без количества {uuid.uuid4().hex}",
        unit="шт.",
    )
    db.add(product)
    db.flush()

    match = CommercialMatchDB(
        analysis_id=analysis.id,
        product_id=product.id,
        tender_requirement="Количество не указано",
        match_status="Полное соответствие",
        estimated_quantity=None,
    )
    db.add(match)
    db.commit()

    response = client.get(
        f"/commercial/analyses/{analysis.id}/matches/{match.id}/offers/compare"
    )

    assert response.status_code == 422
    assert "количество не определено" in response.json()["detail"]


def test_compare_offers_api_rejects_match_from_another_analysis(client, db):
    _, analysis, _, _ = create_scenario(db)
    _, other_analysis, _, _ = create_scenario(db)

    product = ProductDB(
        name=f"Чужой товар {uuid.uuid4().hex}",
        unit="шт.",
    )
    db.add(product)
    db.flush()

    match = CommercialMatchDB(
        analysis_id=other_analysis.id,
        product_id=product.id,
        tender_requirement="10 штук",
        match_status="Полное соответствие",
        estimated_quantity=10,
    )
    db.add(match)
    db.commit()

    response = client.get(
        f"/commercial/analyses/{analysis.id}/matches/{match.id}/offers/compare"
    )

    assert response.status_code == 404



def _create_match_with_offer(db, verification_status="Не проверено", expired=False):
    _, analysis, _, _ = create_scenario(db)

    product = ProductDB(
        name=f"Товар выбора предложения {uuid.uuid4().hex}",
        unit="шт.",
    )
    supplier = SupplierDB(
        name=f"Поставщик выбора предложения {uuid.uuid4().hex}"
    )
    db.add_all([product, supplier])
    db.flush()

    match = CommercialMatchDB(
        analysis_id=analysis.id,
        product_id=product.id,
        tender_requirement="10 штук",
        match_status="Полное соответствие",
        estimated_quantity=10,
        notes="Существующая заметка",
    )
    db.add(match)
    db.flush()

    offer = SupplierOfferDB(
        supplier_id=supplier.id,
        product_id=product.id,
        price=150,
        currency="RUB",
        unit="шт.",
        available_quantity=100,
        delivery_cost=100,
        received_at=datetime.now(),
        valid_until=(
            datetime.now() - timedelta(days=1)
            if expired
            else datetime.now() + timedelta(days=5)
        ),
        source_type="manual",
        verification_status=verification_status,
    )
    db.add(offer)
    db.commit()
    db.refresh(match)
    db.refresh(offer)

    return analysis, match, offer


def test_select_commercial_match_offer_saves_calculated_prices(client, db):
    analysis, match, offer = _create_match_with_offer(db)

    response = client.put(
        f"/commercial/analyses/{analysis.id}/matches/{match.id}/offer",
        json={"offer_id": offer.id},
    )

    assert response.status_code == 200
    result = response.json()
    assert result["offer_id"] == offer.id
    assert result["verification_status"] == "Не проверено"
    assert float(result["estimated_unit_price"]) == 150
    assert float(result["estimated_total_price"]) == 1600
    assert result["currency"] == "RUB"

    db.refresh(match)
    assert match.offer_id == offer.id
    assert float(match.estimated_unit_price) == 150
    assert float(match.estimated_total_price) == 1600
    assert match.notes == "Существующая заметка"


def test_select_commercial_match_offer_rejects_expired_offer(client, db):
    analysis, match, offer = _create_match_with_offer(db, expired=True)

    response = client.put(
        f"/commercial/analyses/{analysis.id}/matches/{match.id}/offer",
        json={"offer_id": offer.id},
    )

    assert response.status_code == 422
    db.refresh(match)
    assert match.offer_id is None


def test_select_commercial_match_offer_rejects_declined_offer(client, db):
    analysis, match, offer = _create_match_with_offer(
        db,
        verification_status="Отклонено",
    )

    response = client.put(
        f"/commercial/analyses/{analysis.id}/matches/{match.id}/offer",
        json={"offer_id": offer.id},
    )

    assert response.status_code == 422
    db.refresh(match)
    assert match.offer_id is None


def test_compare_offers_api_keeps_expired_confirmed_offer_separate(client, db):
    _, analysis, _, _ = create_scenario(db)

    product = ProductDB(
        name=f"Просроченный товар {uuid.uuid4().hex}",
        unit="шт.",
    )
    supplier = SupplierDB(name=f"Поставщик просроченного товара {uuid.uuid4().hex}")
    db.add_all([product, supplier])
    db.flush()

    match = CommercialMatchDB(
        analysis_id=analysis.id,
        product_id=product.id,
        tender_requirement="10 штук",
        match_status="Полное соответствие",
        estimated_quantity=10,
    )
    db.add(match)
    db.flush()

    offer = SupplierOfferDB(
        supplier_id=supplier.id,
        product_id=product.id,
        price=150,
        unit="шт.",
        available_quantity=100,
        delivery_cost=0,
        received_at=datetime.now(),
        valid_until=datetime.now() - timedelta(days=1),
        source_type="manual",
        verification_status="Подтверждено",
    )
    db.add(offer)
    db.commit()

    response = client.get(
        f"/commercial/analyses/{analysis.id}/matches/{match.id}/offers/compare"
    )

    assert response.status_code == 200
    result = response.json()
    assert result["ranked_offers"] == []
    assert len(result["expired_offers"]) == 1

    expired = result["expired_offers"][0]
    assert expired["verification_status"] == "Подтверждено"
    assert expired["freshness_status"] == "Требуется перепроверка"
    assert expired["freshness_warning"] == (
        "Требуется уточнить у поставщика актуальность цены и наличия"
    )
    assert float(expired["landed_total"]) == 1500


def test_excel_imported_catalog_product_is_used_by_matcher_api(
    client, db, tmp_path, monkeypatch
):
    supplier = SupplierDB(name=f"Matcher Excel supplier {uuid.uuid4().hex}")
    article = f"MATCHER-EXCEL-{uuid.uuid4().hex}"
    product = ProductDB(
        name=f"Matcher Excel product {article}",
        article_number=article,
        technical_attributes={
            "diameter": {"value": 10, "unit": "mm"},
            "material": "steel",
        },
        created_at=datetime.now(),
    )
    db.add_all([supplier, product])
    db.commit()
    db.refresh(supplier)
    db.refresh(product)

    _, analysis, tender_analysis, _ = create_scenario(db)
    monkeypatch.setattr(
        main_module, "COMMERCIAL_PRICE_LISTS_DIR", tmp_path
    )

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Прайс"
    sheet.append(["Артикул", "Наименование", "Цена", "Валюта", "Ед. изм."])
    sheet.append([article, product.name, 150, "RUB", "шт."])
    buffer = io.BytesIO()
    workbook.save(buffer)

    imported = client.post(
        "/commercial/imports/excel",
        data={
            "supplier_id": str(supplier.id),
            "column_mapping": json.dumps({
                "article_number": 1,
                "name": 2,
                "price": 3,
                "currency": 4,
                "unit": 5,
            }),
            "header_row": "1",
            "sheet_name": "Прайс",
        },
        files={"file": (
            "matcher.xlsx",
            buffer.getvalue(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )},
    )

    assert imported.status_code == 200
    import_id = imported.json()["result"]["import_id"]

    import_row = db.query(PriceListImportRowDB).filter_by(
        import_id=import_id
    ).one()
    assert import_row.product_id == product.id

    response = client.post(
        f"/commercial/analyses/{analysis.id}/matches/run",
        json={"tender_analysis_id": tender_analysis.id},
    )

    assert response.status_code == 200
    run_id = response.json()["id"]
    match = db.query(CommercialMatchDB).filter_by(
        match_run_id=run_id,
        product_id=product.id,
    ).one()

    assert match.match_status == "Полное соответствие"
    assert response.json()["statistics"]["matches_created"] >= 1

def test_calculate_commercial_analysis_uses_confirmed_landed_total(client, db):
    analysis, match, offer = _create_match_with_offer(
        db,
        verification_status="Подтверждено",
    )
    selected = client.put(
        f"/commercial/analyses/{analysis.id}/matches/{match.id}/offer",
        json={"offer_id": offer.id},
    )
    assert selected.status_code == 200

    response = client.post(
        f"/commercial/analyses/{analysis.id}/calculate",
        json={"contract_revenue": 5000, "additional_costs": 100},
    )

    assert response.status_code == 200
    result = response.json()
    assert result["calculation_status"] == "complete"
    assert float(result["total_purchase_cost"]) == 1600
    assert float(result["gross_profit"]) == 3300
    assert result["status"] == "Завершён"

    db.refresh(analysis)
    assert float(analysis.total_purchase_cost) == 1600
    assert float(analysis.gross_profit) == 3300
    assert analysis.completed_at is not None


def test_calculate_commercial_analysis_excludes_unverified_offer(client, db):
    analysis, match, offer = _create_match_with_offer(
        db,
        verification_status="Не проверено",
    )
    selected = client.put(
        f"/commercial/analyses/{analysis.id}/matches/{match.id}/offer",
        json={"offer_id": offer.id},
    )
    assert selected.status_code == 200

    response = client.post(
        f"/commercial/analyses/{analysis.id}/calculate",
        json={"contract_revenue": 5000, "additional_costs": 100},
    )

    assert response.status_code == 200
    result = response.json()
    assert result["calculation_status"] == "incomplete"
    assert result["total_purchase_cost"] is None
    assert result["known_purchase_cost"] == 0
    assert result["status"] == "Не завершён"
    assert any("не подтверждена" in item for item in result["missing_data"])

    db.refresh(analysis)
    assert analysis.total_purchase_cost is None
    assert analysis.completed_at is None



def test_calculate_commercial_analysis_excludes_expired_selected_offer(client, db):
    analysis, match, offer = _create_match_with_offer(
        db,
        verification_status="Подтверждено",
    )
    selected = client.put(
        f"/commercial/analyses/{analysis.id}/matches/{match.id}/offer",
        json={"offer_id": offer.id},
    )
    assert selected.status_code == 200

    offer.valid_until = datetime.now() - timedelta(days=1)
    db.commit()

    response = client.post(
        f"/commercial/analyses/{analysis.id}/calculate",
        json={"contract_revenue": 5000, "additional_costs": 100},
    )

    assert response.status_code == 200
    result = response.json()
    assert result["calculation_status"] == "incomplete"
    assert result["total_purchase_cost"] is None
    assert result["status"] == "Не завершён"


def test_calculate_commercial_analysis_excludes_offer_rejected_after_selection(client, db):
    analysis, match, offer = _create_match_with_offer(
        db,
        verification_status="Подтверждено",
    )
    selected = client.put(
        f"/commercial/analyses/{analysis.id}/matches/{match.id}/offer",
        json={"offer_id": offer.id},
    )
    assert selected.status_code == 200

    verification = client.post(
        f"/commercial/offers/{offer.id}/verification",
        json={
            "verification_status": "Отклонено",
            "verified_by": "Тестовый пользователь",
            "notes": "Цена не подтверждена",
        },
    )
    assert verification.status_code == 200
    assert verification.json()["verification_status"] == "Отклонено"

    response = client.post(
        f"/commercial/analyses/{analysis.id}/calculate",
        json={"contract_revenue": 5000, "additional_costs": 100},
    )

    assert response.status_code == 200
    result = response.json()
    assert result["calculation_status"] == "incomplete"
    assert result["total_purchase_cost"] is None
    assert result["status"] == "Не завершён"


def test_calculate_commercial_analysis_uses_saved_price_snapshot(client, db):
    analysis, match, offer = _create_match_with_offer(
        db,
        verification_status="Подтверждено",
    )
    selected = client.put(
        f"/commercial/analyses/{analysis.id}/matches/{match.id}/offer",
        json={"offer_id": offer.id},
    )
    assert selected.status_code == 200

    saved_unit_price = match.estimated_unit_price
    saved_total_price = match.estimated_total_price
    assert float(saved_total_price) == 1600

    offer.price = 999
    offer.delivery_cost = 999
    db.commit()

    response = client.post(
        f"/commercial/analyses/{analysis.id}/calculate",
        json={"contract_revenue": 5000, "additional_costs": 100},
    )

    assert response.status_code == 200
    result = response.json()
    assert result["calculation_status"] == "complete"
    assert float(result["total_purchase_cost"]) == 1600

    db.refresh(match)
    assert match.estimated_unit_price == saved_unit_price
    assert match.estimated_total_price == saved_total_price


def test_calculate_commercial_analysis_requires_landed_total(client, db):
    analysis, match, offer = _create_match_with_offer(
        db,
        verification_status="Подтверждено",
    )
    selected = client.put(
        f"/commercial/analyses/{analysis.id}/matches/{match.id}/offer",
        json={"offer_id": offer.id},
    )
    assert selected.status_code == 200

    match.estimated_total_price = None
    db.commit()

    response = client.post(
        f"/commercial/analyses/{analysis.id}/calculate",
        json={"contract_revenue": 5000, "additional_costs": 100},
    )

    assert response.status_code == 200
    result = response.json()
    assert result["calculation_status"] == "incomplete"
    assert result["total_purchase_cost"] is None
    assert any("полная стоимость" in item for item in result["missing_data"])


def test_calculate_commercial_analysis_validates_payload_and_analysis(client):
    assert client.post(
        "/commercial/analyses/999999/calculate",
        json={"contract_revenue": 1000, "additional_costs": 0},
    ).status_code == 404

    assert client.post(
        "/commercial/analyses/1/calculate",
        json={"contract_revenue": 1000},
    ).status_code == 422

def _create_evidence_verification_match(db):
    _, analysis, _, requirement = create_scenario(db)
    match = CommercialMatchDB(
        analysis_id=analysis.id,
        tender_requirement_id=requirement.id,
        tender_requirement=requirement.requirement_text,
        match_status="Полное соответствие",
        evidence_status="Не проверено",
    )
    db.add(match)
    db.commit()
    db.refresh(match)
    return analysis, match


def test_manual_evidence_verification_history_is_append_only_and_updates_current_status(client, db):
    analysis, match = _create_evidence_verification_match(db)
    url = f"/commercial/analyses/{analysis.id}/matches/{match.id}/evidence-verification"
    for status, person, basis in (
        ("Подтверждено", "Иванов И.И.", "Сверка паспорта изделия"),
        ("Отклонено", "Петров П.П.", "Характеристика не подтверждена"),
    ):
        response = client.post(url, json={
            "verification_status": status,
            "verified_by": person,
            "basis": basis,
        })
        assert response.status_code == 200

    history = client.get(
        f"/commercial/analyses/{analysis.id}/matches/{match.id}/evidence-verifications"
    )
    assert history.status_code == 200
    assert [x["verification_status"] for x in history.json()] == ["Отклонено", "Подтверждено"]
    db.refresh(match)
    assert match.evidence_status == "Отклонено"
    assert db.query(CommercialMatchEvidenceVerificationDB).filter_by(
        commercial_match_id=match.id
    ).count() == 2


@pytest.mark.parametrize("payload", [
    {"verification_status": "Не проверено", "verified_by": "Иванов", "basis": "Основание"},
    {"verification_status": "Подтверждено", "verified_by": "", "basis": "Основание"},
    {"verification_status": "Подтверждено", "verified_by": "Иванов", "basis": ""},
    {"verification_status": "Подтверждено", "verified_by": "Иванов", "basis": "Основание", "unexpected": 1},
])
def test_manual_evidence_verification_rejects_invalid_payload(client, db, payload):
    analysis, match = _create_evidence_verification_match(db)
    response = client.post(
        f"/commercial/analyses/{analysis.id}/matches/{match.id}/evidence-verification",
        json=payload,
    )
    assert response.status_code == 422


def test_manual_evidence_verification_rejects_match_from_another_analysis(client, db):
    analysis, match = _create_evidence_verification_match(db)
    other_analysis, _ = _create_evidence_verification_match(db)
    response = client.post(
        f"/commercial/analyses/{other_analysis.id}/matches/{match.id}/evidence-verification",
        json={
            "verification_status": "Подтверждено",
            "verified_by": "Иванов",
            "basis": "Проверка паспорта",
        },
    )
    assert response.status_code == 404


def test_product_evidence_history_is_independent_from_supplier_offer_history(client, db):
    from app.commercial.models import SupplierOfferVerificationDB

    analysis, match, offer = _create_match_with_offer(db)
    evidence_url = (
        f"/commercial/analyses/{analysis.id}/matches/{match.id}"
    )
    evidence_history_url = f"{evidence_url}/evidence-verifications"
    supplier_history_url = f"/commercial/offers/{offer.id}/verifications"

    evidence_response = client.post(
        f"{evidence_url}/evidence-verification",
        json={
            "verification_status": "Отклонено",
            "verified_by": "Иванов И.И.",
            "basis": "Характеристика не подтверждена",
            "evidence_reference": "Паспорт изделия, стр. 4",
        },
    )
    assert evidence_response.status_code == 200

    db.refresh(match)
    db.refresh(offer)
    assert match.evidence_status == "Отклонено"
    assert offer.verification_status == "Не проверено"

    evidence_history_response = client.get(evidence_history_url)
    supplier_history_response = client.get(supplier_history_url)
    assert evidence_history_response.status_code == 200
    assert supplier_history_response.status_code == 200

    evidence_history_before = evidence_history_response.json()
    assert len(evidence_history_before) == 1
    assert evidence_history_before[0]["verification_status"] == "Отклонено"
    assert supplier_history_response.json() == []

    supplier_response = client.post(
        f"/commercial/offers/{offer.id}/verification",
        json={
            "verification_status": "Подтверждено",
            "verified_by": "Петров П.П.",
            "notes": "Цена и наличие проверены",
        },
    )
    assert supplier_response.status_code == 200

    db.refresh(match)
    db.refresh(offer)
    assert offer.verification_status == "Подтверждено"
    assert match.evidence_status == "Отклонено"

    evidence_history_after = client.get(evidence_history_url)
    supplier_history_after = client.get(supplier_history_url)
    assert evidence_history_after.status_code == 200
    assert supplier_history_after.status_code == 200

    assert evidence_history_after.json() == evidence_history_before
    supplier_history = supplier_history_after.json()
    assert len(supplier_history) == 1
    assert supplier_history[0]["verification_status"] == "Подтверждено"

    assert (
        CommercialMatchEvidenceVerificationDB.__tablename__
        != SupplierOfferVerificationDB.__tablename__
    )
    assert (
        CommercialMatchEvidenceVerificationDB.__table__.c.commercial_match_id
        is not None
    )
    assert SupplierOfferVerificationDB.__table__.c.offer_id is not None


def test_matcher_and_auto_select_pick_best_offer_across_many_suppliers(client, db):
    tender, analysis, tender_analysis, requirement = create_scenario(db)
    doc = db.get(TenderDocumentDB, requirement.document_id)
    if doc is not None and tender is not None:
        doc.tender_id = tender.id

    product = ProductDB(
        name=f"Товар N поставщиков {uuid.uuid4().hex}",
        unit="шт.",
        technical_attributes={
            "diameter": {"value": 10, "unit": "mm"},
            "material": "steel",
        },
    )
    db.add(product)
    db.flush()

    suppliers = [
        SupplierDB(name=f"Поставщик {idx} {uuid.uuid4().hex}")
        for idx in range(1, 6)
    ]
    db.add_all(suppliers)
    db.flush()

    # 5 поставщиков: #1 дорогой, #2 не хватает остатка, #3 лучший подтверждённый, #4 дешевле но просрочен, #5 дороже #3
    offers = [
        SupplierOfferDB(
            supplier_id=suppliers[0].id,
            product_id=product.id,
            price=200,
            currency="RUB",
            unit="шт.",
            available_quantity=50,
            delivery_cost=100,
            delivery_time_days=3,
            received_at=datetime.now(),
            valid_until=datetime.now() + timedelta(days=10),
            source_type="manual",
            verification_status="Подтверждено",
        ),
        SupplierOfferDB(
            supplier_id=suppliers[1].id,
            product_id=product.id,
            price=90,
            currency="RUB",
            unit="шт.",
            available_quantity=5,
            delivery_cost=0,
            delivery_time_days=1,
            received_at=datetime.now(),
            valid_until=datetime.now() + timedelta(days=10),
            source_type="manual",
            verification_status="Подтверждено",
        ),
        SupplierOfferDB(
            supplier_id=suppliers[2].id,
            product_id=product.id,
            price=120,
            currency="RUB",
            unit="шт.",
            available_quantity=20,
            delivery_cost=50,
            delivery_time_days=2,
            received_at=datetime.now(),
            valid_until=datetime.now() + timedelta(days=10),
            source_type="manual",
            verification_status="Подтверждено",
        ),
        SupplierOfferDB(
            supplier_id=suppliers[3].id,
            product_id=product.id,
            price=80,
            currency="RUB",
            unit="шт.",
            available_quantity=100,
            delivery_cost=0,
            delivery_time_days=1,
            received_at=datetime.now(),
            valid_until=datetime.now() - timedelta(days=1),
            source_type="manual",
            verification_status="Подтверждено",
        ),
        SupplierOfferDB(
            supplier_id=suppliers[4].id,
            product_id=product.id,
            price=135,
            currency="RUB",
            unit="шт.",
            available_quantity=30,
            delivery_cost=0,
            delivery_time_days=1,
            received_at=datetime.now(),
            valid_until=datetime.now() + timedelta(days=10),
            source_type="manual",
            verification_status="Подтверждено",
        ),
    ]
    db.add_all(offers)
    db.commit()

    run_resp = client.post(
        f"/commercial/analyses/{analysis.id}/matches/run",
        json={"tender_analysis_id": tender_analysis.id},
    )
    assert run_resp.status_code == 200, f"Unexpected status {run_resp.status_code}: {run_resp.text}"
    run_id = run_resp.json()["id"]

    match_obj = db.query(CommercialMatchDB).filter_by(
        match_run_id=run_id,
        product_id=product.id,
    ).one()
    match_obj.estimated_quantity = 10
    db.commit()

    auto_resp = client.post(
        f"/commercial/analyses/{analysis.id}/matches/auto-select-offers",
        json={"run_id": run_id, "require_verified": True},
    )
    assert auto_resp.status_code == 200
    auto_data = auto_resp.json()
    assert auto_data["selected_count"] == 1

    picked_item = next(x for x in auto_data["items"] if x["match_id"] == match_obj.id)
    assert picked_item["offer_id"] == offers[2].id
    assert picked_item["estimated_unit_price"] == 120.0
    assert picked_item["estimated_total_price"] == 1250.0
    assert len(picked_item["alternatives"]) == 2

    matches_resp = client.get(
        f"/commercial/analyses/{analysis.id}/matches",
        params={"run_id": run_id},
    )
    assert matches_resp.status_code == 200
    full_matches = matches_resp.json()["full_matches"]
    picked_match = next(m for m in full_matches if m["id"] == match_obj.id)
    assert picked_match["offer_id"] == offers[2].id
    assert len(picked_match["offers_comparison"]["ranked_offers"]) == 3


