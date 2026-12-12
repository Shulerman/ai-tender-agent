import uuid

import pytest
from sqlalchemy.exc import IntegrityError

from app.database import SessionLocal, TenderDB
from app.documents.models import (
    EISTenderDocumentDB,
    EISTenderDocumentVersionDB,
    TenderDocumentDB,
)


@pytest.fixture
def eis_document_records():
    db = SessionLocal()
    suffix = uuid.uuid4().hex

    tender = TenderDB(
        tender_id=f"eis-test-{suffix}",
        title="Тестовая закупка",
    )
    db.add(tender)
    db.commit()
    db.refresh(tender)

    eis_document = EISTenderDocumentDB(
        tender_id=tender.id,
        tender_registry_number=f"registry-{suffix}",
        source_document_id="source-document-1",
        title="Техническое задание",
        document_url="https://example.test/document",
    )
    db.add(eis_document)
    db.commit()
    db.refresh(eis_document)

    processed_document = TenderDocumentDB(
        tender_id=tender.id,
        document_uuid=str(uuid.uuid4()),
        original_name="technical-specification.pdf",
        file_path="data/documents/test-technical-specification.pdf",
        file_hash="a" * 64,
        detected_extension=".pdf",
        size_bytes=128,
    )
    db.add(processed_document)
    db.commit()
    db.refresh(processed_document)

    try:
        yield db, tender, eis_document, processed_document
    finally:
        db.query(EISTenderDocumentVersionDB).filter_by(
            eis_document_id=eis_document.id
        ).delete(synchronize_session=False)
        db.query(EISTenderDocumentDB).filter_by(
            id=eis_document.id
        ).delete(synchronize_session=False)
        db.query(TenderDocumentDB).filter_by(
            id=processed_document.id
        ).delete(synchronize_session=False)
        db.query(TenderDB).filter_by(id=tender.id).delete(
            synchronize_session=False
        )
        db.commit()
        db.close()


def test_eis_document_source_identity_is_unique_per_tender(eis_document_records):
    db, tender, document, _ = eis_document_records

    duplicate = EISTenderDocumentDB(
        tender_id=tender.id,
        tender_registry_number=document.tender_registry_number,
        source_document_id=document.source_document_id,
        title="Дубликат",
        document_url="https://example.test/duplicate",
    )
    db.add(duplicate)

    with pytest.raises(IntegrityError):
        db.commit()

    db.rollback()
    assert db.query(EISTenderDocumentDB).filter_by(
        tender_registry_number=document.tender_registry_number,
        source_document_id=document.source_document_id,
    ).count() == 1


def test_eis_document_versions_preserve_history_and_link_processed_document(
    eis_document_records,
):
    db, _, document, processed_document = eis_document_records

    first_version = EISTenderDocumentVersionDB(
        eis_document_id=document.id,
        source_revision_id="revision-1",
        revision_url="https://example.test/document?v=1",
        content_hash="1" * 64,
        file_path="data/documents/original-v1.pdf",
        detected_extension=".pdf",
        size_bytes=100,
        download_status="downloaded",
        tender_document_id=processed_document.id,
    )
    second_version = EISTenderDocumentVersionDB(
        eis_document_id=document.id,
        source_revision_id="revision-2",
        revision_url="https://example.test/document?v=2",
        content_hash="2" * 64,
        file_path="data/documents/original-v2.pdf",
        detected_extension=".pdf",
        size_bytes=120,
        download_status="downloaded",
    )
    db.add_all([first_version, second_version])
    db.commit()

    document.is_available = False
    db.commit()

    versions = (
        db.query(EISTenderDocumentVersionDB)
        .filter_by(eis_document_id=document.id)
        .order_by(EISTenderDocumentVersionDB.id)
        .all()
    )

    assert document.is_available is False
    assert len(versions) == 2
    assert versions[0].content_hash == "1" * 64
    assert versions[1].content_hash == "2" * 64
    assert versions[0].file_path.endswith("v1.pdf")
    assert versions[1].file_path.endswith("v2.pdf")
    assert versions[0].tender_document_id == processed_document.id
    assert versions[1].tender_document_id is None


def test_same_content_hash_can_be_recorded_for_distinct_source_versions(
    eis_document_records,
):
    db, _, document, _ = eis_document_records
    digest = "f" * 64

    db.add_all([
        EISTenderDocumentVersionDB(
            eis_document_id=document.id,
            source_revision_id="revision-a",
            content_hash=digest,
            download_status="downloaded",
        ),
        EISTenderDocumentVersionDB(
            eis_document_id=document.id,
            source_revision_id="revision-b",
            content_hash=digest,
            download_status="downloaded",
        ),
    ])
    db.commit()

    assert db.query(EISTenderDocumentVersionDB).filter_by(
        eis_document_id=document.id,
        content_hash=digest,
    ).count() == 2

def test_collect_tender_documents_playwright_fallback(monkeypatch, tmp_path):
    import httpx
    from app.database import SessionLocal
    from app.tenders import eis_documents as docs_mod
    from app.tenders.browser_session import clear_session_cache, get_cached_session

    clear_session_cache()
    db = SessionLocal()
    attempts = {"page": 0}
    card_url = "https://zakupki.gov.ru/epz/order/notice/ea20/view/common-info.html?regNumber=0173100007026000001"
    docs_url = docs_mod.documents_page_url(card_url)

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == docs_url:
            attempts["page"] += 1
            if attempts["page"] == 1:
                return httpx.Response(
                    200,
                    headers={"content-type": "text/html; charset=utf-8"},
                    text="<html><body>Проверяем, что вы не робот</body></html>",
                )
            assert "eis_sid=solved_eis" in request.headers.get("cookie", "")
            html = (
                '<html><body><div class="notice-documents">'
                '<a href="https://zakupki.gov.ru/44fz/filestore/public/download/file.html?uid=777">'
                "ТЗ_закупки.pdf</a>"
                "</div></body></html>"
            )
            return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, text=html)
        if "/file.html" in url:
            return httpx.Response(
                200,
                headers={"content-type": "application/pdf"},
                content=b"%PDF-1.4 fake document content",
            )
        return httpx.Response(404)

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    import app.database as db_mod
    import app.documents.models as doc_models

    test_db_path = tmp_path / "eis_fallback.db"
    test_engine = create_engine(
        f"sqlite:///{test_db_path.as_posix()}",
        connect_args={"check_same_thread": False},
    )
    base_cls = getattr(db_mod, "Base", None) or getattr(doc_models, "Base", None)
    assert base_cls is not None, "Declarative Base not found"
    base_cls.metadata.create_all(bind=test_engine)
    TestingSessionLocal = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(db_mod, "engine", test_engine, raising=False)
    monkeypatch.setattr(db_mod, "SessionLocal", TestingSessionLocal, raising=False)
    monkeypatch.setattr(docs_mod, "SessionLocal", TestingSessionLocal, raising=False)
    db.close()
    db = TestingSessionLocal()

    docs_dir = tmp_path / "documents"
    docs_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(docs_mod, "EIS_DOCUMENTS_DIR", docs_dir)
    monkeypatch.setattr(docs_mod, "_create_eis_ssl_context", lambda: False)
    monkeypatch.setattr(
        docs_mod,
        "fetch_session_via_playwright",
        lambda target_url, **kwargs: ({"eis_sid": "solved_eis"}, "UA-EIS-PW"),
    )

    real_client_cls = httpx.Client

    class _PatchedClient(real_client_cls):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(docs_mod.httpx, "Client", _PatchedClient)

    try:
        metrics = docs_mod.collect_tender_documents(
            db,
            tender_id=None,
            tender_registry_number="0173100007026000001",
            card_url=card_url,
            enable_browser_fallback=True,
        )
        assert metrics["documents_found"] >= 1
        assert metrics["documents_downloaded"] >= 1
        cached_cookies, cached_ua = get_cached_session("eis_44fz")
        assert cached_cookies == {"eis_sid": "solved_eis"}
        assert cached_ua == "UA-EIS-PW"
    finally:
        db.close()
        test_engine.dispose()
        clear_session_cache()


def test_extract_zip_child_documents_filters_unsafe_paths_and_formats(monkeypatch, tmp_path):
    from pathlib import Path
    import zipfile
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.database import Base
    from app.documents.models import TenderDocumentDB
    import app.tenders.eis_documents as eis_docs

    docs_dir = tmp_path / "eis_docs"
    docs_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(eis_docs, "EIS_DOCUMENTS_DIR", docs_dir)

    archive_path = tmp_path / "bundle.zip"
    with zipfile.ZipFile(archive_path, "w") as zf:
        zf.writestr("../evil.txt", b"traversal")
        zf.writestr("script.exe", b"MZ-binary")
        zf.writestr("nested/spec.docx", b"valid specification text")

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine)
    session = SessionLocal()

    try:
        docs = eis_docs._extract_zip_child_documents(
            session,
            tender_id=None,
            archive_path=archive_path,
            parent_original_name="bundle.zip",
        )
        assert len(docs) == 1
        assert docs[0].original_name.endswith("spec.docx")
        assert Path(docs[0].file_path).exists()
        assert not (tmp_path / "evil.txt").exists()
        assert session.query(TenderDocumentDB).count() == 1
    finally:
        session.close()
        engine.dispose()
