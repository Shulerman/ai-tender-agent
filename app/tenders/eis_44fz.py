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


_DEFAULT_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_SESSION_CACHE: dict[str, Any] = {
    "cookies": {},
    "user_agent": _DEFAULT_BROWSER_UA,
}


def _looks_like_anubis_challenge(html_text: str) -> bool:
    if not html_text:
        return False
    return "anubis_challenge" in html_text or "Проверяем, что вы не робот" in html_text


def _fetch_eis_session_via_playwright(target_url: str, timeout_ms: int = 45000) -> tuple[dict[str, str], str]:
    """Solve Anubis challenge in headless Chromium and return (cookies_dict, user_agent)."""
    from playwright.sync_api import sync_playwright

    ua = _DEFAULT_BROWSER_UA
    cookies_dict: dict[str, str] = {}

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            context = browser.new_context(user_agent=ua, ignore_https_errors=True)
            page = context.new_page()
            page.goto(target_url, wait_until="domcontentloaded", timeout=timeout_ms)
            try:
                page.wait_for_function(
                    """() => {
                        const hasBlocks = document.querySelectorAll('.search-registry-entry-block').length > 0;
                        const noAnubis = !document.getElementById('anubis_challenge');
                        return hasBlocks || (noAnubis && document.readyState === 'complete');
                    }""",
                    timeout=30000,
                )
            except Exception:
                pass
            page.wait_for_timeout(1500)
            for cookie in context.cookies():
                name = cookie.get("name")
                value = cookie.get("value")
                if name and value is not None:
                    cookies_dict[str(name)] = str(value)
        finally:
            browser.close()

    return cookies_dict, ua


class EIS44FZClient:
    """Client for the public EIS 44-FZ HTML search interface."""

    def __init__(
        self,
        *,
        base_url: str = EIS_SEARCH_URL,
        timeout: float = 20.0,
        transport: httpx.BaseTransport | None = None,
        enable_browser_fallback: bool = True,
    ) -> None:
        if timeout <= 0:
            raise ValueError("timeout must be positive")

        self.base_url = base_url
        self.timeout = timeout
        self.transport = transport
        self.enable_browser_fallback = enable_browser_fallback

    def _request_html(self, params: dict[str, str]) -> str:
        cookies = dict(_SESSION_CACHE.get("cookies") or {})
        user_agent = str(_SESSION_CACHE.get("user_agent") or _DEFAULT_BROWSER_UA)

        with httpx.Client(
            verify=_create_eis_ssl_context(),
            timeout=self.timeout,
            follow_redirects=True,
            transport=self.transport,
            headers={"User-Agent": user_agent},
            cookies=cookies or None,
        ) as client:
            response = client.get(self.base_url, params=params)
            response.raise_for_status()

        content_type = response.headers.get("content-type", "").casefold()
        if "text/html" not in content_type and "application/xhtml+xml" not in content_type:
            raise ValueError(f"Unexpected EIS response content type: {content_type or 'missing'}")

        html_text = response.text
        if (
            self.enable_browser_fallback
            and self.transport is None
            and _looks_like_anubis_challenge(html_text)
        ):
            target_url = str(response.url) if response.url else self.base_url
            fresh_cookies, fresh_ua = _fetch_eis_session_via_playwright(
                target_url,
                timeout_ms=max(int(self.timeout * 1000), 30000),
            )
            if fresh_cookies:
                _SESSION_CACHE["cookies"] = fresh_cookies
                _SESSION_CACHE["user_agent"] = fresh_ua
                with httpx.Client(
                    verify=_create_eis_ssl_context(),
                    timeout=self.timeout,
                    follow_redirects=True,
                    transport=self.transport,
                    headers={"User-Agent": fresh_ua},
                    cookies=fresh_cookies,
                ) as retry_client:
                    retry_resp = retry_client.get(self.base_url, params=params)
                    retry_resp.raise_for_status()
                retry_ct = retry_resp.headers.get("content-type", "").casefold()
                if "text/html" not in retry_ct and "application/xhtml+xml" not in retry_ct:
                    raise ValueError(f"Unexpected EIS response content type: {retry_ct or 'missing'}")
                html_text = retry_resp.text

        return html_text

    def search(
        self,
        query: str | None = None,
        *,
        page: int = 1,
        region: str | None = None,
    ) -> list[dict[str, Any]]:
        if page < 1:
            raise ValueError("page must be greater than or equal to 1")

        params = {
            "fz44": "on",
            "pageNumber": str(page),
        }
        normalized_query = query.strip() if isinstance(query, str) and query.strip() else None
        if normalized_query:
            params["searchString"] = normalized_query

        normalized_region = region.strip() if isinstance(region, str) and region.strip() else None
        if normalized_region:
            params["regionFilter"] = normalized_region

        html_text = self._request_html(params)
        items = parse_search_results(html_text)
        if not normalized_region:
            return items

        needle = normalized_region.casefold()
        return [
            item
            for item in items
            if not item.get("region") or needle in str(item["region"]).casefold()
        ]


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
