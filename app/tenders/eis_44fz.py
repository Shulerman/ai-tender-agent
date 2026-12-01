from __future__ import annotations

import re
import ssl
from pathlib import Path
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import parse_qs, urljoin, urlparse

import httpx
from lxml import html


EIS_SEARCH_URL = "https://zakupki.gov.ru/epz/order/extendedsearch/results.html"
ENTRY_CLASS = "search-registry-entry-block"

def _create_eis_ssl_context() -> ssl.SSLContext:
    """Use default trusted CAs plus the verified Russian EIS root CA."""
    ca_file = Path(__file__).resolve().parents[2] / "certs" / "russian_trusted_root_ca.pem"
    if not ca_file.is_file():
        raise FileNotFoundError(f"EIS CA certificate not found: {ca_file}")
    context = ssl.create_default_context()
    context.load_verify_locations(cafile=str(ca_file))
    return context


def _clean(value: str | None) -> str:
    return " ".join((value or "").replace("\xa0", " ").split()).strip(" :\t\r\n")


def _field(block: Any, label: str) -> str | None:
    expected = label.casefold()

    for node in block.iter():
        node_text = _clean(node.text_content() if hasattr(node, "text_content") else node.text)
        if node_text.rstrip(":").casefold() != expected:
            continue

        siblings = node.xpath("following-sibling::*[1]")
        if siblings:
            value = _clean(siblings[0].text_content())
            if value:
                return value

        parent = node.getparent()
        if parent is not None:
            parent_text = _clean(parent.text_content())
            prefix = re.compile(r"^\s*" + re.escape(label) + r"\s*:?\s*", re.IGNORECASE)
            value = _clean(prefix.sub("", parent_text, count=1))
            if value and value.casefold() != expected:
                return value

    return None


def _tender_id(block: Any) -> str | None:
    for href in block.xpath(".//@href"):
        parsed = urlparse(href)
        values = parse_qs(parsed.query)
        for key in ("regNumber", "regnumber"):
            found = values.get(key)
            if found and found[0].strip():
                return found[0].strip()

    return None


def _card_url(block: Any) -> str | None:
    for href in block.xpath(".//@href"):
        parsed = urlparse(href)
        if "/epz/order/notice/" not in parsed.path or not parsed.path.casefold().endswith("/common-info.html"):
            continue
        return urljoin("https://zakupki.gov.ru", href)
    return None


def _price(value: str | None) -> float | None:
    if not value:
        return None

    match = re.search(r"(?<!\d)(\d[\d\s\u00a0]*(?:[,.]\d{1,2})?)(?!\d)", value)
    if not match:
        return None

    normalized = re.sub(r"[\s\u00a0]", "", match.group(1)).replace(",", ".")
    try:
        result = Decimal(normalized)
    except InvalidOperation:
        return None

    if not result.is_finite() or result < 0:
        return None
    return float(result)


def parse_search_results(source: str | bytes) -> list[dict[str, Any]]:
    """Parse 44-FZ search-result blocks into Tender-compatible dictionaries."""
    if not source:
        return []

    try:
        document = html.fromstring(source)
    except (ValueError, TypeError):
        return []

    blocks = document.xpath(
        "//*[contains(concat(' ', normalize-space(@class), ' '), "
        "' search-registry-entry-block ')]"
    )

    results: list[dict[str, Any]] = []
    seen: set[str] = set()

    for block in blocks:
        tender_id = _tender_id(block)
        title = _field(block, "Объект закупки")

        if not title:
            headings = block.xpath(".//h1|.//h2|.//h3")
            title = _clean(headings[0].text_content()) if headings else None

        if not tender_id or not title or tender_id in seen:
            continue

        item: dict[str, Any] = {
            "tender_id": tender_id,
            "title": title,
            "law": "44-ФЗ",
        }
        card_url = _card_url(block)
        if card_url:
            item["card_url"] = card_url

        customer = _field(block, "Заказчик")
        if customer:
            item["customer"] = customer

        price = _price(_field(block, "Начальная цена"))
        if price is not None:
            item["price"] = price

        results.append(item)
        seen.add(tender_id)

    return results


class EIS44FZClient:
    """Client for the public EIS 44-FZ HTML search interface."""

    def __init__(
        self,
        *,
        base_url: str = EIS_SEARCH_URL,
        timeout: float = 20.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if timeout <= 0:
            raise ValueError("timeout must be positive")

        self.base_url = base_url
        self.timeout = timeout
        self.transport = transport

    def search(self, query: str | None = None, *, page: int = 1) -> list[dict[str, Any]]:
        if page < 1:
            raise ValueError("page must be greater than or equal to 1")

        params = {
            "fz44": "on",
            "pageNumber": str(page),
        }
        if query and query.strip():
            params["searchString"] = query.strip()

        with httpx.Client(
            verify=_create_eis_ssl_context(),
            timeout=self.timeout,
            follow_redirects=True,
            transport=self.transport,
            headers={"User-Agent": "AI-Tender-Agent/1.0"},
        ) as client:
            response = client.get(self.base_url, params=params)
            response.raise_for_status()

        content_type = response.headers.get("content-type", "").casefold()
        if "text/html" not in content_type and "application/xhtml+xml" not in content_type:
            raise ValueError(f"Unexpected EIS response content type: {content_type or 'missing'}")

        return parse_search_results(response.text)


def import_results(db: Any, items: list[dict[str, Any]]) -> list[Any]:
    """Persist normalized results through the existing tender upsert service."""
    from app.tenders.service import upsert_tender

    saved = []
    for item in items:
        if not item.get("tender_id") or not item.get("title"):
            continue
        # Do not pass absent fields as None: upsert_tender treats explicit None
        # as an instruction to clear an existing value.
        payload = {
            key: value
            for key, value in item.items()
            if value is not None and key != "card_url"
        }
        saved.append(upsert_tender(db, payload))
    return saved
