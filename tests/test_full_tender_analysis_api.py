import uuid

import pytest
from fastapi.testclient import TestClient

from app import main as main_module
from app.database import SessionLocal, TenderDB
from app.documents.models import TenderDocumentDB, TenderAnalysisDB, TenderRequirementDB
from app.commercial.models import (
    CommercialAnalysisDB,
    CommercialMatchRunDB,
    CommercialMatchDB,
    ProductDB,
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


@pytest.fixture
def scenario(db):
    suffix = uuid.uuid4().hex

    tender = TenderDB(
        tender_id=f"FULL-ANALYSIS-{suffix}",
        title="Тест полного анализа",
    )
    db.add(tender)
    db.commit()
    db.refresh(tender)

    commercial = create_commercial_analysis(
        db,
        {"tender_id": tender.tender_id},
    )

    document = TenderDocumentDB(
        document_uuid=str(uuid.uuid4()),
        tender_id=tender.id,
        original_name="full_analysis_test.html",
        file_path="full_analysis_test.html",
        file_hash=None,
        detected_extension=".html",
        size_bytes=100,
    )
    db.add(document)
    db.commit()
    db.refresh(document)

    yield tender, commercial, document

    db.query(CommercialMatchDB).filter(
        CommercialMatchDB.analysis_id == commercial.id
    ).delete(synchronize_session=False)

    db.query(CommercialMatchRunDB).filter(
        CommercialMatchRunDB.commercial_analysis_id == commercial.id
    ).delete(synchronize_session=False)

    db.query(TenderRequirementDB).filter(
        TenderRequirementDB.document_id == document.id
    ).delete(synchronize_session=False)

    db.query(TenderAnalysisDB).filter(
        TenderAnalysisDB.document_id == document.id
    ).delete(synchronize_session=False)

    db.query(TenderDocumentDB).filter(
        TenderDocumentDB.id == document.id
    ).delete(synchronize_session=False)

    db.query(CommercialAnalysisDB).filter(
        CommercialAnalysisDB.id == commercial.id
    ).delete(synchronize_session=False)

    db.query(TenderDB).filter(
        TenderDB.id == tender.id
    ).delete(synchronize_session=False)

    db.commit()


def test_full_analysis_rejects_request_when_gemini_is_disabled(
    client,
    db,
    scenario,
    monkeypatch,
):
    _, commercial, document = scenario
    called = False

    async def forbidden_analyzer(**kwargs):
        nonlocal called
        called = True
        raise AssertionError("Анализ не должен запускаться")

    monkeypatch.setattr(main_module, "is_gemini_enabled", lambda: False)
    monkeypatch.setattr(
        main_module,
        "analyze_and_save_document_requirements",
        forbidden_analyzer,
    )

    response = client.post(
        f"/documents/{document.id}/full-analysis",
        json={"commercial_analysis_id": commercial.id},
    )

    assert response.status_code == 503
    assert called is False


def test_full_analysis_runs_both_stages(
    client,
    db,
    scenario,
    monkeypatch,
):
    _, commercial, document = scenario

    product = ProductDB(
        name=f"Full pipeline product {uuid.uuid4().hex}",
        technical_attributes={
            "diameter": {"value": 10, "unit": "mm"},
            "material": "steel",
        },
    )
    db.add(product)
    db.commit()
    db.refresh(product)

    async def fake_analyzer(db, document_id):
        analysis = TenderAnalysisDB(
            document_id=document_id,
            analysis_type="technical_requirements",
            status="Завершён",
            result_json={"products": [{"name": "Тестовый товар"}]},
        )
        db.add(analysis)
        db.flush()

        requirement = TenderRequirementDB(
            document_id=document_id,
            analysis_id=analysis.id,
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
        db.refresh(analysis)
        db.refresh(requirement)

        return {
            "analysis_id": analysis.id,
            "document_id": document_id,
            "status": "Завершён",
            "requirements_count": 1,
            "requirements_with_source": 1,
            "result": {"products": [{"name": "Тестовый товар"}]},
        }

    monkeypatch.setattr(main_module, "is_gemini_enabled", lambda: True)
    monkeypatch.setattr(
        main_module,
        "analyze_and_save_document_requirements",
        fake_analyzer,
    )

    response = client.post(
        f"/documents/{document.id}/full-analysis",
        json={"commercial_analysis_id": commercial.id},
    )

    assert response.status_code == 200
    result = response.json()

    assert result["document_analysis"]["status"] == "Завершён"
    assert result["document_analysis"]["analysis_id"] is not None

    match_run = result["commercial_match_run"]
    assert match_run["commercial_analysis_id"] == commercial.id
    assert match_run["tender_analysis_id"] == result["document_analysis"]["analysis_id"]
    assert match_run["status"] == "Завершён"
    assert isinstance(match_run["statistics"], dict)

    requirement = db.query(TenderRequirementDB).filter(
        TenderRequirementDB.analysis_id == match_run["tender_analysis_id"],
        TenderRequirementDB.requirement_type == "product",
    ).one()

    match = db.query(CommercialMatchDB).filter(
        CommercialMatchDB.match_run_id == match_run["id"],
        CommercialMatchDB.product_id == product.id,
    ).one()

    assert match.tender_requirement_id == requirement.id
    assert match.analysis_id == commercial.id
    assert match.match_status == "Полное соответствие"



def test_full_analysis_does_not_mark_conflicting_product_as_full_match(
    client,
    db,
    scenario,
    monkeypatch,
):
    _, commercial, document = scenario
    unique_attribute = f"pipeline_dimension_{uuid.uuid4().hex}"
    created_requirement = {}

    product = ProductDB(
        name=f"Full pipeline product {uuid.uuid4().hex}",
        technical_attributes={
            unique_attribute: {"value": 12, "unit": "mm"},
            "material": "steel",
        },
    )
    db.add(product)
    db.commit()
    db.refresh(product)

    async def fake_analyzer(db, document_id):
        analysis = TenderAnalysisDB(
            document_id=document_id,
            analysis_type="technical_requirements",
            status="Завершён",
            result_json={"products": [{"name": "Тестовый товар"}]},
        )
        db.add(analysis)
        db.flush()

        requirement = TenderRequirementDB(
            document_id=document_id,
            analysis_id=analysis.id,
            requirement_type="product",
            requirement_text="Тестовое требование: диаметр 10 мм, сталь",
            attributes={
                "name": "Тестовый товар",
                "attributes": [
                    {
                        "name": unique_attribute,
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
        db.refresh(analysis)
        db.refresh(requirement)
        created_requirement["requirement"] = requirement

        return {
            "analysis_id": analysis.id,
            "document_id": document_id,
            "status": "Завершён",
            "requirements_count": 1,
            "requirements_with_source": 1,
            "result": {"products": [{"name": "Тестовый товар"}]},
        }

    monkeypatch.setattr(main_module, "is_gemini_enabled", lambda: True)
    monkeypatch.setattr(
        main_module,
        "analyze_and_save_document_requirements",
        fake_analyzer,
    )

    response = client.post(
        f"/documents/{document.id}/full-analysis",
        json={"commercial_analysis_id": commercial.id},
    )

    assert response.status_code == 200
    result = response.json()

    assert result["document_analysis"]["status"] == "Завершён"
    assert result["document_analysis"]["analysis_id"] is not None

    match_run = result["commercial_match_run"]
    assert match_run["commercial_analysis_id"] == commercial.id
    assert match_run["tender_analysis_id"] == result["document_analysis"]["analysis_id"]
    assert match_run["status"] == "Завершён"
    assert isinstance(match_run["statistics"], dict)

    requirement = created_requirement["requirement"]

    matches = db.query(CommercialMatchDB).filter(
        CommercialMatchDB.match_run_id == match_run["id"],
        CommercialMatchDB.product_id == product.id,
        CommercialMatchDB.tender_requirement_id == requirement.id,
    ).all()

    assert matches
    assert all(match.match_status != "Полное соответствие" for match in matches)
    assert all(match.analysis_id == commercial.id for match in matches)


def test_full_analysis_matches_multiple_requirements_independently(
    client,
    db,
    scenario,
    monkeypatch,
):
    _, commercial, document = scenario

    attribute_a = f"pipeline_dimension_a_{uuid.uuid4().hex}"
    attribute_b = f"pipeline_dimension_b_{uuid.uuid4().hex}"

    product_a = ProductDB(
        name=f"Pipeline product A {uuid.uuid4().hex}",
        technical_attributes={
            attribute_a: {"value": 10, "unit": "mm"},
            "material": "steel",
        },
    )
    product_b = ProductDB(
        name=f"Pipeline product B {uuid.uuid4().hex}",
        technical_attributes={
            attribute_b: {"value": 20, "unit": "mm"},
            "material": "steel",
        },
    )
    db.add_all([product_a, product_b])
    db.commit()
    db.refresh(product_a)
    db.refresh(product_b)

    created_requirements = {}

    async def fake_analyzer(db, document_id):
        analysis = TenderAnalysisDB(
            document_id=document_id,
            analysis_type="technical_requirements",
            status="Завершён",
            result_json={"products": [{"name": "Тестовые товары"}]},
        )
        db.add(analysis)
        db.flush()

        definitions = [
            ("a", attribute_a, 10),
            ("b", attribute_b, 20),
        ]

        for key, attribute, value in definitions:
            requirement = TenderRequirementDB(
                document_id=document_id,
                analysis_id=analysis.id,
                requirement_type="product",
                requirement_text=f"Требование {key}: {attribute} = {value} мм, сталь",
                attributes={
                    "name": f"Товар {key}",
                    "attributes": [
                        {
                            "name": attribute,
                            "value": value,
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
                evidence_quote=f"Требование {key}",
                extraction_status="Проверено",
            )
            db.add(requirement)
            db.flush()
            created_requirements[key] = requirement

        db.commit()
        db.refresh(analysis)

        for requirement in created_requirements.values():
            db.refresh(requirement)

        return {
            "analysis_id": analysis.id,
            "document_id": document_id,
            "status": "Завершён",
            "requirements_count": 2,
            "requirements_with_source": 2,
            "result": {"products": [{"name": "Тестовые товары"}]},
        }

    monkeypatch.setattr(main_module, "is_gemini_enabled", lambda: True)
    monkeypatch.setattr(
        main_module,
        "analyze_and_save_document_requirements",
        fake_analyzer,
    )

    response = client.post(
        f"/documents/{document.id}/full-analysis",
        json={"commercial_analysis_id": commercial.id},
    )

    assert response.status_code == 200
    result = response.json()

    assert result["document_analysis"]["status"] == "Завершён"

    match_run = result["commercial_match_run"]
    assert match_run["status"] == "Завершён"
    assert match_run["commercial_analysis_id"] == commercial.id

    requirement_a = created_requirements["a"]
    requirement_b = created_requirements["b"]

    matches = db.query(CommercialMatchDB).filter(
        CommercialMatchDB.match_run_id == match_run["id"],
    ).all()

    full_pairs = {
        (match.tender_requirement_id, match.product_id)
        for match in matches
        if match.match_status == "Полное соответствие"
    }

    expected_pairs = {
        (requirement_a.id, product_a.id),
        (requirement_b.id, product_b.id),
    }

    assert full_pairs == expected_pairs

    assert all(match.analysis_id == commercial.id for match in matches)

    cross_matches = [
        match
        for match in matches
        if (
            (match.tender_requirement_id == requirement_a.id and match.product_id == product_b.id)
            or
            (match.tender_requirement_id == requirement_b.id and match.product_id == product_a.id)
        )
    ]

    assert all(
        match.match_status != "Полное соответствие"
        for match in cross_matches
    )

@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"commercial_analysis_id": 0},
        {"commercial_analysis_id": -1},
        {"commercial_analysis_id": "1"},
        {"commercial_analysis_id": True},
        {"commercial_analysis_id": 1, "unexpected": True},
    ],
)
def test_full_analysis_rejects_invalid_payload(
    client,
    scenario,
    monkeypatch,
    payload,
):
    _, _, document = scenario
    monkeypatch.setattr(main_module, "is_gemini_enabled", lambda: True)

    response = client.post(
        f"/documents/{document.id}/full-analysis",
        json=payload,
    )

    assert response.status_code == 422
