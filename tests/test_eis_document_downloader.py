import hashlib
from pathlib import Path

import httpx
import pytest

import uuid

from app.database import SessionLocal, TenderDB
from app.documents.models import (
    EISTenderDocumentDB,
    EISTenderDocumentVersionDB,
    TenderDocumentDB,
)
from app.tenders import eis_documents
from app.tenders.eis_44fz import parse_search_results


@pytest.fixture
def eis_test_records():
    db = SessionLocal()
    suffix = uuid.uuid4().hex
    tender = TenderDB(tender_id=f"eis-downloader-{suffix}", title="Тестовая закупка")
    db.add(tender)
    db.commit()
    db.refresh(tender)
    document = EISTenderDocumentDB(
        tender_id=tender.id,
        tender_registry_number=tender.tender_id,
        source_document_id="OLD-UID",
        title="Старый документ",
        document_url="https://example.test/old",
    )
    db.add(document)
    db.commit()
    db.refresh(document)
    try:
        yield db, tender, document
    finally:
        db.query(EISTenderDocumentVersionDB).filter_by(eis_document_id=document.id).delete(
            synchronize_session=False
        )
        db.query(EISTenderDocumentDB).filter_by(id=document.id).delete(
            synchronize_session=False
        )
        db.query(TenderDocumentDB).filter_by(tender_id=tender.id).delete(
            synchronize_session=False
        )
        db.query(TenderDB).filter_by(id=tender.id).delete(synchronize_session=False)
        db.commit()
        db.close()


def test_search_parser_returns_card_url_without_changing_tender_payload():
    source = """
    <div class="search-registry-entry-block">
      <a href="/epz/order/notice/ea44/view/common-info.html?regNumber=0123456789">Карточка</a>
      <h2>Поставка оборудования</h2>
      <div>Объект закупки: <span>Поставка оборудования</span></div>
    </div>
    """
    result = parse_search_results(source)
    assert result[0]["tender_id"] == "0123456789"
    assert result[0]["card_url"] == (
        "https://zakupki.gov.ru/epz/order/notice/ea44/view/common-info.html?regNumber=0123456789"
    )


def test_documents_page_parser_includes_hidden_rows_and_distinct_revisions():
    source = """
    <html><body>
      <div class="notice-documents">
        <div class="col-sm-6 b-r">Размещение документации 01.11.2026 10:30 Редакция № 1</div>
        <div class="col-sm-6">
          <div class="attachment"><a href="/44fz/filestore/public/1.0/download/priz/file.html?uid=UID-A">Техническое задание.pdf</a></div>
          <div class="attachment" style="display:none">
            <a href="/44fz/filestore/public/1.0/download/priz/file.html?uid=UID-HIDDEN">Скрытый файл.docx</a>
          </div>
        </div>
      </div>
      <div class="notice-documents">
        <div class="col-sm-6 b-r">Изменение № 2 03.11.2026 12:00 Редакция № 2</div>
        <div class="col-sm-6">
          <div class="attachment"><a href="/44fz/filestore/public/1.0/download/priz/file.html?uid=UID-A">Техническое задание.pdf</a></div>
          <div class="attachment"><a href="/epz/order/notice/signview/ep/listModal.html?uid=SIGN">Подпись</a></div>
        </div>
      </div>
    </body></html>
    """
    parsed = eis_documents.parse_eis_documents_page(
        source,
        "https://zakupki.gov.ru/epz/order/notice/ea44/view/documents.html?regNumber=123",
    )
    assert len(parsed) == 3
    assert {item["source_document_id"] for item in parsed} == {
        "UID-A", "UID-HIDDEN"
    }
    revisions = {
        item["source_revision_id"]
        for item in parsed
        if item["source_document_id"] == "UID-A"
    }
    assert len(revisions) == 2
    hidden = next(item for item in parsed if item["source_document_id"] == "UID-HIDDEN")
    assert hidden["metadata_json"]["hidden_in_source"] is True
    assert all(item["document_url"].startswith("https://zakupki.gov.ru/") for item in parsed)


def test_documents_parser_rejects_unexpected_page_to_prevent_false_reconciliation():
    with pytest.raises(ValueError, match="не найдена секция"):
        eis_documents.parse_eis_documents_page(
            "<html><body>Сервис временно недоступен</body></html>",
            "https://zakupki.gov.ru/documents.html",
        )


def test_documents_page_url_preserves_notice_query():
    assert eis_documents.documents_page_url(
        "https://zakupki.gov.ru/epz/order/notice/ea44/view/common-info.html?regNumber=123"
    ) == (
        "https://zakupki.gov.ru/epz/order/notice/ea44/view/documents.html?regNumber=123"
    )


def test_filename_rfc5987_and_arbitrary_extension_detection():
    name = eis_documents._content_disposition_filename(
        "attachment; filename=old.txt; filename*=UTF-8''%D0%A2%D0%B5%D1%81%D1%82.bin"
    )
    assert name == "Тест.bin"
    assert eis_documents._safe_original_name(r"..\\folder\\evil.bin") == "evil.bin"
    assert eis_documents._detect_extension(b"arbitrary", "payload.bin") == ".bin"


def test_collect_downloads_original_and_skips_same_revision(
    eis_test_records, tmp_path, monkeypatch
):
    db, tender, eis_document = eis_test_records
    monkeypatch.setattr(eis_documents, "EIS_DOCUMENTS_DIR", tmp_path)
    monkeypatch.setattr(eis_documents, "_create_eis_ssl_context", lambda: True)

    page_html = """
    <html><body><div class="notice-documents">
      <div class="col-sm-6 b-r">Размещение 01.11.2026 10:30 Редакция № 1</div>
      <div class="col-sm-6"><div class="attachment">
        <a href="/44fz/filestore/public/1.0/download/priz/file.html?uid=UID-NEW">Исходный файл.bin</a>
      </div></div>
    </div></body></html>
    """
    file_bytes = b"arbitrary EIS binary"
    requests = []

    def handler(request):
        requests.append(request.url.path)
        if request.url.path.endswith("/documents.html"):
            return httpx.Response(
                200,
                text=page_html,
                headers={"content-type": "text/html; charset=utf-8"},
                request=request,
            )
        return httpx.Response(
            200,
            content=file_bytes,
            headers={
                "content-type": "application/octet-stream",
                "content-disposition": "attachment; filename*=UTF-8''source.bin",
            },
            request=request,
        )

    transport = httpx.MockTransport(handler)
    first = eis_documents.collect_tender_documents(
        db,
        tender_id=tender.id,
        tender_registry_number=tender.tender_id,
        card_url="https://zakupki.gov.ru/epz/order/notice/ea44/view/common-info.html?regNumber=123",
        transport=transport,
    )
    assert first["documents_found"] == 1
    assert first["documents_downloaded"] == 1
    assert first["documents_failed"] == 0

    version = (
        db.query(EISTenderDocumentVersionDB)
        .filter_by(
            eis_document_id=db.query(EISTenderDocumentDB)
            .filter_by(tender_registry_number=tender.tender_id, source_document_id="UID-NEW")
            .one().id
        )
        .one()
    )
    assert version.download_status == "downloaded"
    assert version.content_hash == hashlib.sha256(file_bytes).hexdigest()
    assert Path(version.file_path).read_bytes() == file_bytes

    second = eis_documents.collect_tender_documents(
        db,
        tender_id=tender.id,
        tender_registry_number=tender.tender_id,
        card_url="https://zakupki.gov.ru/epz/order/notice/ea44/view/common-info.html?regNumber=123",
        transport=transport,
    )
    assert second["documents_skipped"] == 1
    assert requests.count("/44fz/filestore/public/1.0/download/priz/file.html") == 1
    processed = db.get(TenderDocumentDB, version.tender_document_id)
    assert processed.processing_status == "Формат не поддерживается"
    assert "извлечения текста" in processed.extraction_error


def test_failed_page_fetch_does_not_mark_existing_documents_unavailable(
    eis_test_records, monkeypatch
):
    db, tender, document = eis_test_records
    monkeypatch.setattr(eis_documents, "_create_eis_ssl_context", lambda: True)

    def handler(request):
        return httpx.Response(
            200,
            text="<html><body>Сервис недоступен</body></html>",
            headers={"content-type": "text/html"},
            request=request,
        )

    with pytest.raises(ValueError):
        eis_documents.collect_tender_documents(
            db,
            tender_id=tender.id,
            tender_registry_number=document.tender_registry_number,
            card_url="https://zakupki.gov.ru/epz/order/notice/ea44/view/common-info.html?regNumber=123",
            transport=httpx.MockTransport(handler),
        )
    db.refresh(document)
    assert document.is_available is True



def test_import_results_does_not_pass_card_url_to_tender_upsert(monkeypatch):
    from app.tenders import service as tender_service
    from app.tenders.eis_44fz import import_results

    captured = {}

    def fake_upsert(db, payload):
        captured.update(payload)
        return ("saved-tender", "created")

    monkeypatch.setattr(tender_service, "upsert_tender", fake_upsert)
    import_results(
        object(),
        [{
            "tender_id": "123",
            "title": "Тест",
            "law": "44-ФЗ",
            "card_url": "https://zakupki.gov.ru/card",
        }],
    )
    assert captured == {"tender_id": "123", "title": "Тест", "law": "44-ФЗ"}


def test_one_failed_file_does_not_stop_other_files(
    eis_test_records, tmp_path, monkeypatch
):
    db, tender, _old_document = eis_test_records
    monkeypatch.setattr(eis_documents, "EIS_DOCUMENTS_DIR", tmp_path)
    monkeypatch.setattr(eis_documents, "_create_eis_ssl_context", lambda: True)

    page_html = """
    <html><body><div class="notice-documents">
      <div class="col-sm-6 b-r">Размещение 01.11.2026 10:30 Редакция № 1</div>
      <div class="col-sm-6">
        <div class="attachment"><a href="/44fz/filestore/public/1.0/download/priz/file.html?uid=UID-BAD">bad.bin</a></div>
        <div class="attachment"><a href="/44fz/filestore/public/1.0/download/priz/file.html?uid=UID-GOOD">good.bin</a></div>
      </div>
    </div></body></html>
    """

    def handler(request):
        if request.url.path.endswith("/documents.html"):
            return httpx.Response(
                200, text=page_html,
                headers={"content-type": "text/html"}, request=request
            )
        if request.url.params.get("uid") == "UID-BAD":
            return httpx.Response(503, text="temporary failure", request=request)
        return httpx.Response(
            200, content=b"good file",
            headers={"content-type": "application/octet-stream"}, request=request
        )

    metrics = eis_documents.collect_tender_documents(
        db,
        tender_id=tender.id,
        tender_registry_number=tender.tender_id,
        card_url="https://zakupki.gov.ru/epz/order/notice/ea44/view/common-info.html?regNumber=123",
        transport=httpx.MockTransport(handler),
    )
    assert metrics["documents_found"] == 2
    assert metrics["documents_downloaded"] == 1
    assert metrics["documents_failed"] == 1

    rows = (
        db.query(EISTenderDocumentDB)
        .filter(EISTenderDocumentDB.tender_registry_number == tender.tender_id)
        .all()
    )
    by_uid = {row.source_document_id: row for row in rows}
    versions = {
        row.eis_document_id: row
        for row in db.query(EISTenderDocumentVersionDB).all()
        if row.eis_document_id in {by_uid["UID-BAD"].id, by_uid["UID-GOOD"].id}
    }
    assert versions[by_uid["UID-BAD"].id].download_status == "failed"
    assert versions[by_uid["UID-GOOD"].id].download_status == "downloaded"


def test_extract_zip_child_documents_filters_and_blocks_traversal(tmp_path, monkeypatch, eis_test_records):
    import io
    import zipfile

    db, tender, _ = eis_test_records
    target_dir = tmp_path / "eis_docs"
    monkeypatch.setattr(eis_documents, "EIS_DOCUMENTS_DIR", target_dir)

    archive_path = tmp_path / "bundle.zip"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("spec/tz.html", "<html><body><p>Техническое задание из архива</p></body></html>")
        zf.writestr("../../outside.html", "<html><body><p>Traversal attempt</p></body></html>")
        zf.writestr("notes.bin", b"\x00\x01\x02")
    archive_path.write_bytes(buf.getvalue())

    created = eis_documents._extract_zip_child_documents(
        db,
        tender_id=tender.id,
        archive_path=archive_path,
        parent_original_name="bundle.zip",
    )

    assert len(created) == 1
    assert created[0].tender_id == tender.id
    assert created[0].detected_extension == ".html"
    assert not (tmp_path / "outside.html").exists()
