"""Client and parser for public procurement search on berezka.roseltorg.ru."""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urljoin
from app.tenders.browser_session import (
    DEFAULT_BROWSER_UA,
    fetch_session_via_playwright,
    get_cached_session,
    looks_like_bot_challenge,
    store_cached_session,
)

import httpx
from html.parser import HTMLParser

BEREZKA_BASE_URL = "https://berezka.roseltorg.ru"
BEREZKA_SEARCH_URL = "https://berezka.roseltorg.ru/api/v1/purchases"

_DEFAULT_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _clean(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def _parse_price(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if value >= 0 else None
    raw = _clean(value)
    s = "".join(ch for ch in raw if ch.isdigit() or ch in (",", ".")).strip(",.")
    if not s:
        return None
    has_comma = "," in s
    has_dot = "." in s
    if has_comma and has_dot:
        sep = "," if s.rfind(",") > s.rfind(".") else "."
        left, right = s.rsplit(sep, 1)
        w = "".join(c for c in left if c.isdigit())
        f = "".join(c for c in right if c.isdigit())
        s = f"{w}.{f}" if f else w
    elif has_comma:
        left, right = s.rsplit(",", 1)
        w = "".join(c for c in left if c.isdigit())
        f = "".join(c for c in right if c.isdigit())
        s = f"{w}.{f}" if 1 <= len(f) <= 2 else f"{w}{f}"
    elif s.count(".") > 1:
        left, right = s.rsplit(".", 1)
        w = "".join(c for c in left if c.isdigit())
        f = "".join(c for c in right if c.isdigit())
        s = f"{w}.{f}" if 1 <= len(f) <= 2 else f"{w}{f}"
    try:
        num = float(s)
    except ValueError:
        return None
    return num if num >= 0 else None


def _extract_records_from_json(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if isinstance(payload, dict):
        for key in ("items", "results", "data", "records", "purchases", "content"):
            val = payload.get(key)
            if isinstance(val, list):
                return [row for row in val if isinstance(row, dict)]
            if isinstance(val, dict):
                nested = _extract_records_from_json(val)
                if nested:
                    return nested
    return []


def _normalize_record(record: dict[str, Any], base_url: str) -> dict[str, Any] | None:
    tender_id = _clean(
        record.get("tender_id")
        or record.get("id")
        or record.get("purchase_number")
        or record.get("number")
        or record.get("reg_number")
    )
    title = _clean(
        record.get("title")
        or record.get("name")
        or record.get("subject")
        or record.get("purchase_name")
    )
    if not tender_id or not title:
        return None

    item: dict[str, Any] = {
        "tender_id": tender_id,
        "title": title,
        "source": "Берёзка, Росэлторг",
    }

    raw_url = record.get("card_url") or record.get("url") or record.get("link")
    if raw_url:
        item["card_url"] = urljoin(base_url, _clean(raw_url))

    customer = _clean(
        record.get("customer")
        or record.get("customer_name")
        or record.get("organizer")
        or record.get(" заказчик")
    )
    if customer:
        item["customer"] = customer

    region = _clean(record.get("region") or record.get("region_name") or record.get("subject_rf"))
    if region:
        item["region"] = region

    price = _parse_price(
        record.get("price")
        if record.get("price") is not None
        else (record.get("initial_price") or record.get("nmck") or record.get("max_price"))
    )
    if price is not None:
        item["price"] = price

    return item


def parse_berezka_results(
    source: str | bytes | dict[str, Any] | list[Any],
    *,
    base_url: str = BEREZKA_BASE_URL,
) -> list[dict[str, Any]]:
    """Parse JSON or HTML search output from berezka.roseltorg.ru into normalized items."""
    seen: set[str] = set()
    results: list[dict[str, Any]] = []

    if isinstance(source, (dict, list)):
        records = _extract_records_from_json(source)
        for rec in records:
            item = _normalize_record(rec, base_url=base_url)
            if item and item["tender_id"] not in seen:
                seen.add(item["tender_id"])
                results.append(item)
        return results

    raw_text = source.decode("utf-8", errors="replace") if isinstance(source, bytes) else str(source)
    stripped = raw_text.strip()
    if not stripped:
        return []

    if stripped.startswith(("{", "[")):
        try:
            parsed_json = json.loads(stripped)
        except json.JSONDecodeError:
            parsed_json = None
        if parsed_json is not None:
            return parse_berezka_results(parsed_json, base_url=base_url)

    class _CardExtractor(HTMLParser):
        def __init__(self) -> None:
            super().__init__()
            self.cards: list[dict[str, Any]] = []
            self._current: dict[str, Any] | None = None
            self._card_depth = 0
            self._capture_tag: str | None = None
            self._capture_field: str | None = None
            self._buf: list[str] = []

        @staticmethod
        def _has_card_hint(attrs_dict: dict[str, str]) -> bool:
            for key in ("data-purchase-id", "data-tender-id", "data-id"):
                if attrs_dict.get(key):
                    return True
            cls = f" {attrs_dict.get('class', '')} "
            return any(token in cls for token in (" purchase-card ", " search-result-item "))

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            attrs_dict = {k: (v or "") for k, v in attrs}
            if self._current is None and (tag == "article" or self._has_card_hint(attrs_dict)):
                self._current = {
                    "tender_id": _clean(
                        attrs_dict.get("data-purchase-id")
                        or attrs_dict.get("data-tender-id")
                        or attrs_dict.get("data-id")
                    ),
                    "href": "",
                    "title_parts": [],
                    "region_parts": [],
                    "price_parts": [],
                }
                self._card_depth = 1
                return

            if self._current is not None:
                self._card_depth += 1
                if tag == "a" and not self._current["href"] and attrs_dict.get("href"):
                    self._current["href"] = _clean(attrs_dict["href"])

                field_name: str | None = None
                data_field = attrs_dict.get("data-field", "")
                cls = f" {attrs_dict.get('class', '')} "
                if data_field == "region" or any(c in cls for c in (" region ", " purchase-region ")):
                    field_name = "region"
                elif data_field == "price" or any(c in cls for c in (" price ", " purchase-price ")):
                    field_name = "price"
                elif tag in ("h1", "h2", "h3", "h4", "a"):
                    field_name = "title"

                if field_name and self._capture_field is None:
                    self._capture_field = field_name
                    self._capture_tag = tag
                    self._buf = []

        def handle_data(self, data: str) -> None:
            if self._current is not None and self._capture_field is not None:
                self._buf.append(data)

        def handle_endtag(self, tag: str) -> None:
            if self._current is None:
                return
            if self._capture_field is not None and tag == self._capture_tag:
                text = _clean(" ".join(self._buf))
                if text:
                    self._current[f"{self._capture_field}_parts"].append(text)
                self._capture_field = None
                self._capture_tag = None
                self._buf = []

            self._card_depth -= 1
            if self._card_depth <= 0:
                self.cards.append(self._current)
                self._current = None
                self._card_depth = 0

    extractor = _CardExtractor()
    extractor.feed(raw_text)

    for card in extractor.cards:
        tender_id = _clean(card.get("tender_id"))
        href = _clean(card.get("href"))
        if not tender_id and href:
            m = re.search(r"(\d{6,})", href)
            if m:
                tender_id = m.group(1)

        title = _clean(" ".join(card.get("title_parts") or []))
        if not tender_id or not title or tender_id in seen:
            continue

        item: dict[str, Any] = {
            "tender_id": tender_id,
            "title": title,
            "source": "Берёзка, Росэлторг",
        }
        if href:
            item["card_url"] = urljoin(base_url, href)

        reg_val = _clean(" ".join(card.get("region_parts") or []))
        if reg_val:
            item["region"] = reg_val

        price_val = _parse_price(" ".join(card.get("price_parts") or []))
        if price_val is not None:
            item["price"] = price_val

        seen.add(tender_id)
        results.append(item)

    return results


class BerezkaClient:
    """Client for searching small procurements on berezka.roseltorg.ru."""

    def __init__(
        self,
        *,
        base_url: str = BEREZKA_SEARCH_URL,
        portal_url: str = BEREZKA_BASE_URL,
        timeout: float = 20.0,
        transport: httpx.BaseTransport | None = None,
        enable_browser_fallback: bool = True,
    ) -> None:
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        self.base_url = base_url
        self.portal_url = portal_url
        self.timeout = timeout
        self.transport = transport
        self.enable_browser_fallback = enable_browser_fallback

    def search(
        self,
        query: str | None = None,
        *,
        page: int = 1,
        region: str | None = None,
    ) -> list[dict[str, Any]]:
        if page < 1:
            raise ValueError("page must be greater than or equal to 1")

        params: dict[str, str] = {"page": str(page)}
        normalized_query = _clean(query)
        if normalized_query:
            params["q"] = normalized_query

        normalized_region = _clean(region)
        if normalized_region:
            params["region"] = normalized_region

        cookies, cached_ua = get_cached_session("berezka")
        active_ua = cached_ua or DEFAULT_BROWSER_UA

        with httpx.Client(
            timeout=self.timeout,
            follow_redirects=True,
            transport=self.transport,
            headers={
                "User-Agent": active_ua,
                "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
            },
            cookies=cookies or None,
        ) as client:
            response = client.get(self.base_url, params=params)
            response.raise_for_status()
            body_text = response.text

            if (
                self.enable_browser_fallback
                and self.transport is None
                and looks_like_bot_challenge(body_text)
            ):
                fresh_cookies, fresh_ua = fetch_session_via_playwright(
                    str(response.url) if response.url else self.portal_url,
                    timeout_ms=max(int(self.timeout * 1000), 30000),
                    user_agent=active_ua,
                )
                if fresh_cookies:
                    store_cached_session(fresh_cookies, fresh_ua, scope="berezka")
                    client.cookies.update(fresh_cookies)
                    client.headers["User-Agent"] = fresh_ua or active_ua
                    retry_resp = client.get(self.base_url, params=params)
                    retry_resp.raise_for_status()
                    body_text = retry_resp.text

        items = parse_berezka_results(body_text, base_url=self.portal_url)
        if not normalized_region:
            return items

        needle = normalized_region.casefold()
        return [
            item
            for item in items
            if not item.get("region") or needle in str(item["region"]).casefold()
        ]


def import_berezka_results(db: Any, items: list[dict[str, Any]]) -> list[Any]:
    """Import normalized Berezka items through existing EIS/tender importer."""
    from app.tenders.eis_44fz import import_results

    return import_results(db, items)
