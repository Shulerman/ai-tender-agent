import csv
import io
import json
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation

from app.ai.technical_models import ProductAnalysis, NOT_SPECIFIED
from app.commercial.quantity_parser import parse_product_quantity
from app.commercial.delivery import evaluate_delivery_requirements

from sqlalchemy.orm import Session

from app.database import TenderDB
from app.documents.models import (
    TenderDocumentDB,
    TenderAnalysisDB,
    TenderRequirementDB,
)
from app.commercial.unit_normalizer import get_unit_definition, normalize_unit_price
from app.commercial.matcher import compare_product_to_requirement, ALGORITHM_VERSION
from app.commercial.models import (
    ManufacturerDB,
    SupplierDB,
    ProductDB,
    SupplierOfferDB,
    SupplierOfferVerificationDB,
    CommercialMatchEvidenceVerificationDB,
    PriceListImportDB,
    CommercialAnalysisDB,
    CommercialMatchDB,
    CommercialMatchRunDB,
    CommercialProposalDB,
    CommercialProposalItemDB,
    ProductUnitConversionDB,
)


def _validate_fields(data: dict, allowed_fields: set, required_fields: set):
    """Проверяет состав и обязательные поля входных данных."""

    if not isinstance(data, dict):
        raise ValueError("Данные должны быть переданы в виде словаря")

    unknown_fields = set(data.keys()) - allowed_fields

    if unknown_fields:
        raise ValueError(
            f"Неизвестные поля: {', '.join(sorted(unknown_fields))}"
        )

    missing_fields = {
        field
        for field in required_fields
        if data.get(field) is None or data.get(field) == ""
    }

    if missing_fields:
        raise ValueError(
            f"Не заполнены обязательные поля: "
            f"{', '.join(sorted(missing_fields))}"
        )


def _validate_non_negative(value, field_name: str):
    """Проверяет, что значение является неотрицательным числом."""

    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"Некорректное значение поля {field_name}")

    if not number.is_finite() or number < 0:
        raise ValueError(
            f"Поле {field_name} должно быть неотрицательным числом"
        )


def _save_record(db: Session, record, data: dict):
    """Сохраняет запись и возвращает обновлённый объект."""

    try:
        for field, value in data.items():
            setattr(record, field, value)

        db.add(record)
        db.commit()
        db.refresh(record)

        return record

    except Exception:
        db.rollback()
        raise


def upsert_manufacturer(db: Session, manufacturer_data: dict):
    """Создаёт производителя или обновляет существующего по названию."""

    allowed_fields = {
        "name",
        "country",
        "website",
        "description",
    }

    _validate_fields(
        manufacturer_data,
        allowed_fields,
        {"name"},
    )

    name = manufacturer_data["name"].strip()

    if not name:
        raise ValueError("Название производителя не может быть пустым")

    existing = db.query(ManufacturerDB).filter(
        ManufacturerDB.name == name
    ).first()

    data = dict(manufacturer_data)
    data["name"] = name

    if existing is not None:
        return _save_record(db, existing, data), "updated"

    manufacturer = ManufacturerDB()

    return _save_record(db, manufacturer, data), "created"


def upsert_supplier(db: Session, supplier_data: dict):
    """Создаёт поставщика или обновляет существующего."""

    allowed_fields = {
        "name",
        "inn",
        "country",
        "region",
        "address",
        "contact_person",
        "phone",
        "email",
        "website",
        "description",
    }

    _validate_fields(
        supplier_data,
        allowed_fields,
        {"name"},
    )

    name = supplier_data["name"].strip()

    if not name:
        raise ValueError("Название поставщика не может быть пустым")

    inn = supplier_data.get("inn")

    if isinstance(inn, str):
        inn = inn.strip() or None

    if inn:
        existing = db.query(SupplierDB).filter(
            SupplierDB.inn == inn
        ).first()
    else:
        existing = db.query(SupplierDB).filter(
            SupplierDB.name == name,
            SupplierDB.inn.is_(None),
        ).first()

    data = dict(supplier_data)
    data["name"] = name
    data["inn"] = inn

    if existing is not None:
        return _save_record(db, existing, data), "updated"

    supplier = SupplierDB()

    return _save_record(db, supplier, data), "created"


def upsert_product(db: Session, product_data: dict):
    """Создаёт товар или обновляет его по артикулу либо названию."""

    allowed_fields = {
        "name",
        "article_number",
        "manufacturer_id",
        "description",
        "technical_characteristics",
        "technical_attributes",
        "unit",
        "category",
    }

    _validate_fields(
        product_data,
        allowed_fields,
        {"name"},
    )

    name = product_data["name"].strip()

    if not name:
        raise ValueError("Название товара не может быть пустым")

    article_number = product_data.get("article_number")
    manufacturer_id = product_data.get("manufacturer_id")

    if article_number:
        query = db.query(ProductDB).filter(
            ProductDB.article_number == article_number,
        )
    else:
        query = db.query(ProductDB).filter(
            ProductDB.name == name,
        )

    if manufacturer_id is None:
        query = query.filter(ProductDB.manufacturer_id.is_(None))
    else:
        manufacturer = db.get(ManufacturerDB, manufacturer_id)

        if manufacturer is None:
            raise ValueError("Производитель не найден")

        query = query.filter(
            ProductDB.manufacturer_id == manufacturer_id
        )

    existing = query.first()

    data = dict(product_data)
    data["name"] = name

    if existing is not None:
        return _save_record(db, existing, data), "updated"

    product = ProductDB()

    return _save_record(db, product, data), "created"


def upsert_product_unit_conversion(
    db: Session,
    conversion_data: dict,
):
    """Создаёт или обновляет коэффициент пересчёта единиц товара."""

    allowed_fields = {
        "product_id",
        "supplier_id",
        "source_unit",
        "target_unit",
        "conversion_factor",
    }

    _validate_fields(
        conversion_data,
        allowed_fields,
        {
            "product_id",
            "source_unit",
            "target_unit",
            "conversion_factor",
        },
    )

    product = db.get(ProductDB, conversion_data["product_id"])

    if product is None:
        raise ValueError("Товар не найден")

    supplier_id = conversion_data.get("supplier_id")

    if supplier_id is not None and db.get(SupplierDB, supplier_id) is None:
        raise ValueError("Поставщик не найден")

    source_unit = conversion_data["source_unit"].strip()
    target_unit = conversion_data["target_unit"].strip()

    if not source_unit or not target_unit:
        raise ValueError("Единицы измерения не могут быть пустыми")

    if not product.unit or target_unit != product.unit.strip():
        raise ValueError(
            "Целевая единица должна совпадать с единицей товара в каталоге"
        )

    _validate_non_negative(
        conversion_data["conversion_factor"],
        "conversion_factor",
    )

    factor = Decimal(str(conversion_data["conversion_factor"]))

    if factor <= 0:
        raise ValueError("Коэффициент пересчёта должен быть больше нуля")

    now = datetime.now()

    query = db.query(ProductUnitConversionDB).filter(
        ProductUnitConversionDB.product_id == product.id,
        ProductUnitConversionDB.source_unit == source_unit,
        ProductUnitConversionDB.target_unit == target_unit,
    )

    if supplier_id is None:
        query = query.filter(
            ProductUnitConversionDB.supplier_id.is_(None)
        )
    else:
        query = query.filter(
            ProductUnitConversionDB.supplier_id == supplier_id
        )

    existing = query.first()

    data = {
        "product_id": product.id,
        "supplier_id": supplier_id,
        "source_unit": source_unit,
        "target_unit": target_unit,
        "conversion_factor": factor,
        "updated_at": now,
    }

    if existing is not None:
        return _save_record(db, existing, data), "updated"

    data["created_at"] = now

    conversion = ProductUnitConversionDB()

    return _save_record(db, conversion, data), "created"


def get_product_unit_conversion(
    db: Session,
    product_id: int,
    source_unit: str,
    target_unit: str,
    supplier_id: int = None,
):
    """Ищет коэффициент: сначала поставщика, затем общий."""

    product = db.get(ProductDB, product_id)

    if product is None:
        raise ValueError("Товар не найден")

    if not product.unit or target_unit.strip() != product.unit.strip():
        raise ValueError(
            "Целевая единица должна совпадать с единицей товара в каталоге"
        )

    query = db.query(ProductUnitConversionDB).filter(
        ProductUnitConversionDB.product_id == product_id,
        ProductUnitConversionDB.source_unit == source_unit.strip(),
        ProductUnitConversionDB.target_unit == target_unit.strip(),
    )

    if supplier_id is not None:
        if db.get(SupplierDB, supplier_id) is None:
            raise ValueError("Поставщик не найден")

        supplier_conversion = query.filter(
            ProductUnitConversionDB.supplier_id == supplier_id
        ).first()

        if supplier_conversion is not None:
            return supplier_conversion

    return query.filter(
        ProductUnitConversionDB.supplier_id.is_(None)
    ).first()


def create_price_list_import(db: Session, import_data: dict):
    """Создаёт запись об импорте прайс-листа поставщика."""

    allowed_fields = {
        "supplier_id",
        "file_name",
        "file_path",
        "file_hash",
        "sheet_name",
        "header_row",
        "column_mapping",
    }

    _validate_fields(
        import_data,
        allowed_fields,
        {"supplier_id", "file_name"},
    )

    supplier = db.get(SupplierDB, import_data["supplier_id"])

    if supplier is None:
        raise ValueError("Поставщик не найден")

    file_name = import_data["file_name"]

    if not isinstance(file_name, str) or not file_name.strip():
        raise ValueError("Имя файла не должно быть пустым")

    header_row = import_data.get("header_row", 1)

    if (
        not isinstance(header_row, int)
        or isinstance(header_row, bool)
        or header_row < 1
    ):
        raise ValueError("header_row должен быть положительным целым числом")

    file_hash = import_data.get("file_hash")

    if file_hash is not None:
        if (
            not isinstance(file_hash, str)
            or len(file_hash) != 64
            or any(char not in "0123456789abcdefABCDEF" for char in file_hash)
        ):
            raise ValueError("file_hash должен содержать 64 шестнадцатеричных символа")

        file_hash = file_hash.lower()

    column_mapping = import_data.get("column_mapping")

    if column_mapping is not None and not isinstance(column_mapping, dict):
        raise ValueError("column_mapping должен быть словарём")

    file_path = import_data.get("file_path")
    sheet_name = import_data.get("sheet_name")

    if file_path is not None and not isinstance(file_path, str):
        raise ValueError("file_path должен быть строкой")

    if sheet_name is not None and not isinstance(sheet_name, str):
        raise ValueError("sheet_name должен быть строкой")

    record = PriceListImportDB(
        supplier_id=import_data["supplier_id"],
        file_name=file_name.strip(),
        file_path=file_path,
        file_hash=file_hash,
        sheet_name=sheet_name,
        header_row=header_row,
        column_mapping=column_mapping,
        status="Создан",
        total_rows=0,
        imported_rows=0,
        error_rows=0,
        errors=None,
        created_at=datetime.now(),
    )

    try:
        db.add(record)
        db.commit()
        db.refresh(record)
        return record

    except Exception:
        db.rollback()
        raise


def create_supplier_offer(db: Session, offer_data: dict):
    """Создаёт новое предложение поставщика без перезаписи истории цен."""

    allowed_fields = {
        "supplier_id",
        "product_id",
        "price",
        "currency",
        "unit",
        "available_quantity",
        "availability_status",
        "delivery_time_days",
        "delivery_time_day_type",
        "delivery_start_event",
        "payment_terms",
        "delivery_cost",
        "received_at",
        "valid_until",
        "source_type",
        "source_reference",
        "notes",
    }

    _validate_fields(
        offer_data,
        allowed_fields,
        {
            "supplier_id",
            "product_id",
            "price",
            "received_at",
            "source_type",
        },
    )

    _validate_non_negative(offer_data["price"], "price")

    if offer_data.get("delivery_cost") is not None:
        _validate_non_negative(
            offer_data["delivery_cost"],
            "delivery_cost",
        )

    if offer_data.get("available_quantity") is not None:
        _validate_non_negative(
            offer_data["available_quantity"],
            "available_quantity",
        )

    supplier = db.get(SupplierDB, offer_data["supplier_id"])
    product = db.get(ProductDB, offer_data["product_id"])

    if supplier is None:
        raise ValueError("Поставщик не найден")

    if product is None:
        raise ValueError("Товар не найден")

    if not isinstance(offer_data["received_at"], datetime):
        raise ValueError("received_at должен иметь тип datetime")

    if (
        offer_data.get("valid_until") is not None
        and not isinstance(offer_data["valid_until"], datetime)
    ):
        raise ValueError("valid_until должен иметь тип datetime")

    if offer_data.get("delivery_time_days") is not None:
        days = offer_data["delivery_time_days"]

        if not isinstance(days, int) or isinstance(days, bool) or days < 0:
            raise ValueError(
                "delivery_time_days должно быть неотрицательным целым числом"
            )

    offer = SupplierOfferDB(**offer_data, verification_status="Не проверено")

    try:
        db.add(offer)
        db.commit()
        db.refresh(offer)

        return offer

    except Exception:
        db.rollback()
        raise



def verify_supplier_offer(
    db: Session,
    offer_id: int,
    verification_status: str,
    verified_by: str = None,
    notes: str = None,
    verified_at: datetime = None,
):
    """Изменяет статус предложения и сохраняет отдельную запись аудита."""

    allowed_statuses = {"Подтверждено", "Отклонено"}

    if verification_status not in allowed_statuses:
        raise ValueError(
            "verification_status должен быть 'Подтверждено' или 'Отклонено'"
        )

    if verified_by is not None and not isinstance(verified_by, str):
        raise ValueError("verified_by должен быть строкой")

    if notes is not None and not isinstance(notes, str):
        raise ValueError("notes должны быть строкой")

    if verified_at is None:
        verified_at = datetime.now()
    elif not isinstance(verified_at, datetime):
        raise ValueError("verified_at должен быть объектом datetime")

    offer = db.get(SupplierOfferDB, offer_id)

    if offer is None:
        raise ValueError("Предложение поставщика не найдено")

    verification = SupplierOfferVerificationDB(
        offer_id=offer.id,
        verification_status=verification_status,
        verified_at=verified_at,
        verified_by=verified_by.strip() or None if verified_by is not None else None,
        notes=notes,
    )

    try:
        offer.verification_status = verification_status
        db.add(verification)
        db.commit()
        db.refresh(offer)
        db.refresh(verification)

        return verification

    except Exception:
        db.rollback()
        raise

def verify_commercial_match_evidence(
    db: Session,
    analysis_id: int,
    match_id: int,
    verification_status: str,
    verified_by: str,
    basis: str,
    evidence_reference: str = None,
    notes: str = None,
):
    """Добавляет запись ручной проверки и обновляет текущий статус сопоставления."""

    if verification_status not in {"Подтверждено", "Отклонено"}:
        raise ValueError("Недопустимый статус проверки")
    if not isinstance(verified_by, str) or not verified_by.strip():
        raise ValueError("verified_by обязателен")
    if not isinstance(basis, str) or not basis.strip():
        raise ValueError("basis обязателен")
    if evidence_reference is not None and not isinstance(evidence_reference, str):
        raise ValueError("evidence_reference должен быть строкой")
    if notes is not None and not isinstance(notes, str):
        raise ValueError("notes должен быть строкой")

    match = db.query(CommercialMatchDB).filter(
        CommercialMatchDB.id == match_id,
        CommercialMatchDB.analysis_id == analysis_id,
    ).first()
    if match is None:
        raise ValueError("Сопоставление не найдено в указанном анализе")

    item = CommercialMatchEvidenceVerificationDB(
        commercial_match_id=match.id,
        verification_status=verification_status,
        verified_at=datetime.now(),
        verified_by=verified_by.strip(),
        basis=basis.strip(),
        evidence_reference=evidence_reference.strip() if evidence_reference else None,
        notes=notes,
    )
    try:
        match.evidence_status = verification_status
        db.add(item)
        db.commit()
        db.refresh(item)
        return item
    except Exception:
        db.rollback()
        raise


def get_commercial_match_evidence_verifications(db: Session, analysis_id: int, match_id: int):
    """Возвращает историю проверок от новых к старым."""

    match = db.query(CommercialMatchDB).filter(
        CommercialMatchDB.id == match_id,
        CommercialMatchDB.analysis_id == analysis_id,
    ).first()
    if match is None:
        raise ValueError("Сопоставление не найдено в указанном анализе")
    return (
        db.query(CommercialMatchEvidenceVerificationDB)
        .filter(CommercialMatchEvidenceVerificationDB.commercial_match_id == match_id)
        .order_by(
            CommercialMatchEvidenceVerificationDB.verified_at.desc(),
            CommercialMatchEvidenceVerificationDB.id.desc(),
        )
        .all()
    )



def get_all_supplier_offers(
    db: Session,
    supplier_id: int = None,
    product_id: int = None,
):
    """Возвращает все предложения, включая предложения с истёкшим сроком."""

    query = db.query(SupplierOfferDB)

    if supplier_id is not None:
        query = query.filter(
            SupplierOfferDB.supplier_id == supplier_id
        )

    if product_id is not None:
        query = query.filter(
            SupplierOfferDB.product_id == product_id
        )

    return query.order_by(
        SupplierOfferDB.received_at.desc()
    ).all()

def get_current_supplier_offers(
    db: Session,
    supplier_id: int = None,
    product_id: int = None,
):
    """Возвращает предложения, срок действия которых не истёк."""

    now = datetime.now()

    query = db.query(SupplierOfferDB).filter(
        (SupplierOfferDB.valid_until.is_(None))
        | (SupplierOfferDB.valid_until >= now)
    )

    if supplier_id is not None:
        query = query.filter(
            SupplierOfferDB.supplier_id == supplier_id
        )

    if product_id is not None:
        query = query.filter(
            SupplierOfferDB.product_id == product_id
        )

    return query.order_by(
        SupplierOfferDB.received_at.desc()
    ).all()


def create_commercial_analysis(db: Session, analysis_data: dict):
    """Создаёт коммерческий анализ существующего тендера."""

    allowed_fields = {
        "tender_id",
        "status",
        "total_purchase_cost",
        "additional_costs",
        "contract_revenue",
        "gross_profit",
        "gross_margin_percent",
        "currency",
        "data_completeness",
        "commercial_risks",
        "recommendations",
        "created_at",
        "completed_at",
    }

    _validate_fields(
        analysis_data,
        allowed_fields,
        {"tender_id"},
    )

    tender_id = analysis_data["tender_id"]

    tender = db.query(TenderDB).filter(
        TenderDB.tender_id == tender_id
    ).first()

    if tender is None:
        raise ValueError("Тендер не найден")

    for field in (
        "total_purchase_cost",
        "additional_costs",
        "contract_revenue",
    ):
        value = analysis_data.get(field)

        if value is not None:
            _validate_non_negative(value, field)

    data = dict(analysis_data)
    data.setdefault("created_at", datetime.now())

    analysis = CommercialAnalysisDB(**data)

    try:
        db.add(analysis)
        db.commit()
        db.refresh(analysis)

        return analysis

    except Exception:
        db.rollback()
        raise


def create_commercial_match(db: Session, match_data: dict):
    """Сохраняет сопоставление требования тендера с товаром."""

    allowed_fields = {
        "analysis_id",
        "tender_requirement_id",
        "match_run_id",
        "product_id",
        "offer_id",
        "tender_requirement",
        "match_status",
        "match_score",
        "confirmed_characteristics",
        "missing_characteristics",
        "discrepancies",
        "evidence_status",
        "evidence_references",
        "estimated_quantity",
        "estimated_unit_price",
        "estimated_total_price",
        "currency",
        "notes",
        "recommendation",
        "created_at",
    }

    _validate_fields(
        match_data,
        allowed_fields,
        {"analysis_id", "tender_requirement"},
    )

    analysis = db.get(
        CommercialAnalysisDB,
        match_data["analysis_id"],
    )

    if analysis is None:
        raise ValueError("Коммерческий анализ не найден")

    tender_requirement_id = match_data.get("tender_requirement_id")
    match_run_id = match_data.get("match_run_id")

    requirement = None

    if tender_requirement_id is not None:
        requirement = db.get(TenderRequirementDB, tender_requirement_id)

        if requirement is None:
            raise ValueError("Требование тендера не найдено")

        if requirement.requirement_type != "product":
            raise ValueError(
                "Для коммерческого сопоставления допускаются "
                "только товарные требования"
            )

        requirement_analysis = db.get(
            TenderAnalysisDB,
            requirement.analysis_id,
        )
        document = db.get(TenderDocumentDB, requirement.document_id)

        if requirement_analysis is None or document is None:
            raise ValueError("Не удалось проверить источник требования")

        if requirement_analysis.document_id != requirement.document_id:
            raise ValueError("Требование не соответствует анализу документа")

        tender = db.query(TenderDB).filter(
            TenderDB.tender_id == analysis.tender_id
        ).first()

        if tender is None or document.tender_id is None:
            raise ValueError("Документ требования не связан с тендером")

        if document.tender_id != tender.id:
            raise ValueError("Требование относится к другому тендеру")

    if match_run_id is not None:
        match_run = db.get(CommercialMatchRunDB, match_run_id)

        if match_run is None:
            raise ValueError("Запуск сопоставления не найден")

        if match_run.commercial_analysis_id != analysis.id:
            raise ValueError(
                "Запуск сопоставления относится к другому коммерческому анализу"
            )

        if (
            requirement is not None
            and match_run.tender_analysis_id != requirement.analysis_id
        ):
            raise ValueError(
                "Требование не относится к анализу этого запуска"
            )

        if match_run.tender_analysis_id is not None:
            run_analysis = db.get(
                TenderAnalysisDB,
                match_run.tender_analysis_id,
            )

            if run_analysis is None:
                raise ValueError("Анализ тендера запуска не найден")

            run_document = db.get(
                TenderDocumentDB,
                run_analysis.document_id,
            )
            tender = db.query(TenderDB).filter(
                TenderDB.tender_id == analysis.tender_id
            ).first()

            if (
                run_document is None
                or tender is None
                or run_document.tender_id != tender.id
            ):
                raise ValueError(
                    "Анализ запуска относится к другому тендеру"
                )



    product_id = match_data.get("product_id")
    offer_id = match_data.get("offer_id")

    product = None
    offer = None

    if product_id is not None:
        product = db.get(ProductDB, product_id)

        if product is None:
            raise ValueError("Товар не найден")

    if offer_id is not None:
        offer = db.get(SupplierOfferDB, offer_id)

        if offer is None:
            raise ValueError("Предложение поставщика не найдено")

        if product_id is not None and offer.product_id != product_id:
            raise ValueError(
                "Предложение поставщика относится к другому товару"
            )

        if product_id is None:
            product_id = offer.product_id

    score = match_data.get("match_score")

    if score is not None:
        try:
            score = Decimal(str(score))
        except (InvalidOperation, TypeError, ValueError):
            raise ValueError("Некорректное значение match_score")

        if not score.is_finite() or score < 0 or score > 100:
            raise ValueError("match_score должен быть от 0 до 100")

    for field in (
        "estimated_quantity",
        "estimated_unit_price",
        "estimated_total_price",
    ):
        value = match_data.get(field)

        if value is not None:
            _validate_non_negative(value, field)

    data = dict(match_data)
    if requirement is not None:
        data["tender_requirement"] = requirement.requirement_text
    data["product_id"] = product_id
    data["match_score"] = score
    data.setdefault("created_at", datetime.now())

    match = CommercialMatchDB(**data)

    try:
        db.add(match)
        db.commit()
        db.refresh(match)

        return match

    except Exception:
        db.rollback()
        raise



def select_best_supplier_offer_for_match(
    db: Session,
    match: CommercialMatchDB,
    require_verified: bool = False,
    preloaded_offers=None,
):
    """Выбирает лучшее актуальное предложение среди всех поставщиков для сопоставления."""
    if match.product_id is None or match.estimated_quantity is None:
        return None

    try:
        qty = Decimal(str(match.estimated_quantity))
    except (InvalidOperation, TypeError, ValueError):
        return None

    if not qty.is_finite() or qty <= 0:
        return None

    try:
        comparison = compare_supplier_offers(
            db=db,
            product_id=match.product_id,
            required_quantity=qty,
            preloaded_offers=preloaded_offers,
        )
    except ValueError:
        return None
    ranked = comparison.get("ranked_offers", [])
    if not ranked:
        return None

    if require_verified:
        candidates = [
            item for item in ranked
            if item.get("verification_status") == "Подтверждено"
        ]
    else:
        verified = [
            item for item in ranked
            if item.get("verification_status") == "Подтверждено"
        ]
        candidates = verified if verified else ranked

    if not candidates:
        return None

    best = candidates[0]
    best_offer = best["offer"]
    unit_price = best["normalized_unit_price"].quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    total_price = best["landed_total"].quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )

    match.offer_id = best_offer.id
    match.estimated_unit_price = unit_price
    match.estimated_total_price = total_price
    match.currency = "RUB"

    distinct_by_supplier = []
    seen_suppliers = {best_offer.supplier_id} if getattr(best_offer, "supplier_id", None) is not None else set()
    overflow_items = []
    for item in candidates[1:]:
        sid = getattr(item["offer"], "supplier_id", None)
        if sid is not None and sid not in seen_suppliers:
            seen_suppliers.add(sid)
            distinct_by_supplier.append(item)
        else:
            overflow_items.append(item)

    prioritized_alts = (distinct_by_supplier + overflow_items)[:3]
    backup_suppliers = [
        {
            "offer_id": item["offer"].id,
            "supplier_id": item["offer"].supplier_id,
            "supplier_name": item["supplier"].name if item.get("supplier") else None,
            "landed_total": str(
                item["landed_total"].quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            ),
            "delivery_time_days": item["offer"].delivery_time_days,
            "verification_status": item["verification_status"],
        }
        for item in prioritized_alts
    ]

    return {
        "selected": best,
        "alternatives": backup_suppliers,
        "total_ranked_suppliers": len(ranked),
    }


def auto_select_offers_for_analysis(
    db: Session,
    analysis_id: int,
    run_id: int = None,
    require_verified: bool = False,
    overwrite_existing: bool = True,
):
    """Автоматически подбирает лучшие предложения среди N поставщиков для всех сопоставлений анализа."""
    analysis = db.get(CommercialAnalysisDB, analysis_id)
    if analysis is None:
        raise ValueError("Коммерческий анализ не найден")

    query = db.query(CommercialMatchDB).filter(
        CommercialMatchDB.analysis_id == analysis_id
    )
    if run_id is not None:
        run = db.get(CommercialMatchRunDB, run_id)
        if run is None or run.commercial_analysis_id != analysis_id:
            raise ValueError("Запуск сопоставления не найден для указанного анализа")
        query = query.filter(CommercialMatchDB.match_run_id == run_id)

    matches = query.order_by(CommercialMatchDB.id.asc()).all()
    candidate_product_ids = {
        m.product_id
        for m in matches
        if m.product_id is not None and (overwrite_existing or m.offer_id is None)
    }
    offers_by_product = {}
    if candidate_product_ids:
        batched_offers = (
            db.query(SupplierOfferDB)
            .filter(SupplierOfferDB.product_id.in_(candidate_product_ids))
            .order_by(SupplierOfferDB.received_at.desc())
            .all()
        )
        for bo in batched_offers:
            offers_by_product.setdefault(bo.product_id, []).append(bo)

    selected_count = 0
    skipped_count = 0
    details = []

    for match in matches:
        if not overwrite_existing and match.offer_id is not None:
            skipped_count += 1
            continue

        pick = select_best_supplier_offer_for_match(
            db=db,
            match=match,
            require_verified=require_verified,
            preloaded_offers=offers_by_product.get(match.product_id),
        )
        if pick is None:
            skipped_count += 1
            details.append({
                "match_id": match.id,
                "product_id": match.product_id,
                "status": "no_eligible_offer",
            })
            continue

        selected_count += 1
        best_offer = pick["selected"]["offer"]
        best_supplier = pick["selected"].get("supplier")
        details.append({
            "match_id": match.id,
            "product_id": match.product_id,
            "status": "selected",
            "offer_id": best_offer.id,
            "supplier_id": best_offer.supplier_id,
            "supplier_name": best_supplier.name if best_supplier else None,
            "estimated_unit_price": float(match.estimated_unit_price),
            "estimated_total_price": float(match.estimated_total_price),
            "total_ranked_suppliers": pick["total_ranked_suppliers"],
            "alternatives": pick["alternatives"],
        })

    db.commit()
    return {
        "analysis_id": analysis_id,
        "run_id": run_id,
        "total_matches": len(matches),
        "selected_count": selected_count,
        "skipped_count": skipped_count,
        "items": details,
    }


def get_commercial_matches(db: Session, analysis_id: int):
    """Возвращает все сопоставления для конкретного анализа."""

    analysis = db.get(CommercialAnalysisDB, analysis_id)

    if analysis is None:
        raise ValueError("Коммерческий анализ не найден")

    return (
        db.query(CommercialMatchDB)
        .filter(CommercialMatchDB.analysis_id == analysis_id)
        .order_by(CommercialMatchDB.id.asc())
        .all()
    )


def run_commercial_matcher(
    db: Session,
    analysis_id: int,
    tender_analysis_id: int,
):
    """Запускает автоматическое сопоставление требований с каталогом."""

    analysis = db.get(CommercialAnalysisDB, analysis_id)
    if analysis is None:
        raise ValueError("Коммерческий анализ не найден")

    tender_analysis = db.get(TenderAnalysisDB, tender_analysis_id)
    if tender_analysis is None:
        raise ValueError("Анализ требований тендера не найден")

    if tender_analysis.analysis_type != "technical_requirements":
        raise ValueError("Выбранный анализ не является техническим анализом")

    if tender_analysis.status != "Завершён":
        raise ValueError("Технический анализ ещё не завершён")

    document = db.get(TenderDocumentDB, tender_analysis.document_id)
    tender = db.query(TenderDB).filter(
        TenderDB.tender_id == analysis.tender_id
    ).first()

    if document is None or tender is None or document.tender_id != tender.id:
        raise ValueError("Анализ требований относится к другому тендеру")

    run = CommercialMatchRunDB(
        commercial_analysis_id=analysis.id,
        tender_analysis_id=tender_analysis.id,
        status="Выполняется",
        algorithm_version=ALGORITHM_VERSION,
        started_at=datetime.now(),
    )

    try:
        db.add(run)
        db.flush()

        requirements = (
            db.query(TenderRequirementDB)
            .filter(
                TenderRequirementDB.analysis_id == tender_analysis.id,
                TenderRequirementDB.document_id == document.id,
                TenderRequirementDB.requirement_type == "product",
            )
            .order_by(TenderRequirementDB.id.asc())
            .all()
        )

        products = (
            db.query(ProductDB)
            .order_by(ProductDB.id.asc())
            .all()
        )

        from app.commercial.matcher import _normalize_name as _normalize_attr_name

        product_norm_keys = {}
        for prod in products:
            attrs = prod.technical_attributes
            keys = set()
            if isinstance(attrs, dict):
                for attr_name in attrs.keys():
                    norm_k = _normalize_attr_name(attr_name)
                    if norm_k:
                        keys.add(norm_k)
            product_norm_keys[prod.id] = keys

        catalog_product_ids = [p.id for p in products if p.id is not None]
        matcher_offers_by_product = {}
        if catalog_product_ids:
            for m_offer in (
                db.query(SupplierOfferDB)
                .filter(SupplierOfferDB.product_id.in_(catalog_product_ids))
                .order_by(SupplierOfferDB.received_at.desc())
                .all()
            ):
                matcher_offers_by_product.setdefault(m_offer.product_id, []).append(m_offer)

        statistics = {
            "requirements_total": len(requirements),
            "products_checked": 0,
            "matches_created": 0,
            "full_matches": 0,
            "potential_analogues": 0,
            "insufficient_data": 0,
        }

        for requirement in requirements:
            attributes = requirement.attributes
            if not isinstance(attributes, dict):
                attributes = {}

            required_attributes = attributes.get("attributes", [])
            if not isinstance(required_attributes, list):
                required_attributes = []

            raw_quantity = attributes.get("quantity")
            if isinstance(raw_quantity, bool):
                raw_quantity = NOT_SPECIFIED
            elif isinstance(raw_quantity, (int, float, Decimal)):
                raw_quantity = str(raw_quantity)
            elif not isinstance(raw_quantity, str):
                raw_quantity = NOT_SPECIFIED

            quantity_analysis = ProductAnalysis(
                name=(
                    attributes.get("name")
                    if isinstance(attributes.get("name"), str)
                    else requirement.requirement_text or "Товар"
                ),
                quantity=raw_quantity,
                unit=(
                    attributes.get("unit")
                    if isinstance(attributes.get("unit"), str)
                    else NOT_SPECIFIED
                ),
            )
            quantity_result = parse_product_quantity(quantity_analysis)

            req_norm_keys = {
                norm_k
                for attr_item in required_attributes
                if (
                    isinstance(attr_item, dict)
                    and attr_item.get("is_required") is not False
                    and isinstance(attr_item.get("name"), str)
                    and attr_item["name"].strip()
                )
                for norm_k in [_normalize_attr_name(attr_item["name"])]
                if norm_k
            }

            for product in products:
                statistics["products_checked"] += 1

                prod_keys = product_norm_keys.get(product.id, set())
                if not req_norm_keys or not prod_keys or req_norm_keys.isdisjoint(prod_keys):
                    statistics["insufficient_data"] += 1
                    continue

                result = compare_product_to_requirement(
                    required_attributes,
                    product.technical_attributes,
                )

                if not result["is_candidate"]:
                    statistics["insufficient_data"] += 1
                    continue

                requirement_evidence = {}
                for attribute in required_attributes:
                    if not isinstance(attribute, dict):
                        continue
                    attribute_name = attribute.get("name")
                    attribute_evidence = attribute.get("evidence", [])
                    if (
                        isinstance(attribute_name, str)
                        and isinstance(attribute_evidence, list)
                        and attribute_evidence
                    ):
                        requirement_evidence[attribute_name] = (
                            attribute_evidence
                        )

                evidence_references = {
                    "evidence_quote": requirement.evidence_quote,
                    "source_chunk_id": requirement.source_chunk_id,
                    "extraction_status": requirement.extraction_status,
                    "requirement_attribute_evidence": requirement_evidence,
                    "quantity_analysis": {
                        "source_quantity": quantity_result["source_quantity"],
                        "source_unit": quantity_result["source_unit"],
                        "parse_status": quantity_result["parse_status"],
                        "parse_reason": quantity_result["parse_reason"],
                    },
                    "evidence_note": (
                        "Цитаты подтверждают требования тендера, "
                        "но не являются доказательствами характеристик "
                        "товара в каталоге"
                    ),
                }

                match = CommercialMatchDB(
                    analysis_id=analysis.id,
                    tender_requirement_id=requirement.id,
                    match_run_id=run.id,
                    product_id=product.id,
                    estimated_quantity=quantity_result["estimated_quantity"],
                    tender_requirement=requirement.requirement_text,
                    match_status=result["match_status"],
                    match_score=result["match_score"],
                    confirmed_characteristics=json.dumps(
                        result["confirmed_characteristics"],
                        ensure_ascii=False,
                    ),
                    missing_characteristics=json.dumps(
                        result["missing_characteristics"],
                        ensure_ascii=False,
                    ),
                    discrepancies=json.dumps(
                        result["discrepancies"],
                        ensure_ascii=False,
                    ),
                    evidence_status="Не проверено",
                    evidence_references=json.dumps(
                        evidence_references,
                        ensure_ascii=False,
                    ),
                    currency="RUB",
                    notes="Автоматическое сопоставление, требуется проверка",
                    recommendation=(
                        "Проверить характеристики и документальные доказательства"
                    ),
                    created_at=datetime.now(),
                )

                db.add(match)
                db.flush()
                auto_pick = select_best_supplier_offer_for_match(
                    db=db,
                    match=match,
                    require_verified=False,
                    preloaded_offers=matcher_offers_by_product.get(product.id),
                )
                if auto_pick is not None:
                    statistics["offers_auto_selected"] = (
                        statistics.get("offers_auto_selected", 0) + 1
                    )
                statistics["matches_created"] += 1

                if result["match_status"] == "Полное соответствие":
                    statistics["full_matches"] += 1
                elif result["match_status"] == "Потенциальный аналог":
                    statistics["potential_analogues"] += 1

        run.status = "Завершён"
        run.completed_at = datetime.now()
        run.statistics = statistics

        db.commit()
        db.refresh(run)

        return run

    except Exception as error:
        db.rollback()

        try:
            failed_run = CommercialMatchRunDB(
                commercial_analysis_id=analysis_id,
                tender_analysis_id=tender_analysis_id,
                status="Ошибка",
                algorithm_version=ALGORITHM_VERSION,
                started_at=run.started_at,
                completed_at=datetime.now(),
                error=str(error),
            )
            db.add(failed_run)
            db.commit()
        except Exception as persistence_error:
            db.rollback()
            if hasattr(error, "add_note"):
                error.add_note(
                    "Не удалось сохранить запись о неудачном запуске Matcher: "
                    f"{persistence_error}"
                )

        raise

def get_supplier_offers_freshness_summary(
    db: Session,
    supplier_id: int,
    expiring_within_days: int = 7,
    product_id: int = None,
):
    """Возвращает сводку актуальности и сроков действия предложений поставщика."""

    if not isinstance(expiring_within_days, int) or expiring_within_days < 0:
        raise ValueError("expiring_within_days должен быть неотрицательным целым числом")

    supplier = db.get(SupplierDB, supplier_id)
    if supplier is None:
        raise ValueError("Поставщик не найден")

    query = db.query(SupplierOfferDB).filter(
        SupplierOfferDB.supplier_id == supplier_id
    )
    if product_id is not None:
        query = query.filter(SupplierOfferDB.product_id == product_id)

    offers = query.order_by(SupplierOfferDB.id.asc()).all()
    now = datetime.now()
    horizon = now + timedelta(days=expiring_within_days)

    expired_offers = []
    expiring_soon_offers = []
    valid_offers = []
    no_expiry_offers = []

    for offer in offers:
        if offer.verification_status == "Отклонено":
            continue
        if offer.valid_until is None:
            no_expiry_offers.append(offer)
        elif offer.valid_until < now:
            expired_offers.append(offer)
        elif offer.valid_until <= horizon:
            expiring_soon_offers.append(offer)
        else:
            valid_offers.append(offer)

    return {
        "supplier_id": supplier_id,
        "product_id": product_id,
        "expiring_within_days": expiring_within_days,
        "total_active_offers": (
            len(expired_offers)
            + len(expiring_soon_offers)
            + len(valid_offers)
            + len(no_expiry_offers)
        ),
        "expired_count": len(expired_offers),
        "expiring_soon_count": len(expiring_soon_offers),
        "valid_count": len(valid_offers),
        "no_expiry_count": len(no_expiry_offers),
        "expired_offers": expired_offers,
        "expiring_soon_offers": expiring_soon_offers,
        "expiring_soon_offer_ids": [o.id for o in expiring_soon_offers],
        "expired_offer_ids": [o.id for o in expired_offers],
        "nearest_expiration_at": min(
            (o.valid_until for o in (expiring_soon_offers + valid_offers) if o.valid_until is not None),
            default=None,
        ),
    }


def get_product_offers_freshness_summary(
    db: Session,
    product_id: int,
    expiring_within_days: int = 7,
):
    """Возвращает сводку актуальности и сроков действия предложений по конкретному товару."""

    if not isinstance(expiring_within_days, int) or expiring_within_days < 0:
        raise ValueError("expiring_within_days должен быть неотрицательным целым числом")

    product = db.get(ProductDB, product_id)
    if product is None:
        raise ValueError("Товар не найден")

    offers = get_all_supplier_offers(db=db, product_id=product_id)
    now = datetime.now()
    horizon = now + timedelta(days=expiring_within_days)

    expired_offers = []
    expiring_soon_offers = []
    valid_offers = []
    no_expiry_offers = []

    for offer in offers:
        if offer.verification_status == "Отклонено":
            continue
        if offer.valid_until is None:
            no_expiry_offers.append(offer)
        elif offer.valid_until < now:
            expired_offers.append(offer)
        elif offer.valid_until <= horizon:
            expiring_soon_offers.append(offer)
        else:
            valid_offers.append(offer)

    return {
        "product_id": product_id,
        "expiring_within_days": expiring_within_days,
        "total_active_offers": (
            len(expired_offers)
            + len(expiring_soon_offers)
            + len(valid_offers)
            + len(no_expiry_offers)
        ),
        "expired_count": len(expired_offers),
        "expiring_soon_count": len(expiring_soon_offers),
        "valid_count": len(valid_offers),
        "no_expiry_count": len(no_expiry_offers),
        "expired_offers": expired_offers,
        "expiring_soon_offers": expiring_soon_offers,
        "expiring_soon_offer_ids": [o.id for o in expiring_soon_offers],
        "expired_offer_ids": [o.id for o in expired_offers],
        "nearest_expiration_at": min(
            (o.valid_until for o in (expiring_soon_offers + valid_offers) if o.valid_until is not None),
            default=None,
        ),
    }


def compare_supplier_offers(
    db: Session,
    product_id: int,
    required_quantity,
    preloaded_offers=None,
):
    """Сравнивает актуальные предложения по полной стоимости закупки."""
    from app.commercial.unit_normalizer import normalize_unit_quantity

    try:
        quantity = Decimal(str(required_quantity))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("Некорректное требуемое количество")

    if not quantity.is_finite() or quantity <= 0:
        raise ValueError("Требуемое количество должно быть больше нуля")

    product = db.get(ProductDB, product_id)

    if product is None:
        raise ValueError("Товар не найден")

    if not product.unit:
        raise ValueError("У товара не указана единица измерения")


    ranked_offers = []
    unranked_offers = []
    expired_offers = []
    expired_unranked_offers = []

    offers = (
        list(preloaded_offers)
        if preloaded_offers is not None
        else get_all_supplier_offers(
            db=db,
            product_id=product_id,
        )
    )

    supplier_ids = {
        offer.supplier_id
        for offer in offers
        if getattr(offer, "supplier_id", None) is not None
    }
    suppliers_by_id = {}
    if supplier_ids:
        suppliers = (
            db.query(SupplierDB)
            .filter(SupplierDB.id.in_(supplier_ids))
            .all()
        )
        suppliers_by_id = {s.id: s for s in suppliers}

    conversion_cache = {}

    for offer in offers:
        if offer.verification_status == "Отклонено":
            continue

        is_expired = (
            offer.valid_until is not None
            and offer.valid_until < datetime.now()
        )
        freshness_status = (
            "Требуется перепроверка"
            if is_expired
            else "Срок не указан"
            if offer.valid_until is None
            else "Не просрочено"
        )
        freshness_warning = (
            "Требуется уточнить у поставщика актуальность цены и наличия"
            if is_expired
            else None
        )
        is_expiring_soon = (
            not is_expired
            and offer.valid_until is not None
            and offer.valid_until <= (datetime.now() + timedelta(days=7))
        )

        supplier = suppliers_by_id.get(offer.supplier_id)
        if supplier is None and offer.supplier_id is not None:
            supplier = db.get(SupplierDB, offer.supplier_id)

        def add_unranked(reason):
            target = expired_unranked_offers if is_expired else unranked_offers
            target.append({
                "offer": offer,
                "supplier": supplier,
                "reason": reason,
                "freshness_status": freshness_status,
                "freshness_warning": freshness_warning,
                "is_expiring_soon": is_expiring_soon,
            })

        if str(offer.currency or "").strip().upper() != "RUB":
            add_unranked("Валюта предложения не RUB; конвертация не поддерживается")
            continue
        if not offer.unit:
            add_unranked("У предложения не указана единица измерения")
            continue

        if offer.available_quantity is None:
            add_unranked("Количество у поставщика не указано")
            continue

        if offer.delivery_cost is None:
            add_unranked("Стоимость доставки не указана")
            continue

        try:
            available = Decimal(str(offer.available_quantity))
            delivery_cost = Decimal(str(offer.delivery_cost))

            if not available.is_finite() or available < 0:
                raise ValueError("Некорректное доступное количество")

            if not delivery_cost.is_finite() or delivery_cost < 0:
                raise ValueError("Некорректная стоимость доставки")

            conv_key = (offer.unit.strip(), product.unit.strip(), offer.supplier_id)
            if conv_key not in conversion_cache:
                conversion_cache[conv_key] = get_product_unit_conversion(
                    db=db,
                    product_id=product_id,
                    source_unit=offer.unit,
                    target_unit=product.unit,
                    supplier_id=offer.supplier_id,
                )
            available_target = normalize_unit_quantity(
                quantity=available,
                source_unit=offer.unit,
                target_unit=product.unit,
                db=db,
                product_id=product_id,
                supplier_id=offer.supplier_id,
                conversion=conversion_cache[conv_key],
            )

            if available_target < quantity:
                add_unranked("Недостаточно товара у поставщика")
                continue

            if conv_key not in conversion_cache:
                conversion_cache[conv_key] = get_product_unit_conversion(
                    db=db,
                    product_id=product_id,
                    source_unit=offer.unit,
                    target_unit=product.unit,
                    supplier_id=offer.supplier_id,
                )
            normalized_price = normalize_unit_price(
                price=offer.price,
                source_unit=offer.unit,
                target_unit=product.unit,
                db=db,
                product_id=product_id,
                supplier_id=offer.supplier_id,
                conversion=conversion_cache[conv_key],
            )
            if normalized_price <= 0:
                add_unranked("Цена предложения должна быть больше нуля")
                continue

        except (ValueError, InvalidOperation, TypeError) as exc:
            add_unranked(str(exc))
            continue

        goods_total = normalized_price * quantity
        landed_total = goods_total + delivery_cost

        target = expired_offers if is_expired else ranked_offers
        target.append({
            "offer": offer,
            "supplier": supplier,
            "normalized_unit_price": normalized_price,
            "goods_total": goods_total,
            "delivery_cost": delivery_cost,
            "landed_total": landed_total,
            "verification_status": offer.verification_status,
            "available_quantity": available_target,
            "freshness_status": freshness_status,
            "freshness_warning": freshness_warning,
                "is_expiring_soon": is_expiring_soon,
        })

    def _offer_sort_key(item):
        days = item["offer"].delivery_time_days
        normalized_days = days if isinstance(days, int) and days >= 0 else 10**9
        offer_id = getattr(item["offer"], "id", None)
        normalized_id = offer_id if isinstance(offer_id, int) else 10**9
        return (item["landed_total"], normalized_days, normalized_id)

    ranked_offers.sort(key=_offer_sort_key)
    expired_offers.sort(key=_offer_sort_key)

    return {
        "ranked_offers": ranked_offers,
        "unranked_offers": unranked_offers,
        "expired_offers": expired_offers,
        "expired_unranked_offers": expired_unranked_offers,
    }


def create_commercial_proposal_version(
    db: Session,
    commercial_analysis_id: int,
    tender_analysis_id: int,
    match_selections: dict = None,
    selection_mode: str = "manual",
):
    """Создаёт неизменяемую версию предложения в ручном или автоматическом режиме."""

    from copy import deepcopy
    from decimal import ROUND_HALF_UP
    from app.commercial.unit_normalizer import normalize_unit_quantity, normalize_unit_price

    analysis = (
        db.query(CommercialAnalysisDB)
        .filter(CommercialAnalysisDB.id == commercial_analysis_id)
        .with_for_update()
        .populate_existing()
        .first()
    )
    if analysis is None:
        raise ValueError("Коммерческий анализ не найден")

    tender_analysis = db.get(TenderAnalysisDB, tender_analysis_id)
    if (
        tender_analysis is None
        or tender_analysis.analysis_type != "technical_requirements"
        or tender_analysis.status != "Завершён"
    ):
        raise ValueError("Требуется завершённый технический анализ")

    document = db.get(TenderDocumentDB, tender_analysis.document_id)
    tender = db.get(TenderDB, document.tender_id) if document else None
    if document is None or tender is None or tender.tender_id != analysis.tender_id:
        raise ValueError("Технический анализ относится к другому тендеру")

    if match_selections is None:
        match_selections = {}
    if not isinstance(match_selections, dict):
        raise ValueError("match_selections должен быть словарём")
    if selection_mode not in {"manual", "automatic"}:
        raise ValueError("selection_mode должен быть manual или automatic")
    if selection_mode == "automatic" and match_selections:
        raise ValueError("В автоматическом режиме match_selections должен быть пустым")

    selections = {}
    for requirement_id, match_id in match_selections.items():
        try:
            req_id = int(requirement_id)
            selected_match_id = int(match_id)
        except (TypeError, ValueError):
            raise ValueError("Идентификаторы в match_selections должны быть целыми числами")
        if isinstance(requirement_id, bool) or isinstance(match_id, bool):
            raise ValueError("Булевы значения недопустимы в match_selections")
        if req_id in selections:
            raise ValueError("Повторный tender_requirement_id в match_selections")
        selections[req_id] = selected_match_id

    requirements = (
        db.query(TenderRequirementDB)
        .filter(
            TenderRequirementDB.analysis_id == tender_analysis_id,
            TenderRequirementDB.document_id == document.id,
            TenderRequirementDB.requirement_type == "product",
        )
        .order_by(TenderRequirementDB.id)
        .all()
    )
    requirement_ids = {item.id for item in requirements}
    unknown_ids = set(selections) - requirement_ids
    if unknown_ids:
        raise ValueError(
            "Выбор содержит требования вне указанного технического анализа: "
            + ", ".join(map(str, sorted(unknown_ids)))
        )

    latest = (
        db.query(CommercialProposalDB)
        .filter(CommercialProposalDB.commercial_analysis_id == analysis.id)
        .order_by(
            CommercialProposalDB.version.desc(),
            CommercialProposalDB.id.desc(),
        )
        .first()
    )
    version = (latest.version if latest else 0) + 1
    now = datetime.now()
    issues = []
    prepared_items = []
    known_total = Decimal("0.00")
    all_ready = bool(requirements)

    def as_decimal(value):
        if value is None:
            return None
        try:
            result = Decimal(str(value))
        except (InvalidOperation, TypeError, ValueError):
            return None
        return result if result.is_finite() else None

    def decode_json_text(value):
        if not value:
            return None
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            expiring_proposal_items = [
                {
                    "position": item.get("position"),
                    "requirement_id": item.get("tender_requirement_id"),
                    "product_id": item.get("product_id"),
                    "offer_id": item.get("supplier_offer_id"),
                    "supplier_id": item.get("supplier_id"),
                    "valid_until": ((item.get("source_references") or {}).get("delivery") or {}).get("offer_valid_until"),
                }
                for item in prepared_items
                if (((item.get("source_references") or {}).get("delivery") or {}).get("is_expiring_soon"))
            ]
            expiring_offers_summary = {
                "has_expiring_soon": bool(expiring_proposal_items),
                "total_expiring_soon": len(expiring_proposal_items),
                "items": expiring_proposal_items,
            }
            return {"raw": value}

    analysis_result = tender_analysis.result_json or {}
    if isinstance(analysis_result, str):
        try:
            analysis_result = json.loads(analysis_result)
        except (TypeError, ValueError):
            analysis_result = {}
    if not isinstance(analysis_result, dict):
        analysis_result = {}
    expiring_offers_summary = {
        "has_expiring_soon": False,
        "total_expiring_soon": 0,
        "items": [],
    }
    tender_delivery_requirements = analysis_result.get("delivery_requirements", [])
    if not isinstance(tender_delivery_requirements, list):
        tender_delivery_requirements = [{
            "delivery_time": "не удалось прочитать требования к сроку",
            "scope": "неизвестно",
        }]

    for position, requirement in enumerate(requirements, start=1):
        match = None
        product = None
        manufacturer = None
        offer = None
        supplier = None
        offer_verification = None
        evidence_verification = None
        position_issues = []
        delivery_evaluation = None

        def check_delivery(candidate_offer):
            return evaluate_delivery_requirements(
                tender_delivery_requirements,
                product.name if product is not None else None,
                candidate_offer,
            )

        selected_match_id = selections.get(requirement.id)
        if selection_mode == "automatic":
            eligible_matches = []
            candidates = (
                db.query(CommercialMatchDB)
                .filter(
                    CommercialMatchDB.analysis_id == analysis.id,
                    CommercialMatchDB.tender_requirement_id == requirement.id,
                    CommercialMatchDB.match_status == "Полное соответствие",
                    CommercialMatchDB.evidence_status == "Подтверждено",
                )
                .order_by(CommercialMatchDB.id)
                .all()
            )
            for candidate in candidates:
                latest_evidence = (
                    db.query(CommercialMatchEvidenceVerificationDB)
                    .filter(
                        CommercialMatchEvidenceVerificationDB.commercial_match_id == candidate.id
                    )
                    .order_by(
                        CommercialMatchEvidenceVerificationDB.verified_at.desc(),
                        CommercialMatchEvidenceVerificationDB.id.desc(),
                    )
                    .first()
                )
                if (
                    latest_evidence is not None
                    and latest_evidence.verification_status == "Подтверждено"
                ):
                    eligible_matches.append((candidate, latest_evidence))

            if len(eligible_matches) == 1:
                match, evidence_verification = eligible_matches[0]
            elif len(eligible_matches) > 1:
                position_issues.append({
                    "code": "MATCH_AMBIGUOUS",
                    "message": "Найдено несколько товаров с подтверждённым полным соответствием; автоматический выбор невозможен",
                })
            else:
                position_issues.append({
                    "code": "NO_CONFIRMED_FULL_MATCH",
                    "message": "Не найдено единственного товара с подтверждённым полным соответствием",
                })
        elif selected_match_id is None:
            position_issues.append({
                "code": "MATCH_NOT_SELECTED",
                "message": "Для требования не выбран товар из результатов сопоставления",
                "expiring_offers_summary": expiring_offers_summary,
            })
        else:
            match = (
                db.query(CommercialMatchDB)
                .filter(
                    CommercialMatchDB.id == selected_match_id,
                    CommercialMatchDB.analysis_id == analysis.id,
                    CommercialMatchDB.tender_requirement_id == requirement.id,
                )
                .first()
            )
            if match is None:
                raise ValueError(
                    f"Сопоставление {selected_match_id} не принадлежит "
                    f"требованию {requirement.id} и коммерческому анализу"
                )

        if match is not None:
            product = db.get(ProductDB, match.product_id) if match.product_id else None
            if product is None:
                position_issues.append({
                    "code": "PRODUCT_MISSING",
                    "message": "У выбранного сопоставления отсутствует товар каталога",
                })
            elif product.manufacturer_id:
                manufacturer = db.get(ManufacturerDB, product.manufacturer_id)

            if match.match_status != "Полное соответствие":
                position_issues.append({
                    "code": "TECHNICAL_MISMATCH",
                    "message": "Техническое соответствие не подтверждено",
                })

            evidence_verification = (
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
            evidence_ok = (
                match.evidence_status == "Подтверждено"
                and evidence_verification is not None
                and evidence_verification.verification_status == "Подтверждено"
            )
            if not evidence_ok:
                position_issues.append({
                    "code": "EVIDENCE_NOT_CONFIRMED",
                    "message": "Ручная проверка доказательств характеристик не подтверждена",
                })

            quantity = as_decimal(match.estimated_quantity)
            automatic_unit_price = None
            automatic_line_total = None

            if selection_mode == "automatic":
                eligible_offers = []
                if product is not None and product.unit and quantity is not None and quantity > 0:
                    offers = (
                        db.query(SupplierOfferDB)
                        .filter(SupplierOfferDB.product_id == product.id)
                        .order_by(SupplierOfferDB.id)
                        .all()
                    )
                    for candidate_offer in offers:
                        if (
                            candidate_offer.verification_status != "Подтверждено"
                            or (candidate_offer.valid_until is not None and candidate_offer.valid_until < now)
                            or str(candidate_offer.currency or "").strip().upper() != "RUB"
                        ):
                            continue

                        candidate_price = as_decimal(candidate_offer.price)
                        candidate_available = as_decimal(candidate_offer.available_quantity)
                        candidate_delivery = as_decimal(candidate_offer.delivery_cost)
                        if (
                            candidate_price is None or candidate_price <= 0
                            or candidate_available is None
                            or candidate_delivery is None or candidate_delivery < 0
                            or not candidate_offer.unit
                        ):
                            continue

                        latest_offer_verification = (
                            db.query(SupplierOfferVerificationDB)
                            .filter(
                                SupplierOfferVerificationDB.offer_id == candidate_offer.id
                            )
                            .order_by(
                                SupplierOfferVerificationDB.verified_at.desc(),
                                SupplierOfferVerificationDB.id.desc(),
                            )
                            .first()
                        )
                        if (
                            latest_offer_verification is None
                            or latest_offer_verification.verification_status != "Подтверждено"
                        ):
                            continue

                        try:
                            normalized_available = normalize_unit_quantity(
                                quantity=candidate_available,
                                source_unit=candidate_offer.unit,
                                target_unit=product.unit,
                                db=db,
                                product_id=product.id,
                                supplier_id=candidate_offer.supplier_id,
                            )
                            normalized_price = normalize_unit_price(
                                price=candidate_offer.price,
                                source_unit=candidate_offer.unit,
                                target_unit=product.unit,
                                db=db,
                                product_id=product.id,
                                supplier_id=candidate_offer.supplier_id,
                            )
                        except (ValueError, InvalidOperation, TypeError):
                            continue

                        if normalized_available < quantity or normalized_price <= 0:
                            continue

                        candidate_delivery_check = check_delivery(candidate_offer)
                        if not candidate_delivery_check["is_compliant"]:
                            continue

                        landed_total = normalized_price * quantity + candidate_delivery
                        candidate_unit_price = normalized_price.quantize(
                            Decimal("0.01"), rounding=ROUND_HALF_UP
                        )
                        candidate_line_total = landed_total.quantize(
                            Decimal("0.01"), rounding=ROUND_HALF_UP
                        )
                        delivery_days_sort = (
                            candidate_offer.delivery_time_days
                            if candidate_offer.delivery_time_days is not None and candidate_offer.delivery_time_days >= 0
                            else 10**9
                        )
                        eligible_offers.append((
                            landed_total,
                            delivery_days_sort,
                            candidate_offer.id,
                            candidate_offer,
                            latest_offer_verification,
                            candidate_unit_price,
                            candidate_line_total,
                        ))

                if eligible_offers:
                    (
                        _,
                        _,
                        _,
                        offer,
                        offer_verification,
                        automatic_unit_price,
                        automatic_line_total,
                    ) = min(eligible_offers, key=lambda item: (item[0], item[1], item[2]))
                    supplier = db.get(SupplierDB, offer.supplier_id)
                else:
                    delivery_candidates = []
                    for candidate_offer in offers if product is not None and product.unit and quantity is not None and quantity > 0 else []:
                        check = check_delivery(candidate_offer)
                        if not check["is_compliant"]:
                            delivery_candidates.append(check["explanation"])
                    if delivery_candidates:
                        position_issues.append({
                            "code": "DELIVERY_TIME_NOT_CONFIRMED",
                            "message": "Автоматический выбор исключил предложения из-за срока поставки: " + "; ".join(dict.fromkeys(delivery_candidates)),
                        })
                    position_issues.append({
                        "code": "NO_ELIGIBLE_OFFER",
                        "message": "Нет подтверждённого действующего предложения в RUB с достаточным остатком и проверяемой стоимостью доставки",
                    })
            elif not match.offer_id:
                position_issues.append({
                    "code": "OFFER_NOT_SELECTED",
                    "message": "Для сопоставления не выбрано предложение поставщика",
                })
            else:
                offer = db.get(SupplierOfferDB, match.offer_id)
                if offer is None or product is None or offer.product_id != product.id:
                    position_issues.append({
                        "code": "OFFER_PRODUCT_MISMATCH",
                        "message": "Выбранное предложение отсутствует или относится к другому товару",
                    })
                    offer = None
                else:
                    supplier = db.get(SupplierDB, offer.supplier_id)
                    offer_verification = (
                        db.query(SupplierOfferVerificationDB)
                        .filter(SupplierOfferVerificationDB.offer_id == offer.id)
                        .order_by(
                            SupplierOfferVerificationDB.verified_at.desc(),
                            SupplierOfferVerificationDB.id.desc(),
                        )
                        .first()
                    )

            if offer is not None:
                delivery_evaluation = check_delivery(offer)
                if not delivery_evaluation["is_compliant"]:
                    position_issues.append({
                        "code": "DELIVERY_TIME_NOT_CONFIRMED",
                        "message": delivery_evaluation["explanation"],
                    })
            else:
                delivery_evaluation = check_delivery(None)

            unit_price = (
                automatic_unit_price
                if selection_mode == "automatic"
                else as_decimal(match.estimated_unit_price)
            )
            line_total = (
                automatic_line_total
                if selection_mode == "automatic"
                else as_decimal(match.estimated_total_price)
            )
            offer_price = as_decimal(offer.price) if offer is not None else None
            available = as_decimal(offer.available_quantity) if offer is not None else None
            offer_currency = str(offer.currency or "").strip().upper() if offer else ""
            delivery_cost = as_decimal(offer.delivery_cost) if offer is not None else None

            normalized_available = None
            availability_conversion_error = None
            if offer is not None and available is not None and product is not None:
                try:
                    if not product.unit or not offer.unit:
                        raise ValueError("Не указана единица измерения товара или предложения")
                    normalized_available = normalize_unit_quantity(
                        quantity=available,
                        source_unit=offer.unit,
                        target_unit=product.unit,
                        db=db,
                        product_id=product.id,
                        supplier_id=offer.supplier_id,
                    )
                except (ValueError, InvalidOperation, TypeError) as exc:
                    availability_conversion_error = str(exc)

            price_errors = []
            if offer is None:
                price_errors.append("Предложение не выбрано или не соответствует товару")
            else:
                if (
                    offer.verification_status != "Подтверждено"
                    or offer_verification is None
                    or offer_verification.verification_status != "Подтверждено"
                ):
                    price_errors.append("Предложение поставщика не подтверждено")
                if offer.valid_until is not None and offer.valid_until < now:
                    price_errors.append("Срок действия предложения истёк")
                if offer_currency != "RUB" or (selection_mode == "manual" and str(match.currency or "").upper() != "RUB"):
                    price_errors.append("Для расчёта поддерживается только RUB")
                if offer_price is None or offer_price <= 0:
                    price_errors.append("Цена предложения отсутствует или некорректна")
                if quantity is None or quantity <= 0:
                    price_errors.append("Количество для расчёта отсутствует или некорректно")
                elif available is None:
                    price_errors.append("Доступное количество поставщика не указано")
                elif normalized_available is None:
                    price_errors.append(
                        "Не удалось проверить доступное количество в единицах товара"
                        + (f": {availability_conversion_error}" if availability_conversion_error else "")
                    )
                elif normalized_available < quantity:
                    price_errors.append("Недостаточно подтверждённого доступного количества")
                if unit_price is None or unit_price <= 0:
                    price_errors.append("Расчётная цена за единицу отсутствует или не положительна")
                if line_total is None or line_total <= 0:
                    price_errors.append("Итоговая стоимость позиции отсутствует или не положительна")
                if delivery_cost is None or delivery_cost < 0:
                    price_errors.append("Стоимость доставки отсутствует или некорректна")
                if offer is not None and (not offer.unit or product is None or not product.unit):
                    price_errors.append("Не указана единица измерения товара или предложения")

                if (
                    quantity is not None and quantity > 0
                    and offer_price is not None and offer_price > 0
                    and delivery_cost is not None and delivery_cost >= 0
                    and offer is not None and offer.unit
                    and product is not None and product.unit
                ):
                    try:
                        current_normalized_price = normalize_unit_price(
                            price=offer.price,
                            source_unit=offer.unit,
                            target_unit=product.unit,
                            db=db,
                            product_id=product.id,
                            supplier_id=offer.supplier_id,
                        )
                        expected_unit_price = current_normalized_price.quantize(
                            Decimal("0.01"), rounding=ROUND_HALF_UP
                        )
                        expected_line_total = (
                            current_normalized_price * quantity + delivery_cost
                        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                        if expected_unit_price <= 0:
                            price_errors.append("Нормализованная цена предложения не положительна")
                        if selection_mode == "manual":
                            if unit_price is not None and unit_price != expected_unit_price:
                                price_errors.append("Сохранённая цена за единицу не соответствует текущему предложению")
                            if line_total is not None and line_total != expected_line_total:
                                price_errors.append("Сохранённая сумма позиции не соответствует текущей цене и доставке")
                    except (ValueError, InvalidOperation, TypeError) as exc:
                        price_errors.append("Не удалось перепроверить цену предложения: " + str(exc))

            price_ok = not price_errors
            if not price_ok:
                for message in price_errors:
                    position_issues.append({
                        "code": "PRICE_NOT_VERIFIED",
                        "message": message,
                    })
            else:
                known_total += line_total

            if position_issues:
                all_ready = False

            is_expiring_soon = bool(
                offer is not None
                and getattr(offer, "valid_until", None) is not None
                and offer.valid_until >= now
                and offer.valid_until <= now + timedelta(days=7)
            )
            source_references = {
                "tender_analysis_id": tender_analysis.id,
                "document_id": requirement.document_id,
                "source_chunk_id": requirement.source_chunk_id,
                "evidence_quote": requirement.evidence_quote,
                "match_evidence_references": decode_json_text(match.evidence_references),
                "delivery": {
                    "tender_requirements": delivery_evaluation,
                    "offer_valid_until": offer.valid_until.isoformat() if offer is not None and getattr(offer, "valid_until", None) is not None else None,
                    "is_expiring_soon": is_expiring_soon,
                    "supplier": {
                        "delivery_time_days": offer.delivery_time_days if offer else None,
                        "delivery_time_day_type": offer.delivery_time_day_type if offer else "не указано",
                        "delivery_start_event": offer.delivery_start_event if offer else "не указано",
                    },
                },
            }

            prepared_items.append({
                "proposal_id": None,
                "tender_requirement_id": requirement.id,
                "commercial_match_id": match.id,
                "product_id": product.id if product else None,
                "offer_id": offer.id if offer else None,
                "supplier_id": supplier.id if supplier else None,
                "position_number": position,
                "requirement_text_snapshot": requirement.requirement_text,
                "product_name_snapshot": product.name if product else None,
                "product_article_snapshot": product.article_number if product else None,
                "manufacturer_name_snapshot": manufacturer.name if manufacturer else None,
                "product_description_snapshot": product.description if product else None,
                "technical_characteristics_snapshot": product.technical_characteristics if product else None,
                "technical_attributes_snapshot": deepcopy(product.technical_attributes) if product else None,
                "product_unit_snapshot": product.unit if product else None,
                "supplier_name_snapshot": supplier.name if supplier else None,
                "offer_price_snapshot": offer.price if offer else None,
                "offer_currency_snapshot": offer.currency if offer else None,
                "offer_unit_snapshot": offer.unit if offer else None,
                "available_quantity_snapshot": offer.available_quantity if offer else None,
                "availability_status_snapshot": offer.availability_status if offer else None,
                "delivery_time_days_snapshot": offer.delivery_time_days if offer else None,
                "payment_terms_snapshot": offer.payment_terms if offer else None,
                "delivery_cost_snapshot": offer.delivery_cost if offer else None,
                "offer_received_at_snapshot": offer.received_at if offer else None,
                "offer_valid_until_snapshot": offer.valid_until if offer else None,
                "offer_verification_status_snapshot": offer.verification_status if offer else None,
                "quantity": quantity,
                "unit": match.estimated_quantity and (product.unit if product else None),
                "unit_price": unit_price if price_ok else None,
                "line_total": line_total if price_ok else None,
                "currency": "RUB",
                "price_verification_status": "Подтверждена" if price_ok else "Не подтверждена",
                "match_status_snapshot": match.match_status,
                "match_score_snapshot": match.match_score,
                "confirmed_characteristics_snapshot": match.confirmed_characteristics,
                "missing_characteristics_snapshot": match.missing_characteristics,
                "discrepancies_snapshot": match.discrepancies,
                "evidence_status_snapshot": match.evidence_status,
                "evidence_references_snapshot": match.evidence_references,
                "evidence_verified_at_snapshot": evidence_verification.verified_at if evidence_verification else None,
                "evidence_verified_by_snapshot": evidence_verification.verified_by if evidence_verification else None,
                "evidence_basis_snapshot": evidence_verification.basis if evidence_verification else None,
                "evidence_reference_snapshot": evidence_verification.evidence_reference if evidence_verification else None,
                "evidence_notes_snapshot": evidence_verification.notes if evidence_verification else None,
                "source_references": source_references,
                "notes": match.notes,
                "recommendation": match.recommendation,
            })
        else:
            all_ready = False
            prepared_items.append({
                "proposal_id": None,
                "tender_requirement_id": requirement.id,
                "commercial_match_id": None,
                "product_id": None,
                "offer_id": None,
                "supplier_id": None,
                "position_number": position,
                "requirement_text_snapshot": requirement.requirement_text,
                "currency": "RUB",
                "price_verification_status": "Не подтверждена",
                "source_references": {
                    "tender_analysis_id": tender_analysis.id,
                    "document_id": requirement.document_id,
                    "source_chunk_id": requirement.source_chunk_id,
                    "evidence_quote": requirement.evidence_quote,
                    "delivery": {
                        "tender_requirements": evaluate_delivery_requirements(
                            tender_delivery_requirements, None, None
                        ),
                        "supplier": {
                            "delivery_time_days": None,
                            "delivery_time_day_type": "не указано",
                            "delivery_start_event": "не указано",
                        },
                    },
                },
                "notes": "Товар не выбран",
            })

        for issue in position_issues:
            issues.append({
                "position_number": position,
                "tender_requirement_id": requirement.id,
                **issue,
            })

    if not requirements:
        issues.append({
            "code": "NO_PRODUCT_REQUIREMENTS",
            "message": "В техническом анализе не найдены товарные требования",
        })

    status = "Готово" if all_ready and requirements else "Неполное"
    proposal = CommercialProposalDB(
        commercial_analysis_id=analysis.id,
        tender_analysis_id=tender_analysis.id,
        version=version,
        status=status,
        currency="RUB",
        total_amount=known_total if status == "Готово" else None,
        known_total_amount=known_total,
        issues=issues,
        generated_at=now,
    )

    try:
        db.add(proposal)
        db.flush()
        for item_data in prepared_items:
            item_data["proposal_id"] = proposal.id
            db.add(CommercialProposalItemDB(**item_data))
        db.commit()
        db.refresh(proposal)
        return proposal
    except Exception:
        db.rollback()
        raise


def calculate_best_commercial_quote(
    items: list[dict],
    margin_percent: Decimal | float | int | str = Decimal("15"),
) -> dict:
    """Подбирает минимальную валидную цену поставщика по каждой позиции и считает КП."""
    margin_rate = Decimal(str(margin_percent)) / Decimal("100")
    selected_lines = []
    cost_total = Decimal("0.00")

    for item in items:
        qty = Decimal(str(item.get("quantity", "0")))
        offers = item.get("offers") or []
        valid_offers = [
            o for o in offers
            if o.get("price") is not None and Decimal(str(o["price"])) >= Decimal("0")
        ]
        if not valid_offers or qty <= Decimal("0"):
            selected_lines.append({
                "line_id": item.get("line_id"),
                "name": item.get("name", ""),
                "quantity": qty,
                "supplier": None,
                "unit_cost": None,
                "line_cost": Decimal("0.00"),
                "missing_offer": True,
            })
            continue

        best = min(valid_offers, key=lambda o: Decimal(str(o["price"])))
        unit_cost = Decimal(str(best["price"]))
        line_cost = (unit_cost * qty).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        cost_total += line_cost
        selected_lines.append({
            "line_id": item.get("line_id"),
            "name": item.get("name", ""),
            "quantity": qty,
            "supplier": best.get("supplier"),
            "unit_cost": unit_cost,
            "line_cost": line_cost,
            "missing_offer": False,
        })

    cost_total = cost_total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    quote_total = (cost_total * (Decimal("1") + margin_rate)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    profit_total = (quote_total - cost_total).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    return {
        "lines": selected_lines,
        "cost_total": cost_total,
        "quote_total": quote_total,
        "profit_total": profit_total,
        "has_missing_offers": any(x["missing_offer"] for x in selected_lines),
    }


def validate_price_list_rows(rows: list[dict]) -> dict:
    """Проверяет строки прайса на ошибки значений и дубли артикулов."""
    seen_skus: set[str] = set()
    valid_rows: list[dict] = []
    errors: list[dict] = []

    for idx_row, row in enumerate(rows, start=1):
        row_num = row.get("row_number", idx_row)
        sku = str(row.get("sku") or "").strip()
        name = str(row.get("name") or "").strip()
        raw_price = row.get("price")
        raw_qty = row.get("quantity", 1)
        row_errors: list[str] = []

        if not sku and not name:
            row_errors.append("missing_sku_and_name")

        sku_key = sku.lower()
        if sku_key:
            if sku_key in seen_skus:
                row_errors.append("duplicate_sku")
            else:
                seen_skus.add(sku_key)

        price_val: Decimal | None = None
        try:
            price_val = Decimal(str(raw_price).replace(",", ".").strip())
            if not price_val.is_finite() or price_val <= Decimal("0"):
                row_errors.append("invalid_price")
        except Exception:
            row_errors.append("invalid_price")

        qty_val: Decimal | None = None
        try:
            qty_val = Decimal(str(raw_qty).replace(",", ".").strip())
            if not qty_val.is_finite() or qty_val <= Decimal("0"):
                row_errors.append("invalid_quantity")
        except Exception:
            row_errors.append("invalid_quantity")

        if row_errors:
            errors.append({
                "row_number": row_num,
                "sku": sku or None,
                "name": name or None,
                "errors": row_errors,
            })
        else:
            valid_rows.append({
                "row_number": row_num,
                "sku": sku,
                "name": name,
                "price": price_val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
                "quantity": qty_val,
            })

    return {
        "total_rows": len(rows),
        "valid_count": len(valid_rows),
        "error_count": len(errors),
        "valid_rows": valid_rows,
        "errors": errors,
    }


def classify_offer_expiration(
    valid_until,
    reference_date=None,
    warn_within_days: int = 7,
) -> dict:
    """Оценивает статус срока действия КП по дате окончания и порогу предупреждения."""
    from datetime import date, datetime

    def _to_date(val):
        if val is None:
            return None
        if isinstance(val, datetime):
            return val.date()
        if isinstance(val, date):
            return val
        return date.fromisoformat(str(val)[:10])

    ref = _to_date(reference_date) or date.today()
    exp = _to_date(valid_until)
    if exp is None:
        return {
            "status": "no_expiration",
            "days_remaining": None,
            "is_usable": True,
        }

    days_remaining = (exp - ref).days
    if days_remaining < 0:
        status = "expired"
        is_usable = False
    elif days_remaining <= warn_within_days:
        status = "expiring_soon"
        is_usable = True
    else:
        status = "valid"
        is_usable = True

    return {
        "status": status,
        "days_remaining": days_remaining,
        "is_usable": is_usable,
    }


def evaluate_lot_submission_window(
    deadline_at,
    reference_time=None,
    urgent_within_hours: int = 48,
) -> dict:
    """Оценивает окно подачи заявки по лоту относительно текущего момента."""
    from datetime import datetime, timezone

    def _to_utc_dt(val):
        if val is None:
            return None
        if isinstance(val, datetime):
            dt = val
        else:
            dt = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)

    ref = _to_utc_dt(reference_time) or datetime.now(timezone.utc)
    deadline = _to_utc_dt(deadline_at)
    if deadline is None:
        return {
            "status": "no_deadline",
            "hours_remaining": None,
            "can_submit": True,
        }

    delta_seconds = (deadline - ref).total_seconds()
    hours_remaining = round(delta_seconds / 3600, 2)
    if delta_seconds < 0:
        status = "overdue"
        can_submit = False
    elif hours_remaining <= urgent_within_hours:
        status = "urgent"
        can_submit = True
    else:
        status = "active"
        can_submit = True

    return {
        "status": status,
        "hours_remaining": hours_remaining,
        "can_submit": can_submit,
    }


def assess_lot_submission_readiness(
    items: list[dict],
    deadline_at=None,
    margin_percent="15",
    reference_date=None,
    reference_time=None,
    warn_within_days: int = 7,
    urgent_within_hours: int = 48,
) -> dict:
    """Формирует сводку готовности лота: дедлайн, КП, покрытие позиций и сроки КП."""
    window = evaluate_lot_submission_window(
        deadline_at=deadline_at,
        reference_time=reference_time,
        urgent_within_hours=urgent_within_hours,
    )
    quote = calculate_best_commercial_quote(items=items, margin_percent=margin_percent)

    expired_offers = 0
    expiring_soon_offers = 0
    for item in items:
        for offer in (item.get("offers") or []):
            exp_info = classify_offer_expiration(
                valid_until=offer.get("valid_until"),
                reference_date=reference_date,
                warn_within_days=warn_within_days,
            )
            if exp_info["status"] == "expired":
                expired_offers += 1
            elif exp_info["status"] == "expiring_soon":
                expiring_soon_offers += 1

    blockers = []
    warnings = []
    if not window["can_submit"]:
        blockers.append("deadline_overdue")
    elif window["status"] == "urgent":
        warnings.append("deadline_urgent")

    if quote["has_missing_offers"]:
        blockers.append("missing_supplier_offers")

    if expired_offers > 0:
        warnings.append("expired_supplier_offers")
    if expiring_soon_offers > 0:
        warnings.append("expiring_soon_supplier_offers")

    return {
        "ready_to_submit": len(blockers) == 0,
        "blockers": blockers,
        "warnings": warnings,
        "submission_window": window,
        "quote_summary": {
            "cost_total": quote["cost_total"],
            "quote_total": quote["quote_total"],
            "profit_total": quote["profit_total"],
            "has_missing_offers": quote["has_missing_offers"],
        },
        "expired_offers_count": expired_offers,
        "expiring_soon_offers_count": expiring_soon_offers,
    }


def filter_usable_supplier_offers(
    offers: list[dict],
    reference_date=None,
    warn_within_days: int = 7,
    exclude_expired: bool = True,
) -> dict:
    """Фильтрует годные предложения поставщиков, помечает сроки и сортирует по цене."""
    usable = []
    excluded = []

    for offer in (offers or []):
        raw_price = offer.get("price")
        if raw_price is None:
            excluded.append({**offer, "exclusion_reason": "missing_price"})
            continue

        try:
            price = Decimal(str(raw_price).replace(",", ".").strip())
        except Exception:
            excluded.append({**offer, "exclusion_reason": "invalid_price"})
            continue

        if not price.is_finite() or price < Decimal("0"):
            excluded.append({**offer, "exclusion_reason": "negative_price"})
            continue

        exp_info = classify_offer_expiration(
            valid_until=offer.get("valid_until"),
            reference_date=reference_date,
            warn_within_days=warn_within_days,
        )
        if exclude_expired and exp_info["status"] == "expired":
            excluded.append({
                **offer,
                "price": price,
                "expiration": exp_info,
                "exclusion_reason": "expired_offer",
            })
            continue

        usable.append({
            **offer,
            "price": price,
            "expiration": exp_info,
        })

    usable.sort(key=lambda o: o["price"])
    return {
        "usable_offers": usable,
        "excluded_offers": excluded,
        "best_offer": usable[0] if usable else None,
    }


def calculate_quote_savings(items: list[dict]) -> dict:
    """Считает экономию между лучшей (минимальной) и худшей валидной ценой по позициям."""
    best_total = Decimal("0.00")
    worst_total = Decimal("0.00")
    lines_summary = []

    for item in (items or []):
        qty = Decimal(str(item.get("quantity", "0")))
        prices = []
        for offer in (item.get("offers") or []):
            if offer.get("price") is None:
                continue
            try:
                p = Decimal(str(offer["price"]).replace(",", ".").strip())
                if p.is_finite() and p >= Decimal("0"):
                    prices.append(p)
            except Exception:
                continue

        if not prices or qty <= Decimal("0"):
            lines_summary.append({
                "line_id": item.get("line_id"),
                "name": item.get("name", ""),
                "best_cost": Decimal("0.00"),
                "worst_cost": Decimal("0.00"),
                "savings": Decimal("0.00"),
            })
            continue

        best_cost = (min(prices) * qty).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        worst_cost = (max(prices) * qty).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        line_savings = (worst_cost - best_cost).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        best_total += best_cost
        worst_total += worst_cost
        lines_summary.append({
            "line_id": item.get("line_id"),
            "name": item.get("name", ""),
            "best_cost": best_cost,
            "worst_cost": worst_cost,
            "savings": line_savings,
        })

    best_total = best_total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    worst_total = worst_total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    total_savings = (worst_total - best_total).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    savings_percent = (
        (total_savings / worst_total) * Decimal("100")
    ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if worst_total > Decimal("0") else Decimal("0.00")

    return {
        "lines": lines_summary,
        "best_total": best_total,
        "worst_total": worst_total,
        "total_savings": total_savings,
        "savings_percent": savings_percent,
    }


def build_lot_quote_rows(items: list[dict], margin_percent: str = "15") -> list[dict]:
    """Формирует плоскую сводку позиций лота с лучшим КП, маржой и экономией."""
    margin_rate = Decimal(str(margin_percent).replace(",", ".").strip()) / Decimal("100")
    rows = []

    for item in (items or []):
        qty = Decimal(str(item.get("quantity", "0")))
        valid_offers = []
        for offer in (item.get("offers") or []):
            if offer.get("price") is None:
                continue
            try:
                p = Decimal(str(offer["price"]).replace(",", ".").strip())
                if p.is_finite() and p >= Decimal("0"):
                    valid_offers.append((p, offer.get("supplier")))
            except Exception:
                continue

        if not valid_offers or qty <= Decimal("0"):
            rows.append({
                "line_id": item.get("line_id"),
                "name": item.get("name", ""),
                "quantity": qty,
                "supplier": None,
                "unit_cost": None,
                "cost_total": Decimal("0.00"),
                "quote_total": Decimal("0.00"),
                "margin_amount": Decimal("0.00"),
                "savings_vs_max": Decimal("0.00"),
                "missing_offer": True,
            })
            continue

        valid_offers.sort(key=lambda pair: pair[0])
        best_price, best_supplier = valid_offers[0]
        worst_price = valid_offers[-1][0]

        cost_total = (best_price * qty).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        quote_total = (cost_total * (Decimal("1") + margin_rate)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        margin_amount = (quote_total - cost_total).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        worst_total = (worst_price * qty).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        savings_vs_max = (worst_total - cost_total).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        rows.append({
            "line_id": item.get("line_id"),
            "name": item.get("name", ""),
            "quantity": qty,
            "supplier": best_supplier,
            "unit_cost": best_price,
            "cost_total": cost_total,
            "quote_total": quote_total,
            "margin_amount": margin_amount,
            "savings_vs_max": savings_vs_max,
            "missing_offer": False,
        })

    return rows


def group_lot_lines_by_supplier(items: list[dict], margin_percent: str = "15") -> list[dict]:
    """Группирует выбранные минимальные позиции лота по поставщику с суммами закупки и КП."""
    rows = build_lot_quote_rows(items=items, margin_percent=margin_percent)
    grouped: dict[str, dict] = {}

    for row in rows:
        if row["missing_offer"] or not row["supplier"]:
            continue
        supplier_name = str(row["supplier"])
        if supplier_name not in grouped:
            grouped[supplier_name] = {
                "supplier": supplier_name,
                "lines_count": 0,
                "cost_total": Decimal("0.00"),
                "quote_total": Decimal("0.00"),
                "margin_amount": Decimal("0.00"),
                "savings_vs_max": Decimal("0.00"),
            }
        bucket = grouped[supplier_name]
        bucket["lines_count"] += 1
        bucket["cost_total"] = (bucket["cost_total"] + row["cost_total"]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        bucket["quote_total"] = (bucket["quote_total"] + row["quote_total"]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        bucket["margin_amount"] = (bucket["margin_amount"] + row["margin_amount"]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        bucket["savings_vs_max"] = (bucket["savings_vs_max"] + row["savings_vs_max"]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    result = list(grouped.values())
    result.sort(key=lambda entry: entry["cost_total"], reverse=True)
    return result


def build_lot_executive_report(
    items: list[dict],
    deadline_at=None,
    margin_percent: str = "15",
    reference_date=None,
    reference_time=None,
    warn_within_days: int = 7,
    urgent_within_hours: int = 48,
) -> dict:
    """Формирует сводный отчёт по лоту: готовность, экономия, поставщики и строки."""
    readiness = assess_lot_submission_readiness(
        items=items,
        deadline_at=deadline_at,
        margin_percent=margin_percent,
        reference_date=reference_date,
        reference_time=reference_time,
        warn_within_days=warn_within_days,
        urgent_within_hours=urgent_within_hours,
    )
    savings = calculate_quote_savings(items=items)
    suppliers = group_lot_lines_by_supplier(items=items, margin_percent=margin_percent)
    rows = build_lot_quote_rows(items=items, margin_percent=margin_percent)

    return {
        "readiness": readiness,
        "savings": savings,
        "suppliers": suppliers,
        "rows": rows,
        "lines_count": len(rows),
        "suppliers_count": len(suppliers),
    }


def format_lot_quote_rows_csv(
    items: list[dict],
    margin_percent: str = "15",
    delimiter: str = ";",
) -> str:
    """Формирует CSV-строку со сводкой позиций лота по лучшим ценам и марже."""
    rows = build_lot_quote_rows(items=items, margin_percent=margin_percent)
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=delimiter, lineterminator="\n")
    writer.writerow([
        "line_id",
        "name",
        "quantity",
        "supplier",
        "unit_cost",
        "cost_total",
        "quote_total",
        "margin_amount",
        "savings_vs_max",
        "missing_offer",
    ])
    for r in rows:
        writer.writerow([
            r["line_id"] if r["line_id"] is not None else "",
            r["name"],
            str(r["quantity"]),
            r["supplier"] if r["supplier"] is not None else "",
            str(r["unit_cost"]) if r["unit_cost"] is not None else "",
            str(r["cost_total"]),
            str(r["quote_total"]),
            str(r["margin_amount"]),
            str(r["savings_vs_max"]),
            "1" if r["missing_offer"] else "0",
        ])
    return buf.getvalue()


from app.commercial.calculator import calculate_lot_net_benefit  # noqa: F401


def build_lot_benefit_summary(
    items: list[dict],
    margin_percent: str = "15",
) -> dict:
    """Формирует сводку лота с учётом экономии, торговой маржи и суммарной чистой выгоды."""
    report = build_lot_executive_report(items=items, margin_percent=margin_percent)
    savings_block = report.get("savings") or {}
    readiness_block = report.get("readiness") or {}
    quote_summary = readiness_block.get("quote_summary") or {}

    savings_amount = savings_block.get("total_savings", Decimal("0.00"))
    margin_amount = quote_summary.get("profit_total", Decimal("0.00"))
    net_benefit = calculate_lot_net_benefit(
        savings_amount=savings_amount,
        margin_amount=margin_amount,
    )
    return {
        **report,
        "savings_amount": savings_amount,
        "margin_amount": margin_amount,
        "net_benefit": net_benefit,
    }


from app.commercial.calculator import check_lot_budget_limit  # noqa: F401


def build_proposal_benefit_summary(
    db: Session,
    proposal_id: int,
    margin_percent: str = "15",
    budget_limit: Decimal | int | float | str | None = None,
) -> dict:
    """Собирает позиции КП из БД и возвращает сводку лота, чистую выгоду и проверку бюджета."""
    proposal = db.get(CommercialProposalDB, proposal_id)
    if proposal is None:
        raise ValueError(f"CommercialProposal {proposal_id} not found")

    db_items = (
        db.query(CommercialProposalItemDB)
        .filter(CommercialProposalItemDB.proposal_id == proposal_id)
        .order_by(CommercialProposalItemDB.position_number.asc(), CommercialProposalItemDB.id.asc())
        .all()
    )

    lot_items: list[dict] = []
    for row in db_items:
        qty = row.quantity if row.quantity is not None else Decimal("0")
        unit_price = row.offer_price_snapshot if row.offer_price_snapshot is not None else row.unit_price
        offers = []
        if unit_price is not None:
            offers.append(
                {
                    "supplier": row.supplier_name_snapshot or "Supplier",
                    "unit_price": str(unit_price),
                }
            )
        lot_items.append(
            {
                "line_id": str(row.position_number or row.id),
                "name": row.product_name_snapshot or row.requirement_text_snapshot or f"Item {row.id}",
                "quantity": str(qty),
                "offers": offers,
            }
        )

    summary = build_lot_benefit_summary(items=lot_items, margin_percent=margin_percent)
    budget_check = None
    if budget_limit is not None:
        total_for_check = summary.get("readiness", {}).get("quote_summary", {}).get("quote_total", Decimal("0.00"))
        budget_check = check_lot_budget_limit(total_amount=total_for_check, budget_limit=budget_limit)

    return {
        "proposal_id": proposal.id,
        "version": proposal.version,
        "benefit_summary": summary,
        "budget_check": budget_check,
    }
