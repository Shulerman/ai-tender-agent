from datetime import datetime, timedelta
from decimal import Decimal
import os
import tempfile
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


def _setup_e2e_env():
    tmp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp_db.close()
    os.environ["DATABASE_URL"] = f"sqlite:///{tmp_db.name}"
    os.environ["POSTGRES_PASSWORD"] = "ci-test-only"
    os.environ["GEMINI_ENABLED"] = "false"

    from app.database import Base
    from app.main import app, get_db
    from app import main as m

    engine = create_engine(
        os.environ["DATABASE_URL"],
        connect_args={"check_same_thread": False},
    )
    TestingSessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
    )
    Base.metadata.create_all(bind=engine)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    client = TestClient(app)
    return tmp_db.name, engine, TestingSessionLocal, app, m, client


def _teardown_e2e_env(db_path, engine, app):
    app.dependency_overrides.clear()
    engine.dispose()
    try:
        os.remove(db_path)
    except OSError:
        pass


def _seed_commercial_fixture(db, m, code_suffix: str):
    sup = m.SupplierDB(name=f"Поставщик {code_suffix}")
    db.add(sup)
    db.flush()

    tender = m.TenderDB(
        tender_id=f"T-{code_suffix}",
        title=f"Тендер {code_suffix}",
        status="Новый",
    )
    db.add(tender)
    db.flush()

    doc = m.TenderDocumentDB(
        document_uuid=str(uuid.uuid4()),
        tender_id=tender.id,
        original_name="tz.html",
        file_path="tz.html",
        detected_extension="html",
        size_bytes=128,
    )
    db.add(doc)
    db.flush()

    t_analysis = m.TenderAnalysisDB(
        document_id=doc.id,
        analysis_type="technical_requirements",
        status="Завершён",
        result_json={"delivery_requirements": []},
    )
    db.add(t_analysis)
    db.flush()

    req = m.TenderRequirementDB(
        analysis_id=t_analysis.id,
        document_id=doc.id,
        requirement_type="product",
        requirement_text=f"Товар {code_suffix} 10 шт",
        attributes={
            "name": f"Товар {code_suffix}",
            "quantity": "10",
            "unit": "шт",
            "attributes": [
                {"name": "мощность", "value": "100 Вт", "mandatory": True}
            ],
        },
        extraction_status="Извлечено",
    )
    db.add(req)

    product = m.ProductDB(
        name=f"Товар {code_suffix}",
        unit="шт",
        technical_attributes={"мощность": "100 Вт"},
    )
    db.add(product)
    db.flush()

    offer = m.SupplierOfferDB(
        supplier_id=sup.id,
        product_id=product.id,
        price=Decimal("100"),
        currency="RUB",
        available_quantity=Decimal("50"),
        unit="шт",
        delivery_cost=Decimal("500"),
        delivery_time_days=5,
        delivery_time_day_type="рабочие",
        delivery_start_event="после заключения контракта",
        received_at=datetime.now(),
        valid_until=datetime.now() + timedelta(days=30),
        source_type="manual",
        verification_status="Подтверждено",
    )
    db.add(offer)
    db.flush()

    ver = m.SupplierOfferVerificationDB(
        offer_id=offer.id,
        verification_status="Подтверждено",
        verified_at=datetime.now(),
    )
    db.add(ver)

    c_analysis = m.CommercialAnalysisDB(
        tender_id=tender.tender_id,
        status="Черновик",
        currency="RUB",
    )
    db.add(c_analysis)
    db.commit()
    return c_analysis.id, t_analysis.id, req.id, offer.id


def test_commercial_e2e_automatic_proposal_and_exports():
    db_path, engine, SessionLocal, app, m, client = _setup_e2e_env()
    try:
        db = SessionLocal()
        try:
            c_id, t_a_id, _, _ = _seed_commercial_fixture(db, m, "AUTO")
        finally:
            db.close()

        r_match = client.post(
            f"/commercial/analyses/{c_id}/matches/run",
            json={"tender_analysis_id": t_a_id},
        )
        assert r_match.status_code == 200
        assert r_match.json()["statistics"]["matches_created"] == 1

        db = SessionLocal()
        try:
            match_row = (
                db.query(m.CommercialMatchDB)
                .filter(m.CommercialMatchDB.analysis_id == c_id)
                .first()
            )
            assert match_row is not None
            match_row.evidence_status = "Подтверждено"
            db.add(
                m.CommercialMatchEvidenceVerificationDB(
                    commercial_match_id=match_row.id,
                    verification_status="Подтверждено",
                    verified_at=datetime.now(),
                    verified_by="e2e-tester",
                    basis="passport",
                )
            )
            db.commit()
        finally:
            db.close()

        r_prop = client.post(
            f"/commercial/analyses/{c_id}/proposals",
            json={
                "tender_analysis_id": t_a_id,
                "selection_mode": "automatic",
                "match_selections": {},
            },
        )
        assert r_prop.status_code == 200
        body = r_prop.json()
        assert body["status"] == "Готово"
        assert body["issues"] == []

        pid = body["id"]
        r_doc = client.get(f"/commercial/proposals/{pid}/document")
        r_xls = client.get(f"/commercial/proposals/{pid}/spreadsheet")
        assert r_doc.status_code == 200 and len(r_doc.content) > 0
        assert r_xls.status_code == 200 and len(r_xls.content) > 0
    finally:
        _teardown_e2e_env(db_path, engine, app)


def test_commercial_e2e_calculate_and_manual_proposal():
    db_path, engine, SessionLocal, app, m, client = _setup_e2e_env()
    try:
        db = SessionLocal()
        try:
            c_id, t_a_id, req_id, offer_id = _seed_commercial_fixture(db, m, "MANUAL")
        finally:
            db.close()

        r_match = client.post(
            f"/commercial/analyses/{c_id}/matches/run",
            json={"tender_analysis_id": t_a_id},
        )
        assert r_match.status_code == 200

        db = SessionLocal()
        try:
            match_row = (
                db.query(m.CommercialMatchDB)
                .filter(m.CommercialMatchDB.analysis_id == c_id)
                .first()
            )
            assert match_row is not None
            match_row.offer_id = offer_id
            match_row.currency = "RUB"
            match_row.estimated_quantity = Decimal("10")
            match_row.estimated_unit_price = Decimal("100")
            match_row.estimated_total_price = Decimal("1500")
            match_row.evidence_status = "Подтверждено"
            db.add(
                m.CommercialMatchEvidenceVerificationDB(
                    commercial_match_id=match_row.id,
                    verification_status="Подтверждено",
                    verified_at=datetime.now(),
                    verified_by="e2e-tester",
                    basis="passport",
                )
            )
            db.commit()
            match_id = match_row.id
        finally:
            db.close()

        r_calc = client.post(
            f"/commercial/analyses/{c_id}/calculate",
            json={"contract_revenue": 2500, "additional_costs": 200},
        )
        assert r_calc.status_code == 200
        calc_body = r_calc.json()
        assert calc_body["calculation_status"] == "complete"
        assert calc_body["status"] == "Завершён"
        assert calc_body["total_purchase_cost"] == 1500.0
        assert calc_body["gross_profit"] == 800.0
        assert calc_body["gross_margin_percent"] == 32.0

        r_prop = client.post(
            f"/commercial/analyses/{c_id}/proposals",
            json={
                "tender_analysis_id": t_a_id,
                "selection_mode": "manual",
                "match_selections": {str(req_id): match_id},
            },
        )
        assert r_prop.status_code == 200
        prop_body = r_prop.json()
        assert prop_body["status"] == "Готово"
        assert prop_body["issues"] == []
        assert prop_body["total_amount"] == 1500.0

        pid = prop_body["id"]
        r_doc = client.get(f"/commercial/proposals/{pid}/document")
        r_xls = client.get(f"/commercial/proposals/{pid}/spreadsheet")
        assert r_doc.status_code == 200 and len(r_doc.content) > 0
        assert r_xls.status_code == 200 and len(r_xls.content) > 0
    finally:
        _teardown_e2e_env(db_path, engine, app)


def test_commercial_e2e_negative_proposal_cases():
    # 1. Просроченный оффер -> Неполное, issues не пуст, экспорты 409
    db_path, engine, SessionLocal, app, m, client = _setup_e2e_env()
    try:
        db = SessionLocal()
        try:
            c_id, t_a_id, _, offer_id = _seed_commercial_fixture(db, m, "EXP")
            offer_row = db.get(m.SupplierOfferDB, offer_id)
            offer_row.valid_until = datetime.now() - timedelta(days=1)
            db.commit()
        finally:
            db.close()

        assert client.post(
            f"/commercial/analyses/{c_id}/matches/run",
            json={"tender_analysis_id": t_a_id},
        ).status_code == 200

        db = SessionLocal()
        try:
            match_row = (
                db.query(m.CommercialMatchDB)
                .filter(m.CommercialMatchDB.analysis_id == c_id)
                .first()
            )
            match_row.evidence_status = "Подтверждено"
            db.add(
                m.CommercialMatchEvidenceVerificationDB(
                    commercial_match_id=match_row.id,
                    verification_status="Подтверждено",
                    verified_at=datetime.now(),
                    verified_by="e2e-tester",
                    basis="passport",
                )
            )
            db.commit()
        finally:
            db.close()

        r_prop = client.post(
            f"/commercial/analyses/{c_id}/proposals",
            json={"tender_analysis_id": t_a_id, "selection_mode": "automatic", "match_selections": {}},
        )
        assert r_prop.status_code == 200
        body = r_prop.json()
        assert body["status"] == "Неполное"
        assert len(body["issues"]) > 0
        pid = body["id"]
        assert client.get(f"/commercial/proposals/{pid}/document").status_code == 409
        assert client.get(f"/commercial/proposals/{pid}/spreadsheet").status_code == 409
    finally:
        _teardown_e2e_env(db_path, engine, app)

    # 2. Валюта оффера не RUB -> Неполное, issues не пуст
    db_path, engine, SessionLocal, app, m, client = _setup_e2e_env()
    try:
        db = SessionLocal()
        try:
            c_id, t_a_id, _, offer_id = _seed_commercial_fixture(db, m, "USD")
            offer_row = db.get(m.SupplierOfferDB, offer_id)
            offer_row.currency = "USD"
            db.commit()
        finally:
            db.close()

        assert client.post(
            f"/commercial/analyses/{c_id}/matches/run",
            json={"tender_analysis_id": t_a_id},
        ).status_code == 200

        db = SessionLocal()
        try:
            match_row = (
                db.query(m.CommercialMatchDB)
                .filter(m.CommercialMatchDB.analysis_id == c_id)
                .first()
            )
            match_row.evidence_status = "Подтверждено"
            db.add(
                m.CommercialMatchEvidenceVerificationDB(
                    commercial_match_id=match_row.id,
                    verification_status="Подтверждено",
                    verified_at=datetime.now(),
                    verified_by="e2e-tester",
                    basis="passport",
                )
            )
            db.commit()
        finally:
            db.close()

        r_prop = client.post(
            f"/commercial/analyses/{c_id}/proposals",
            json={"tender_analysis_id": t_a_id, "selection_mode": "automatic", "match_selections": {}},
        )
        assert r_prop.status_code == 200
        body = r_prop.json()
        assert body["status"] == "Неполное"
        assert len(body["issues"]) > 0
    finally:
        _teardown_e2e_env(db_path, engine, app)

    # 3. Неподтверждённые доказательства -> Неполное, issues не пуст
    db_path, engine, SessionLocal, app, m, client = _setup_e2e_env()
    try:
        db = SessionLocal()
        try:
            c_id, t_a_id, _, _ = _seed_commercial_fixture(db, m, "NOEV")
        finally:
            db.close()

        assert client.post(
            f"/commercial/analyses/{c_id}/matches/run",
            json={"tender_analysis_id": t_a_id},
        ).status_code == 200

        r_prop = client.post(
            f"/commercial/analyses/{c_id}/proposals",
            json={"tender_analysis_id": t_a_id, "selection_mode": "automatic", "match_selections": {}},
        )
        assert r_prop.status_code == 200
        body = r_prop.json()
        assert body["status"] == "Неполное"
        assert len(body["issues"]) > 0
    finally:
        _teardown_e2e_env(db_path, engine, app)

    # 4. Недостаточный остаток оффера -> Неполное, issues не пуст
    db_path, engine, SessionLocal, app, m, client = _setup_e2e_env()
    try:
        db = SessionLocal()
        try:
            c_id, t_a_id, _, offer_id = _seed_commercial_fixture(db, m, "QTY")
            offer_row = db.get(m.SupplierOfferDB, offer_id)
            offer_row.available_quantity = Decimal("2")
            db.commit()
        finally:
            db.close()

        assert client.post(
            f"/commercial/analyses/{c_id}/matches/run",
            json={"tender_analysis_id": t_a_id},
        ).status_code == 200

        db = SessionLocal()
        try:
            match_row = (
                db.query(m.CommercialMatchDB)
                .filter(m.CommercialMatchDB.analysis_id == c_id)
                .first()
            )
            match_row.evidence_status = "Подтверждено"
            db.add(
                m.CommercialMatchEvidenceVerificationDB(
                    commercial_match_id=match_row.id,
                    verification_status="Подтверждено",
                    verified_at=datetime.now(),
                    verified_by="e2e-tester",
                    basis="passport",
                )
            )
            db.commit()
        finally:
            db.close()

        r_prop = client.post(
            f"/commercial/analyses/{c_id}/proposals",
            json={"tender_analysis_id": t_a_id, "selection_mode": "automatic", "match_selections": {}},
        )
        assert r_prop.status_code == 200
        body = r_prop.json()
        assert body["status"] == "Неполное"
        assert len(body["issues"]) > 0
    finally:
        _teardown_e2e_env(db_path, engine, app)

    # 5. Нарушение срока поставки относительно ТЗ -> Неполное, issues не пуст
    db_path, engine, SessionLocal, app, m, client = _setup_e2e_env()
    try:
        db = SessionLocal()
        try:
            c_id, t_a_id, _, offer_id = _seed_commercial_fixture(db, m, "DLV")
            t_row = db.get(m.TenderAnalysisDB, t_a_id)
            t_row.result_json = {"delivery_requirements": [{"delivery_time": "не более 2 рабочих дней", "delivery_days": 2}]}
            offer_row = db.get(m.SupplierOfferDB, offer_id)
            offer_row.delivery_time_days = 10
            db.commit()
        finally:
            db.close()

        assert client.post(
            f"/commercial/analyses/{c_id}/matches/run",
            json={"tender_analysis_id": t_a_id},
        ).status_code == 200

        db = SessionLocal()
        try:
            match_row = (
                db.query(m.CommercialMatchDB)
                .filter(m.CommercialMatchDB.analysis_id == c_id)
                .first()
            )
            match_row.evidence_status = "Подтверждено"
            db.add(
                m.CommercialMatchEvidenceVerificationDB(
                    commercial_match_id=match_row.id,
                    verification_status="Подтверждено",
                    verified_at=datetime.now(),
                    verified_by="e2e-tester",
                    basis="passport",
                )
            )
            db.commit()
        finally:
            db.close()

        r_prop = client.post(
            f"/commercial/analyses/{c_id}/proposals",
            json={"tender_analysis_id": t_a_id, "selection_mode": "automatic", "match_selections": {}},
        )
        assert r_prop.status_code == 200
        body = r_prop.json()
        assert body["status"] == "Неполное"
        assert len(body["issues"]) > 0
    finally:
        _teardown_e2e_env(db_path, engine, app)


def test_commercial_e2e_full_pipeline_and_read_endpoints():
    db_path, engine, SessionLocal, app, m, client = _setup_e2e_env()
    try:
        db = SessionLocal()
        try:
            c_id, t_a_id, _, offer_id = _seed_commercial_fixture(db, m, "PIPE")
            tender_code = "T-PIPE"
        finally:
            db.close()

        r_runs_post = client.post(
            f"/commercial/analyses/{c_id}/matches/run",
            json={"tender_analysis_id": t_a_id},
        )
        assert r_runs_post.status_code == 200

        db = SessionLocal()
        try:
            match_row = (
                db.query(m.CommercialMatchDB)
                .filter(m.CommercialMatchDB.analysis_id == c_id)
                .first()
            )
            assert match_row is not None
            match_row.offer_id = offer_id
            match_row.estimated_quantity = Decimal("10")
            match_row.estimated_unit_price = Decimal("100")
            match_row.estimated_total_price = Decimal("1500")
            match_row.evidence_status = "Подтверждено"
            db.add(
                m.CommercialMatchEvidenceVerificationDB(
                    commercial_match_id=match_row.id,
                    verification_status="Подтверждено",
                    verified_at=datetime.now(),
                    verified_by="e2e-tester",
                    basis="passport",
                )
            )
            db.commit()
        finally:
            db.close()

        r_calc = client.post(
            f"/commercial/analyses/{c_id}/calculate",
            json={"contract_revenue": 2500, "additional_costs": 200},
        )
        assert r_calc.status_code == 200
        assert r_calc.json()["calculation_status"] == "complete"

        r_prop = client.post(
            f"/commercial/analyses/{c_id}/proposals",
            json={"tender_analysis_id": t_a_id, "selection_mode": "automatic", "match_selections": {}},
        )
        assert r_prop.status_code == 200
        prop_body = r_prop.json()
        assert prop_body["status"] == "Готово"
        pid = prop_body["id"]

        assert client.get(f"/tenders/{tender_code}/summary").status_code == 200
        assert client.get(f"/commercial/analyses/{c_id}/match-runs").status_code == 200
        assert client.get(f"/commercial/analyses/{c_id}/matches").status_code == 200
        assert client.get(f"/commercial/analyses/{c_id}/proposals").status_code == 200
        assert client.get(f"/commercial/proposals/{pid}").status_code == 200
        assert client.get(f"/commercial/proposals/{pid}/document").status_code == 200
        assert client.get(f"/commercial/proposals/{pid}/spreadsheet").status_code == 200
    finally:
        _teardown_e2e_env(db_path, engine, app)


def test_discovery_queries_crud_and_runs_endpoint():
    db_path, engine, _, app, _, client = _setup_e2e_env()
    try:
        r_init = client.get("/tenders/discovery/queries")
        assert r_init.status_code == 200
        assert r_init.json() == []

        r_create = client.post(
            "/tenders/discovery/queries",
            json={"query": "абразивные круги", "enabled": True},
        )
        assert r_create.status_code == 201
        created = r_create.json()
        qid = created["id"]
        assert created["query"] == "абразивные круги"
        assert created["enabled"] is True

        r_list = client.get("/tenders/discovery/queries")
        assert r_list.status_code == 200
        assert len(r_list.json()) == 1

        r_patch = client.patch(
            f"/tenders/discovery/queries/{qid}",
            json={"enabled": False},
        )
        assert r_patch.status_code == 200
        assert r_patch.json()["enabled"] is False

        r_runs = client.get("/tenders/discovery/runs")
        assert r_runs.status_code == 200
        assert r_runs.json() == []

        r_del = client.delete(f"/tenders/discovery/queries/{qid}")
        assert r_del.status_code == 200

        r_after_del = client.get("/tenders/discovery/queries")
        assert r_after_del.status_code == 200
        assert r_after_del.json() == []
    finally:
        _teardown_e2e_env(db_path, engine, app)


def test_discovery_active_search_and_run_details_mocked(monkeypatch):
    from app.tenders import eis_44fz, eis_documents

    mock_items = [
        {
            "tender_id": "EIS-MOCK-44-001",
            "title": "Поставка абразивных кругов для нужд заказчика",
            "source": "ЕИС, 44-ФЗ",
            "url": "https://zakupki.gov.ru/epz/order/notice/ea20/view/common-info.html?regNumber=0100000000126000001",
        }
    ]

    class _DummyClient:
        def search(self, query: str, page: int = 1, region=None):
            assert query == "абразивные круги"
            assert page == 1
            return mock_items

    def _fake_import_results(db, items):
        return [(item["tender_id"], "created") for item in items]

    def _fake_collect_docs(db, items, saved):
        return {
            "documents_found": 0,
            "documents_downloaded": 0,
            "documents_failed": 0,
            "documents_skipped": 0,
            "tenders_document_collection_failed": 0,
        }

    monkeypatch.setattr(eis_44fz, "EIS44FZClient", _DummyClient)
    monkeypatch.setattr(eis_44fz, "import_results", _fake_import_results)
    monkeypatch.setattr(eis_documents, "collect_documents_for_discovered_tenders", _fake_collect_docs)

    db_path, engine, _, app, _, client = _setup_e2e_env()
    try:
        r_create = client.post(
            "/tenders/discovery/queries",
            json={"query": "абразивные круги", "enabled": True},
        )
        assert r_create.status_code == 201

        r_active = client.post("/tenders/discovery/eis-44fz/active")
        assert r_active.status_code == 200
        active_body = r_active.json()
        run_id = active_body["run_id"]
        assert active_body["status"] == "completed"
        assert active_body["queries_processed"] == 1
        assert active_body["found"] == 1
        assert active_body["created"] == 1

        r_runs = client.get("/tenders/discovery/runs")
        assert r_runs.status_code == 200
        runs_list = r_runs.json()
        assert len(runs_list) == 1
        assert runs_list[0]["id"] == run_id
        assert runs_list[0]["status"] == "completed"

        r_run_detail = client.get(f"/tenders/discovery/runs/{run_id}")
        assert r_run_detail.status_code == 200
        detail_body = r_run_detail.json()
        assert detail_body["id"] == run_id
        assert detail_body["status"] == "completed"
        assert len(detail_body["queries"]) == 1
        assert detail_body["queries"][0]["query"] == "абразивные круги"
        assert detail_body["queries"][0]["status"] == "completed"
    finally:
        _teardown_e2e_env(db_path, engine, app)


def test_commercial_e2e_multi_positions_analogs_and_partial_stock():
    db_path, engine, SessionLocal, app, m, client = _setup_e2e_env()
    try:
        db = SessionLocal()
        try:
            sup = m.SupplierDB(name="Поставщик MULTI")
            db.add(sup)
            db.flush()

            tender = m.TenderDB(
                tender_id="T-MULTI",
                title="Тендер с несколькими позициями",
                status="Новый",
            )
            db.add(tender)
            db.flush()

            doc = m.TenderDocumentDB(
                document_uuid=str(uuid.uuid4()),
                tender_id=tender.id,
                original_name="tz_multi.html",
                file_path="tz_multi.html",
                detected_extension="html",
                size_bytes=256,
            )
            db.add(doc)
            db.flush()

            t_analysis = m.TenderAnalysisDB(
                document_id=doc.id,
                analysis_type="technical_requirements",
                status="Завершён",
                result_json={"delivery_requirements": []},
            )
            db.add(t_analysis)
            db.flush()

            req1 = m.TenderRequirementDB(
                analysis_id=t_analysis.id,
                document_id=doc.id,
                requirement_type="product",
                requirement_text="Светильник промышленный 10 шт",
                attributes={
                    "name": "Светильник промышленный",
                    "quantity": "10",
                    "unit": "шт",
                    "attributes": [{"name": "мощность", "value": "100 Вт", "mandatory": True}],
                },
                extraction_status="Извлечено",
            )
            req2 = m.TenderRequirementDB(
                analysis_id=t_analysis.id,
                document_id=doc.id,
                requirement_type="product",
                requirement_text="Кабель силовой 20 шт",
                attributes={
                    "name": "Кабель силовой",
                    "quantity": "20",
                    "unit": "шт",
                    "attributes": [{"name": "сечение", "value": "2.5 мм2", "mandatory": True}],
                },
                extraction_status="Извлечено",
            )
            db.add_all([req1, req2])
            db.flush()

            prod1 = m.ProductDB(
                name="Светильник промышленный",
                unit="шт",
                technical_attributes={"мощность": "100 Вт"},
            )
            analog_prod2 = m.ProductDB(
                name="Кабель силовой аналог 3x2.5",
                unit="шт",
                technical_attributes={"сечение": "2.5 мм2"},
            )
            db.add_all([prod1, analog_prod2])
            db.flush()

            now = datetime.now()
            valid_until = now + timedelta(days=30)

            offer1 = m.SupplierOfferDB(
                supplier_id=sup.id,
                product_id=prod1.id,
                price=Decimal("200"),
                currency="RUB",
                available_quantity=Decimal("30"),
                unit="шт",
                delivery_cost=Decimal("400"),
                delivery_time_days=5,
                delivery_time_day_type="рабочие",
                delivery_start_event="после заключения контракта",
                received_at=now,
                valid_until=valid_until,
                source_type="manual",
                verification_status="Подтверждено",
            )
            offer2_partial = m.SupplierOfferDB(
                supplier_id=sup.id,
                product_id=analog_prod2.id,
                price=Decimal("150"),
                currency="RUB",
                available_quantity=Decimal("5"),
                unit="шт",
                delivery_cost=Decimal("300"),
                delivery_time_days=5,
                delivery_time_day_type="рабочие",
                delivery_start_event="после заключения контракта",
                received_at=now,
                valid_until=valid_until,
                source_type="manual",
                verification_status="Подтверждено",
            )
            db.add_all([offer1, offer2_partial])
            db.flush()

            db.add_all([
                m.SupplierOfferVerificationDB(
                    offer_id=offer1.id,
                    verification_status="Подтверждено",
                    verified_at=now,
                ),
                m.SupplierOfferVerificationDB(
                    offer_id=offer2_partial.id,
                    verification_status="Подтверждено",
                    verified_at=now,
                ),
            ])

            c_analysis = m.CommercialAnalysisDB(
                tender_id=tender.tender_id,
                status="Черновик",
                currency="RUB",
            )
            db.add(c_analysis)
            db.commit()

            c_id = c_analysis.id
            t_a_id = t_analysis.id
            req1_id = req1.id
            req2_id = req2.id
            offer1_id = offer1.id
            offer2_id = offer2_partial.id
            analog_prod2_id = analog_prod2.id
        finally:
            db.close()

        r_match = client.post(
            f"/commercial/analyses/{c_id}/matches/run",
            json={"tender_analysis_id": t_a_id},
        )
        assert r_match.status_code == 200

        r_analogs = client.post(
            f"/commercial/analyses/{c_id}/matches/suggest-analogs",
            json={"limit_per_item": 2},
        )
        assert r_analogs.status_code == 200

        db = SessionLocal()
        try:
            m1 = (
                db.query(m.CommercialMatchDB)
                .filter(
                    m.CommercialMatchDB.analysis_id == c_id,
                    m.CommercialMatchDB.tender_requirement_id == req1_id,
                )
                .first()
            )
            m2 = (
                db.query(m.CommercialMatchDB)
                .filter(
                    m.CommercialMatchDB.analysis_id == c_id,
                    m.CommercialMatchDB.tender_requirement_id == req2_id,
                )
                .first()
            )
            assert m1 is not None and m2 is not None

            m1.offer_id = offer1_id
            m1.currency = "RUB"
            m1.estimated_quantity = Decimal("10")
            m1.estimated_unit_price = Decimal("200")
            m1.estimated_total_price = Decimal("2400")
            m1.evidence_status = "Подтверждено"

            m2.product_id = analog_prod2_id
            m2.offer_id = offer2_id
            m2.match_status = "Потенциальный аналог"
            m2.currency = "RUB"
            m2.estimated_quantity = Decimal("20")
            m2.estimated_unit_price = Decimal("150")
            m2.estimated_total_price = Decimal("3300")
            m2.evidence_status = "Подтверждено"

            db.add_all([
                m.CommercialMatchEvidenceVerificationDB(
                    commercial_match_id=m1.id,
                    verification_status="Подтверждено",
                    verified_at=datetime.now(),
                    verified_by="e2e-tester",
                    basis="passport",
                ),
                m.CommercialMatchEvidenceVerificationDB(
                    commercial_match_id=m2.id,
                    verification_status="Подтверждено",
                    verified_at=datetime.now(),
                    verified_by="e2e-tester",
                    basis="analog_spec",
                ),
            ])
            db.commit()
            m1_id = m1.id
            m2_id = m2.id
        finally:
            db.close()

        r_matches_get = client.get(f"/commercial/analyses/{c_id}/matches")
        assert r_matches_get.status_code == 200
        matches_payload = r_matches_get.json()
        assert len(matches_payload["full_matches"]) + len(matches_payload["potential_analogues"]) >= 2

        r_calc = client.post(
            f"/commercial/analyses/{c_id}/calculate",
            json={"contract_revenue": 9000, "additional_costs": 500},
        )
        assert r_calc.status_code == 200
        calc_body = r_calc.json()
        assert calc_body["calculation_status"] == "complete"
        assert calc_body["total_purchase_cost"] == 5700.0
        assert calc_body["gross_profit"] == 2800.0

        r_prop = client.post(
            f"/commercial/analyses/{c_id}/proposals",
            json={
                "tender_analysis_id": t_a_id,
                "selection_mode": "manual",
                "match_selections": {
                    str(req1_id): m1_id,
                    str(req2_id): m2_id,
                },
            },
        )
        assert r_prop.status_code == 200
        prop_body = r_prop.json()
        assert prop_body["status"] == "Неполное"
        assert len(prop_body["issues"]) > 0

        pid = prop_body["id"]
        assert client.get(f"/commercial/proposals/{pid}/document").status_code == 409
        assert client.get(f"/commercial/proposals/{pid}/spreadsheet").status_code == 409
    finally:
        _teardown_e2e_env(db_path, engine, app)