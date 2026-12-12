from fastapi.responses import HTMLResponse
from datetime import timezone, datetime
from app.commercial.service import build_proposal_benefit_summary
import os
def utcnow_naive(): return datetime.now(timezone.utc).replace(tzinfo=None)
from difflib import SequenceMatcher
import hashlib
import json
import tempfile
import uuid
from pathlib import Path

from fastapi import (
    FastAPI,
    Depends,
    HTTPException,
    UploadFile,
    File,
    Form,
)
from sqlalchemy.orm import Session

from app.tenders.models import Tender
from app.database import SessionLocal, TenderDB, SearchQueryDB

from app.documents.storage import save_document
from app.documents.extraction_service import extract_document_content
from app.documents.persistence_service import save_document_with_chunks
from app.documents.models import (
    TenderDocumentDB,
    TenderAnalysisDB,
    TenderRequirementDB,
)
from app.documents.analysis_service import (
    analyze_and_save_document_requirements,
    retry_semantic_validation,
)

from app.ai.gemini import is_gemini_enabled
from app.ai.technical_analyst import analyze_technical_requirements
from app.ai.legal_analyst import analyze_legal_requirements
from app.ai.full_analyst import analyze_full_tender

from app.commercial.models import (
    SupplierDB,
    SupplierProductMappingDB,
    ProductDB,
    ManufacturerDB,
    PriceListImportDB,
    PriceListImportRowDB,
    SupplierOfferDB,
    SupplierOfferVerificationDB,
    CommercialMatchEvidenceVerificationDB,
    CommercialAnalysisDB,
    CommercialMatchRunDB,
    CommercialMatchDB,
    ProductDuplicateReviewDB,
    CommercialProposalDB,
    CommercialProposalItemDB,
)

from app.commercial.excel_importer import inspect_price_list
from app.commercial.import_service import (
    _normalize,
    import_price_list,
    match_import_row,
)
from app.commercial.calculator import calculate_commercial_result
from app.commercial.service import (
    get_all_supplier_offers,
    get_current_supplier_offers,
    verify_supplier_offer,
    verify_commercial_match_evidence,
    get_commercial_match_evidence_verifications,
    run_commercial_matcher,
    compare_supplier_offers,
    auto_select_offers_for_analysis,
    create_commercial_proposal_version,
    create_supplier_offer,
)



app = FastAPI(
    title="AI Tender Agent",
    description="Tender monitoring and analysis system",
    version="0.1.0",
)


COMMERCIAL_PRICE_LISTS_DIR = Path("data/commercial/price_lists")
ALLOWED_EXCEL_EXTENSIONS = {".xlsx", ".xlsm"}


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _get_excel_filename(file: UploadFile) -> tuple[str, str]:
    """Проверяет имя и расширение загруженного Excel-файла."""

    original_name = Path(
        (file.filename or "").replace("\\", "/")
    ).name

    if not original_name or original_name in {".", ".."}:
        raise ValueError("Не указано имя Excel-файла")

    extension = Path(original_name).suffix.lower()

    if extension not in ALLOWED_EXCEL_EXTENSIONS:
        raise ValueError(
            "Поддерживаются только файлы XLSX и XLSM"
        )

    return original_name, extension


def _read_column_mapping(mapping_json: str) -> dict:
    """Преобразует JSON сопоставления столбцов в словарь."""

    try:
        mapping = json.loads(mapping_json)
    except (json.JSONDecodeError, TypeError):
        raise ValueError(
            "column_mapping должен содержать корректный JSON"
        )

    if not isinstance(mapping, dict):
        raise ValueError(
            "column_mapping должен быть JSON-объектом"
        )

    return mapping


@app.get("/")
def home():
    return {
        "project": "AI Tender Agent",
        "status": "running",
    }


@app.get("/health")
def health():
    return {
        "status": "healthy",
    }


@app.post("/documents/upload")
async def upload_document(
    file: UploadFile = File(...),
    tender_id: int | None = Form(default=None),
    db: Session = Depends(get_db),
):
    try:
        if tender_id is not None and db.get(TenderDB, tender_id) is None:
            raise HTTPException(
                status_code=404,
                detail="Тендер не найден",
            )

        document = await save_document(file)

        extension = document["detected_extension"]
        extracted = extract_document_content(document["file_path"])
        extracted_text = extracted["text"]
        blocks = extracted["blocks"]

        document_record = save_document_with_chunks(
            db=db,
            document=document,
            blocks=blocks,
            tender_id=tender_id,
        )

        return {
            "message": "Документ успешно загружен и обработан",
            "document_id": document["document_id"],
            "database_id": document_record.id,
            "chunks_count": len(blocks),
            "original_name": document["original_name"],
            "detected_extension": extension,
            "size_bytes": document["size_bytes"],
            "text_length": len(extracted_text),
            "text": extracted_text,
        }

    except HTTPException:
        raise

    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        )

    except Exception:
        raise HTTPException(
            status_code=500,
            detail="Ошибка при обработке документа",
        )


@app.post("/documents/{document_id}/analyze")
async def analyze_document(
    document_id: int,
    db: Session = Depends(get_db),
):
    try:
        return await analyze_and_save_document_requirements(
            db=db,
            document_id=document_id,
        )

    except ValueError as exc:
        message = str(exc)

        if message == "Документ не найден":
            status_code = 404
        elif message in {
            "У документа нет текстовых фрагментов",
            "Текст документа пуст",
        }:
            status_code = 400
        else:
            status_code = 422

        raise HTTPException(
            status_code=status_code,
            detail=message,
        )

    except Exception:
        raise HTTPException(
            status_code=502,
            detail="Ошибка анализа документа",
        )




@app.post(
    "/documents/{document_id}/analyses/{analysis_id}/retry-semantic-validation"
)
async def retry_document_semantic_validation(
    document_id: int,
    analysis_id: int,
    db: Session = Depends(get_db),
):
    try:
        return await retry_semantic_validation(
            db=db,
            document_id=document_id,
            analysis_id=analysis_id,
        )
    except ValueError as exc:
        message = str(exc)
        if message == "Анализ не найден":
            status_code = 404
        elif message in (
            "Основной анализ ещё не завершён",
            "Семантическая проверка уже выполняется",
            "Не удалось захватить анализ для повторной проверки",
        ):
            status_code = 409
        else:
            status_code = 422

        raise HTTPException(status_code=status_code, detail=message)
    except Exception:
        raise HTTPException(
            status_code=502,
            detail="Ошибка повторной семантической проверки",
        )


@app.get("/documents/{document_id}/requirements")
def get_document_requirements(
    document_id: int,
    analysis_id: int | None = None,
    db: Session = Depends(get_db),
):
    document = db.get(TenderDocumentDB, document_id)

    if document is None:
        raise HTTPException(
            status_code=404,
            detail="Документ не найден",
        )

    if analysis_id is not None:
        analysis = (
            db.query(TenderAnalysisDB)
            .filter(
                TenderAnalysisDB.id == analysis_id,
                TenderAnalysisDB.document_id == document_id,
                TenderAnalysisDB.status == "Завершён",
            )
            .first()
        )
    else:
        analysis = (
            db.query(TenderAnalysisDB)
            .filter(
                TenderAnalysisDB.document_id == document_id,
                TenderAnalysisDB.status == "Завершён",
            )
            .order_by(
                TenderAnalysisDB.created_at.desc(),
                TenderAnalysisDB.id.desc(),
            )
            .first()
        )

    if analysis is None:
        if analysis_id is not None:
            raise HTTPException(
                status_code=404,
                detail="Завершённый анализ не найден",
            )

        return {
            "document_id": document_id,
            "analysis_id": None,
            "semantic_validation_status": None,
            "requirements": [],
        }

    requirements = (
        db.query(TenderRequirementDB)
        .filter(
            TenderRequirementDB.document_id == document_id,
            TenderRequirementDB.analysis_id == analysis.id,
        )
        .order_by(TenderRequirementDB.id)
        .all()
    )

    return {
        "document_id": document_id,
        "analysis_id": analysis.id,
        "semantic_validation_status": analysis.semantic_validation_status,
        "requirements": [
            {
                "id": item.id,
                "requirement_type": item.requirement_type,
                "requirement_text": item.requirement_text,
                "attributes": item.attributes,
                "source_chunk_id": item.source_chunk_id,
                "evidence_quote": item.evidence_quote,
                "confidence": item.confidence,
                "extraction_status": item.extraction_status,
            }
            for item in requirements
        ],
    }


@app.post("/commercial/imports/excel/preview")
async def preview_excel_price_list(
    file: UploadFile = File(...),
    header_row: int = Form(default=1),
    sheet_name: str | None = Form(default=None),
):
    """
    Предварительно анализирует Excel-прайс.

    Не сохраняет файл постоянно и не изменяет базу данных.
    Возвращает структуру книги и предлагаемое сопоставление столбцов.
    """

    temporary_path = None

    try:
        original_name, extension = _get_excel_filename(file)

        content = await file.read()

        if not content:
            raise ValueError("Загруженный файл пуст")

        with tempfile.NamedTemporaryFile(
            suffix=extension,
            delete=False,
        ) as temporary_file:
            temporary_file.write(content)
            temporary_path = Path(temporary_file.name)

        result = inspect_price_list(
            temporary_path,
            sheet_name=sheet_name,
            header_row=header_row,
        )

        result["file_name"] = original_name
        result["size_bytes"] = len(content)

        return {
            "message": "Предварительный просмотр Excel выполнен",
            "preview": result,
        }

    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        )

    except Exception:
        raise HTTPException(
            status_code=400,
            detail="Не удалось прочитать Excel-файл",
        )

    finally:
        await file.close()

        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


@app.post("/commercial/imports/excel")
async def upload_excel_price_list(
    supplier_id: int = Form(...),
    file: UploadFile = File(...),
    column_mapping: str = Form(...),
    header_row: int = Form(default=1),
    sheet_name: str | None = Form(default=None),
    db: Session = Depends(get_db),
):
    """
    Сохраняет и импортирует Excel-прайс поставщика.

    Файл сохраняется отдельно от документов тендера.
    Все операции импорта выполняются сервисом одной транзакцией.
    """

    saved_directory = None

    try:
        supplier = db.get(SupplierDB, supplier_id)

        if supplier is None:
            raise HTTPException(
                status_code=404,
                detail="Поставщик не найден",
            )

        original_name, extension = _get_excel_filename(file)

        mapping = _read_column_mapping(column_mapping)

        content = await file.read()

        if not content:
            raise ValueError("Загруженный файл пуст")

        file_hash = hashlib.sha256(content).hexdigest()

        unique_directory = uuid.uuid4().hex
        saved_directory = (
            COMMERCIAL_PRICE_LISTS_DIR / unique_directory
        )

        saved_directory.mkdir(
            parents=True,
            exist_ok=False,
        )

        saved_path = saved_directory / original_name
        saved_path.write_bytes(content)

        result = import_price_list(
            db,
            supplier_id=supplier_id,
            file_path=str(saved_path),
            column_mapping=mapping,
            header_row=header_row,
            sheet_name=sheet_name,
            file_hash=file_hash,
        )

        return {
            "message": "Импорт прайс-листа завершён",
            "original_name": original_name,
            "file_hash": file_hash,
            "result": result,
        }

    except HTTPException:
        if saved_directory is not None:
            import shutil
            shutil.rmtree(saved_directory, ignore_errors=True)
        raise

    except (ValueError, FileNotFoundError) as exc:
        if saved_directory is not None:
            import shutil
            shutil.rmtree(saved_directory, ignore_errors=True)

        raise HTTPException(
            status_code=400,
            detail=str(exc),
        )

    except Exception:
        if saved_directory is not None:
            import shutil
            shutil.rmtree(saved_directory, ignore_errors=True)

        raise HTTPException(
            status_code=500,
            detail="Ошибка при импорте прайс-листа",
        )

    finally:
        await file.close()



@app.get("/commercial/products/search")
def search_commercial_products(
    q: str,
    limit: int = 20,
    db: Session = Depends(get_db),
):
    """Ищет товары каталога по названию и артикулу."""

    search_term = q.strip().casefold()

    if not search_term:
        raise HTTPException(
            status_code=422,
            detail="Поисковый запрос не может быть пустым",
        )

    if len(search_term) > 500:
        raise HTTPException(
            status_code=422,
            detail="Поисковый запрос не должен превышать 500 символов",
        )

    if limit < 1 or limit > 50:
        raise HTTPException(
            status_code=422,
            detail="limit должен быть от 1 до 50",
        )

    products = (
        db.query(ProductDB, ManufacturerDB)
        .outerjoin(
            ManufacturerDB,
            ProductDB.manufacturer_id == ManufacturerDB.id,
        )
        .order_by(ProductDB.id.asc())
        .all()
    )

    exact_matches = []
    partial_matches = []

    for product, manufacturer in products:
        name = (product.name or "").casefold()
        article = (product.article_number or "").casefold()

        if search_term == name or search_term == article:
            exact_matches.append((product, manufacturer))
        elif search_term in name or search_term in article:
            partial_matches.append((product, manufacturer))

    matches = (exact_matches + partial_matches)[:limit]

    return {
        "query": q.strip(),
        "count": len(matches),
        "limit": limit,
        "products": [
            {
                "id": product.id,
                "name": product.name,
                "article_number": product.article_number,
                "manufacturer": manufacturer.name if manufacturer else None,
                "manufacturer_country": manufacturer.country if manufacturer else None,
                "unit": product.unit,
                "category": product.category,
            }
            for product, manufacturer in matches
        ],
    }


@app.get("/commercial/products/duplicates")
def get_commercial_product_duplicates(
    db: Session = Depends(get_db),
):
    """Находит точные совпадения товаров каталога для ручной проверки."""

    rows = (
        db.query(ProductDB, ManufacturerDB)
        .outerjoin(
            ManufacturerDB,
            ProductDB.manufacturer_id == ManufacturerDB.id,
        )
        .order_by(ProductDB.id.asc())
        .all()
    )

    records = []
    technical_data_by_product_id = {}
    articles = {}
    names = {}

    for product, manufacturer in rows:
        record = {
            "id": product.id,
            "name": product.name,
            "article_number": product.article_number,
            "manufacturer_id": product.manufacturer_id,
            "manufacturer": manufacturer.name if manufacturer else None,
            "unit": product.unit,
            "category": product.category,
        }
        technical_data_by_product_id[product.id] = {
            "technical_attributes": product.technical_attributes,
            "technical_characteristics": product.technical_characteristics,
        }
        records.append((product, record))

        article = _normalize(product.article_number)
        if article:
            articles.setdefault(article, []).append(record)

        name = _normalize(product.name)
        if name:
            names.setdefault(
                (product.manufacturer_id, name),
                [],
            ).append(record)

    groups = []

    def add_group(group_type, match_value, manufacturer_id, products, requires_review):
        if len(products) < 2:
            return

        manufacturer_names = {
            item["manufacturer"]
            for item in products
            if item["manufacturer"] is not None
        }

        groups.append({
            "type": group_type,
            "match_value": match_value,
            "manufacturer_id": manufacturer_id,
            "manufacturer": (
                next(iter(manufacturer_names))
                if len(manufacturer_names) == 1
                else None
            ),
            "requires_review": requires_review,
            "products": products,
        })

    for article, article_records in articles.items():
        known_manufacturer_records = [
            item
            for item in article_records
            if item["manufacturer_id"] is not None
        ]
        manufacturer_ids = {
            item["manufacturer_id"]
            for item in known_manufacturer_records
        }

        if len(manufacturer_ids) > 1:
            add_group(
                "article_across_manufacturers",
                article,
                None,
                known_manufacturer_records,
                True,
            )

        by_manufacturer = {}
        for item in article_records:
            by_manufacturer.setdefault(
                item["manufacturer_id"],
                [],
            ).append(item)

        for manufacturer_id, products in by_manufacturer.items():
            if len(products) > 1:
                add_group(
                    (
                        "article_without_manufacturer"
                        if manufacturer_id is None
                        else "duplicate_article"
                    ),
                    article,
                    manufacturer_id,
                    products,
                    manufacturer_id is None,
                )

    for (manufacturer_id, name), products in names.items():
        if len(products) > 1:
            add_group(
                (
                    "name_without_manufacturer"
                    if manufacturer_id is None
                    else "duplicate_name"
                ),
                name,
                manufacturer_id,
                products,
                manufacturer_id is None,
            )

    # Потенциальные дубли: отдельные пары для ручной проверки.
    products_by_manufacturer = {}
    for product, record in records:
        if record["manufacturer_id"] is not None:
            products_by_manufacturer.setdefault(
                record["manufacturer_id"],
                [],
            ).append(record)

    reviewed_pairs = {
        (review.product_id_1, review.product_id_2)
        for review in db.query(ProductDuplicateReviewDB.product_id_1,
                               ProductDuplicateReviewDB.product_id_2).all()
    }

    def normalize_attribute_value(value):
        if isinstance(value, dict):
            normalized = tuple(sorted(
                (str(key), normalize_attribute_value(item))
                for key, item in value.items()
            ))
            return normalized or None
        if isinstance(value, (list, tuple)):
            normalized = tuple(normalize_attribute_value(item) for item in value)
            return normalized or None
        if isinstance(value, str):
            normalized = _normalize(value)
            return normalized or None
        if value is None:
            return None
        if isinstance(value, (int, float, bool)):
            return value
        normalized = _normalize(str(value))
        return normalized or None

    for manufacturer_id, manufacturer_products in products_by_manufacturer.items():
        for index, first in enumerate(manufacturer_products):
            first_name = _normalize(first["name"])
            if not first_name:
                continue

            for second in manufacturer_products[index + 1:]:
                second_name = _normalize(second["name"])
                if not second_name or first_name == second_name:
                    continue

                similarity = SequenceMatcher(
                    None,
                    first_name,
                    second_name,
                ).ratio()

                if similarity < 0.85:
                    continue

                pair = tuple(sorted((first["id"], second["id"])))
                if pair in reviewed_pairs:
                    continue

                matching_attributes = []
                first_attributes = technical_data_by_product_id[first["id"]]["technical_attributes"] or {}
                second_attributes = technical_data_by_product_id[second["id"]]["technical_attributes"] or {}

                if isinstance(first_attributes, dict) and isinstance(second_attributes, dict):
                    common_keys = first_attributes.keys() & second_attributes.keys()
                    technical_conflict = any(
                        normalize_attribute_value(first_attributes[key]) is not None
                        and normalize_attribute_value(second_attributes[key]) is not None
                        and normalize_attribute_value(first_attributes[key])
                            != normalize_attribute_value(second_attributes[key])
                        for key in common_keys
                    )
                    if technical_conflict:
                        continue

                for field in ("category", "unit"):
                    first_value = _normalize(first[field])
                    second_value = _normalize(second[field])
                    if (
                        first_value
                        and second_value
                        and first_value == second_value
                    ):
                        matching_attributes.append(field)

                first_attributes = technical_data_by_product_id[first["id"]]["technical_attributes"] or {}
                second_attributes = technical_data_by_product_id[second["id"]]["technical_attributes"] or {}
                if isinstance(first_attributes, dict) and isinstance(second_attributes, dict):
                    for key in sorted(first_attributes.keys() & second_attributes.keys()):
                        first_value = normalize_attribute_value(first_attributes[key])
                        second_value = normalize_attribute_value(second_attributes[key])
                        if first_value is not None and first_value == second_value:
                            matching_attributes.append(f"technical_attributes.{key}")

                first_characteristics = _normalize(technical_data_by_product_id[first["id"]]["technical_characteristics"])
                second_characteristics = _normalize(technical_data_by_product_id[second["id"]]["technical_characteristics"])
                if (
                    first_characteristics
                    and second_characteristics
                    and first_characteristics == second_characteristics
                ):
                    matching_attributes.append("technical_characteristics")

                if not matching_attributes:
                    continue

                groups.append({
                    "type": "potential_name_match",
                    "match_value": f'{first["name"]} <> {second["name"]}',
                    "manufacturer_id": manufacturer_id,
                    "manufacturer": first["manufacturer"],
                    "requires_review": True,
                    "similarity_percent": round(similarity * 100, 1),
                    "matching_attributes": matching_attributes,
                    "products": [first, second],
                })

    groups.sort(
        key=lambda group: (
            group["type"],
            group["match_value"],
            group["manufacturer_id"] or 0,
        )
    )

    return {
        "count": len(groups),
        "groups": groups,
    }



DUPLICATE_REVIEW_STATUSES = {
    "Ожидает решения",
    "Один товар",
    "Разные товары",
    "Требует уточнения",
}


def _duplicate_review_payload(db, review):
    product_1 = db.get(ProductDB, review.product_id_1)
    product_2 = db.get(ProductDB, review.product_id_2)

    return {
        "id": review.id,
        "product_id_1": review.product_id_1,
        "product_1_name": product_1.name if product_1 else None,
        "product_id_2": review.product_id_2,
        "product_2_name": product_2.name if product_2 else None,
        "status": review.status,
        "comment": review.comment,
        "created_at": review.created_at,
        "reviewed_at": review.reviewed_at,
    }


@app.get("/commercial/products/duplicate-reviews")
def get_product_duplicate_reviews(db: Session = Depends(get_db)):
    """Возвращает журнал ручной проверки дублей товаров."""

    reviews = (
        db.query(ProductDuplicateReviewDB)
        .order_by(ProductDuplicateReviewDB.created_at.desc())
        .all()
    )

    return {
        "count": len(reviews),
        "reviews": [
            _duplicate_review_payload(db, review)
            for review in reviews
        ],
    }


@app.post("/commercial/products/duplicate-reviews")
def create_product_duplicate_review(
    payload: dict,
    db: Session = Depends(get_db),
):
    """Создаёт запись ручной проверки пары товаров."""

    if (
        not isinstance(payload, dict)
        or set(payload) - {"product_id_1", "product_id_2", "comment"}
        or not {"product_id_1", "product_id_2"}.issubset(payload)
    ):
        raise HTTPException(
            status_code=422,
            detail="Ожидаются product_id_1, product_id_2 и необязательный comment",
        )

    first_id = payload["product_id_1"]
    second_id = payload["product_id_2"]

    for value in (first_id, second_id):
        if not isinstance(value, int) or isinstance(value, bool):
            raise HTTPException(
                status_code=422,
                detail="ID товаров должны быть целыми числами",
            )

    if first_id <= 0 or second_id <= 0 or first_id == second_id:
        raise HTTPException(
            status_code=422,
            detail="Необходимо указать два разных положительных ID товаров",
        )

    comment = payload.get("comment")
    if comment is not None and not isinstance(comment, str):
        raise HTTPException(
            status_code=422,
            detail="comment должен быть строкой или null",
        )

    for product_id in (first_id, second_id):
        if db.get(ProductDB, product_id) is None:
            raise HTTPException(
                status_code=404,
                detail=f"Товар каталога с ID {product_id} не найден",
            )

    product_id_1, product_id_2 = sorted((first_id, second_id))

    existing = (
        db.query(ProductDuplicateReviewDB)
        .filter_by(
            product_id_1=product_id_1,
            product_id_2=product_id_2,
        )
        .first()
    )
    if existing is not None:
        raise HTTPException(
            status_code=409,
            detail="Проверка этой пары товаров уже существует",
        )

    review = ProductDuplicateReviewDB(
        product_id_1=product_id_1,
        product_id_2=product_id_2,
        status="Ожидает решения",
        comment=comment,
    )
    db.add(review)
    db.commit()
    db.refresh(review)

    return _duplicate_review_payload(db, review)


@app.put("/commercial/products/duplicate-reviews/{review_id}")
def update_product_duplicate_review(
    review_id: int,
    payload: dict,
    db: Session = Depends(get_db),
):
    """Сохраняет решение по ручной проверке пары товаров."""

    if (
        not isinstance(payload, dict)
        or not payload
        or set(payload) - {"status", "comment"}
        or "status" not in payload
    ):
        raise HTTPException(
            status_code=422,
            detail="Ожидаются обязательный status и необязательный comment",
        )

    status = payload["status"]
    if not isinstance(status, str) or status not in DUPLICATE_REVIEW_STATUSES:
        raise HTTPException(
            status_code=422,
            detail="Недопустимый статус проверки",
        )

    if "comment" in payload:
        comment = payload["comment"]
        if comment is not None and not isinstance(comment, str):
            raise HTTPException(
                status_code=422,
                detail="comment должен быть строкой или null",
            )
    else:
        comment = None

    review = db.get(ProductDuplicateReviewDB, review_id)
    if review is None:
        raise HTTPException(
            status_code=404,
            detail="Запись проверки дублей не найдена",
        )

    review.status = status
    if "comment" in payload:
        review.comment = comment
    review.reviewed_at = (
        None if status == "Ожидает решения" else datetime.now()
    )

    db.commit()
    db.refresh(review)

    return _duplicate_review_payload(db, review)


@app.post("/commercial/products/duplicate-reviews/{review_id}/merge")
def merge_product_duplicate_review(
    review_id: int,
    payload: dict = None,
    db: Session = Depends(get_db),
):
    """Объединяет пару дублей Product в мастер-карточку без потери истории предложений."""

    payload = payload or {}
    if not isinstance(payload, dict) or set(payload) - {"master_product_id", "comment"}:
        raise HTTPException(
            status_code=422,
            detail="Ожидаются необязательные поля master_product_id и comment",
        )

    review = db.get(ProductDuplicateReviewDB, review_id)
    if review is None:
        raise HTTPException(
            status_code=404,
            detail="Запись проверки дублей не найдена",
        )

    pair_ids = {review.product_id_1, review.product_id_2}
    master_product_id = payload.get("master_product_id", review.product_id_1)
    if (
        isinstance(master_product_id, bool)
        or not isinstance(master_product_id, int)
        or master_product_id not in pair_ids
    ):
        raise HTTPException(
            status_code=422,
            detail="master_product_id должен совпадать с одним из товаров пары",
        )

    duplicate_product_id = (
        review.product_id_2 if master_product_id == review.product_id_1 else review.product_id_1
    )

    master = db.get(ProductDB, master_product_id)
    duplicate = db.get(ProductDB, duplicate_product_id)
    if master is None or duplicate is None:
        raise HTTPException(status_code=404, detail="Товар из пары не найден")

    for field in (
        "article_number",
        "manufacturer_id",
        "description",
        "technical_characteristics",
        "unit",
        "category",
    ):
        if getattr(master, field) in (None, "") and getattr(duplicate, field) not in (None, ""):
            setattr(master, field, getattr(duplicate, field))

    if isinstance(duplicate.technical_attributes, dict) and duplicate.technical_attributes:
        merged_attrs = dict(master.technical_attributes or {})
        for k, v in duplicate.technical_attributes.items():
            if k not in merged_attrs or merged_attrs[k] in (None, ""):
                merged_attrs[k] = v
        master.technical_attributes = merged_attrs

    moved_offers = (
        db.query(SupplierOfferDB)
        .filter(SupplierOfferDB.product_id == duplicate_product_id)
        .update({"product_id": master_product_id}, synchronize_session=False)
    )
    moved_mappings = (
        db.query(SupplierProductMappingDB)
        .filter(SupplierProductMappingDB.product_id == duplicate_product_id)
        .update({"product_id": master_product_id}, synchronize_session=False)
    )
    moved_import_rows = (
        db.query(PriceListImportRowDB)
        .filter(PriceListImportRowDB.product_id == duplicate_product_id)
        .update({"product_id": master_product_id}, synchronize_session=False)
    )
    moved_matches = (
        db.query(CommercialMatchDB)
        .filter(CommercialMatchDB.product_id == duplicate_product_id)
        .update({"product_id": master_product_id}, synchronize_session=False)
    )

    confirmed_status = next(
        (s for s in DUPLICATE_REVIEW_STATUSES if "дубл" in s.lower() and "не " not in s.lower()),
        review.status,
    )
    review.status = confirmed_status
    if "comment" in payload:
        review.comment = payload["comment"]
    review.reviewed_at = datetime.now()

    db.commit()
    db.refresh(review)

    return {
        "review": _duplicate_review_payload(db, review),
        "master_product_id": master_product_id,
        "merged_product_id": duplicate_product_id,
        "moved_offers": moved_offers,
        "moved_mappings": moved_mappings,
        "moved_import_rows": moved_import_rows,
        "moved_matches": moved_matches,
    }


@app.get("/commercial/suppliers/{supplier_id}/offers-freshness")
def get_supplier_offers_freshness(
    supplier_id: int,
    expiring_within_days: int = 7,
    product_id: int | None = None,
    db: Session = Depends(get_db),
):
    """Возвращает сводку актуальности и сроков действия предложений поставщика."""

    from app.commercial.service import get_supplier_offers_freshness_summary

    try:
        summary = get_supplier_offers_freshness_summary(
            db=db,
            supplier_id=supplier_id,
            expiring_within_days=expiring_within_days,
            product_id=product_id,
        )
    except ValueError as exc:
        msg = str(exc)
        status = 404 if "не найден" in msg else 422
        raise HTTPException(status_code=status, detail=msg)

    def _serialize_offer(offer):
        return {
            "id": offer.id,
            "product_id": offer.product_id,
            "supplier_id": offer.supplier_id,
            "unit": offer.unit,
            "price_per_unit": float(offer.price_per_unit) if offer.price_per_unit is not None else None,
            "stock_quantity": float(offer.stock_quantity) if offer.stock_quantity is not None else None,
            "verification_status": offer.verification_status,
            "valid_until": offer.valid_until.isoformat() if offer.valid_until is not None else None,
        }

    return {
        "supplier_id": summary["supplier_id"],
        "product_id": summary["product_id"],
        "expiring_within_days": summary["expiring_within_days"],
        "total_active_offers": summary["total_active_offers"],
        "expired_count": summary["expired_count"],
        "expiring_soon_count": summary["expiring_soon_count"],
        "valid_count": summary["valid_count"],
        "no_expiry_count": summary["no_expiry_count"],
        "expiring_soon_offer_ids": summary["expiring_soon_offer_ids"],
        "expired_offer_ids": summary["expired_offer_ids"],
        "nearest_expiration_at": (
            summary["nearest_expiration_at"].isoformat()
            if summary.get("nearest_expiration_at") is not None
            else None
        ),
        "expired_offers": [_serialize_offer(o) for o in summary["expired_offers"]],
        "expiring_soon_offers": [_serialize_offer(o) for o in summary["expiring_soon_offers"]],
    }


@app.get("/commercial/suppliers/{supplier_id}/imports")
def list_supplier_imports(
    supplier_id: int,
    db: Session = Depends(get_db),
):
    # История импортов прайс-листов поставщика, новые первыми.
    if db.get(SupplierDB, supplier_id) is None:
        raise HTTPException(
            status_code=404,
            detail="Поставщик не найден",
        )

    imports = (
        db.query(PriceListImportDB)
        .filter(PriceListImportDB.supplier_id == supplier_id)
        .order_by(
            PriceListImportDB.created_at.desc(),
            PriceListImportDB.id.desc(),
        )
        .all()
    )

    return {
        "supplier_id": supplier_id,
        "count": len(imports),
        "imports": [
            {
                "import_id": item.id,
                "file_name": item.file_name,
                "file_hash": item.file_hash,
                "sheet_name": item.sheet_name,
                "status": item.status,
                "total_rows": item.total_rows,
                "imported_rows": item.imported_rows,
                "error_rows": item.error_rows,
                "created_at": item.created_at,
                "completed_at": item.completed_at,
            }
            for item in imports
        ],
    }


@app.get("/commercial/imports/{import_id}/errors")
def get_import_error_rows(
    import_id: int,
    db: Session = Depends(get_db),
):
    """Возвращает строки импорта, не разобранные из-за ошибок, с причинами."""

    if db.get(PriceListImportDB, import_id) is None:
        raise HTTPException(
            status_code=404,
            detail="Импорт не найден",
        )

    rows = (
        db.query(PriceListImportRowDB)
        .filter(
            PriceListImportRowDB.import_id == import_id,
            PriceListImportRowDB.status == "Ошибка",
        )
        .order_by(PriceListImportRowDB.source_row.asc())
        .all()
    )

    return {
        "import_id": import_id,
        "count": len(rows),
        "rows": [
            {
                "row_id": row.id,
                "source_row": row.source_row,
                "article_number": row.source_article_number,
                "name": row.source_name,
                "error": row.error,
                "source_values": row.source_values,
            }
            for row in rows
        ],
    }


@app.get("/commercial/imports/{import_id}/unmatched")
def get_unmatched_import_rows(
    import_id: int,
    db: Session = Depends(get_db),
):
    """Возвращает строки импорта, ожидающие ручного сопоставления."""

    import_record = db.get(PriceListImportDB, import_id)

    if import_record is None:
        raise HTTPException(
            status_code=404,
            detail="Импорт не найден",
        )

    rows = (
        db.query(PriceListImportRowDB)
        .filter(
            PriceListImportRowDB.import_id == import_id,
            PriceListImportRowDB.status == "Требует сопоставления",
        )
        .order_by(PriceListImportRowDB.source_row.asc())
        .all()
    )

    return {
        "import_id": import_id,
        "count": len(rows),
        "rows": [
            {
                "row_id": row.id,
                "source_row": row.source_row,
                "article_number": row.source_article_number,
                "name": row.source_name,
                "price": row.price,
                "currency": row.currency,
                "unit": row.unit,
                "available_quantity": row.available_quantity,
                "delivery_time_days": row.delivery_time_days,
                "delivery_time_day_type": row.delivery_time_day_type,
                "delivery_start_event": row.delivery_start_event,
                "valid_until": row.valid_until,
                "status": row.status,
            }
            for row in rows
        ],
    }


@app.post("/commercial/analyses/{analysis_id}/matches/suggest-analogs")
def suggest_catalog_analogs_for_analysis(
    analysis_id: int,
    payload: dict | None = None,
    db: Session = Depends(get_db),
):
    """Подбирает потенциальные аналоги из каталога для незакрытых позиций анализа без конфликта обязательных характеристик."""
    from app.documents.models import TenderRequirementDB
    from app.commercial.matcher import compare_product_to_requirement

    body = payload if isinstance(payload, dict) else {}
    limit_per_item = body.get("limit_per_item", 1)
    if isinstance(limit_per_item, bool) or not isinstance(limit_per_item, int) or limit_per_item < 1 or limit_per_item > 10:
        raise HTTPException(
            status_code=422,
            detail="limit_per_item должен быть целым числом от 1 до 10",
        )

    analysis = db.get(CommercialAnalysisDB, analysis_id)
    if analysis is None:
        raise HTTPException(status_code=404, detail="Коммерческий анализ не найден")

    target_matches = (
        db.query(CommercialMatchDB)
        .filter(
            CommercialMatchDB.analysis_id == analysis_id,
            CommercialMatchDB.match_status != "Полное соответствие",
        )
        .order_by(CommercialMatchDB.id.asc())
        .all()
    )

    products = db.query(ProductDB).all()
    from datetime import datetime as _dt
    _now = _dt.now()
    offers = (
        db.query(SupplierOfferDB)
        .filter(
            SupplierOfferDB.price.isnot(None),
            SupplierOfferDB.verification_status != "Отклонено",
        )
        .order_by(SupplierOfferDB.price.asc(), SupplierOfferDB.id.asc())
        .all()
    )
    cheapest_offer_by_product: dict[int, SupplierOfferDB] = {}
    fallback_offer_by_product: dict[int, SupplierOfferDB] = {}
    for off in offers:
        is_expired = off.valid_until is not None and off.valid_until < _now
        if not is_expired and off.product_id not in cheapest_offer_by_product:
            cheapest_offer_by_product[off.product_id] = off
        elif off.product_id not in fallback_offer_by_product:
            fallback_offer_by_product[off.product_id] = off
    for pid, off in fallback_offer_by_product.items():
        cheapest_offer_by_product.setdefault(pid, off)

    suggestions = []
    req_ids = [
        m.tender_requirement_id
        for m in target_matches
        if getattr(m, "tender_requirement_id", None) is not None
    ]
    reqs_by_id: dict[int, TenderRequirementDB] = {}
    if req_ids:
        for req_row in db.query(TenderRequirementDB).filter(TenderRequirementDB.id.in_(req_ids)).all():
            reqs_by_id[req_row.id] = req_row

    for match in target_matches:
        req_id = getattr(match, "tender_requirement_id", None)
        req = reqs_by_id.get(req_id) if req_id is not None else None
        req_attrs = []
        req_unit = None
        if req is not None and isinstance(getattr(req, "attributes", None), dict):
            raw_attrs = req.attributes.get("attributes")
            if isinstance(raw_attrs, list):
                req_attrs = raw_attrs
            raw_u = req.attributes.get("unit")
            if isinstance(raw_u, str) and raw_u.strip():
                req_unit = raw_u.strip().casefold()

        scored_candidates = []
        for prod in products:
            cmp_res = compare_product_to_requirement(
                req_attrs,
                getattr(prod, "technical_attributes", None),
            )
            discrepancies = cmp_res.get("discrepancies") or []
            if discrepancies:
                continue

            confirmed = cmp_res.get("confirmed_characteristics") or []
            missing = cmp_res.get("missing_characteristics") or []
            prod_unit = (getattr(prod, "unit", None) or "").strip().casefold()
            unit_bonus = 1 if (req_unit and prod_unit and req_unit == prod_unit) else 0
            score = len(confirmed) * 10 + unit_bonus - len(missing)

            if len(confirmed) > 0 or unit_bonus > 0:
                scored_candidates.append((score, len(confirmed), prod, confirmed, missing))

        scored_candidates.sort(key=lambda item: (item[0], item[1], -item[2].id), reverse=True)
        top_candidates = scored_candidates[:limit_per_item]

        if top_candidates:
            best_score, _, best_prod, best_conf, best_miss = top_candidates[0]
            best_offer = cheapest_offer_by_product.get(best_prod.id)

            match.product_id = best_prod.id
            if best_offer is not None:
                match.offer_id = best_offer.id
                match.unit_price = best_offer.price
            match.match_status = "Потенциальный аналог"
            match.confirmed_characteristics = json.dumps(best_conf, ensure_ascii=False)
            match.missing_characteristics = json.dumps(best_miss, ensure_ascii=False)

        suggestions.append({
            "match_id": match.id,
            "tender_requirement_id": match.tender_requirement_id,
            "assigned_status": "Потенциальный аналог" if top_candidates else match.match_status,
            "candidates": [
                {
                    "product_id": cand_prod.id,
                    "name": cand_prod.name,
                    "article_number": cand_prod.article_number,
                    "match_type": "Потенциальный аналог",
                    "score": cand_score,
                    "confirmed_characteristics": cand_conf,
                    "missing_characteristics": cand_miss,
                    "offer_id": cheapest_offer_by_product[cand_prod.id].id if cand_prod.id in cheapest_offer_by_product else None,
                }
                for cand_score, _, cand_prod, cand_conf, cand_miss in top_candidates
            ],
        })

    db.commit()

    return {
        "analysis_id": analysis_id,
        "processed_matches_count": len(target_matches),
        "analog_assigned_count": sum(1 for s in suggestions if s["candidates"]),
        "suggestions": suggestions,
    }


@app.post("/commercial/imports/{import_id}/auto-match")
def auto_match_import_rows(
    import_id: int,
    db: Session = Depends(get_db),
):
    """Автоматически привязывает строки импорта с однозначным совпадением артикула."""

    import_record = db.get(PriceListImportDB, import_id)
    if import_record is None:
        raise HTTPException(
            status_code=404,
            detail="Импорт не найден",
        )

    def _norm_art(val: str | None) -> str:
        if not val:
            return ""
        return re.sub(r"[\s\-_/\\.]+", "", str(val).strip().casefold())

    mappings = (
        db.query(SupplierProductMappingDB)
        .filter(SupplierProductMappingDB.supplier_id == import_record.supplier_id)
        .all()
    )
    mapping_by_art: dict[str, set[int]] = {}
    for m in mappings:
        key = m.normalized_supplier_article_number or _norm_art(m.supplier_article_number)
        if key and m.product_id is not None:
            mapping_by_art.setdefault(key, set()).add(m.product_id)

    products_by_art: dict[str, list[int]] = {}
    for prod_id, prod_art in db.query(ProductDB.id, ProductDB.article_number).filter(
        ProductDB.article_number.isnot(None)
    ).all():
        key = _norm_art(prod_art)
        if key:
            products_by_art.setdefault(key, []).append(prod_id)

    unmatched_rows = (
        db.query(PriceListImportRowDB)
        .filter(
            PriceListImportRowDB.import_id == import_id,
            PriceListImportRowDB.status == "Требует сопоставления",
        )
        .order_by(PriceListImportRowDB.source_row.asc())
        .all()
    )

    matched_items = []
    skipped_items = []

    for row in unmatched_rows:
        if row.price is None:
            skipped_items.append({"row_id": row.id, "source_row": row.source_row, "reason": "missing_price"})
            continue

        norm_art = _norm_art(row.source_article_number)
        if not norm_art:
            skipped_items.append({"row_id": row.id, "source_row": row.source_row, "reason": "missing_article"})
            continue

        mapped_ids = mapping_by_art.get(norm_art, set())
        target_product_id = None
        match_source = None
        if len(mapped_ids) == 1:
            target_product_id = next(iter(mapped_ids))
            match_source = "supplier_mapping"
        elif len(mapped_ids) > 1:
            skipped_items.append({"row_id": row.id, "source_row": row.source_row, "reason": "ambiguous_mapping"})
            continue

        if target_product_id is None:
            candidates = products_by_art.get(norm_art, [])
            if len(candidates) == 1:
                target_product_id = candidates[0]
                match_source = "catalog_article"
            elif len(candidates) > 1:
                skipped_items.append({"row_id": row.id, "source_row": row.source_row, "reason": "ambiguous_article"})
                continue
            else:
                skipped_items.append({"row_id": row.id, "source_row": row.source_row, "reason": "not_found"})
                continue

        result = match_import_row(
            db,
            import_id=import_id,
            row_id=row.id,
            product_id=target_product_id,
        )
        matched_items.append({
            "row_id": row.id,
            "source_row": row.source_row,
            "product_id": target_product_id,
            "match_source": match_source,
            "result": result,
        })

    return {
        "import_id": import_id,
        "processed_count": len(unmatched_rows),
        "matched_count": len(matched_items),
        "skipped_count": len(skipped_items),
        "matched": matched_items,
        "skipped": skipped_items,
    }


@app.post("/commercial/imports/{import_id}/rows/{row_id}/match")
def manually_match_import_row(
    import_id: int,
    row_id: int,
    payload: dict,
    db: Session = Depends(get_db),
):
    """Связывает строку импорта с существующим товаром каталога."""

    product_id = payload.get("product_id")

    if (
        not isinstance(product_id, int)
        or isinstance(product_id, bool)
    ):
        raise HTTPException(
            status_code=422,
            detail="product_id должен быть целым числом",
        )

    import_record = db.get(PriceListImportDB, import_id)

    if import_record is None:
        raise HTTPException(
            status_code=404,
            detail="Импорт не найден",
        )

    import_row = (
        db.query(PriceListImportRowDB)
        .filter_by(
            id=row_id,
            import_id=import_id,
        )
        .first()
    )

    if import_row is None:
        raise HTTPException(
            status_code=404,
            detail="Строка не найдена в указанном импорте",
        )

    if import_row.status != "Требует сопоставления":
        raise HTTPException(
            status_code=409,
            detail="Строка уже обработана или не требует сопоставления",
        )

    if db.get(ProductDB, product_id) is None:
        raise HTTPException(
            status_code=404,
            detail="Товар каталога не найден",
        )

    if import_row.price is None:
        raise HTTPException(
            status_code=400,
            detail="Нельзя создать предложение: в строке отсутствует цена",
        )

    try:
        result = match_import_row(
            db,
            import_id=import_id,
            row_id=row_id,
            product_id=product_id,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        )

    return {
        "message": "Строка успешно сопоставлена",
        "result": result,
    }

@app.get("/commercial/suppliers/{supplier_id}/product-mappings")
def list_supplier_product_mappings(
    supplier_id: int,
    db: Session = Depends(get_db),
):
    """Возвращает постоянные сопоставления артикулов поставщика с каталогом."""

    supplier = db.get(SupplierDB, supplier_id)
    if supplier is None:
        raise HTTPException(status_code=404, detail="Поставщик не найден")

    rows = (
        db.query(SupplierProductMappingDB, ProductDB)
        .join(ProductDB, ProductDB.id == SupplierProductMappingDB.product_id)
        .filter(SupplierProductMappingDB.supplier_id == supplier_id)
        .order_by(SupplierProductMappingDB.id.asc())
        .all()
    )

    return [
        {
            "id": mapping.id,
            "supplier_id": mapping.supplier_id,
            "supplier_name": supplier.name,
            "supplier_article_number": mapping.supplier_article_number,
            "normalized_supplier_article_number": (
                mapping.normalized_supplier_article_number
            ),
            "supplier_product_name": mapping.supplier_product_name,
            "product_id": product.id,
            "product_name": product.name,
            "product_article_number": product.article_number,
            "product_unit": product.unit,
            "created_at": mapping.created_at,
            "updated_at": mapping.updated_at,
        }
        for mapping, product in rows
    ]


@app.put("/commercial/suppliers/{supplier_id}/product-mappings/{mapping_id}")
def reassign_supplier_product_mapping(
    supplier_id: int,
    mapping_id: int,
    payload: dict,
    db: Session = Depends(get_db),
):
    """Явно переназначает артикул поставщика на товар каталога."""

    if payload.get("confirm_reassignment") is not True:
        raise HTTPException(
            status_code=422,
            detail="Для переназначения требуется confirm_reassignment=true",
        )

    product_id = payload.get("product_id")
    if not isinstance(product_id, int) or isinstance(product_id, bool):
        raise HTTPException(
            status_code=422,
            detail="product_id должен быть целым числом",
        )

    supplier = (
        db.query(SupplierDB)
        .filter_by(id=supplier_id)
        .with_for_update()
        .first()
    )
    if supplier is None:
        raise HTTPException(
            status_code=404,
            detail="Поставщик не найден",
        )

    mapping = (
        db.query(SupplierProductMappingDB)
        .filter_by(id=mapping_id, supplier_id=supplier_id)
        .with_for_update()
        .first()
    )
    if mapping is None:
        raise HTTPException(
            status_code=404,
            detail="Связь артикула поставщика не найдена",
        )

    product = db.get(ProductDB, product_id)
    if product is None:
        raise HTTPException(
            status_code=404,
            detail="Товар каталога не найден",
        )

    try:
        mapping.product_id = product.id
        mapping.updated_at = datetime.now()
        db.commit()
        db.refresh(mapping)
    except Exception:
        db.rollback()
        raise

    return {
        "supplier_id": mapping.supplier_id,
        "mapping_id": mapping.id,
        "product_id": mapping.product_id,
        "updated_at": mapping.updated_at,
    }


@app.post("/tenders/discovery/eis-44fz")
def discover_eis_tenders(
    query: str | None = None,
    page: int = 1,
    db: Session = Depends(get_db),
):
    from fastapi import HTTPException
    import httpx

    from app.tenders.eis_44fz import EIS44FZClient, import_results
    from app.tenders.eis_documents import collect_documents_for_discovered_tenders

    if page < 1:
        raise HTTPException(status_code=422, detail="page must be greater than or equal to 1")

    normalized_query = query.strip() if isinstance(query, str) else None
    if normalized_query == "":
        normalized_query = None

    try:
        items = EIS44FZClient().search(query=normalized_query, page=page)
        saved = import_results(db, _berezka_items_to_import_payloads(items))
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"ЕИС недоступна или вернула ошибку HTTP: {type(exc).__name__}",
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    created = sum(1 for _, status in saved if status == "created")
    updated = sum(1 for _, status in saved if status == "updated")
    document_metrics = collect_documents_for_discovered_tenders(db, items, saved)

    return {
        "source": "ЕИС, 44-ФЗ",
        "found": len(items),
        "created": created,
        "updated": updated,
        **document_metrics,
        "tender_ids": [tender.tender_id for tender, _ in saved],
    }

@app.post("/tenders")
def create_tender(
    tender: Tender,
    db: Session = Depends(get_db),
):
    existing = db.query(TenderDB).filter(
        TenderDB.tender_id == tender.tender_id
    ).first()

    if existing:
        raise HTTPException(
            status_code=409,
            detail="Tender already exists",
        )

    new_tender = TenderDB(**tender.model_dump())

    db.add(new_tender)
    db.commit()
    db.refresh(new_tender)

    return {
        "message": "Tender successfully saved",
        "database_id": new_tender.id,
        "tender": tender,
    }


@app.get("/tenders/{tender_ref}/summary")
def get_tender_summary(
    tender_ref: str,
    db: Session = Depends(get_db),
):
    """Возвращает агрегированную сводку по тендеру для Telegram и n8n."""
    from decimal import Decimal, ROUND_HALF_UP

    def _q2(val):
        if val is None:
            return None
        d = val if isinstance(val, Decimal) else Decimal(str(val))
        return float(d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

    tender = db.query(TenderDB).filter(TenderDB.tender_id == tender_ref).first()
    if tender is None and tender_ref.isdigit():
        tender = db.query(TenderDB).filter(TenderDB.id == int(tender_ref)).first()

    if tender is None:
        raise HTTPException(status_code=404, detail="Тендер не найден")

    documents = (
        db.query(TenderDocumentDB)
        .filter(TenderDocumentDB.tender_id == tender.id)
        .order_by(TenderDocumentDB.id.desc())
        .all()
    )
    doc_ids = [doc.id for doc in documents]

    analysis_cols = set(TenderAnalysisDB.__table__.columns.keys())
    latest_tender_analysis = None
    analysis_query = db.query(TenderAnalysisDB)
    if "document_id" in analysis_cols and doc_ids:
        latest_tender_analysis = (
            analysis_query.filter(TenderAnalysisDB.document_id.in_(doc_ids))
            .order_by(TenderAnalysisDB.id.desc())
            .first()
        )
    elif "tender_id" in analysis_cols and tender.tender_id:
        latest_tender_analysis = (
            analysis_query.filter(TenderAnalysisDB.tender_id == tender.tender_id)
            .order_by(TenderAnalysisDB.id.desc())
            .first()
        )

    latest_comm_analysis = (
        db.query(CommercialAnalysisDB)
        .filter(CommercialAnalysisDB.tender_id == tender.tender_id)
        .order_by(CommercialAnalysisDB.id.desc())
        .first()
    )

    matches_summary = {
        "total": 0,
        "by_status": {},
    }
    latest_proposal_data = None

    if latest_comm_analysis is not None:
        matches = (
            db.query(CommercialMatchDB)
            .filter(CommercialMatchDB.analysis_id == latest_comm_analysis.id)
            .all()
        )
        by_status: dict[str, int] = {}
        for m in matches:
            st = getattr(m, "match_status", None) or "Не указан"
            by_status[st] = by_status.get(st, 0) + 1
        matches_summary = {
            "total": len(matches),
            "by_status": by_status,
        }

        proposal = (
            db.query(CommercialProposalDB)
            .filter(CommercialProposalDB.commercial_analysis_id == latest_comm_analysis.id)
            .order_by(CommercialProposalDB.version.desc())
            .first()
        )
        if proposal is not None:
            latest_proposal_data = {
                "id": proposal.id,
                "version": proposal.version,
                "status": proposal.status,
                "currency": proposal.currency,
                "total_amount": _q2(proposal.total_amount),
                "known_total_amount": _q2(proposal.known_total_amount),
                "issues": proposal.issues or [],
                "generated_at": proposal.generated_at,
                "export_urls": {
                    "docx": f"/commercial/proposals/{proposal.id}/document",
                    "xlsx": f"/commercial/proposals/{proposal.id}/spreadsheet",
                },
            }

    tender_analysis_payload = None
    if latest_tender_analysis is not None:
        res_json = getattr(latest_tender_analysis, "result_json", None)
        summary_text = None
        if isinstance(res_json, dict):
            summary_text = res_json.get("summary") or res_json.get("executive_summary")
        tender_analysis_payload = {
            "id": latest_tender_analysis.id,
            "document_id": getattr(latest_tender_analysis, "document_id", None),
            "analysis_type": getattr(latest_tender_analysis, "analysis_type", None),
            "status": getattr(latest_tender_analysis, "status", None),
            "semantic_validation_status": getattr(latest_tender_analysis, "semantic_validation_status", None),
            "summary": summary_text,
            "error": getattr(latest_tender_analysis, "error", None),
        }

    return {
        "tender": {
            "id": tender.id,
            "tender_id": tender.tender_id,
            "title": tender.title,
            "customer": tender.customer,
            "price": _q2(tender.price),
            "region": tender.region,
            "law": tender.law,
            "status": tender.status,
            "application_start": tender.application_start,
            "application_end": tender.application_end,
            "price_procedure_date": tender.price_procedure_date,
            "results_date": tender.results_date,
        },
        "documents": [
            {
                "id": doc.id,
                "document_uuid": doc.document_uuid,
                "original_name": getattr(doc, "original_name", None),
                "processing_status": getattr(doc, "processing_status", None),
                "extraction_error": getattr(doc, "extraction_error", None),
                "detected_extension": getattr(doc, "detected_extension", None),
                "size_bytes": getattr(doc, "size_bytes", None),
            }
            for doc in documents
        ],
        "tender_analysis": tender_analysis_payload,
        "commercial_analysis": (
            {
                "id": latest_comm_analysis.id,
                "status": latest_comm_analysis.status,
                "total_purchase_cost": _q2(latest_comm_analysis.total_purchase_cost),
                "additional_costs": _q2(latest_comm_analysis.additional_costs),
                "contract_revenue": _q2(latest_comm_analysis.contract_revenue),
                "gross_profit": _q2(latest_comm_analysis.gross_profit),
                "matches": matches_summary,
            }
            if latest_comm_analysis is not None
            else None
        ),
        "latest_proposal": latest_proposal_data,
    }
@app.get("/tenders")
def get_tenders(db: Session = Depends(get_db)):
    tenders = (
        db.query(TenderDB)
        .order_by(TenderDB.id.desc())
        .all()
    )

    return [
        {
            "id": tender.id,
            "tender_id": tender.tender_id,
            "title": tender.title,
            "customer": tender.customer,
            "customer_phone": tender.customer_phone,
            "customer_email": tender.customer_email,
            "customer_address": tender.customer_address,
            "delivery_address": tender.delivery_address,
            "price": tender.price,
            "region": tender.region,
            "law": tender.law,
            "status": tender.status,
            "application_start": tender.application_start,
            "application_end": tender.application_end,
            "price_procedure_date": tender.price_procedure_date,
            "results_date": tender.results_date,
        }
        for tender in tenders
    ]


@app.patch("/tenders/{tender_id}")
def update_tender(
    tender_id: str,
    updates: dict,
    db: Session = Depends(get_db),
):
    existing = db.query(TenderDB).filter(
        TenderDB.tender_id == tender_id
    ).first()

    if not existing:
        raise HTTPException(
            status_code=404,
            detail="Tender not found",
        )

    allowed_fields = (
        set(Tender.model_fields.keys()) - {"tender_id"}
    )

    unknown_fields = set(updates.keys()) - allowed_fields

    if unknown_fields:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown fields: {', '.join(sorted(unknown_fields))}",
        )

    current_data = {
        field: getattr(existing, field)
        for field in Tender.model_fields.keys()
    }

    current_data.update(updates)

    try:
        validated = Tender.model_validate(current_data)
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        )

    for field, value in validated.model_dump().items():
        if field != "tender_id":
            setattr(existing, field, value)

    db.commit()
    db.refresh(existing)

    return {
        "message": "Tender successfully updated",
        "tender_id": existing.tender_id,
        "updated_fields": sorted(updates.keys()),
    }


@app.post("/analysis/technical")
async def analyze_technical(payload: dict):
    document_text = payload.get("document_text")

    if not isinstance(document_text, str) or not document_text.strip():
        raise HTTPException(
            status_code=400,
            detail="Document text is required",
        )

    try:
        result = await analyze_technical_requirements(document_text)

        return {
            "message": "Technical analysis completed",
            "analysis": result,
        }

    except Exception:
        raise HTTPException(
            status_code=500,
            detail="Ошибка технического анализа",
        )


@app.post("/analysis/legal")
async def analyze_legal(payload: dict):
    document_text = payload.get("document_text")

    if not isinstance(document_text, str) or not document_text.strip():
        raise HTTPException(
            status_code=400,
            detail="Document text is required",
        )

    try:
        result = await analyze_legal_requirements(document_text)

        return {
            "message": "Legal analysis completed",
            "analysis": result,
        }

    except Exception:
        raise HTTPException(
            status_code=500,
            detail="Ошибка юридического анализа",
        )


@app.post("/analysis/full")
async def analyze_full(payload: dict):
    document_text = payload.get("document_text")

    if not isinstance(document_text, str) or not document_text.strip():
        raise HTTPException(
            status_code=400,
            detail="Document text is required",
        )

    if not os.getenv("GEMINI_API_KEY"):
        raise HTTPException(
            status_code=503,
            detail="Не задан GEMINI_API_KEY для выполнения полного анализа закупки",
        )

    try:
        result = await analyze_full_tender(document_text)
        return {
            "message": "Full tender analysis completed",
            "analysis": result,
        }
    except RuntimeError as exc:
        raise HTTPException(
            status_code=503,
            detail=str(exc) or "Ошибка конфигурации AI анализа",
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Ошибка полного анализа закупки: {exc}",
        ) from exc




def _matcher_json_value(value):
    """Преобразует сохранённое JSON-поле в Python-объект."""

    if value is None:
        return None
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return value


def _matcher_run_payload(run):
    return {
        "id": run.id,
        "commercial_analysis_id": run.commercial_analysis_id,
        "tender_analysis_id": run.tender_analysis_id,
        "status": run.status,
        "algorithm_version": run.algorithm_version,
        "started_at": run.started_at,
        "completed_at": run.completed_at,
        "error": run.error,
        "statistics": run.statistics,
        "created_at": run.created_at,
    }


def _matcher_result_payload(db, match, preloaded_product=None, preloaded_requirement=None):
    product = preloaded_product if preloaded_product is not None else (db.get(ProductDB, match.product_id) if match.product_id else None)
    requirement = (
        preloaded_requirement
        if preloaded_requirement is not None
        else (
            db.get(TenderRequirementDB, match.tender_requirement_id)
            if match.tender_requirement_id
            else None
        )
    )

    return {
        "id": match.id,
        "match_run_id": match.match_run_id,
        "match_status": match.match_status,
        "match_score": (
            float(match.match_score)
            if match.match_score is not None
            else None
        ),
        "product": (
            {
                "id": product.id,
                "name": product.name,
                "article_number": product.article_number,
                "manufacturer_id": product.manufacturer_id,
                "description": product.description,
                "technical_characteristics": product.technical_characteristics,
                "technical_attributes": product.technical_attributes,
                "unit": product.unit,
                "category": product.category,
            }
            if product is not None
            else None
        ),
        "offer_id": match.offer_id,
        "tender_requirement": match.tender_requirement,
        "requirement": (
            {
                "id": requirement.id,
                "requirement_type": requirement.requirement_type,
                "requirement_text": requirement.requirement_text,
                "attributes": requirement.attributes,
                "evidence_quote": requirement.evidence_quote,
                "extraction_status": requirement.extraction_status,
            }
            if requirement is not None
            else None
        ),
        "confirmed_characteristics": _matcher_json_value(
            match.confirmed_characteristics
        ),
        "missing_characteristics": _matcher_json_value(
            match.missing_characteristics
        ),
        "discrepancies": _matcher_json_value(match.discrepancies),
        "evidence_status": match.evidence_status,
        "evidence_references": _matcher_json_value(
            match.evidence_references
        ),
        "estimated_quantity": (
            float(match.estimated_quantity)
            if match.estimated_quantity is not None
            else None
        ),
        "estimated_unit_price": (
            float(match.estimated_unit_price)
            if match.estimated_unit_price is not None
            else None
        ),
        "estimated_total_price": (
            float(match.estimated_total_price)
            if match.estimated_total_price is not None
            else None
        ),
        "currency": match.currency,
        "notes": match.notes,
        "recommendation": match.recommendation,
        "created_at": match.created_at,
    }


def _run_commercial_matcher_api(
    analysis_id: int,
    payload: dict,
    db: Session = Depends(get_db),
):
    """Запускает сопоставление товаров с требованиями тендера."""

    if not isinstance(payload, dict):
        raise HTTPException(
            status_code=422,
            detail="Тело запроса должно быть JSON-объектом",
        )

    if set(payload) != {"tender_analysis_id"}:
        raise HTTPException(
            status_code=422,
            detail="Ожидается только поле tender_analysis_id",
        )

    tender_analysis_id = payload.get("tender_analysis_id")
    if (
        isinstance(tender_analysis_id, bool)
        or not isinstance(tender_analysis_id, int)
        or tender_analysis_id <= 0
    ):
        raise HTTPException(
            status_code=422,
            detail="tender_analysis_id должен быть положительным целым числом",
        )

    try:
        run = run_commercial_matcher(
            db=db,
            analysis_id=analysis_id,
            tender_analysis_id=tender_analysis_id,
        )
    except ValueError as exc:
        message = str(exc)
        status_code = (
            404
            if message in {
                "Коммерческий анализ не найден",
                "Анализ требований тендера не найден",
            }
            else 400
        )
        raise HTTPException(status_code=status_code, detail=message)

    return _matcher_run_payload(run)


@app.post("/commercial/analyses/{analysis_id}/calculate")
def calculate_commercial_analysis_endpoint(
    analysis_id: int,
    payload: dict,
    db: Session = Depends(get_db),
):
    """Рассчитывает экономику анализа по выбранным предложениям."""

    if not isinstance(payload, dict) or set(payload) != {
        "contract_revenue",
        "additional_costs",
    }:
        raise HTTPException(
            status_code=422,
            detail="Ожидаются поля contract_revenue и additional_costs",
        )

    analysis = db.get(CommercialAnalysisDB, analysis_id)
    if analysis is None:
        raise HTTPException(
            status_code=404,
            detail="Коммерческий анализ не найден",
        )

    matches = (
        db.query(CommercialMatchDB)
        .filter(CommercialMatchDB.analysis_id == analysis_id)
        .order_by(CommercialMatchDB.id)
        .all()
    )

    calc_now = datetime.now()
    product_ids = {m.product_id for m in matches if m.product_id}
    offer_ids = {m.offer_id for m in matches if m.offer_id}

    products_by_id = {}
    if product_ids:
        products_by_id = {
            p.id: p
            for p in db.query(ProductDB).filter(ProductDB.id.in_(product_ids)).all()
        }

    offers_by_id = {}
    if offer_ids:
        offers_by_id = {
            o.id: o
            for o in db.query(SupplierOfferDB).filter(SupplierOfferDB.id.in_(offer_ids)).all()
        }

    latest_verifications_by_offer = {}
    if offer_ids and "SupplierOfferVerificationDB" in globals():
        ver_rows = (
            db.query(SupplierOfferVerificationDB)
            .filter(SupplierOfferVerificationDB.offer_id.in_(offer_ids))
            .order_by(
                SupplierOfferVerificationDB.offer_id,
                SupplierOfferVerificationDB.verified_at.desc(),
                SupplierOfferVerificationDB.id.desc(),
            )
            .all()
        )
        for v_row in ver_rows:
            if v_row.offer_id not in latest_verifications_by_offer:
                latest_verifications_by_offer[v_row.offer_id] = v_row

    items = []
    for match in matches:
        product = products_by_id.get(match.product_id) if match.product_id else None
        offer = offers_by_id.get(match.offer_id) if match.offer_id else None

        match_currency = str(match.currency or "").strip().upper()
        offer_currency = (
            str(offer.currency or "").strip().upper()
            if offer is not None
            else ""
        )
        offer_product_ok = (
            offer is not None
            and (match.product_id is None or offer.product_id == match.product_id)
        )
        latest_ver = (
            latest_verifications_by_offer.get(offer.id)
            if offer is not None
            else None
        )
        verification_history_ok = (
            latest_ver is None
            or getattr(latest_ver, "verification_status", None) == "Подтверждено"
        )
        has_valid_numbers = (
            match.estimated_quantity is not None
            and match.estimated_unit_price is not None
            and match.estimated_total_price is not None
        )
        price_verified = bool(
            offer is not None
            and offer_product_ok
            and offer.verification_status == "Подтверждено"
            and verification_history_ok
            and (offer.valid_until is None or offer.valid_until >= calc_now)
            and offer_currency == "RUB"
            and match_currency == "RUB"
            and has_valid_numbers
        )

        items.append({
            "name": (
                product.name
                if product is not None
                else match.tender_requirement or f"Сопоставление {match.id}"
            ),
            "quantity": match.estimated_quantity,
            "unit_price": match.estimated_unit_price,
            "line_total": match.estimated_total_price,
            "price_verified": price_verified,
        })

    try:
        result = calculate_commercial_result(
            contract_revenue=payload["contract_revenue"],
            items=items,
            additional_costs=payload["additional_costs"],
        )
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    analysis.contract_revenue = result["contract_revenue"]
    analysis.additional_costs = result["additional_costs"]
    analysis.total_purchase_cost = result["total_purchase_cost"]
    analysis.gross_profit = result["gross_profit"]
    analysis.gross_margin_percent = result["gross_margin_percent"]
    analysis.data_completeness = result["data_completeness"]
    analysis.status = (
        "Завершён"
        if result["calculation_status"] == "complete"
        else "Не завершён"
    )
    analysis.completed_at = (
        datetime.now()
        if result["calculation_status"] == "complete"
        else None
    )
    analysis.currency = "RUB"

    db.commit()
    db.refresh(analysis)

    return {
        "analysis_id": analysis.id,
        **result,
        "status": analysis.status,
        "completed_at": analysis.completed_at,
    }


@app.post("/commercial/analyses/{analysis_id}/matches/run")
def run_commercial_matcher_endpoint(
    analysis_id: int,
    payload: dict,
    db: Session = Depends(get_db),
):
    return _run_commercial_matcher_api(analysis_id, payload, db)


@app.post("/documents/{document_id}/full-analysis")
async def run_full_document_analysis(
    document_id: int,
    payload: dict,
    db: Session = Depends(get_db),
):
    """Выполняет технический анализ документа и коммерческий подбор."""

    if not isinstance(payload, dict) or set(payload) != {"commercial_analysis_id"}:
        raise HTTPException(
            status_code=422,
            detail="Ожидается только поле commercial_analysis_id",
        )

    commercial_analysis_id = payload.get("commercial_analysis_id")

    if (
        isinstance(commercial_analysis_id, bool)
        or not isinstance(commercial_analysis_id, int)
        or commercial_analysis_id <= 0
    ):
        raise HTTPException(
            status_code=422,
            detail="commercial_analysis_id должен быть положительным целым числом",
        )

    if not is_gemini_enabled():
        raise HTTPException(
            status_code=503,
            detail="Gemini отключён. Установите GEMINI_ENABLED=true.",
        )

    document = db.get(TenderDocumentDB, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="Документ не найден")

    commercial_analysis = db.get(
        CommercialAnalysisDB,
        commercial_analysis_id,
    )
    if commercial_analysis is None:
        raise HTTPException(
            status_code=404,
            detail="Коммерческий анализ не найден",
        )

    tender = db.query(TenderDB).filter(
        TenderDB.tender_id == commercial_analysis.tender_id
    ).first()

    if tender is None or document.tender_id != tender.id:
        raise HTTPException(
            status_code=400,
            detail="Документ относится к другому тендеру",
        )

    try:
        technical_result = await analyze_and_save_document_requirements(
            db=db,
            document_id=document_id,
        )
    except ValueError as exc:
        message = str(exc)
        status_code = (
            404 if message == "Документ не найден"
            else 400 if message in {
                "У документа нет текстовых фрагментов",
                "Текст документа пуст",
            }
            else 422
        )
        raise HTTPException(status_code=status_code, detail=message)
    except Exception:
        raise HTTPException(
            status_code=502,
            detail="Ошибка технического анализа документа",
        )

    technical_analysis_id = technical_result.get("analysis_id")

    if (
        technical_result.get("status") != "Завершён"
        or isinstance(technical_analysis_id, bool)
        or not isinstance(technical_analysis_id, int)
        or technical_analysis_id <= 0
    ):
        raise HTTPException(
            status_code=502,
            detail="Технический анализ не вернул завершённый результат",
        )

    matcher_result = _run_commercial_matcher_api(
        analysis_id=commercial_analysis_id,
        payload={"tender_analysis_id": technical_analysis_id},
        db=db,
    )

    return {
        "document_analysis": technical_result,
        "commercial_match_run": matcher_result,
    }


@app.post("/documents/{document_id}/auto-quote")
async def run_document_auto_quote(
    document_id: int,
    payload: dict,
    db: Session = Depends(get_db),
):
    """Сквозной пайплайн: тех. анализ -> подбор -> расчёт экономики -> авто-КП."""

    if not isinstance(payload, dict):
        raise HTTPException(
            status_code=422,
            detail="Тело запроса должно быть JSON-объектом",
        )

    allowed_fields = {
        "commercial_analysis_id",
        "contract_revenue",
        "additional_costs",
    }
    if set(payload) - allowed_fields or "commercial_analysis_id" not in payload:
        raise HTTPException(
            status_code=422,
            detail="Ожидается commercial_analysis_id и опционально contract_revenue, additional_costs",
        )

    commercial_analysis_id = payload["commercial_analysis_id"]
    full_result = await run_full_document_analysis(
        document_id=document_id,
        payload={"commercial_analysis_id": commercial_analysis_id},
        db=db,
    )

    calculation_result = None
    if payload.get("contract_revenue") is not None:
        calculation_result = calculate_commercial_analysis_endpoint(
            analysis_id=commercial_analysis_id,
            payload={
                "contract_revenue": payload["contract_revenue"],
                "additional_costs": payload.get("additional_costs", 0),
            },
            db=db,
        )

    tender_analysis_id = full_result["document_analysis"]["analysis_id"]
    proposal_result = None
    proposal_skipped_reason = None
    try:
        proposal_result = create_commercial_proposal_endpoint(
            analysis_id=commercial_analysis_id,
            payload={
                "tender_analysis_id": tender_analysis_id,
                "selection_mode": "automatic",
            },
            db=db,
        )
    except HTTPException as exc:
        if exc.status_code in {400, 409, 422}:
            proposal_skipped_reason = exc.detail
        else:
            raise

    skip_reasons = []
    skipped_items = []
    if proposal_skipped_reason is not None:
        skip_reasons.append(str(proposal_skipped_reason))

    if isinstance(proposal_result, dict):
        for field in ("skipped_items", "excluded_items", "unmatched_items", "items"):
            entries = proposal_result.get(field)
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                reason = (
                    entry.get("skip_reason")
                    or entry.get("reason")
                    or entry.get("status_reason")
                    or entry.get("price_status")
                )
                status = entry.get("status")
                if reason and status not in (None, "OK", "INCLUDED", "READY"):
                    skip_reasons.append(str(reason))
                    skipped_items.append({
                        "requirement_id": entry.get("requirement_id"),
                        "product_id": entry.get("product_id"),
                        "status": status,
                        "reason": str(reason),
                    })

    reason_counts = {}
    for reason in skip_reasons:
        reason_counts[reason] = reason_counts.get(reason, 0) + 1

    proposal_skip_summary = {
        "has_skips": bool(skip_reasons),
        "total_skipped": len(skip_reasons),
        "reason_counts": reason_counts,
        "skipped_items": skipped_items,
    }

    skip_reasons = []
    skipped_items = []
    if proposal_skipped_reason is not None:
        skip_reasons.append(str(proposal_skipped_reason))

    if isinstance(proposal_result, dict):
        for field in ("skipped_items", "excluded_items", "unmatched_items", "items"):
            entries = proposal_result.get(field)
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                reason = (
                    entry.get("skip_reason")
                    or entry.get("reason")
                    or entry.get("status_reason")
                    or entry.get("price_status")
                )
                status = entry.get("status")
                if reason and status not in (None, "OK", "INCLUDED", "READY"):
                    skip_reasons.append(str(reason))
                    skipped_items.append({
                        "requirement_id": entry.get("requirement_id"),
                        "product_id": entry.get("product_id"),
                        "status": status,
                        "reason": str(reason),
                    })

    reason_counts = {}
    for reason in skip_reasons:
        reason_counts[reason] = reason_counts.get(reason, 0) + 1

    proposal_skip_summary = {
        "has_skips": bool(skip_reasons),
        "total_skipped": len(skip_reasons),
        "reason_counts": reason_counts,
        "skipped_items": skipped_items,
    }

    expiring_items = []
    for _src in (full_result, proposal_result):
        if not isinstance(_src, dict):
            continue
        for _key, _rows in _src.items():
            if not isinstance(_rows, list):
                continue
            for _entry in _rows:
                if not isinstance(_entry, dict):
                    continue
                if _entry.get('is_expiring_soon'):
                    expiring_items.append({
                        'source_key': _key,
                        'requirement_id': _entry.get('requirement_id'),
                        'product_id': _entry.get('product_id'),
                        'offer_id': _entry.get('offer_id') or _entry.get('id'),
                        'supplier_id': _entry.get('supplier_id'),
                        'valid_until': _entry.get('valid_until'),
                    })
    expiring_offers_summary = {
        'has_expiring_soon': bool(expiring_items),
        'total_expiring_soon': len(expiring_items),
        'items': expiring_items,
    }
    return {
        "document_analysis": full_result["document_analysis"],
        "commercial_match_run": full_result["commercial_match_run"],
        "commercial_calculation": calculation_result,
        "proposal": proposal_result,
        "proposal_skipped_reason": proposal_skipped_reason,
        "proposal_skip_summary": proposal_skip_summary,
        "expiring_offers_summary": expiring_offers_summary,
    }


@app.get("/commercial/analyses/{analysis_id}/match-runs")
def get_commercial_match_runs(
    analysis_id: int,
    db: Session = Depends(get_db),
):
    """Возвращает историю запусков сопоставления, новые первыми."""

    if db.get(CommercialAnalysisDB, analysis_id) is None:
        raise HTTPException(
            status_code=404,
            detail="Коммерческий анализ не найден",
        )

    runs = (
        db.query(CommercialMatchRunDB)
        .filter(
            CommercialMatchRunDB.commercial_analysis_id == analysis_id
        )
        .order_by(
            CommercialMatchRunDB.created_at.desc(),
            CommercialMatchRunDB.id.desc(),
        )
        .all()
    )
    return [_matcher_run_payload(run) for run in runs]


@app.get("/commercial/analyses/{analysis_id}/matches")
def get_commercial_analysis_matches(
    analysis_id: int,
    run_id: int | None = None,
    db: Session = Depends(get_db),
):
    """Возвращает полные совпадения и потенциальные аналоги отдельно."""

    if db.get(CommercialAnalysisDB, analysis_id) is None:
        raise HTTPException(
            status_code=404,
            detail="Коммерческий анализ не найден",
        )

    if run_id is not None:
        run = db.get(CommercialMatchRunDB, run_id)
        if run is None or run.commercial_analysis_id != analysis_id:
            raise HTTPException(
                status_code=404,
                detail="Запуск сопоставления не найден для указанного анализа",
            )
    else:
        run = (
            db.query(CommercialMatchRunDB)
            .filter(
                CommercialMatchRunDB.commercial_analysis_id == analysis_id
            )
            .order_by(
                CommercialMatchRunDB.created_at.desc(),
                CommercialMatchRunDB.id.desc(),
            )
            .first()
        )

    if run is None:
        return {
            "analysis_id": analysis_id,
            "run_id": None,
            "full_matches": [],
            "potential_analogues": [],
        }

    matches = (
        db.query(CommercialMatchDB)
        .filter(
            CommercialMatchDB.analysis_id == analysis_id,
            CommercialMatchDB.match_run_id == run.id,
        )
        .order_by(CommercialMatchDB.id.asc())
        .all()
    )

    preloaded_products = {
        p.id: p
        for p in db.query(ProductDB).filter(
            ProductDB.id.in_({m.product_id for m in matches if m.product_id})
        ).all()
    } if matches else {}
    preloaded_requirements = {
        r.id: r
        for r in db.query(TenderRequirementDB).filter(
            TenderRequirementDB.id.in_({m.tender_requirement_id for m in matches if m.tender_requirement_id})
        ).all()
    } if matches else {}

    full_matches = []
    potential_analogues = []

    for match in matches:
        item = _matcher_result_payload(
            db,
            match,
            preloaded_product=preloaded_products.get(match.product_id),
            preloaded_requirement=preloaded_requirements.get(match.tender_requirement_id),
        )
        item["offers_comparison"] = _match_offers_comparison_payload(
            db,
            match,
            unavailable_as_status=True,
        )
        if match.match_status == "Полное соответствие":
            full_matches.append(item)
        elif match.match_status == "Потенциальный аналог":
            potential_analogues.append(item)

    return {
        "analysis_id": analysis_id,
        "run_id": run.id,
        "full_matches": full_matches,
        "potential_analogues": potential_analogues,
    }


def _match_offers_comparison_payload(
    db,
    match,
    unavailable_as_status=False,
):
    """Формирует единый результат сравнения предложений для сопоставления."""

    def unavailable(reason):
        if not unavailable_as_status:
            raise HTTPException(status_code=422, detail=reason)

        return {
            "status": "unavailable",
            "reason": reason,
            "ranked_offers": [],
            "unranked_offers": [],
            "expired_offers": [],
            "expired_unranked_offers": [],
        }

    if match.product_id is None:
        return unavailable("Для сопоставления не выбран товар каталога")

    if match.estimated_quantity is None:
        return unavailable(
            "Нельзя сравнить предложения: количество не определено достоверно"
        )

    try:
        comparison = compare_supplier_offers(
            db=db,
            product_id=match.product_id,
            required_quantity=match.estimated_quantity,
        )
    except ValueError as exc:
        return unavailable(str(exc))

    def serialize_item(item, include_totals=False):
        offer = item["offer"]
        supplier = item.get("supplier")
        result = {
            "id": offer.id,
            "supplier_id": offer.supplier_id,
            "import_id": offer.import_id,
            "product_id": offer.product_id,
            "price": offer.price,
            "currency": offer.currency,
            "unit": offer.unit,
            "available_quantity": offer.available_quantity,
            "availability_status": offer.availability_status,
            "delivery_time_days": offer.delivery_time_days,
            "delivery_time_day_type": getattr(offer, "delivery_time_day_type", None),
            "delivery_start_event": getattr(offer, "delivery_start_event", None),
            "payment_terms": offer.payment_terms,
            "delivery_cost": offer.delivery_cost,
            "received_at": offer.received_at,
            "valid_until": offer.valid_until,
            "source_type": offer.source_type,
            "source_reference": offer.source_reference,
            "verification_status": offer.verification_status,
            "notes": offer.notes,
            "supplier_name": supplier.name if supplier else None,
            "freshness_status": item.get("freshness_status"),
            "freshness_warning": item.get("freshness_warning"),
            "is_expiring_soon": bool(item.get("is_expiring_soon", False)),
        }

        if include_totals:
            for field in (
                "normalized_unit_price",
                "goods_total",
                "landed_total",
            ):
                result[field] = item.get(field)
        elif item.get("reason") is not None:
            result["reason"] = item["reason"]

        return result

    return {
        "status": "available",
        "reason": None,
        "ranked_offers": [
            serialize_item(item, include_totals=True)
            for item in comparison["ranked_offers"]
        ],
        "unranked_offers": [
            serialize_item(item)
            for item in comparison["unranked_offers"]
        ],
        "expired_offers": [
            serialize_item(item, include_totals=True)
            for item in comparison["expired_offers"]
        ],
        "expired_unranked_offers": [
            serialize_item(item)
            for item in comparison["expired_unranked_offers"]
        ],
    }


@app.post("/commercial/analyses/{analysis_id}/matches/auto-select-offers")
def auto_select_match_offers_endpoint(
    analysis_id: int,
    payload: dict = None,
    db: Session = Depends(get_db),
):
    """Автоматически выбирает лучшие предложения среди всех поставщиков по позициям анализа."""
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="Тело запроса должно быть JSON-объектом")

    allowed_fields = {"run_id", "require_verified", "overwrite_existing"}
    if set(payload) - allowed_fields:
        raise HTTPException(
            status_code=422,
            detail="Допускаются только поля run_id, require_verified, overwrite_existing",
        )

    run_id = payload.get("run_id")
    if run_id is not None and (isinstance(run_id, bool) or not isinstance(run_id, int) or run_id <= 0):
        raise HTTPException(status_code=422, detail="run_id должен быть положительным целым числом")

    require_verified = payload.get("require_verified", False)
    overwrite_existing = payload.get("overwrite_existing", True)
    if not isinstance(require_verified, bool) or not isinstance(overwrite_existing, bool):
        raise HTTPException(status_code=422, detail="require_verified и overwrite_existing должны быть bool")

    try:
        return auto_select_offers_for_analysis(
            db=db,
            analysis_id=analysis_id,
            run_id=run_id,
            require_verified=require_verified,
            overwrite_existing=overwrite_existing,
        )
    except ValueError as exc:
        msg = str(exc)
        code = 404 if "не найден" in msg else 400
        raise HTTPException(status_code=code, detail=msg)


@app.get("/commercial/analyses/{analysis_id}/matches/{match_id}/offers/compare")
def compare_match_supplier_offers(
    analysis_id: int,
    match_id: int,
    db: Session = Depends(get_db),
):
    """Сравнивает предложения по количеству из требования тендера."""

    if db.get(CommercialAnalysisDB, analysis_id) is None:
        raise HTTPException(status_code=404, detail="Коммерческий анализ не найден")

    match = db.get(CommercialMatchDB, match_id)
    if match is None or match.analysis_id != analysis_id:
        raise HTTPException(
            status_code=404,
            detail="Сопоставление не найдено для указанного анализа",
        )

    comparison = _match_offers_comparison_payload(db, match)

    return {
        "analysis_id": analysis_id,
        "match_id": match_id,
        "product_id": match.product_id,
        "estimated_quantity": match.estimated_quantity,
        **comparison,
    }




@app.put("/commercial/analyses/{analysis_id}/matches/{match_id}/offer")
def select_commercial_match_offer(
    analysis_id: int,
    match_id: int,
    payload: dict,
    db: Session = Depends(get_db),
):
    """Сохраняет выбранное актуальное предложение для сопоставления."""

    if not isinstance(payload, dict) or set(payload) != {"offer_id"}:
        raise HTTPException(
            status_code=422,
            detail="Ожидается только поле offer_id",
        )

    offer_id = payload.get("offer_id")
    if not isinstance(offer_id, int) or isinstance(offer_id, bool):
        raise HTTPException(
            status_code=422,
            detail="offer_id должен быть целым числом",
        )

    if db.get(CommercialAnalysisDB, analysis_id) is None:
        raise HTTPException(
            status_code=404,
            detail="Коммерческий анализ не найден",
        )

    match = db.get(CommercialMatchDB, match_id)
    if match is None or match.analysis_id != analysis_id:
        raise HTTPException(
            status_code=404,
            detail="Сопоставление не найдено для указанного анализа",
        )

    comparison = _match_offers_comparison_payload(db, match)
    selected = next(
        (
            item
            for item in comparison["ranked_offers"]
            if item["id"] == offer_id
        ),
        None,
    )

    if selected is None:
        raise HTTPException(
            status_code=422,
            detail=(
                "Предложение нельзя выбрать: оно отсутствует среди "
                "актуальных предложений, пригодных для расчёта"
            ),
        )

    match.offer_id = offer_id
    match.estimated_unit_price = selected["normalized_unit_price"]
    match.estimated_total_price = selected["landed_total"]
    match.currency = "RUB"

    db.commit()
    db.refresh(match)

    return {
        "analysis_id": analysis_id,
        "match_id": match.id,
        "offer_id": match.offer_id,
        "supplier_name": selected["supplier_name"],
        "estimated_quantity": match.estimated_quantity,
        "estimated_unit_price": match.estimated_unit_price,
        "estimated_total_price": match.estimated_total_price,
        "currency": match.currency,
        "verification_status": selected["verification_status"],
        "freshness_status": selected["freshness_status"],
        "freshness_warning": selected["freshness_warning"],
    }


def _commercial_proposal_payload(db: Session, proposal: CommercialProposalDB):
    """Возвращает версию предложения вместе с сохранёнными снимками позиций."""

    proposal_data = {
        column.name: getattr(proposal, column.name)
        for column in CommercialProposalDB.__table__.columns
    }
    items = (
        db.query(CommercialProposalItemDB)
        .filter(CommercialProposalItemDB.proposal_id == proposal.id)
        .order_by(
            CommercialProposalItemDB.position_number,
            CommercialProposalItemDB.id,
        )
        .all()
    )
    proposal_data["items"] = [
        {
            column.name: getattr(item, column.name)
            for column in CommercialProposalItemDB.__table__.columns
        }
        for item in items
    ]
    return proposal_data


@app.post("/commercial/analyses/{analysis_id}/proposals")
def create_commercial_proposal_endpoint(
    analysis_id: int,
    payload: dict,
    db: Session = Depends(get_db),
):
    """Создаёт неизменяемую версию предложения по явному выбору сопоставлений."""

    if not isinstance(payload, dict):
        raise HTTPException(
            status_code=422,
            detail="Тело запроса должно быть JSON-объектом",
        )

    if set(payload) - {"tender_analysis_id", "match_selections", "selection_mode"}:
        raise HTTPException(
            status_code=422,
            detail="Недопустимые поля запроса",
        )

    tender_analysis_id = payload.get("tender_analysis_id")
    if (
        isinstance(tender_analysis_id, bool)
        or not isinstance(tender_analysis_id, int)
        or tender_analysis_id <= 0
    ):
        raise HTTPException(
            status_code=422,
            detail="tender_analysis_id должен быть положительным целым числом",
        )

    selection_mode = payload.get("selection_mode", "manual")
    if selection_mode not in {"manual", "automatic"}:
        raise HTTPException(status_code=422, detail="selection_mode должен быть manual или automatic")

    raw_match_selections = payload.get("match_selections", {})
    if raw_match_selections is None:
        raw_match_selections = {}
    if not isinstance(raw_match_selections, dict):
        raise HTTPException(
            status_code=422,
            detail="match_selections должен быть JSON-объектом",
        )

    if selection_mode == "automatic" and raw_match_selections:
        raise HTTPException(status_code=422, detail="В автоматическом режиме match_selections должен быть пустым")

    match_selections: dict[str, int] = {}
    for requirement_id, match_id in raw_match_selections.items():
        valid_req_id = False
        normalized_req_id = ""
        if isinstance(requirement_id, str):
            trimmed = requirement_id.strip()
            if trimmed.isdigit() and int(trimmed) > 0:
                valid_req_id = True
                normalized_req_id = str(int(trimmed))
        elif not isinstance(requirement_id, bool) and isinstance(requirement_id, int) and requirement_id > 0:
            valid_req_id = True
            normalized_req_id = str(requirement_id)

        if (
            not valid_req_id
            or isinstance(match_id, bool)
            or not isinstance(match_id, int)
            or match_id <= 0
        ):
            raise HTTPException(
                status_code=422,
                detail=(
                    "match_selections должен содержать положительные ID "
                    "требований и целочисленные ID сопоставлений"
                ),
            )
        match_selections[normalized_req_id] = match_id

    try:
        proposal = create_commercial_proposal_version(
            db=db,
            commercial_analysis_id=analysis_id,
            tender_analysis_id=tender_analysis_id,
            match_selections=match_selections,
            selection_mode=selection_mode,
        )
    except ValueError as exc:
        message = str(exc)
        status_code = (
            404
            if message in {
                "Коммерческий анализ не найден",
                "Анализ требований тендера не найден",
            }
            or "не найдено" in message.lower()
            else 422
        )
        raise HTTPException(status_code=status_code, detail=message)

    _payload = _commercial_proposal_payload(db, proposal)
    _pid = _payload.get("id") if isinstance(_payload, dict) else getattr(proposal, "id", None)
    if isinstance(_payload, dict) and _pid is not None:
        _summary = build_proposal_benefit_summary(db=db, proposal_id=_pid, budget_limit=None)
        _payload["benefit_summary"] = _summary["benefit_summary"]
        _payload["budget_check"] = _summary["budget_check"]
    return _payload

@app.get("/commercial/analyses/{analysis_id}/proposals")
def list_commercial_proposals(
    analysis_id: int,
    db: Session = Depends(get_db),
):
    """Возвращает все неизменяемые версии КП коммерческого анализа."""

    analysis = db.get(CommercialAnalysisDB, analysis_id)
    if analysis is None:
        raise HTTPException(status_code=404, detail="Коммерческий анализ не найден")

    proposals = (
        db.query(CommercialProposalDB)
        .filter(CommercialProposalDB.commercial_analysis_id == analysis_id)
        .order_by(
            CommercialProposalDB.version.desc(),
            CommercialProposalDB.id.desc(),
        )
        .all()
    )
    return [_commercial_proposal_payload(db, proposal) for proposal in proposals]


@app.get("/commercial/proposals/{proposal_id}")
def get_commercial_proposal(
    proposal_id: int,
    budget_limit: float | None = None,
    db: Session = Depends(get_db),
):
    proposal = db.get(CommercialProposalDB, proposal_id)
    if proposal is None:
        raise HTTPException(status_code=404, detail="Commercial proposal not found")
    _payload = _commercial_proposal_payload(db, proposal)
    if isinstance(_payload, dict):
        _summary = build_proposal_benefit_summary(db=db, proposal_id=proposal_id, budget_limit=budget_limit)
        _payload["benefit_summary"] = _summary["benefit_summary"]
        _payload["budget_check"] = _summary["budget_check"]
    return _payload


def _resolve_tender_for_analysis(db, analysis):
    if analysis is None or not analysis.tender_id:
        return None
    tender_ref = str(analysis.tender_id).strip()
    if not tender_ref:
        return None
    tender = db.query(TenderDB).filter(TenderDB.tender_id == tender_ref).first()
    if tender is None and tender_ref.isdigit():
        tender = db.get(TenderDB, int(tender_ref))
    return tender


@app.get("/ui", response_class=HTMLResponse)
def tender_workflow_ui():
    """Одностраничный интерфейс сквозного цикла закупки."""
    return HTMLResponse(content='<!doctype html>\n<html lang="ru">\n<head>\n  <meta charset="utf-8" />\n  <meta name="viewport" content="width=device-width, initial-scale=1" />\n  <title>AI Tender Agent — Рабочий цикл</title>\n  <style>\n    body { font-family: system-ui, sans-serif; margin: 24px auto; max-width: 1120px; padding: 0 16px; color: #1b1f24; }\n    h1 { font-size: 20px; margin-bottom: 16px; }\n    section { border: 1px solid #d0d7de; border-radius: 8px; padding: 14px 16px; margin-bottom: 16px; }\n    h2 { font-size: 15px; margin: 0 0 10px; }\n    label { display: block; font-size: 13px; margin: 8px 0 4px; }\n    input, textarea, select { width: 100%; box-sizing: border-box; padding: 7px 9px; font-family: inherit; font-size: 13px; }\n    textarea { min-height: 70px; font-family: ui-monospace, Consolas, monospace; }\n    button { margin-top: 10px; margin-right: 8px; padding: 7px 14px; font-size: 13px; cursor: pointer; }\n    pre { background: #f6f8fa; padding: 10px; border-radius: 6px; overflow: auto; font-size: 12px; max-height: 240px; }\n    table { width: 100%; border-collapse: collapse; margin-top: 12px; font-size: 12px; }\n    th, td { border: 1px solid #d0d7de; padding: 6px 8px; text-align: left; vertical-align: top; }\n    th { background: #f6f8fa; }\n    .row { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }\n    .links a { margin-right: 14px; font-size: 13px; }\n    .summary-bar { display: flex; flex-wrap: wrap; gap: 12px; margin-top: 10px; padding: 8px 12px; background: #f6f8fa; border-radius: 6px; font-size: 12px; }\n    .status-note { font-size: 12px; color: #57606a; margin-left: 6px; }\n  </style>\n</head>\n<body>\n  <h1>AI Tender Agent — цикл от документа до КП</h1><section><h2>0. Поиск закупок (ЕИС 44-ФЗ и Берёзка) с сохранением в БД</h2><div class="row"><div><label>Поисковый запрос (query)</label><input type="text" id="discQuery" placeholder="например, картридж или проектор" /></div><div><label>Регион / страница (region / page)</label><div class="row" style="margin-top:0;"><input type="text" id="discRegion" placeholder="например, 77 или Москва" /><input type="number" id="discPage" value="1" min="1" /></div></div></div><button type="button" id="btnRunEis">Поиск в ЕИС 44-ФЗ</button><button type="button" id="btnRunEisActive">ЕИС по активным запросам</button><button type="button" id="btnRunBerezka">Поиск в Берёзке</button><button type="button" id="btnRunBerezkaActive">Берёзка по активным запросам</button><span id="discStatus" class="status-note"></span><div id="discTableWrap"></div><pre id="outDisc">Ожидание действия...</pre><div class="card" id="secDiscoveryManage"><h3>Запросы и история запусков поиска</h3><div class="row"><input id="dqQuery" placeholder="Текст запроса" /><input id="dqRegion" placeholder="Регион (опц.)" style="max-width:160px" /><button id="btnDqAdd" type="button">Добавить запрос</button><button id="btnDqRefresh" type="button">Обновить запросы</button><button id="btnDrRefresh" type="button">Обновить запуски</button><input id="drRunId" placeholder="ID запуска" style="max-width:120px" /><button id="btnDrDetails" type="button">Детали запуска</button></div><div id="dqStatus" class="muted"></div><div id="dqListWrap"></div><div id="drListWrap"></div><pre id="outDiscManage"></pre></div></section>\n\n  <section>\n    <h2>1. Загрузка документа и требования</h2>\n    <form id="docForm">\n      <div class="row">\n        <div>\n          <label>Файл документа</label>\n          <input type="file" name="file" required />\n        </div>\n        <div>\n          <label>ID тендера (необязательно)</label>\n          <input type="text" name="tender_id" placeholder="например, 214 или T-101" />\n        </div>\n      </div>\n      <button type="submit">Загрузить документ</button>\n      <span id="docStatus" class="status-note"></span>\n    </form>\n    <div class="row" style="margin-top:10px;">\n      <div>\n        <label>ID документа (document_id)</label>\n        <input type="number" id="reqDocId" placeholder="document_id" />\n      </div>\n      <div>\n        <label>ID анализа (analysis_id, необязательно)</label>\n        <input type="number" id="reqAnalysisId" placeholder="analysis_id" />\n      </div>\n    </div>\n    <button type="button" id="btnReq">Получить требования</button>\n    <div id="reqTableWrap"></div>\n    <pre id="outDoc">Ожидание действия...</pre>\n  </section>\n\n  <section>\n    <h2>2. Импорт прайса поставщика (Excel)</h2>\n    <form id="priceForm">\n      <div class="row">\n        <div>\n          <label>ID поставщика (supplier_id)</label>\n          <input type="number" name="supplier_id" required />\n        </div>\n        <div>\n          <label>Строка заголовка (header_row)</label>\n          <input type="number" name="header_row" value="1" />\n        </div>\n      </div>\n      <div class="row">\n        <div>\n          <label>Имя листа (sheet_name, необязательно)</label>\n          <input type="text" name="sheet_name" />\n        </div>\n        <div>\n          <label>Файл прайса (.xlsx)</label>\n          <input type="file" name="file" accept=".xlsx,.xls" required />\n        </div>\n      </div>\n      <label>Маппинг колонок (column_mapping JSON)</label>\n      <textarea name="column_mapping">{"name": "A", "price": "B"}</textarea>\n      <button type="submit">Импортировать прайс</button>\n      <span id="priceStatus" class="status-note"></span>\n    </form>\n    <pre id="outPrice">Ожидание действия...</pre>\n  </section>\n\n  <section>\n    <h2>3. Сопоставление позиций и выбор аналогов</h2>\n    <div class="row">\n      <div>\n        <label>ID анализа (analysis_id)</label>\n        <input type="number" id="matchAnalysisId" placeholder="например, 254" />\n      </div>\n      <div>\n        <label>Параметры сопоставления (JSON)</label>\n        <input type="text" id="matchPayload" value="{}" />\n      </div>\n    </div>\n    <button type="button" id="btnRunMatch">Запустить сопоставление</button>\n    <button type="button" id="btnApplySelections">Перенести выбор в запрос КП</button><button type="button" id="btnAutoBestPrice">Автоподбор лучших цен</button>\n    <span id="matchStatus" class="status-note"></span>\n    <div id="matchTableWrap"></div>\n    <pre id="outMatch">Ожидание действия...</pre>\n  </section>\n\n  <section>\n    <h2>4. Создание, просмотр и выгрузка КП</h2>\n    <label>ID анализа (analysis_id)</label>\n    <input type="number" id="propAnalysisId" placeholder="например, 254" />\n    <label>Тело запроса формирования КП (JSON)</label>\n    <textarea id="propPayload">{"match_selections": {}, "selection_mode": "auto"}</textarea>\n    <button type="button" id="btnCreateProp">Сформировать КП</button>\n    <span id="propStatus" class="status-note"></span>\n\n    <div class="row" style="margin-top:10px;">\n      <div>\n        <label>ID версии КП (proposal_id)</label>\n        <input type="number" id="exportPropId" placeholder="например, 60" />\n      </div>\n      <div class="links" style="align-self:end; padding-bottom:6px;">\n        <a id="linkDocx" href="#" target="_blank">Скачать DOCX</a>\n        <a id="linkXlsx" href="#" target="_blank">Скачать XLSX</a>\n      </div>\n    </div>\n    <button type="button" id="btnViewProp">Просмотреть результат КП</button>\n    <div id="propSummaryWrap"></div>\n    <pre id="outProp">Ожидание действия...</pre>\n  </section>\n\n  <script>\n    const show = (el, data) => {\n      el.textContent = typeof data === "string" ? data : JSON.stringify(data, null, 2);\n    };\n    const setStatus = (elId, msg) => {\n      const el = document.getElementById(elId);\n      if (el) el.textContent = msg || "";\n    };\n    const esc = (s) => String(s ?? "").replace(/[&<>"\']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",\'"\':"&quot;","\'":"&#39;"}[c]));\n    const updateExportLinks = (id) => {\n      const pid = id || document.getElementById("exportPropId").value;\n      document.getElementById("linkDocx").href = pid ? `/commercial/proposals/${pid}/document` : "#";\n      document.getElementById("linkXlsx").href = pid ? `/commercial/proposals/${pid}/spreadsheet` : "#";\n    };\n    document.getElementById("exportPropId").addEventListener("input", (e) => updateExportLinks(e.target.value));\n\n    const renderRequirements = (parsed) => {\n      const wrap = document.getElementById("reqTableWrap");\n      const items = Array.isArray(parsed) ? parsed : (parsed.items || parsed.requirements || []);\n      if (!items.length) { wrap.innerHTML = ""; return; }\n      const rows = items.map((it, idx) => {\n        const title = it.name || it.title || it.requirement_text || it.text || JSON.stringify(it);\n        const qty = it.quantity ?? it.qty ?? "";\n        const unit = it.unit ?? "";\n        return `<tr><td>${idx + 1}</td><td>${esc(title)}</td><td>${esc(qty)}</td><td>${esc(unit)}</td></tr>`;\n      }).join("");\n      wrap.innerHTML = `<table><thead><tr><th>#</th><th>Требование / позиция</th><th>Кол-во</th><th>Ед.</th></tr></thead><tbody>${rows}</tbody></table>`;\n    };\n\n    let lastMatchItems = [];\n\n    const formatSupplierOffer = (cand, fallbackName, fallbackPrice) => {\n      if (!cand && !fallbackName) return "Не выбран";\n      const supName = (cand && (cand.supplier_name || cand.supplier)) || fallbackName || "Поставщик не указан";\n      const itemTitle = (cand && (cand.name || cand.title || cand.product_name)) || "";\n      const pVal = cand && cand.price != null ? cand.price : fallbackPrice;\n      const pricePart = pVal != null && pVal !== "" ? ` — ${pVal}` : "";\n      const titlePart = itemTitle ? ` (${itemTitle})` : "";\n      return `${supName}${titlePart}${pricePart}`;\n    };\n\n    const renderMatches = (parsed) => {\n      const wrap = document.getElementById("matchTableWrap");\n      const items = Array.isArray(parsed) ? parsed : (parsed.matches || parsed.items || parsed.results || []);\n      lastMatchItems = items;\n      if (!items.length) { wrap.innerHTML = ""; return; }\n      const rows = items.map((m, idx) => {\n        const reqKey = m.requirement_id ?? m.id ?? idx;\n        const reqName = m.requirement_name || m.requirement_title || m.requirement || `#${reqKey}`;\n        const status = m.match_status || m.status || "";\n        const cands = Array.isArray(m.candidates) ? m.candidates : (Array.isArray(m.matches) ? m.matches : []);\n        const reserves = Array.isArray(m.backup_offers) ? m.backup_offers : (Array.isArray(m.backups) ? m.backups : []);\n        const bestId = m.selected_price_item_id ?? m.price_item_id ?? m.best_match_id ?? (cands[0] ? (cands[0].price_item_id ?? cands[0].id) : "");\n        const opts = cands.length\n          ? cands.map(c => {\n              const cid = c.price_item_id ?? c.id ?? "";\n              const sup = c.supplier_name || c.supplier || "";\n              const cname = c.name || c.title || `Item #${cid}`;\n              const cprice = c.price != null ? ` (${c.price})` : "";\n              const supTag = sup ? `[${sup}] ` : "";\n              const sel = String(cid) === String(bestId) ? " selected" : "";\n              return `<option value="${esc(cid)}"${sel}>${esc(supTag + cname + cprice)}</option>`;\n            }).join("")\n          : `<option value="${esc(bestId)}">${esc(m.matched_name || m.price_item_name || (bestId ? "Item #" + bestId : "Нет варианта"))}</option>`;\n        const selectedCand = cands.find(c => String(c.price_item_id ?? c.id ?? "") === String(bestId)) || cands[0] || null;\n        const selectedSupplierLabel = m.selected_supplier_name || m.supplier_name || (selectedCand && (selectedCand.supplier_name || selectedCand.supplier)) || "—";\n        const backupList = reserves.length\n          ? reserves.map(r => formatSupplierOffer(r, r.supplier_name || r.name, r.price)).join("; ")\n          : (cands.length > 1\n              ? cands.slice(1).map(r => formatSupplierOffer(r, r.supplier_name || r.name, r.price)).join("; ")\n              : "—");\n        const price = m.price ?? m.unit_price ?? (selectedCand ? selectedCand.price : "");\n        return `<tr><td>${idx + 1}</td><td>${esc(reqName)}</td><td>${esc(status)}</td><td><div><strong>${esc(selectedSupplierLabel)}</strong></div><select class="match-sel" data-req-id="${esc(reqKey)}">${opts}</select></td><td>${esc(backupList)}</td><td>${esc(price)}</td></tr>`;\n      }).join("");\n      wrap.innerHTML = `<table><thead><tr><th>#</th><th>Позиция</th><th>Статус</th><th>Выбранный поставщик / аналог</th><th>Резервные предложения</th><th>Цена</th></tr></thead><tbody>${rows}</tbody></table>`;\n    };\n\n    document.getElementById("btnAutoBestPrice").addEventListener("click", () => {\n      let changed = 0;\n      document.querySelectorAll("select.match-sel").forEach((sel, rowIdx) => {\n        const item = lastMatchItems[rowIdx] || {};\n        const cands = Array.isArray(item.candidates) ? item.candidates : (Array.isArray(item.matches) ? item.matches : []);\n        let bestOptVal = "";\n        let bestPrice = Infinity;\n        if (cands.length) {\n          cands.forEach(c => {\n            const cid = String(c.price_item_id ?? c.id ?? "");\n            const p = Number(c.price);\n            if (cid && !Number.isNaN(p) && p >= 0 && p < bestPrice) {\n              bestPrice = p;\n              bestOptVal = cid;\n            }\n          });\n        }\n        if (!bestOptVal && sel.options.length) {\n          for (const opt of sel.options) {\n            const matchPrice = opt.textContent.match(/\\(([0-9]+(?:\\.[0-9]+)?)\\)/);\n            const p = matchPrice ? Number(matchPrice[1]) : NaN;\n            if (!Number.isNaN(p) && p >= 0 && p < bestPrice) {\n              bestPrice = p;\n              bestOptVal = opt.value;\n            }\n          }\n        }\n        if (bestOptVal && sel.value !== bestOptVal) {\n          sel.value = bestOptVal;\n          changed += 1;\n        }\n      });\n      setStatus("matchStatus", `Автоподбор завершён (обновлено позиций: ${changed})`);\n    });\n\n    const renderProposalSummary = (parsed) => {\n      const wrap = document.getElementById("propSummaryWrap");\n      if (!parsed || typeof parsed !== "object") { wrap.innerHTML = ""; return; }\n      const lines = Array.isArray(parsed.items) ? parsed.items : (Array.isArray(parsed.lines) ? parsed.lines : []);\n      const missingCount = parsed.incomplete_count ?? parsed.unmatched_count ?? parsed.missing_items_count\n        ?? lines.filter(x => !(x.price_item_id || x.matched_price_item_id || x.unit_price != null || x.price != null)).length;\n      const totalAmt = parsed.total_amount ?? parsed.grand_total ?? parsed.amount ?? "";\n      const isIncomplete = Boolean(parsed.is_incomplete ?? (missingCount > 0));\n      wrap.innerHTML = `<div class="summary-bar">`\n        + `<span><strong>Позиций в КП:</strong> ${lines.length}</span>`\n        + `<span><strong>Неполных / без цены:</strong> ${esc(missingCount)}</span>`\n        + `<span><strong>Статус:</strong> ${isIncomplete ? "Неполное КП" : "Готово"}</span>`\n        + (totalAmt !== "" ? `<span><strong>Итого:</strong> ${esc(totalAmt)}</span>` : "")\n        + `</div>`;\n    };\n\n    document.getElementById("docForm").addEventListener("submit", async (e) => {\n      e.preventDefault();\n      setStatus("docStatus", "Загрузка...");\n      const fd = new FormData(e.target);\n      if (!fd.get("tender_id")) fd.delete("tender_id");\n      const res = await fetch("/documents/upload", { method: "POST", body: fd });\n      const text = await res.text();\n      setStatus("docStatus", `HTTP ${res.status}`);\n      show(document.getElementById("outDoc"), `${res.status}: ${text}`);\n      try {\n        const parsed = JSON.parse(text);\n        if (parsed.id || parsed.document_id) {\n          document.getElementById("reqDocId").value = parsed.id || parsed.document_id;\n        }\n        const aid = parsed.analysis_id || parsed.commercial_analysis_id;\n        if (aid) {\n          document.getElementById("reqAnalysisId").value = aid;\n          document.getElementById("matchAnalysisId").value = aid;\n          document.getElementById("propAnalysisId").value = aid;\n        }\n      } catch (_) {}\n    });\n\n    document.getElementById("btnReq").addEventListener("click", async () => {\n      const docId = document.getElementById("reqDocId").value;\n      if (!docId) return show(document.getElementById("outDoc"), "Укажите document_id");\n      setStatus("docStatus", "Запрос требований...");\n      const aid = document.getElementById("reqAnalysisId").value;\n      if (aid) {\n        document.getElementById("matchAnalysisId").value = aid;\n        document.getElementById("propAnalysisId").value = aid;\n      }\n      const q = aid ? `?analysis_id=${encodeURIComponent(aid)}` : "";\n      const res = await fetch(`/documents/${encodeURIComponent(docId)}/requirements${q}`);\n      const text = await res.text();\n      setStatus("docStatus", `HTTP ${res.status}`);\n      show(document.getElementById("outDoc"), `${res.status}: ${text}`);\n      try { renderRequirements(JSON.parse(text)); } catch (_) {}\n    });\n\n    document.getElementById("priceForm").addEventListener("submit", async (e) => {\n      e.preventDefault();\n      setStatus("priceStatus", "Импорт...");\n      const fd = new FormData(e.target);\n      if (!fd.get("sheet_name")) fd.delete("sheet_name");\n      const res = await fetch("/commercial/imports/excel", { method: "POST", body: fd });\n      const text = await res.text();\n      setStatus("priceStatus", `HTTP ${res.status}`);\n      show(document.getElementById("outPrice"), `${res.status}: ${text}`);\n    });\n\n    document.getElementById("btnRunMatch").addEventListener("click", async () => {\n      const aid = document.getElementById("matchAnalysisId").value || document.getElementById("propAnalysisId").value;\n      if (!aid) return show(document.getElementById("outMatch"), "Укажите analysis_id");\n      setStatus("matchStatus", "Сопоставление...");\n      document.getElementById("propAnalysisId").value = aid;\n      let bodyObj = {};\n      const rawBody = (document.getElementById("matchPayload").value || "").trim();\n      if (rawBody) {\n        try {\n          bodyObj = JSON.parse(rawBody);\n        } catch (err) {\n          setStatus("matchStatus", "");\n          return show(document.getElementById("outMatch"), "Некорректный JSON: " + err.message);\n        }\n      }\n      const res = await fetch(`/commercial/analyses/${encodeURIComponent(aid)}/match`, {\n        method: "POST",\n        headers: { "Content-Type": "application/json" },\n        body: JSON.stringify(bodyObj),\n      });\n      const text = await res.text();\n      setStatus("matchStatus", `HTTP ${res.status}`);\n      show(document.getElementById("outMatch"), `${res.status}: ${text}`);\n      try { renderMatches(JSON.parse(text)); } catch (_) {}\n    });\n\n    document.getElementById("btnApplySelections").addEventListener("click", () => {\n      const selections = {};\n      document.querySelectorAll("select.match-sel").forEach(sel => {\n        if (sel.value) selections[String(sel.dataset.reqId)] = Number.isNaN(Number(sel.value)) ? sel.value : Number(sel.value);\n      });\n      let cur = {};\n      try { cur = JSON.parse(document.getElementById("propPayload").value || "{}"); } catch (_) {}\n      cur.match_selections = selections;\n      document.getElementById("propPayload").value = JSON.stringify(cur, null, 2);\n      setStatus("matchStatus", `Перенесено позиций: ${Object.keys(selections).length}`);\n      show(document.getElementById("outMatch"), "Выбор позиций перенесён в match_selections");\n    });\n\n    document.getElementById("btnCreateProp").addEventListener("click", async () => {\n      const aid = document.getElementById("propAnalysisId").value;\n      if (!aid) return show(document.getElementById("outProp"), "Укажите analysis_id");\n      setStatus("propStatus", "Формирование КП...");\n      let bodyObj;\n      try {\n        bodyObj = JSON.parse(document.getElementById("propPayload").value);\n      } catch (err) {\n        setStatus("propStatus", "");\n        return show(document.getElementById("outProp"), "Некорректный JSON: " + err.message);\n      }\n      const res = await fetch(`/commercial/analyses/${encodeURIComponent(aid)}/proposals`, {\n        method: "POST",\n        headers: { "Content-Type": "application/json" },\n        body: JSON.stringify(bodyObj),\n      });\n      const text = await res.text();\n      setStatus("propStatus", `HTTP ${res.status}`);\n      show(document.getElementById("outProp"), `${res.status}: ${text}`);\n      try {\n        const parsed = JSON.parse(text);\n        renderProposalSummary(parsed);\n        const pid = parsed.id || parsed.proposal_id;\n        if (pid) {\n          document.getElementById("exportPropId").value = pid;\n          updateExportLinks(pid);\n        }\n      } catch (_) {}\n    });\n\n    const loadDiscoveryQueries = async () => {const res = await fetch("/tenders/discovery/queries");const text = await res.text();setStatus("dqStatus", `Запросы: HTTP ${res.status}`);show(document.getElementById("outDiscManage"), `${res.status}: ${text}`);const wrap = document.getElementById("dqListWrap");if (!wrap) return;try {const items = JSON.parse(text);if (!Array.isArray(items) || !items.length) { wrap.innerHTML = "<div class=\"muted\">Запросов пока нет</div>"; return; }const rows = items.map((q) => `<tr><td>${esc(q.id)}</td><td>${esc(q.query)}</td><td>${esc(q.region ?? "—")}</td><td>${esc(q.is_active ? "Да" : "Нет")}</td></tr>`).join("");wrap.innerHTML = `<table><thead><tr><th>ID</th><th>Запрос</th><th>Регион</th><th>Активен</th></tr></thead><tbody>${rows}</tbody></table>`;} catch (_) {}};const loadDiscoveryRuns = async () => {const res = await fetch("/tenders/discovery/runs?limit=20");const text = await res.text();setStatus("dqStatus", `Запуски: HTTP ${res.status}`);show(document.getElementById("outDiscManage"), `${res.status}: ${text}`);const wrap = document.getElementById("drListWrap");if (!wrap) return;try {const runs = JSON.parse(text);if (!Array.isArray(runs) || !runs.length) { wrap.innerHTML = "<div class=\"muted\">Запусков пока нет</div>"; return; }const rows = runs.map((r) => `<tr><td>${esc(r.id)}</td><td>${esc(r.status)}</td><td>${esc(r.source)}</td><td>${esc(r.queries_succeeded ?? 0)}/${esc(r.queries_total ?? 0)}</td><td>${esc(r.items_found ?? 0)}</td><td>${esc(r.items_created ?? 0)}/${esc(r.items_updated ?? 0)}</td></tr>`).join("");wrap.innerHTML = `<table><thead><tr><th>ID</th><th>Статус</th><th>Источник</th><th>Успешно</th><th>Найдено</th><th>Нов/Обн</th></tr></thead><tbody>${rows}</tbody></table>`;} catch (_) {}};if (document.getElementById("btnDqAdd")) {document.getElementById("btnDqAdd").addEventListener("click", async () => {const query = (document.getElementById("dqQuery").value || "").trim();const regionRaw = (document.getElementById("dqRegion").value || "").trim();const body = { query, ...(regionRaw ? { region: regionRaw } : {}) };const res = await fetch("/tenders/discovery/queries", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });const text = await res.text();setStatus("dqStatus", `Создание запроса: HTTP ${res.status}`);show(document.getElementById("outDiscManage"), `${res.status}: ${text}`);if (res.ok) await loadDiscoveryQueries();});}if (document.getElementById("btnDqRefresh")) { document.getElementById("btnDqRefresh").addEventListener("click", loadDiscoveryQueries); }if (document.getElementById("btnDrRefresh")) { document.getElementById("btnDrRefresh").addEventListener("click", loadDiscoveryRuns); }if (document.getElementById("btnDrDetails")) {document.getElementById("btnDrDetails").addEventListener("click", async () => {const runId = (document.getElementById("drRunId").value || "").trim();if (!runId) return;const res = await fetch(`/tenders/discovery/runs/${encodeURIComponent(runId)}`);const text = await res.text();setStatus("dqStatus", `Детали запуска #${runId}: HTTP ${res.status}`);show(document.getElementById("outDiscManage"), `${res.status}: ${text}`);});}const renderDiscovery = (parsed) => {const wrap = document.getElementById("discTableWrap");const items = Array.isArray(parsed) ? parsed : (parsed.items || parsed.tenders || parsed.results || []);if (!items.length) { wrap.innerHTML = ""; return; }const rows = items.map((it, idx) => {const title = it.title || it.name || it.object_name || it.purchase_number || JSON.stringify(it);const num = it.purchase_number || it.number || it.external_id || "";const price = it.max_price ?? it.price ?? it.nmck ?? "";const srcName = it.source || it.platform || "";return `<tr><td>${idx + 1}</td><td>${esc(num)}</td><td>${esc(title)}</td><td>${esc(srcName)}</td><td>${esc(price)}</td></tr>`;}).join("");wrap.innerHTML = `<table><thead><tr><th>#</th><th>Номер</th><th>Наименование</th><th>Источник</th><th>НМЦК / цена</th></tr></thead><tbody>${rows}</tbody></table>`;};const runDiscoveryRequest = async (url, payloadObj) => {setStatus("discStatus", "Выполнение поиска...");const opts = payloadObj ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payloadObj) } : { method: "POST" };const res = await fetch(url, opts);const text = await res.text();setStatus("discStatus", `HTTP ${res.status}`);show(document.getElementById("outDisc"), `${res.status}: ${text}`);try { renderDiscovery(JSON.parse(text)); } catch (_) {}};document.getElementById("btnRunEis").addEventListener("click", async () => { const q = (document.getElementById("discQuery").value || "").trim(); const region = (document.getElementById("discRegion").value || "").trim() || null; const page = Number(document.getElementById("discPage").value || 1) || 1; await runDiscoveryRequest("/tenders/discovery/eis-44fz", { query: q, page, region }); });document.getElementById("btnRunEisActive").addEventListener("click", async () => { await runDiscoveryRequest("/tenders/discovery/eis-44fz/active", null); });document.getElementById("btnRunBerezka").addEventListener("click", async () => { const q = (document.getElementById("discQuery").value || "").trim(); const page = Number(document.getElementById("discPage").value || 1) || 1; await runDiscoveryRequest("/tenders/discovery/berezka", { query: q, page }); });document.getElementById("btnRunBerezkaActive").addEventListener("click", async () => { await runDiscoveryRequest("/tenders/discovery/berezka/active", null); });document.getElementById("btnViewProp").addEventListener("click", async () => {\n      const pid = document.getElementById("exportPropId").value;\n      if (!pid) return show(document.getElementById("outProp"), "Укажите proposal_id");\n      setStatus("propStatus", "Загрузка КП...");\n      updateExportLinks(pid);\n      const res = await fetch(`/commercial/proposals/${encodeURIComponent(pid)}`);\n      const text = await res.text();\n      setStatus("propStatus", `HTTP ${res.status}`);\n      show(document.getElementById("outProp"), `${res.status}: ${text}`);\n      try { renderProposalSummary(JSON.parse(text)); } catch (_) {}\n    });\n  </script>\n</body>\n</html>')


@app.get("/commercial/proposals/{proposal_id}/document")
def export_commercial_proposal_document(
    proposal_id: int,
    db: Session = Depends(get_db),
):
    """Скачивает DOCX готовой неизменяемой версии КП."""

    from fastapi.responses import FileResponse
    from app.commercial.document_export import create_commercial_proposal_docx

    proposal = db.get(CommercialProposalDB, proposal_id)
    if proposal is None:
        raise HTTPException(
            status_code=404,
            detail="Тендер коммерческого предложения не найден",
        )

    if proposal.status != "Готово":
        raise HTTPException(
            status_code=409,
            detail="Тендер коммерческого предложения не найден",
        )

    analysis = db.get(CommercialAnalysisDB, proposal.commercial_analysis_id)
    tender = _resolve_tender_for_analysis(db, analysis)
    if tender is None:
        raise HTTPException(
            status_code=404,
            detail="Тендер коммерческого предложения не найден",
        )

    items = (
        db.query(CommercialProposalItemDB)
        .filter(CommercialProposalItemDB.proposal_id == proposal.id)
        .order_by(
            CommercialProposalItemDB.position_number,
            CommercialProposalItemDB.id,
        )
        .all()
    )

    if not items:
        raise HTTPException(
            status_code=409,
            detail="В коммерческом предложении нет позиций",
        )

    output_path = create_commercial_proposal_docx(proposal, tender, items)
    return FileResponse(
        path=str(output_path),
        filename=f"commercial_proposal_{proposal.id}_v{proposal.version}.docx",
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )

@app.get("/commercial/proposals/{proposal_id}/spreadsheet")
def export_commercial_proposal_spreadsheet(
    proposal_id: int,
    db: Session = Depends(get_db),
):
    """Скачивает XLSX готовой неизменяемой версии КП."""

    from fastapi.responses import FileResponse
    from app.commercial.document_export import create_commercial_proposal_xlsx

    proposal = db.get(CommercialProposalDB, proposal_id)
    if proposal is None:
        raise HTTPException(
            status_code=404,
            detail="Тендер коммерческого предложения не найден",
        )
    if proposal.status != "Готово":
        raise HTTPException(
            status_code=409,
            detail="Тендер коммерческого предложения не найден",
        )

    analysis = db.get(CommercialAnalysisDB, proposal.commercial_analysis_id)
    tender = _resolve_tender_for_analysis(db, analysis)
    if tender is None:
        raise HTTPException(status_code=404, detail="Тендер коммерческого предложения не найден")

    items = (
        db.query(CommercialProposalItemDB)
        .filter(CommercialProposalItemDB.proposal_id == proposal.id)
        .order_by(
            CommercialProposalItemDB.position_number,
            CommercialProposalItemDB.id,
        )
        .all()
    )
    if not items:
        raise HTTPException(status_code=409, detail="В коммерческом предложении нет позиций")

    output_path = create_commercial_proposal_xlsx(proposal, tender, items)
    return FileResponse(
        path=str(output_path),
        filename=f"commercial_proposal_{proposal.id}_v{proposal.version}.xlsx",
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

@app.get("/commercial/products/{product_id}/offers-freshness")
def get_product_offers_freshness(
    product_id: int,
    expiring_within_days: int = 7,
    db: Session = Depends(get_db),
):
    """Возвращает сводку актуальности и сроков действия предложений по конкретному товару."""

    from app.commercial.service import get_product_offers_freshness_summary

    try:
        summary = get_product_offers_freshness_summary(
            db=db,
            product_id=product_id,
            expiring_within_days=expiring_within_days,
        )
    except ValueError as exc:
        msg = str(exc)
        status = 404 if "не найден" in msg else 422
        raise HTTPException(status_code=status, detail=msg)

    def _serialize_offer(offer):
        return {
            "id": offer.id,
            "product_id": offer.product_id,
            "supplier_id": offer.supplier_id,
            "unit": offer.unit,
            "price_per_unit": float(offer.price_per_unit) if offer.price_per_unit is not None else None,
            "stock_quantity": float(offer.stock_quantity) if offer.stock_quantity is not None else None,
            "verification_status": offer.verification_status,
            "valid_until": offer.valid_until.isoformat() if offer.valid_until is not None else None,
        }

    return {
        "product_id": summary["product_id"],
        "expiring_within_days": summary["expiring_within_days"],
        "total_active_offers": summary["total_active_offers"],
        "expired_count": summary["expired_count"],
        "expiring_soon_count": summary["expiring_soon_count"],
        "valid_count": summary["valid_count"],
        "no_expiry_count": summary["no_expiry_count"],
        "expiring_soon_offer_ids": summary["expiring_soon_offer_ids"],
        "expired_offer_ids": summary["expired_offer_ids"],
        "nearest_expiration_at": (
            summary["nearest_expiration_at"].isoformat()
            if summary.get("nearest_expiration_at") is not None
            else None
        ),
        "expired_offers": [_serialize_offer(o) for o in summary["expired_offers"]],
        "expiring_soon_offers": [_serialize_offer(o) for o in summary["expiring_soon_offers"]],
    }


@app.get("/commercial/products/{product_id}/suppliers/{supplier_id}/price-history")
def get_supplier_product_price_history(
    product_id: int,
    supplier_id: int,
    db: Session = Depends(get_db),
):
    """Возвращает историю цен конкретного товара у конкретного поставщика."""

    if db.get(ProductDB, product_id) is None:
        raise HTTPException(status_code=404, detail="Товар не найден")

    if db.get(SupplierDB, supplier_id) is None:
        raise HTTPException(status_code=404, detail="Поставщик не найден")

    offers = (
        db.query(SupplierOfferDB)
        .filter(
            SupplierOfferDB.product_id == product_id,
            SupplierOfferDB.supplier_id == supplier_id,
        )
        .order_by(
            SupplierOfferDB.received_at.desc(),
            SupplierOfferDB.id.desc(),
        )
        .all()
    )

    now = datetime.now()
    history = []

    for offer in offers:
        is_expired = (
            offer.valid_until is not None
            and offer.valid_until < now
        )
        freshness_status = (
            "Требуется перепроверка"
            if is_expired
            else "Срок не указан"
            if offer.valid_until is None
            else "Не просрочено"
        )

        history.append({
            "id": offer.id,
            "supplier_id": offer.supplier_id,
            "product_id": offer.product_id,
            "import_id": offer.import_id,
            "price": offer.price,
            "currency": offer.currency,
            "unit": offer.unit,
            "available_quantity": offer.available_quantity,
            "availability_status": offer.availability_status,
            "received_at": offer.received_at,
            "valid_until": offer.valid_until,
            "verification_status": offer.verification_status,
            "delivery_time_days": offer.delivery_time_days,
            "delivery_time_day_type": offer.delivery_time_day_type,
            "delivery_start_event": offer.delivery_start_event,
            "delivery_cost": offer.delivery_cost,
            "payment_terms": offer.payment_terms,
            "notes": offer.notes,
            "source_type": offer.source_type,
            "source_reference": offer.source_reference,
            "freshness_status": freshness_status,
            "freshness_warning": (
                "Требуется уточнить у поставщика актуальность цены и наличия"
                if is_expired
                else None
            ),
        })

    return history


@app.get("/commercial/offers")
def list_commercial_offers(
    supplier_id: int | None = None,
    product_id: int | None = None,
    db: Session = Depends(get_db),
):
    """Возвращает все предложения с названиями и статусом актуальности."""

    offers = get_all_supplier_offers(
        db,
        supplier_id=supplier_id,
        product_id=product_id,
    )

    supplier_ids = {offer.supplier_id for offer in offers}
    product_ids = {offer.product_id for offer in offers}

    suppliers = {
        item.id: item.name
        for item in db.query(SupplierDB).filter(
            SupplierDB.id.in_(supplier_ids)
        ).all()
    } if supplier_ids else {}

    products = {
        item.id: item.name
        for item in db.query(ProductDB).filter(
            ProductDB.id.in_(product_ids)
        ).all()
    } if product_ids else {}

    return [
        {
            column.name: getattr(offer, column.name)
            for column in SupplierOfferDB.__table__.columns
        } | {
            "supplier_name": suppliers.get(offer.supplier_id),
            "product_name": products.get(offer.product_id),
            "freshness_status": (
                "Требуется перепроверка"
                if offer.valid_until is not None
                and offer.valid_until < datetime.now()
                else "Срок не указан"
                if offer.valid_until is None
                else "Не просрочено"
            ),
            "freshness_warning": (
                "Требуется уточнить у поставщика актуальность цены и наличия"
                if offer.valid_until is not None
                and offer.valid_until < datetime.now()
                else None
            ),
        }
        for offer in offers
    ]


@app.get("/commercial/offers/{offer_id}")
def get_commercial_offer(offer_id: int, db: Session = Depends(get_db)):
    """Возвращает карточку одного предложения поставщика."""
    offer = db.query(SupplierOfferDB).filter(
        SupplierOfferDB.id == offer_id
    ).first()
    if offer is None:
        raise HTTPException(status_code=404, detail="Предложение не найдено")

    supplier = db.query(SupplierDB).filter(
        SupplierDB.id == offer.supplier_id
    ).first()
    product = db.query(ProductDB).filter(
        ProductDB.id == offer.product_id
    ).first()

    now = datetime.now()
    expired = offer.valid_until is not None and offer.valid_until < now

    return {
        column.name: getattr(offer, column.name)
        for column in SupplierOfferDB.__table__.columns
    } | {
        "supplier_name": supplier.name if supplier else None,
        "product_name": product.name if product else None,
        "freshness_status": (
            "Требуется перепроверка" if expired
            else "Срок не указан" if offer.valid_until is None
            else "Не просрочено"
        ),
        "freshness_warning": (
            "Требуется уточнить у поставщика актуальность цены и наличия"
            if expired else None
        ),
    }



@app.post("/commercial/offers", status_code=201)
def create_manual_commercial_offer(payload: dict, db=Depends(get_db)):
    """Создать предложение поставщика вручную."""
    from datetime import datetime
    from fastapi import HTTPException

    allowed = {
        "supplier_id", "product_id", "price", "currency", "unit",
        "available_quantity", "availability_status", "delivery_time_days",
        "delivery_time_day_type", "delivery_start_event", "payment_terms",
        "delivery_cost", "received_at", "valid_until", "source_reference",
        "notes", "source_type",
    }
    required = {"supplier_id", "product_id", "price", "received_at"}
    unknown = set(payload) - allowed
    missing = required - set(payload)
    if unknown:
        raise HTTPException(status_code=422, detail=f"Неизвестные поля: {sorted(unknown)}")
    if missing:
        raise HTTPException(status_code=422, detail=f"Не заполнены обязательные поля: {sorted(missing)}")
    if payload.get("source_type", "manual") != "manual":
        raise HTTPException(status_code=422, detail="Для ручного создания source_type должен быть manual")

    data = dict(payload)
    data["source_type"] = "manual"
    for field in ("received_at", "valid_until"):
        value = data.get(field)
        if value is not None:
            if not isinstance(value, str):
                raise HTTPException(status_code=422, detail=f"{field} должен быть ISO-датой")
            try:
                data[field] = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                raise HTTPException(status_code=422, detail=f"Некорректная дата в поле {field}")

    try:
        offer = create_supplier_offer(db, data)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    return {
        "id": offer.id,
        "supplier_id": offer.supplier_id,
        "product_id": offer.product_id,
        "price": offer.price,
        "currency": offer.currency,
        "unit": offer.unit,
        "received_at": offer.received_at,
        "valid_until": offer.valid_until,
        "source_type": offer.source_type,
        "verification_status": offer.verification_status,
    }


@app.post("/commercial/imports/{import_id}/offers/verify")
def verify_import_offers_bulk(
    import_id: int,
    payload: dict,
    db: Session = Depends(get_db),
):
    """Массово подтверждает или отклоняет предложения поставщика по итогам импорта."""

    if not isinstance(payload, dict):
        raise HTTPException(
            status_code=422,
            detail="Тело запроса должно быть JSON-объектом",
        )

    allowed_fields = {
        "verification_status",
        "verified_by",
        "notes",
        "only_unverified",
        "offer_ids",
    }
    unknown_fields = set(payload) - allowed_fields
    if unknown_fields:
        raise HTTPException(
            status_code=422,
            detail=f"Неизвестные поля: {', '.join(sorted(unknown_fields))}",
        )

    verification_status = payload.get("verification_status")
    if not isinstance(verification_status, str) or verification_status not in {"Подтверждено", "Отклонено"}:
        raise HTTPException(
            status_code=422,
            detail="verification_status должен быть 'Подтверждено' или 'Отклонено'",
        )

    for field in ("verified_by", "notes"):
        value = payload.get(field)
        if value is not None and not isinstance(value, str):
            raise HTTPException(
                status_code=422,
                detail=f"{field} должен быть строкой",
            )

    only_unverified = payload.get("only_unverified", True)
    if not isinstance(only_unverified, bool):
        raise HTTPException(
            status_code=422,
            detail="only_unverified должен быть булевым значением",
        )

    offer_ids = payload.get("offer_ids")
    if offer_ids is not None:
        if (
            not isinstance(offer_ids, list)
            or not offer_ids
            or any(isinstance(x, bool) or not isinstance(x, int) or x <= 0 for x in offer_ids)
        ):
            raise HTTPException(
                status_code=422,
                detail="offer_ids должен быть непустым списком положительных целых чисел",
            )

    if db.get(PriceListImportDB, import_id) is None:
        raise HTTPException(
            status_code=404,
            detail="Импорт не найден",
        )

    query = db.query(SupplierOfferDB).filter(SupplierOfferDB.import_id == import_id)
    if offer_ids is not None:
        query = query.filter(SupplierOfferDB.id.in_(offer_ids))
    if only_unverified:
        query = query.filter(SupplierOfferDB.verification_status == "Не проверено")

    offers = query.order_by(SupplierOfferDB.id.asc()).all()

    verified_items = []
    for offer in offers:
        verification = verify_supplier_offer(
            db=db,
            offer_id=offer.id,
            verification_status=verification_status,
            verified_by=payload.get("verified_by"),
            notes=payload.get("notes"),
        )
        verified_items.append({
            "verification_id": verification.id,
            "offer_id": verification.offer_id,
            "product_id": offer.product_id,
            "verification_status": verification.verification_status,
            "verified_at": verification.verified_at,
        })

    return {
        "import_id": import_id,
        "verification_status": verification_status,
        "verified_count": len(verified_items),
        "verifications": verified_items,
    }


@app.post("/commercial/offers/{offer_id}/verification")
def create_commercial_offer_verification(
    offer_id: int,
    payload: dict,
    db: Session = Depends(get_db),
):
    """Подтверждает или отклоняет предложение с сохранением истории."""

    allowed_fields = {"verification_status", "verified_by", "notes"}
    unknown_fields = set(payload) - allowed_fields

    if unknown_fields:
        raise HTTPException(
            status_code=422,
            detail=f"Неизвестные поля: {', '.join(sorted(unknown_fields))}",
        )

    verification_status = payload.get("verification_status")

    if not isinstance(verification_status, str) or verification_status not in {"Подтверждено", "Отклонено"}:
        raise HTTPException(
            status_code=422,
            detail="verification_status должен быть 'Подтверждено' или 'Отклонено'",
        )

    for field in ("verified_by", "notes"):
        value = payload.get(field)
        if value is not None and not isinstance(value, str):
            raise HTTPException(
                status_code=422,
                detail=f"{field} должен быть строкой",
            )

    try:
        verification = verify_supplier_offer(
            db=db,
            offer_id=offer_id,
            verification_status=verification_status,
            verified_by=payload.get("verified_by"),
            notes=payload.get("notes"),
        )
    except ValueError as exc:
        if str(exc) == "Предложение поставщика не найдено":
            raise HTTPException(status_code=404, detail=str(exc))
        raise HTTPException(status_code=422, detail=str(exc))

    return {
        "id": verification.id,
        "offer_id": verification.offer_id,
        "verification_status": verification.verification_status,
        "verified_at": verification.verified_at,
        "verified_by": verification.verified_by,
        "notes": verification.notes,
    }


@app.get("/commercial/offers/{offer_id}/verifications")
def get_commercial_offer_verifications(
    offer_id: int,
    db: Session = Depends(get_db),
):
    """Возвращает историю проверок коммерческого предложения."""

    offer = db.get(SupplierOfferDB, offer_id)
    if offer is None:
        raise HTTPException(
            status_code=404,
            detail="Предложение поставщика не найдено",
        )

    verifications = (
        db.query(SupplierOfferVerificationDB)
        .filter(SupplierOfferVerificationDB.offer_id == offer_id)
        .order_by(
            SupplierOfferVerificationDB.verified_at.desc(),
            SupplierOfferVerificationDB.id.desc(),
        )
        .all()
    )

    return [
        {
            "id": item.id,
            "offer_id": item.offer_id,
            "verification_status": item.verification_status,
            "verified_at": item.verified_at,
            "verified_by": item.verified_by,
            "notes": item.notes,
        }
        for item in verifications
    ]

@app.post("/commercial/analyses/{analysis_id}/matches/{match_id}/evidence-verification")
def create_commercial_match_evidence_verification(
    analysis_id: int,
    match_id: int,
    payload: dict,
    db: Session = Depends(get_db),
):
    allowed = {"verification_status", "verified_by", "basis", "evidence_reference", "notes"}
    if not isinstance(payload, dict) or set(payload) - allowed:
        raise HTTPException(status_code=422, detail="Недопустимые поля запроса")
    for field in ("verification_status", "verified_by", "basis"):
        value = payload.get(field)
        if not isinstance(value, str) or not value.strip():
            raise HTTPException(status_code=422, detail=f"{field} обязателен")
    if payload["verification_status"] not in {"Подтверждено", "Отклонено"}:
        raise HTTPException(status_code=422, detail="Недопустимый статус проверки")
    for field in ("evidence_reference", "notes"):
        if payload.get(field) is not None and not isinstance(payload[field], str):
            raise HTTPException(status_code=422, detail=f"{field} должен быть строкой")
    try:
        item = verify_commercial_match_evidence(
            db=db,
            analysis_id=analysis_id,
            match_id=match_id,
            verification_status=payload["verification_status"],
            verified_by=payload["verified_by"],
            basis=payload["basis"],
            evidence_reference=payload.get("evidence_reference"),
            notes=payload.get("notes"),
        )
    except ValueError as exc:
        if "не найдено" in str(exc).lower():
            raise HTTPException(status_code=404, detail=str(exc))
        raise HTTPException(status_code=422, detail=str(exc))
    return {
        "id": item.id,
        "commercial_match_id": item.commercial_match_id,
        "verification_status": item.verification_status,
        "verified_at": item.verified_at,
        "verified_by": item.verified_by,
        "basis": item.basis,
        "evidence_reference": item.evidence_reference,
        "notes": item.notes,
    }


@app.get("/commercial/analyses/{analysis_id}/matches/{match_id}/evidence-verifications")
def read_commercial_match_evidence_verifications(
    analysis_id: int,
    match_id: int,
    db: Session = Depends(get_db),
):
    try:
        items = get_commercial_match_evidence_verifications(db, analysis_id, match_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return [
        {
            "id": item.id,
            "commercial_match_id": item.commercial_match_id,
            "verification_status": item.verification_status,
            "verified_at": item.verified_at,
            "verified_by": item.verified_by,
            "basis": item.basis,
            "evidence_reference": item.evidence_reference,
            "notes": item.notes,
        }
        for item in items
    ]


def _normalize_region(raw_region: Any) -> str | None:
    if raw_region is None:
        return None
    if not isinstance(raw_region, str):
        raise HTTPException(status_code=422, detail="region must be a string or null")
    cleaned = raw_region.strip()
    if len(cleaned) > 200:
        raise HTTPException(status_code=422, detail="region must contain at most 200 characters")
    return cleaned or None


def _serialize_search_query(item: SearchQueryDB) -> dict[str, Any]:
    return {
        "id": item.id,
        "query": item.query,
        "region": item.region,
        "enabled": item.enabled,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
    }


@app.post("/tenders/discovery/queries", status_code=201)
def create_eis_search_query(payload: dict, db: Session = Depends(get_db)):
    query = payload.get("query")
    if not isinstance(query, str) or not query.strip() or len(query.strip()) > 500:
        raise HTTPException(status_code=422, detail="query must contain 1 to 500 characters")
    normalized = query.strip()
    normalized_region = _normalize_region(payload.get("region"))
    if any(item.query.casefold() == normalized.casefold()
           for item in db.query(SearchQueryDB).all()):
        raise HTTPException(status_code=409, detail="Search query already exists")
    item = SearchQueryDB(query=normalized, region=normalized_region, enabled=True)
    db.add(item)
    db.commit()
    db.refresh(item)
    return _serialize_search_query(item)


@app.get("/tenders/discovery/queries")
def list_eis_search_queries(db: Session = Depends(get_db)):
    return [
        _serialize_search_query(item)
        for item in db.query(SearchQueryDB).order_by(SearchQueryDB.id).all()
    ]


@app.patch("/tenders/discovery/queries/{query_id}")
def update_eis_search_query(query_id: int, payload: dict, db: Session = Depends(get_db)):
    if not payload or set(payload) - {"query", "region", "enabled"}:
        raise HTTPException(status_code=422, detail="Only query, region and enabled fields can be updated")
    item = db.get(SearchQueryDB, query_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Search query not found")
    if "query" in payload:
        value = payload["query"]
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > 500:
            raise HTTPException(status_code=422, detail="query must contain 1 to 500 characters")
        value = value.strip()
        if any(other.id != item.id and other.query.casefold() == value.casefold()
               for other in db.query(SearchQueryDB).all()):
            raise HTTPException(status_code=409, detail="Search query already exists")
        item.query = value
    if "region" in payload:
        item.region = _normalize_region(payload["region"])
    if "enabled" in payload:
        if not isinstance(payload["enabled"], bool):
            raise HTTPException(status_code=422, detail="enabled must be a boolean")
        item.enabled = payload["enabled"]
    item.updated_at = utcnow_naive()
    db.commit()
    db.refresh(item)
    return _serialize_search_query(item)


@app.delete("/tenders/discovery/queries/{query_id}")
def delete_eis_search_query(query_id: int, db: Session = Depends(get_db)):
    item = db.get(SearchQueryDB, query_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Search query not found")
    db.delete(item)
    db.commit()
    return {"deleted": True, "id": query_id}


def _berezka_items_to_import_payloads(items: list[dict]) -> list[dict]:
    allowed_keys = {"tender_id", "title", "price", "region", "published_at"}
    payloads: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        row = {k: v for k, v in item.items() if k in allowed_keys and v is not None}
        if row.get("tender_id") and row.get("title"):
            payloads.append(row)
    return payloads


@app.post("/tenders/discovery/berezka")
def discover_berezka_tenders(
    query: str | None = None,
    region: str | None = None,
    page: int = 1,
    db: Session = Depends(get_db),
):
    from fastapi import HTTPException
    import httpx

    from app.tenders.berezka import BerezkaClient
    from app.tenders.eis_44fz import import_results

    if page < 1:
        raise HTTPException(status_code=422, detail="page must be greater than or equal to 1")

    normalized_query = query.strip() if isinstance(query, str) and query.strip() else None
    normalized_region = region.strip() if isinstance(region, str) and region.strip() else None

    try:
        items = BerezkaClient().search(
            query=normalized_query,
            region=normalized_region,
            page=page,
        )
        saved = import_results(db, _berezka_items_to_import_payloads(items))
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Берёзка недоступна или вернула ошибку HTTP: {type(exc).__name__}",
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422 if "page" in str(exc) else 502, detail=str(exc)) from exc

    created = sum(1 for _, status in saved if status == "created")
    updated = sum(1 for _, status in saved if status == "updated")

    return {
        "source": "Берёзка",
        "found": len(items),
        "created": created,
        "updated": updated,
        "tender_ids": [tender.tender_id for tender, _ in saved],
    }

@app.post("/tenders/discovery/eis-44fz/active")
def discover_eis_tenders_by_active_queries(
    db: Session = Depends(get_db),
    triggered_by: str = "manual",
):
    import httpx
    from datetime import datetime
    from app.database import TenderSearchRunDB, TenderSearchRunQueryDB
    from app.tenders.eis_44fz import EIS44FZClient, import_results
    from app.tenders.eis_documents import collect_documents_for_discovered_tenders

    if triggered_by not in {"manual", "scheduled"}:
        raise HTTPException(
            status_code=422,
            detail="triggered_by must be manual or scheduled",
        )

    latest_query = (
        db.query(SearchQueryDB)
        .filter(SearchQueryDB.enabled.is_(True))
        .order_by(SearchQueryDB.id.desc())
        .first()
    )
    queries = [latest_query] if latest_query is not None else []

    run = TenderSearchRunDB(
        status="running",
        triggered_by=triggered_by,
        queries_total=len(queries),
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    run_id = run.id

    results = []
    totals = {
        "found": 0,
        "created": 0,
        "updated": 0,
        "documents_found": 0,
        "documents_downloaded": 0,
        "documents_failed": 0,
        "documents_skipped": 0,
        "tenders_document_collection_failed": 0,
    }
    succeeded = 0
    failed = 0

    for saved_query in queries:
        query_id = saved_query.id
        query_text = saved_query.query

        query_run = TenderSearchRunQueryDB(
            run_id=run_id,
            search_query_id=query_id,
            query_text=query_text,
            status="running",
        )
        db.add(query_run)
        db.commit()
        db.refresh(query_run)
        query_run_id = query_run.id

        try:
            query_region = getattr(saved_query, "region", None)
            items = EIS44FZClient().search(query=query_text, page=1, region=query_region)
            saved = import_results(db, _berezka_items_to_import_payloads(items))
            document_metrics = collect_documents_for_discovered_tenders(db, items, saved)

            created_count = sum(
                status == "created" for _, status in saved
            )
            updated_count = sum(
                status == "updated" for _, status in saved
            )

            query_run = db.get(TenderSearchRunQueryDB, query_run_id)
            query_run.status = "completed"
            query_run.finished_at = utcnow_naive()
            query_run.found = len(items)
            query_run.created = created_count
            query_run.updated = updated_count
            db.commit()

            totals["found"] += len(items)
            totals["created"] += created_count
            totals["updated"] += updated_count
            for metric_name, metric_value in document_metrics.items():
                totals[metric_name] += metric_value
            succeeded += 1

            results.append({
                "query_id": query_id,
                "query": query_text,
                "found": len(items),
                "created": created_count,
                "updated": updated_count,
                **document_metrics,
            })

        except (httpx.HTTPError, ValueError) as exc:
            db.rollback()
            query_run = db.get(TenderSearchRunQueryDB, query_run_id)
            if query_run is None:
                raise

            query_run.status = "failed"
            query_run.finished_at = utcnow_naive()
            query_run.error_type = type(exc).__name__
            query_run.error_message = str(exc)[:1000]
            db.commit()

            failed += 1
            results.append({
                "query_id": query_id,
                "query": query_text,
                "error": type(exc).__name__,
            })

    run = db.get(TenderSearchRunDB, run_id)
    run.finished_at = utcnow_naive()
    run.queries_succeeded = succeeded
    run.queries_failed = failed
    run.found = totals["found"]
    run.created = totals["created"]
    run.updated = totals["updated"]

    if failed == 0:
        run.status = "completed"
    elif succeeded == 0:
        run.status = "failed"
    else:
        run.status = "partial"

    db.commit()

    return {
        "run_id": run.id,
        "status": run.status,
        "source": "ЕИС, 44-ФЗ",
        "triggered_by": run.triggered_by,
        "queries_processed": len(queries),
        **totals,
        "results": results,
    }



@app.post("/tenders/discovery/berezka/active")
def discover_berezka_tenders_by_active_queries(
    db: Session = Depends(get_db),
    triggered_by: str = "manual",
):
    from fastapi import HTTPException
    import httpx

    from app.database import TenderSearchRunDB, TenderSearchRunQueryDB
    from app.tenders.berezka import BerezkaClient
    from app.tenders.eis_44fz import import_results

    if triggered_by not in {"manual", "scheduled"}:
        raise HTTPException(
            status_code=422,
            detail="triggered_by must be manual or scheduled",
        )

    latest_query = (
        db.query(SearchQueryDB)
        .filter(SearchQueryDB.enabled.is_(True))
        .order_by(SearchQueryDB.id.desc())
        .first()
    )
    queries = [latest_query] if latest_query is not None else []

    run = TenderSearchRunDB(
        status="running",
        triggered_by=triggered_by,
        queries_total=len(queries),
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    run_id = run.id

    results = []
    totals = {
        "found": 0,
        "created": 0,
        "updated": 0,
    }
    succeeded = 0
    failed = 0

    for saved_query in queries:
        query_id = saved_query.id
        query_text = saved_query.query
        query_region = getattr(saved_query, "region", None)

        query_run = TenderSearchRunQueryDB(
            run_id=run_id,
            search_query_id=query_id,
            query_text=query_text,
            status="running",
        )
        db.add(query_run)
        db.commit()
        db.refresh(query_run)
        query_run_id = query_run.id

        try:
            items = BerezkaClient().search(
                query=query_text,
                region=query_region,
                page=1,
            )
            saved = import_results(db, _berezka_items_to_import_payloads(items))

            created_count = sum(1 for _, status in saved if status == "created")
            updated_count = sum(1 for _, status in saved if status == "updated")

            query_run = db.get(TenderSearchRunQueryDB, query_run_id)
            query_run.status = "completed"
            query_run.finished_at = utcnow_naive()
            query_run.found = len(items)
            query_run.created = created_count
            query_run.updated = updated_count
            db.commit()

            totals["found"] += len(items)
            totals["created"] += created_count
            totals["updated"] += updated_count
            succeeded += 1
            results.append(
                {
                    "query_id": query_id,
                    "query": query_text,
                    "region": query_region,
                    "status": "completed",
                    "found": len(items),
                    "created": created_count,
                    "updated": updated_count,
                    "tender_ids": [tender.tender_id for tender, _ in saved],
                }
            )
        except Exception as exc:
            failed += 1
            db.rollback()
            query_run = db.get(TenderSearchRunQueryDB, query_run_id)
            if query_run is not None:
                query_run.status = "failed"
                query_run.finished_at = utcnow_naive()
                query_run.error_message = str(exc)[:500]
                db.commit()
            results.append(
                {
                    "query_id": query_id,
                    "query": query_text,
                    "region": query_region,
                    "status": "failed",
                    "error": str(exc),
                }
            )

    run = db.get(TenderSearchRunDB, run_id)
    run.finished_at = utcnow_naive()
    run.queries_succeeded = succeeded
    run.queries_failed = failed
    run.found_total = totals["found"]
    run.created_total = totals["created"]
    run.updated_total = totals["updated"]
    run.status = "completed" if failed == 0 else ("partial" if succeeded > 0 else "failed")
    db.commit()
    db.refresh(run)

    return {
        "run_id": run.id,
        "status": run.status,
        "triggered_by": run.triggered_by,
        "queries_total": len(queries),
        "queries_succeeded": succeeded,
        "queries_failed": failed,
        **totals,
        "results": results,
    }

@app.get("/tenders/discovery/runs")
def list_tender_search_runs(
    limit: int = 20,
    db: Session = Depends(get_db),
):
    from app.database import TenderSearchRunDB

    if limit < 1 or limit > 100:
        raise HTTPException(
            status_code=422,
            detail="limit must be between 1 and 100",
        )

    runs = (
        db.query(TenderSearchRunDB)
        .order_by(TenderSearchRunDB.id.desc())
        .limit(limit)
        .all()
    )

    return [
        {
            "id": item.id,
            "started_at": item.started_at,
            "finished_at": item.finished_at,
            "status": item.status,
            "triggered_by": item.triggered_by,
            "queries_total": item.queries_total,
            "queries_succeeded": item.queries_succeeded,
            "queries_failed": item.queries_failed,
            "found": item.found,
            "created": item.created,
            "updated": item.updated,
        }
        for item in runs
    ]


@app.get("/tenders/discovery/runs/{run_id}")
def read_tender_search_run(
    run_id: int,
    db: Session = Depends(get_db),
):
    from app.database import TenderSearchRunDB, TenderSearchRunQueryDB

    run = db.get(TenderSearchRunDB, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Search run not found")

    query_runs = (
        db.query(TenderSearchRunQueryDB)
        .filter(TenderSearchRunQueryDB.run_id == run_id)
        .order_by(TenderSearchRunQueryDB.id)
        .all()
    )

    return {
        "id": run.id,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "status": run.status,
        "triggered_by": run.triggered_by,
        "queries_total": run.queries_total,
        "queries_succeeded": run.queries_succeeded,
        "queries_failed": run.queries_failed,
        "found": run.found,
        "created": run.created,
        "updated": run.updated,
        "queries": [
            {
                "id": item.id,
                "search_query_id": item.search_query_id,
                "query": item.query_text,
                "status": item.status,
                "started_at": item.started_at,
                "finished_at": item.finished_at,
                "found": item.found,
                "created": item.created,
                "updated": item.updated,
                "error_type": item.error_type,
                "error_message": item.error_message,
            }
            for item in query_runs
        ],
    }
