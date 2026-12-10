from __future__ import annotations

import hashlib
import mimetypes
import re
import uuid
import zipfile
from datetime import datetime, timezone
from email.message import Message
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urljoin, urlsplit, urlunsplit

import httpx
from lxml import html

from app.documents.extraction_service import SUPPORTED_EXTENSIONS, extract_document_content
from app.documents.models import (
    EISTenderDocumentDB,
    EISTenderDocumentVersionDB,
    TenderDocumentDB,
)
from app.documents.persistence_service import save_document_with_chunks
from app.tenders.eis_44fz import _create_eis_ssl_context
from app.tenders.browser_session import (
    DEFAULT_BROWSER_UA,
    fetch_session_via_playwright,
    get_cached_session,
    looks_like_bot_challenge,
    store_cached_session,
)


EIS_DOCUMENTS_DIR = Path("data/documents")
EIS_BASE_URL = "https://zakupki.gov.ru"


def documents_page_url(card_url: str) -> str:
    """Build the EIS documents tab URL from the notice common-info URL."""
    parsed = urlsplit(card_url)
    if not parsed.scheme or not parsed.netloc:
        raise ValueError("Некорректная ссылка на карточку закупки ЕИС")
    path, count = re.subn(
        r"/common-info\.html$",
        "/documents.html",
        parsed.path,
        flags=re.IGNORECASE,
    )
    if count == 0:
        raise ValueError("Ссылка на карточку ЕИС не содержит common-info.html")
    return urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, ""))


def _clean(value: str | None) -> str:
    return " ".join((value or "").replace("\xa0", " ").split()).strip(" :\t\r\n")


def _class_tokens(node: Any) -> set[str]:
    return set((node.get("class") or "").split())


def _revision_metadata(header: Any, edition: Any) -> dict[str, Any]:
    header_text = _clean(" ".join(header.itertext())) if header is not None else ""
    classes = " ".join(sorted(_class_tokens(edition))) if edition is not None else ""
    normalized = re.sub(r"\s+", " ", header_text.casefold()).strip()

    published_at = None
    date_match = re.search(
        r"\b(\d{2}\.\d{2}\.\d{4})(?:\s+(\d{2}:\d{2})(?::(\d{2}))?)?",
        header_text,
    )
    if date_match:
        date_format = "%d.%m.%Y %H:%M:%S" if date_match.group(3) else (
            "%d.%m.%Y %H:%M" if date_match.group(2) else "%d.%m.%Y"
        )
        date_value = " ".join(part for part in date_match.groups() if part)
        try:
            published_at = datetime.strptime(date_value, date_format)
        except ValueError:
            published_at = None

    amendment_match = re.search(
        r"(?:изменени[ея]|поправк[аи])\s*(?:№|номер)?\s*(\d+)",
        header_text,
        re.IGNORECASE,
    )
    revision_match = re.search(
        r"(?:редакци[яи]|верси[яи])\s*(?:№|номер)?\s*(\d+)",
        header_text,
        re.IGNORECASE,
    )

    canonical = "|".join((
        normalized,
        classes,
        published_at.isoformat() if published_at else "",
        amendment_match.group(1) if amendment_match else "",
        revision_match.group(1) if revision_match else "",
    ))
    # Header content and its structural classes are stable across DOM reorderings.
    revision_id = "rev-" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]
    status = None
    for token in ("неактуальная", "утратила силу", "актуальная", "действующая"):
        if token in normalized:
            status = token
            break

    return {
        "source_revision_id": revision_id,
        "published_at": published_at.isoformat() if published_at else None,
        "amendment_number": amendment_match.group(1) if amendment_match else None,
        "revision_number": revision_match.group(1) if revision_match else None,
        "revision_status": status,
        "raw_header": header_text,
        "edition_classes": classes,
    }


def _edition_for_anchor(anchor: Any, document: Any) -> tuple[Any, Any]:
    """Find the closest edition wrapper and its header column."""
    ancestors = list(anchor.iterancestors())
    for candidate in ancestors:
        headers = candidate.xpath(
            ".//div[contains(concat(' ', normalize-space(@class), ' '), ' col-sm-6 ') "
            "and contains(concat(' ', normalize-space(@class), ' '), ' b-r ')]"
        )
        if headers:
            # The nearest enclosing edition that has the characteristic header column.
            return candidate, headers[0]

    notice_roots = document.xpath(
        "//*[contains(concat(' ', normalize-space(@class), ' '), ' notice-documents ')]"
    )
    if notice_roots:
        root = next((node for node in notice_roots if anchor in node.iterdescendants()), notice_roots[0])
        headers = root.xpath(
            ".//div[contains(concat(' ', normalize-space(@class), ' '), ' b-r ')]"
        )
        return root, headers[0] if headers else None
    return document, None


def parse_eis_documents_page(source: str | bytes, page_url: str) -> list[dict[str, Any]]:
    """
    Parse all EIS document links, including hidden rows and every notice edition.

    A successful empty result is possible only when the page contains the
    expected notice-documents section; malformed/unexpected pages raise ValueError
    so callers never mark the previous document set unavailable by accident.
    """
    if not source:
        raise ValueError("ЕИС вернула пустую страницу документов")
    try:
        document = html.fromstring(source)
    except (ValueError, TypeError) as exc:
        raise ValueError("Не удалось разобрать страницу документов ЕИС") from exc

    notice_roots = document.xpath(
        "//*[contains(concat(' ', normalize-space(@class), ' '), ' notice-documents ')]"
    )
    anchors = document.xpath(".//a[@href]")
    parsed: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    for anchor in anchors:
        href = (anchor.get("href") or "").strip()
        lowered = href.casefold()
        if "signview" in lowered or "listmodal" in lowered:
            continue
        parsed_url = urlsplit(urljoin(page_url, href))
        if not parsed_url.path.casefold().endswith("/file.html"):
            continue
        query = parse_qs(parsed_url.query)
        uid_values = query.get("uid") or query.get("UID")
        if not uid_values or not uid_values[0].strip():
            continue
        source_document_id = uid_values[0].strip()

        row = next(
            (node for node in anchor.iterancestors()
             if "attachment" in _class_tokens(node)),
            anchor,
        )
        edition, header = _edition_for_anchor(anchor, document)
        revision = _revision_metadata(header, edition)
        identity = (source_document_id, revision["source_revision_id"])
        if identity in seen:
            continue
        seen.add(identity)

        title = (
            _clean(anchor.get("title"))
            or _clean(anchor.get("aria-label"))
            or _clean(" ".join(anchor.itertext()))
            or _clean(" ".join(row.itertext()))
        )
        if not title:
            title = f"Документ ЕИС {source_document_id}"

        filename = anchor.get("download") or anchor.get("data-filename")
        if filename:
            title = _clean(filename) or title

        hidden = any(
            node.get("hidden") is not None
            or "display:none" in (node.get("style") or "").replace(" ", "").casefold()
            or "hidden" in _class_tokens(node)
            for node in [row, *list(row.iterancestors())[:3]]
        )

        metadata = {
            **revision,
            "hidden_in_source": bool(hidden),
            "source_href": href,
            "source_row_classes": " ".join(sorted(_class_tokens(row))),
        }
        parsed.append({
            "source_document_id": source_document_id,
            "title": title,
            "document_url": parsed_url.geturl(),
            "document_type": Path(title).suffix.lower().lstrip(".") or None,
            "published_at": (
                datetime.fromisoformat(revision["published_at"])
                if revision["published_at"] else None
            ),
            "source_revision_id": revision["source_revision_id"],
            "revision_url": parsed_url.geturl(),
            "metadata_json": metadata,
        })

    if not notice_roots and not parsed:
        raise ValueError("На странице ЕИС не найдена секция документов закупки")
    return parsed


def _content_disposition_filename(value: str | None) -> str | None:
    if not value:
        return None
    # RFC 5987 filename* takes precedence over legacy filename.
    match = re.search(r"""filename\*\s*=\s*(?:UTF-8''|[^']*'[^']*')?("?)([^;"]+)\1""", value, re.I)
    if match:
        candidate = unquote(match.group(2).strip().strip('"'))
        if candidate:
            return candidate
    message = Message()
    message["content-disposition"] = value
    candidate = message.get_filename()
    return candidate if candidate else None


def _safe_original_name(value: str | None) -> str:
    raw = (value or "eis-document").replace("\\", "/").split("/")[-1]
    raw = re.sub(r"[\x00-\x1f<>:\"|?*]", "_", raw).strip(" .")
    return raw[:240] or "eis-document"


def _detect_extension(content: bytes, original_name: str) -> str:
    lower = content[:512].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if content.startswith(b"%PDF-"):
        return ".pdf"
    if content.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return ".doc"
    if lower.startswith((b"<!doctype html", b"<html", b"<?xml")):
        if b"<html" in lower or b"<!doctype html" in lower:
            return ".html"

    suffix = Path(original_name).suffix.lower()
    if content.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(BytesIO(content)) as archive:
                names = set(archive.namelist())
            if "word/document.xml" in names:
                return ".docx"
        except (OSError, zipfile.BadZipFile):
            pass
        if suffix and re.fullmatch(r"\.[a-z0-9]{1,9}", suffix):
            return suffix
        return ".zip"

    if suffix and re.fullmatch(r"\.[a-z0-9]{1,9}", suffix):
        return suffix
    return mimetypes.guess_extension("application/octet-stream") or ".bin"


def _extract_zip_child_documents(
    db: Any,
    *,
    tender_id: int | None,
    archive_path: Path,
    parent_original_name: str,
    max_files: int = 25,
    max_total_bytes: int = 50 * 1024 * 1024,
) -> list[TenderDocumentDB]:
    """Безопасно извлекает поддерживаемые документы из ZIP-архива ЕИС."""
    extracted_docs: list[TenderDocumentDB] = []
    total_extracted_bytes = 0
    seen_members = 0
    base_dir = EIS_DOCUMENTS_DIR.resolve()
    base_dir.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(archive_path, "r") as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            raw_name = info.filename.replace("\\", "/")
            member_path = Path(raw_name)
            if member_path.is_absolute() or ".." in member_path.parts:
                continue
            seen_members += 1
            if seen_members > max_files:
                break
            if info.file_size > max_total_bytes:
                continue

            member_bytes = archive.read(info)
            if not member_bytes:
                continue
            total_extracted_bytes += len(member_bytes)
            if total_extracted_bytes > max_total_bytes:
                break

            child_name = _safe_original_name(f"{parent_original_name}:{member_path.name}")
            child_ext = _detect_extension(member_bytes, child_name)
            if child_ext not in SUPPORTED_EXTENSIONS:
                continue

            child_digest = hashlib.sha256(member_bytes).hexdigest()
            child_stored_path = (base_dir / f"{uuid.uuid4()}{child_ext}").resolve()
            if not str(child_stored_path).startswith(str(base_dir)):
                continue
            child_stored_path.write_bytes(member_bytes)

            child_doc = _create_tender_document(
                db,
                tender_id=tender_id,
                original_name=child_name,
                file_path=str(child_stored_path),
                file_hash=child_digest,
                extension=child_ext,
                size_bytes=len(member_bytes),
            )
            extracted_docs.append(child_doc)

    return extracted_docs


def _create_tender_document(
    db: Any,
    *,
    tender_id: int | None,
    original_name: str,
    file_path: str,
    file_hash: str,
    extension: str,
    size_bytes: int,
) -> TenderDocumentDB:
    existing = (
        db.query(TenderDocumentDB)
        .filter(
            TenderDocumentDB.tender_id == tender_id,
            TenderDocumentDB.file_hash == file_hash,
        )
        .first()
    )
    if existing is not None:
        return existing

    document_uuid = str(uuid.uuid4())
    document_data = {
        "document_id": document_uuid,
        "original_name": original_name,
        "file_path": file_path,
        "file_hash": file_hash,
        "detected_extension": extension,
        "size_bytes": size_bytes,
    }

    if extension in SUPPORTED_EXTENSIONS:
        try:
            extracted = extract_document_content(file_path)
            if extracted.get("blocks"):
                return save_document_with_chunks(
                    db,
                    document_data,
                    extracted["blocks"],
                    tender_id=tender_id,
                )
            extraction_error = "В документе не найден текст для обработки."
            processing_status = "Ошибка извлечения"
        except Exception as exc:
            db.rollback()
            extraction_error = f"{type(exc).__name__}: {exc}"[:2000]
            processing_status = "Ошибка извлечения"
    else:
        extraction_error = f"Формат {extension} сохранён без извлечения текста."
        processing_status = "Формат не поддерживается"

    record = TenderDocumentDB(
        document_uuid=document_uuid,
        tender_id=tender_id,
        original_name=original_name,
        file_path=file_path,
        file_hash=file_hash,
        detected_extension=extension,
        size_bytes=size_bytes,
        processing_status=processing_status,
        extraction_error=extraction_error,
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return record


def collect_tender_documents(
    db: Any,
    *,
    tender_id: int | None,
    tender_registry_number: str,
    card_url: str,
    timeout: float = 30.0,
    transport: httpx.BaseTransport | None = None,
    enable_browser_fallback: bool = True,
) -> dict[str, int]:
    """Collect source documents and immutable revision records for one tender."""
    metrics = {"documents_found": 0, "documents_downloaded": 0, "documents_failed": 0, "documents_skipped": 0}
    page_url = documents_page_url(card_url)

    cookies, user_agent = get_cached_session("eis_44fz")
    active_ua = user_agent or DEFAULT_BROWSER_UA

    with httpx.Client(
        verify=_create_eis_ssl_context(),
        timeout=timeout,
        follow_redirects=True,
        transport=transport,
        headers={"User-Agent": active_ua},
        cookies=cookies or None,
    ) as client:
        page_response = client.get(page_url)
        page_response.raise_for_status()
        content_type = page_response.headers.get("content-type", "").casefold()
        if "text/html" not in content_type and "application/xhtml+xml" not in content_type:
            raise ValueError(f"Неожиданный тип страницы документов ЕИС: {content_type or 'не указан'}")

        if (
            enable_browser_fallback
            and transport is None
            and looks_like_bot_challenge(page_response.text)
        ):
            fresh_cookies, fresh_ua = fetch_session_via_playwright(
                str(page_response.url) if page_response.url else page_url,
                timeout_ms=max(int(timeout * 1000), 30000),
                user_agent=active_ua,
            )
            if fresh_cookies:
                store_cached_session(fresh_cookies, fresh_ua, scope="eis_44fz")
                client.cookies.update(fresh_cookies)
                client.headers["User-Agent"] = fresh_ua or active_ua
                page_response = client.get(page_url)
                page_response.raise_for_status()
                content_type = page_response.headers.get("content-type", "").casefold()
                if "text/html" not in content_type and "application/xhtml+xml" not in content_type:
                    raise ValueError(f"Неожиданный тип страницы документов ЕИС: {content_type or 'не указан'}")

        attachments = parse_eis_documents_page(page_response.text, str(page_response.url))

        metrics["documents_found"] = len(attachments)
        seen_source_ids = {item["source_document_id"] for item in attachments}
        now = datetime.now(timezone.utc).replace(tzinfo=None)

        for item in attachments:
            eis_document = (
                db.query(EISTenderDocumentDB)
                .filter_by(
                    tender_registry_number=tender_registry_number,
                    source_document_id=item["source_document_id"],
                )
                .first()
            )
            if eis_document is None:
                eis_document = EISTenderDocumentDB(
                    tender_id=tender_id,
                    tender_registry_number=tender_registry_number,
                    source_document_id=item["source_document_id"],
                    title=item["title"],
                    document_url=item["document_url"],
                    document_type=item["document_type"],
                    published_at=item["published_at"],
                    metadata_json=item["metadata_json"],
                )
                db.add(eis_document)
                db.commit()
                db.refresh(eis_document)
            else:
                eis_document.tender_id = tender_id
                eis_document.title = item["title"]
                eis_document.document_url = item["document_url"]
                eis_document.document_type = item["document_type"]
                eis_document.published_at = item["published_at"]
                eis_document.is_available = True
                eis_document.last_seen_at = now
                eis_document.metadata_json = item["metadata_json"]
                db.commit()

            existing_version = (
                db.query(EISTenderDocumentVersionDB)
                .filter_by(
                    eis_document_id=eis_document.id,
                    source_revision_id=item["source_revision_id"],
                )
                .order_by(EISTenderDocumentVersionDB.id.desc())
                .first()
            )
            if (
                existing_version is not None
                and existing_version.download_status == "downloaded"
                and existing_version.content_hash
                and existing_version.file_path
                and Path(existing_version.file_path).is_file()
            ):
                metrics["documents_skipped"] += 1
                continue

            version = existing_version
            if version is None:
                version = EISTenderDocumentVersionDB(
                    eis_document_id=eis_document.id,
                    source_revision_id=item["source_revision_id"],
                    revision_url=item["revision_url"],
                    download_status="pending",
                    metadata_json=item["metadata_json"],
                )
                db.add(version)
                db.commit()
                db.refresh(version)
            else:
                version.revision_url = item["revision_url"]
                version.download_status = "pending"
                version.download_error = None
                version.metadata_json = item["metadata_json"]
                db.commit()

            try:
                file_response = client.get(item["document_url"])
                file_response.raise_for_status()
                content = file_response.content
                if not content:
                    raise ValueError("ЕИС вернула пустой файл")

                original_name = _safe_original_name(
                    _content_disposition_filename(file_response.headers.get("content-disposition"))
                    or item["title"]
                )
                extension = _detect_extension(content, original_name)
                digest = hashlib.sha256(content).hexdigest()
                EIS_DOCUMENTS_DIR.mkdir(parents=True, exist_ok=True)
                stored_path = EIS_DOCUMENTS_DIR / f"{uuid.uuid4()}{extension}"
                stored_path.write_bytes(content)

                processed_document = _create_tender_document(
                    db,
                    tender_id=tender_id,
                    original_name=original_name,
                    file_path=str(stored_path),
                    file_hash=digest,
                    extension=extension,
                    size_bytes=len(content),
                )
                if extension == ".zip":
                    _extract_zip_child_documents(
                        db,
                        tender_id=tender_id,
                        archive_path=stored_path,
                        parent_original_name=original_name,
                    )

                version.content_hash = digest
                version.file_path = str(stored_path)
                version.detected_extension = extension
                version.size_bytes = len(content)
                version.download_status = "downloaded"
                version.download_error = None
                version.downloaded_at = datetime.now(timezone.utc).replace(tzinfo=None)
                version.tender_document_id = processed_document.id
                db.commit()
                metrics["documents_downloaded"] += 1

            except Exception as exc:
                db.rollback()
                # Re-fetch after rollback because the current ORM instance may be expired.
                version = db.get(EISTenderDocumentVersionDB, version.id)
                if version is not None:
                    version.download_status = "failed"
                    version.download_error = f"{type(exc).__name__}: {exc}"[:2000]
                    db.commit()
                metrics["documents_failed"] += 1

        # Reconciliation is safe only after the page was fetched and fully parsed.
        for old_document in (
            db.query(EISTenderDocumentDB)
            .filter_by(tender_registry_number=tender_registry_number, is_available=True)
            .all()
        ):
            if old_document.source_document_id not in seen_source_ids:
                old_document.is_available = False
                old_document.last_seen_at = now
        db.commit()

    return metrics


def collect_documents_for_discovered_tenders(
    db: Any,
    items: list[dict[str, Any]],
    saved: list[Any],
) -> dict[str, int]:
    """Best-effort document collection; failures never change tender-search status."""
    totals = {
        "documents_found": 0,
        "documents_downloaded": 0,
        "documents_failed": 0,
        "documents_skipped": 0,
        "tenders_document_collection_failed": 0,
    }
    saved_by_id = {
        tender.tender_id: tender
        for tender, _status in saved
        if tender is not None and getattr(tender, "tender_id", None)
    }
    for item in items:
        card_url = item.get("card_url")
        tender = saved_by_id.get(item.get("tender_id"))
        if not card_url or tender is None:
            continue
        try:
            result = collect_tender_documents(
                db,
                tender_id=tender.id,
                tender_registry_number=tender.tender_id,
                card_url=card_url,
            )
            for key in ("documents_found", "documents_downloaded", "documents_failed", "documents_skipped"):
                totals[key] += result[key]
            if result["documents_failed"]:
                totals["tenders_document_collection_failed"] += 1
        except Exception:
            db.rollback()
            totals["documents_failed"] += 1
            totals["tenders_document_collection_failed"] += 1
    return totals
