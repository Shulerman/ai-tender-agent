from datetime import datetime, timedelta
import uuid

import pytest

from app.database import SessionLocal, TenderDB
from app.documents.models import TenderDocumentDB, TenderAnalysisDB, TenderRequirementDB
from app.commercial.models import (
    CommercialAnalysisDB,
    CommercialMatchDB,
    CommercialMatchEvidenceVerificationDB,
    CommercialProposalDB,
    CommercialProposalItemDB,
    ManufacturerDB,
    ProductDB,
    SupplierDB,
    SupplierOfferDB,
    SupplierOfferVerificationDB,
)
from app.commercial.service import create_commercial_proposal_version


@pytest.fixture
def db():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


def scenario(db):
    suffix = uuid.uuid4().hex
    tender = TenderDB(tender_id=f"PROPOSAL-{suffix}", title="Proposal test")
    db.add(tender)
    db.commit()
    db.refresh(tender)

    analysis = CommercialAnalysisDB(tender_id=tender.tender_id)
    db.add(analysis)
    db.flush()

    document = TenderDocumentDB(
        document_uuid=str(uuid.uuid4()),
        tender_id=tender.id,
        original_name="proposal_test.html",
        file_path="proposal_test.html",
        detected_extension=".html",
        size_bytes=100,
    )
    db.add(document)
    db.flush()

    tender_analysis = TenderAnalysisDB(
        document_id=document.id,
        analysis_type="technical_requirements",
        status="Завершён",
        result_json={},
    )
    db.add(tender_analysis)
    db.flush()

    requirement = TenderRequirementDB(
        document_id=document.id,
        analysis_id=tender_analysis.id,
        requirement_type="product",
        requirement_text="Требуется тестовый товар",
        attributes={"quantity": 2, "unit": "шт."},
        evidence_quote="Тестовая цитата",
        extraction_status="Проверено",
    )
    db.add(requirement)
    db.flush()

    manufacturer = ManufacturerDB(name=f"Maker {suffix}")
    supplier = SupplierDB(name=f"Supplier {suffix}")
    db.add_all([manufacturer, supplier])
    db.flush()

    product = ProductDB(
        name="Test product",
        article_number="T-1",
        manufacturer_id=manufacturer.id,
        unit="шт.",
        technical_attributes={"material": "steel"},
    )
    db.add(product)
    db.flush()

    offer = SupplierOfferDB(
        supplier_id=supplier.id,
        product_id=product.id,
        price=100,
        currency="RUB",
        unit="шт.",
        available_quantity=10,
        availability_status="В наличии",
        delivery_cost=50,
        received_at=datetime.now(),
        valid_until=datetime.now() + timedelta(days=7),
        source_type="manual",
        verification_status="Подтверждено",
    )
    db.add(offer)
    db.flush()

    match = CommercialMatchDB(
        analysis_id=analysis.id,
        tender_requirement_id=requirement.id,
        product_id=product.id,
        offer_id=offer.id,
        tender_requirement=requirement.requirement_text,
        match_status="Полное соответствие",
        match_score=100,
        evidence_status="Подтверждено",
        estimated_quantity=2,
        estimated_unit_price=100,
        estimated_total_price=250,
        currency="RUB",
    )
    db.add(match)
    db.flush()

    db.add_all([
        SupplierOfferVerificationDB(
            offer_id=offer.id,
            verification_status="Подтверждено",
            verified_at=datetime.now(),
            verified_by="tester",
        ),
        CommercialMatchEvidenceVerificationDB(
            commercial_match_id=match.id,
            verification_status="Подтверждено",
            verified_at=datetime.now(),
            verified_by="tester",
            basis="Проверено по документации",
            evidence_reference="page-1",
        ),
    ])
    db.commit()
    return analysis, tender_analysis, requirement, product, offer, match


def test_creates_complete_version_from_explicit_selections(db):
    analysis, tender_analysis, requirement, product, offer, match = scenario(db)

    proposal = create_commercial_proposal_version(
        db,
        analysis.id,
        tender_analysis.id,
        {requirement.id: match.id},
    )

    item = (
        db.query(CommercialProposalItemDB)
        .filter_by(proposal_id=proposal.id)
        .one()
    )
    assert proposal.version == 1
    assert proposal.status == "Готово"
    assert proposal.total_amount == 250
    assert proposal.known_total_amount == 250
    assert item.product_id == product.id
    assert item.offer_id == offer.id
    assert item.supplier_id == offer.supplier_id
    assert item.evidence_verified_by_snapshot == "tester"
    assert item.price_verification_status == "Подтверждена"


def test_keeps_requirement_when_product_is_not_selected(db):
    analysis, tender_analysis, requirement, _, _, _ = scenario(db)

    proposal = create_commercial_proposal_version(
        db,
        analysis.id,
        tender_analysis.id,
    )

    item = (
        db.query(CommercialProposalItemDB)
        .filter_by(proposal_id=proposal.id)
        .one()
    )
    assert proposal.status == "Неполное"
    assert proposal.total_amount is None
    assert item.tender_requirement_id == requirement.id
    assert item.commercial_match_id is None
    assert item.product_id is None
    assert any(issue["code"] == "MATCH_NOT_SELECTED" for issue in proposal.issues)


def test_rejects_match_from_another_requirement(db):
    analysis, tender_analysis, requirement, _, _, match = scenario(db)
    other = TenderRequirementDB(
        document_id=requirement.document_id,
        analysis_id=tender_analysis.id,
        requirement_type="product",
        requirement_text="Другое требование",
    )
    db.add(other)
    db.commit()

    with pytest.raises(ValueError, match="не принадлежит"):
        create_commercial_proposal_version(
            db,
            analysis.id,
            tender_analysis.id,
            {other.id: match.id},
        )


def test_creates_new_immutable_version(db):
    analysis, tender_analysis, requirement, _, _, match = scenario(db)
    first = create_commercial_proposal_version(
        db, analysis.id, tender_analysis.id, {requirement.id: match.id}
    )
    second = create_commercial_proposal_version(
        db, analysis.id, tender_analysis.id, {requirement.id: match.id}
    )

    assert second.version == first.version + 1
    assert db.query(CommercialProposalDB).filter_by(
        commercial_analysis_id=analysis.id
    ).count() == 2
def test_automatic_version_includes_offer_without_expiry(db):
    analysis, tender_analysis, requirement, product, offer, _ = scenario(db)
    offer.valid_until = None
    db.commit()

    proposal = create_commercial_proposal_version(
        db,
        analysis.id,
        tender_analysis.id,
        selection_mode="automatic",
    )

    item = (
        db.query(CommercialProposalItemDB)
        .filter_by(proposal_id=proposal.id)
        .one()
    )
    assert proposal.status == "Готово"
    assert proposal.total_amount == 250
    assert item.tender_requirement_id == requirement.id
    assert item.product_id == product.id
    assert item.offer_id == offer.id
    assert item.offer_valid_until_snapshot is None

def test_manual_proposal_rejects_offer_with_excessive_delivery_time(db):
    analysis, tender_analysis, requirement, _, offer, match = scenario(db)
    tender_analysis.result_json = {
        "delivery_requirements": [{
            "delivery_time": "10 рабочих дней после заключения контракта",
            "scope": "общая",
        }]
    }
    offer.delivery_time_days = 11
    offer.delivery_time_day_type = "рабочие"
    offer.delivery_start_event = "после заключения или подписания контракта"
    db.commit()

    proposal = create_commercial_proposal_version(
        db,
        analysis.id,
        tender_analysis.id,
        {requirement.id: match.id},
    )

    item = (
        db.query(CommercialProposalItemDB)
        .filter_by(proposal_id=proposal.id)
        .one()
    )
    assert proposal.status == "Неполное"
    assert item.offer_id == offer.id
    assert any(
        issue["code"] == "DELIVERY_TIME_NOT_CONFIRMED"
        for issue in proposal.issues
    )
    assert item.source_references["delivery"]["supplier"]["delivery_time_days"] == 11


def test_automatic_proposal_skips_offer_with_excessive_delivery_time(db):
    analysis, tender_analysis, requirement, product, slow_offer, _ = scenario(db)
    tender_analysis.result_json = {
        "delivery_requirements": [{
            "delivery_time": "10 рабочих дней после заключения контракта",
            "scope": "общая",
        }]
    }

    slow_offer.delivery_time_days = 11
    slow_offer.delivery_time_day_type = "рабочие"
    slow_offer.delivery_start_event = "после заключения или подписания контракта"

    supplier = db.get(SupplierDB, slow_offer.supplier_id)
    suitable_offer = SupplierOfferDB(
        supplier_id=supplier.id,
        product_id=product.id,
        price=120,
        currency="RUB",
        unit="шт.",
        available_quantity=10,
        availability_status="В наличии",
        delivery_time_days=8,
        delivery_time_day_type="рабочие",
        delivery_start_event="после заключения или подписания контракта",
        delivery_cost=50,
        received_at=datetime.now(),
        valid_until=datetime.now() + timedelta(days=7),
        source_type="manual",
        verification_status="Подтверждено",
    )
    db.add(suitable_offer)
    db.flush()
    db.add(SupplierOfferVerificationDB(
        offer_id=suitable_offer.id,
        verification_status="Подтверждено",
        verified_at=datetime.now(),
        verified_by="tester",
    ))
    db.commit()

    proposal = create_commercial_proposal_version(
        db,
        analysis.id,
        tender_analysis.id,
        selection_mode="automatic",
    )

    item = (
        db.query(CommercialProposalItemDB)
        .filter_by(proposal_id=proposal.id)
        .one()
    )
    assert proposal.status == "Готово"
    assert item.offer_id == suitable_offer.id
    assert item.offer_id != slow_offer.id
    assert not any(
        issue["code"] == "DELIVERY_TIME_NOT_CONFIRMED"
        for issue in proposal.issues
    )


def _assert_commercial_proposal_issue(proposal, expected_code):
    assert proposal.status == "Неполное"
    assert any(issue.get("code") == expected_code for issue in proposal.issues)


def _latest_offer_verification(db, offer):
    return (
        db.query(SupplierOfferVerificationDB)
        .filter(SupplierOfferVerificationDB.offer_id == offer.id)
        .order_by(
            SupplierOfferVerificationDB.verified_at.desc(),
            SupplierOfferVerificationDB.id.desc(),
        )
        .first()
    )


def _latest_evidence_verification(db, match):
    return (
        db.query(CommercialMatchEvidenceVerificationDB)
        .filter(
            CommercialMatchEvidenceVerificationDB.commercial_match_id == match.id
        )
        .order_by(
            CommercialMatchEvidenceVerificationDB.verified_at.desc(),
            CommercialMatchEvidenceVerificationDB.id.desc(),
        )
        .first()
    )


def test_manual_proposal_rejects_potential_match(db):
    analysis, tender_analysis, requirement, product, offer, match = scenario(db)
    match.match_status = "Потенциальный аналог"
    db.commit()

    proposal = create_commercial_proposal_version(
        db, analysis.id, tender_analysis.id, {requirement.id: match.id}
    )

    _assert_commercial_proposal_issue(proposal, "TECHNICAL_MISMATCH")


def test_manual_proposal_rejects_unconfirmed_match_evidence_status(db):
    analysis, tender_analysis, requirement, product, offer, match = scenario(db)
    match.evidence_status = "Не подтверждено"
    db.commit()

    proposal = create_commercial_proposal_version(
        db, analysis.id, tender_analysis.id, {requirement.id: match.id}
    )

    _assert_commercial_proposal_issue(proposal, "EVIDENCE_NOT_CONFIRMED")


def test_manual_proposal_rejects_latest_declined_evidence_verification(db):
    analysis, tender_analysis, requirement, product, offer, match = scenario(db)
    verification = _latest_evidence_verification(db, match)
    assert verification is not None
    verification.verification_status = "Отклонено"
    db.commit()

    proposal = create_commercial_proposal_version(
        db, analysis.id, tender_analysis.id, {requirement.id: match.id}
    )

    _assert_commercial_proposal_issue(proposal, "EVIDENCE_NOT_CONFIRMED")


def test_manual_proposal_rejects_unconfirmed_supplier_offer(db):
    analysis, tender_analysis, requirement, product, offer, match = scenario(db)
    offer.verification_status = "Не проверено"
    db.commit()

    proposal = create_commercial_proposal_version(
        db, analysis.id, tender_analysis.id, {requirement.id: match.id}
    )

    _assert_commercial_proposal_issue(proposal, "PRICE_NOT_VERIFIED")
    assert any(
        "Предложение поставщика не подтверждено" in issue.get("message", "")
        for issue in proposal.issues
    )


def test_manual_proposal_rejects_expired_supplier_offer(db):
    analysis, tender_analysis, requirement, product, offer, match = scenario(db)
    offer.valid_until = datetime.now() - timedelta(days=1)
    db.commit()

    proposal = create_commercial_proposal_version(
        db, analysis.id, tender_analysis.id, {requirement.id: match.id}
    )

    _assert_commercial_proposal_issue(proposal, "PRICE_NOT_VERIFIED")
    assert any(
        "Срок действия предложения истёк" in issue.get("message", "")
        for issue in proposal.issues
    )


def test_automatic_proposal_rejects_ambiguous_full_matches(db):
    analysis, tender_analysis, requirement, product, offer, match = scenario(db)

    second_product = ProductDB(
        name="Second test product",
        article_number=f"T-AMBIGUOUS-{uuid.uuid4().hex}",
        manufacturer_id=product.manufacturer_id,
        unit="шт.",
        technical_attributes={"material": "steel"},
    )
    db.add(second_product)
    db.flush()

    second_match = CommercialMatchDB(
        analysis_id=analysis.id,
        tender_requirement_id=requirement.id,
        product_id=second_product.id,
        offer_id=None,
        tender_requirement=requirement.requirement_text,
        match_status="Полное соответствие",
        match_score=100,
        evidence_status="Подтверждено",
        estimated_quantity=2,
        estimated_unit_price=100,
        estimated_total_price=200,
        currency="RUB",
    )
    db.add(second_match)
    db.flush()

    db.add(CommercialMatchEvidenceVerificationDB(
        commercial_match_id=second_match.id,
        verification_status="Подтверждено",
        verified_at=datetime.now(),
        verified_by="tester",
        basis="Проверено по документации",
        evidence_reference="page-2",
    ))
    db.commit()

    proposal = create_commercial_proposal_version(
        db,
        analysis.id,
        tender_analysis.id,
        selection_mode="automatic",
    )

    _assert_commercial_proposal_issue(proposal, "MATCH_AMBIGUOUS")

def test_automatic_proposal_skips_potential_match(db):
    analysis, tender_analysis, requirement, product, offer, match = scenario(db)
    match.match_status = "Потенциальный аналог"
    db.commit()

    proposal = create_commercial_proposal_version(
        db, analysis.id, tender_analysis.id, selection_mode="automatic"
    )

    _assert_commercial_proposal_issue(proposal, "NO_CONFIRMED_FULL_MATCH")


def test_automatic_proposal_skips_latest_declined_evidence_verification(db):
    analysis, tender_analysis, requirement, product, offer, match = scenario(db)
    verification = _latest_evidence_verification(db, match)
    assert verification is not None
    verification.verification_status = "Отклонено"
    db.commit()

    proposal = create_commercial_proposal_version(
        db, analysis.id, tender_analysis.id, selection_mode="automatic"
    )

    _assert_commercial_proposal_issue(proposal, "NO_CONFIRMED_FULL_MATCH")


def test_automatic_proposal_skips_latest_declined_supplier_verification(db):
    analysis, tender_analysis, requirement, product, offer, match = scenario(db)
    verification = _latest_offer_verification(db, offer)
    assert verification is not None
    verification.verification_status = "Отклонено"
    db.commit()

    proposal = create_commercial_proposal_version(
        db, analysis.id, tender_analysis.id, selection_mode="automatic"
    )

    _assert_commercial_proposal_issue(proposal, "NO_ELIGIBLE_OFFER")


def test_automatic_proposal_skips_expired_supplier_offer(db):
    analysis, tender_analysis, requirement, product, offer, match = scenario(db)
    offer.valid_until = datetime.now() - timedelta(days=1)
    db.commit()

    proposal = create_commercial_proposal_version(
        db, analysis.id, tender_analysis.id, selection_mode="automatic"
    )

    _assert_commercial_proposal_issue(proposal, "NO_ELIGIBLE_OFFER")

def test_automatic_proposal_selects_lowest_landed_cost_not_lowest_unit_price(db):
    analysis, tender_analysis, requirement, product, best_offer, _ = scenario(db)

    more_expensive_delivery = SupplierOfferDB(
        supplier_id=best_offer.supplier_id,
        product_id=product.id,
        price=90,
        currency="RUB",
        unit="шт.",
        available_quantity=10,
        availability_status="В наличии",
        delivery_cost=80,
        received_at=datetime.now(),
        valid_until=datetime.now() + timedelta(days=7),
        source_type="manual",
        verification_status="Подтверждено",
    )
    db.add(more_expensive_delivery)
    db.flush()
    db.add(SupplierOfferVerificationDB(
        offer_id=more_expensive_delivery.id,
        verification_status="Подтверждено",
        verified_at=datetime.now(),
        verified_by="tester",
    ))
    db.commit()

    proposal = create_commercial_proposal_version(
        db, analysis.id, tender_analysis.id, selection_mode="automatic"
    )
    item = db.query(CommercialProposalItemDB).filter_by(
        proposal_id=proposal.id
    ).one()

    assert more_expensive_delivery.price < best_offer.price
    assert item.offer_id == best_offer.id
    assert proposal.status == "Готово"
    assert proposal.total_amount == 250


def test_compare_supplier_offers_handles_n_suppliers(db):
    from datetime import datetime, timedelta
    from decimal import Decimal
    from app.commercial.service import compare_supplier_offers

    product = ProductDB(name="Тестовый товар N", unit="шт")
    db.add(product)
    db.flush()

    now = datetime.now()
    for idx in range(1, 31):
        sup = SupplierDB(name=f"Поставщик {idx:02d}")
        db.add(sup)
        db.flush()

        valid_until = now - timedelta(days=1) if idx % 10 == 0 else now + timedelta(days=14)
        avail = Decimal("1") if idx % 7 == 0 else Decimal("100")
        price = Decimal(str(200 - idx)) if idx <= 20 else Decimal(str(50 + idx))
        delivery_cost = Decimal("500") if idx % 2 == 0 else Decimal("100")
        days = 15 - (idx % 5)

        offer = SupplierOfferDB(
            product_id=product.id,
            supplier_id=sup.id,
            price=price,
            currency="RUB",
            unit="шт",
            available_quantity=avail,
            delivery_cost=delivery_cost,
            delivery_time_days=days,
            received_at=now,
            source_type="manual",
            verification_status="Подтверждено",
            valid_until=valid_until,
        )
        db.add(offer)

    db.commit()
    res = compare_supplier_offers(db=db, product_id=product.id, required_quantity=Decimal("10"))
    ranked = res["ranked_offers"]
    assert len(ranked) > 15
    keys = [
        (item["landed_total"], item["offer"].delivery_time_days or 10**9, item["offer"].id)
        for item in ranked
    ]
    assert keys == sorted(keys)
    assert len(res["expired_offers"]) >= 2
    assert len(res["unranked_offers"]) >= 3
