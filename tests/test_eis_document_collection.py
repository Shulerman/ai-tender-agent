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