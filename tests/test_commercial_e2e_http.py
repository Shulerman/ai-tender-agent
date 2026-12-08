from datetime import datetime, timedelta
from decimal import Decimal
import os
import tempfile
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


def test_commercial_e2e_automatic_proposal_and_exports():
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

    try:
        db = TestingSessionLocal()
        try:
            sup = m.SupplierDB(name="Поставщик E2E")
            db.add(sup)
            db.flush()

            tender = m.TenderDB(
                tender_id="T-E2E-1",
                title="Тендер E2E",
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
                requirement_text="Товар E2E 10 шт",
                attributes={
                    "name": "Товар E2E",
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
                name="Товар E2E",
                unit="шт",
                technical_attributes={"мощность": "100 Вт"},
            )
            db.add(product)
            db.flush()

            offer = m.SupplierOfferDB(
                supplier_id=sup.id,
                product_id=product.id,
                price=Decimal("120"),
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
            c_id = c_analysis.id
            t_a_id = t_analysis.id
        finally:
            db.close()

        r_match = client.post(
            f"/commercial/analyses/{c_id}/matches/run",
            json={"tender_analysis_id": t_a_id},
        )
        assert r_match.status_code == 200
        assert r_match.json()["statistics"]["matches_created"] == 1

        db = TestingSessionLocal()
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
        app.dependency_overrides.clear()
        engine.dispose()
        try:
            os.remove(tmp_db.name)
        except OSError:
            pass