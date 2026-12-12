from datetime import datetime, timedelta
from decimal import Decimal
import uuid

import pytest

from app.database import SessionLocal, TenderDB
from app.commercial.service import (
    upsert_manufacturer,
    upsert_supplier,
    upsert_product,
    create_supplier_offer,
    verify_supplier_offer,
    create_commercial_analysis,
    create_commercial_match,
    compare_supplier_offers,
    auto_select_offers_for_analysis,
)


@pytest.fixture
def db():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


def _unwrap_entity(res):
    return res[0] if isinstance(res, tuple) else res


def _get_or_create_tender(db, tender_id: str) -> TenderDB:
    tender = db.query(TenderDB).filter(TenderDB.tender_id == tender_id).first()
    if tender is None:
        tender = TenderDB(
            tender_id=tender_id,
            title="Тестовый тендер на 55+ поставщиков",
            customer="Тестовый заказчик",
        )
        db.add(tender)
        db.flush()
    return tender


def test_compare_and_auto_select_across_55_suppliers(db):
    uid = uuid.uuid4().hex[:8]
    tender = _get_or_create_tender(db, f"TENDER-55PLUS-{uid}")
    manufacturer = _unwrap_entity(upsert_manufacturer(db, {"name": f"Вендор {uid}"}))
    product = _unwrap_entity(
        upsert_product(
            db,
            {
                "name": f"Кабель силовой {uid}",
                "article_number": f"ART-{uid}",
                "manufacturer_id": manufacturer.id,
                "unit": "м",
                "category": "Кабельная продукция",
            },
        )
    )
    analysis = _unwrap_entity(
        create_commercial_analysis(
            db,
            {
                "tender_id": tender.tender_id,
                "currency": "RUB",
            },
        )
    )
    _unwrap_entity(
        create_commercial_match(
            db,
            {
                "analysis_id": analysis.id,
                "tender_requirement": f"Кабель силовой {uid}, 10 м",
                "product_id": product.id,
                "match_status": "Полное соответствие",
                "match_score": Decimal("100.00"),
                "estimated_quantity": Decimal("10"),
            },
        )
    )

    now = datetime.now()
    rejected_supplier_ids = set()
    expired_supplier_ids = set()
    verified_supplier_ids = set()

    for idx in range(56):
        supplier = _unwrap_entity(
            upsert_supplier(
                db,
                {
                    "name": f"Поставщик {uid} #{idx:02d}",
                    "inn": f"7700{idx:06d}",
                },
            )
        )
        price = Decimal("500.00") + Decimal(idx * 10)
        delivery_cost = Decimal("100.00") + Decimal((idx % 5) * 20)
        valid_until = now + timedelta(days=15)
        verify_status = None

        if idx == 0:
            price = Decimal("100.00")
            delivery_cost = Decimal("0.00")
            verify_status = "Отклонено"
            rejected_supplier_ids.add(supplier.id)
        elif idx == 1:
            price = Decimal("150.00")
            delivery_cost = Decimal("0.00")
            valid_until = now - timedelta(days=3)
            expired_supplier_ids.add(supplier.id)
        elif idx == 2:
            price = Decimal("300.00")
            delivery_cost = Decimal("50.00")
            valid_until = now + timedelta(days=30)
            verify_status = "Подтверждено"
            verified_supplier_ids.add(supplier.id)
        elif idx == 3:
            price = Decimal("320.00")
            delivery_cost = Decimal("50.00")
            valid_until = now + timedelta(days=20)
            verify_status = "Подтверждено"
            verified_supplier_ids.add(supplier.id)
        elif idx % 11 == 0:
            price = Decimal("200.00")
            delivery_cost = Decimal("0.00")
            verify_status = "Отклонено"
            rejected_supplier_ids.add(supplier.id)
        elif idx % 9 == 0:
            price = Decimal("220.00")
            delivery_cost = Decimal("0.00")
            valid_until = now - timedelta(days=1)
            expired_supplier_ids.add(supplier.id)
        elif idx % 7 == 0:
            valid_until = None

        offer = create_supplier_offer(
            db,
            {
                "supplier_id": supplier.id,
                "received_at": now,
                "source_type": "price_list",
                "product_id": product.id,
                "price": price,
                "currency": "RUB",
                "unit": "м",
                "available_quantity": Decimal("100"),
                "delivery_cost": delivery_cost,
                "delivery_time_days": 3 + (idx % 10),
                "valid_until": valid_until,
            },
        )
        if verify_status is not None:
            verify_supplier_offer(
                db,
                offer_id=offer.id,
                verification_status=verify_status,
                notes="Автотест 55+ поставщиков",
            )

    db.flush()

    comparison = compare_supplier_offers(
        db=db,
        product_id=product.id,
        required_quantity=Decimal("10"),
    )
    ranked_supplier_ids = {item["offer"].supplier_id for item in comparison["ranked_offers"]}
    assert len(comparison["ranked_offers"]) >= 40
    assert ranked_supplier_ids.isdisjoint(rejected_supplier_ids)
    assert ranked_supplier_ids.isdisjoint(expired_supplier_ids)

    res_all = auto_select_offers_for_analysis(
        db=db,
        analysis_id=analysis.id,
        require_verified=False,
        overwrite_existing=True,
    )
    assert res_all["total_matches"] == 1
    assert res_all["selected_count"] == 1
    assert res_all["skipped_count"] == 0

    item = res_all["items"][0]
    assert item["status"] == "selected"
    assert item["supplier_id"] in verified_supplier_ids
    assert item["estimated_total_price"] == pytest.approx(3050.0)
    assert item["total_ranked_suppliers"] >= 40
    assert len(item["alternatives"]) <= 3
    alt_supplier_ids = [alt["supplier_id"] for alt in item["alternatives"]]
    assert len(alt_supplier_ids) == len(set(alt_supplier_ids))
    assert item["supplier_id"] not in alt_supplier_ids

    res_verified = auto_select_offers_for_analysis(
        db=db,
        analysis_id=analysis.id,
        require_verified=True,
        overwrite_existing=True,
    )
    assert res_verified["selected_count"] == 1
    assert res_verified["items"][0]["supplier_id"] in verified_supplier_ids

    res_keep = auto_select_offers_for_analysis(
        db=db,
        analysis_id=analysis.id,
        require_verified=True,
        overwrite_existing=False,
    )
    assert res_keep["selected_count"] == 0
    assert res_keep["skipped_count"] == 1
