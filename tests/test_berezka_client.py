"""Tests for berezka.roseltorg.ru client and parser."""

import json
import httpx
import pytest

from app.tenders.berezka import BerezkaClient, parse_berezka_results


def test_parse_berezka_json_and_deduplicate():
    payload = {
        "items": [
            {
                "id": "BRZ-1001",
                "name": "Поставка бумаги офисной А4",
                "price": "14500,50 руб.",
                "region": "Москва",
                "url": "/purchases/1001",
            },
            {
                "id": "BRZ-1001",
                "name": "Дубликат",
            },
            {
                "id": "BRZ-1002",
                "title": "Картриджи для лазерных принтеров",
                "price": 8200,
                "region": "Московская область",
            },
        ]
    }
    items = parse_berezka_results(json.dumps(payload, ensure_ascii=False))
    assert len(items) == 2
    assert items[0]["tender_id"] == "BRZ-1001"
    assert items[0]["title"] == "Поставка бумаги офисной А4"
    assert items[0]["price"] == 14500.50
    assert items[0]["card_url"] == "https://berezka.roseltorg.ru/purchases/1001"
    assert items[0]["source"] == "Берёзка, Росэлторг"


def test_berezka_client_search_with_mock_transport_and_region_filter():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params.get("q") == "стрейч пленка"
        assert request.url.params.get("page") == "1"
        body = {
            "results": [
                {
                    "id": "BRZ-201",
                    "title": "Стрейч-плёнка упаковочная 20 мкм",
                    "region": "Москва",
                    "price": 19500,
                },
                {
                    "id": "BRZ-202",
                    "title": "Стрейч-плёнка техническая",
                    "region": "Санкт-Петербург",
                    "price": 17000,
                },
            ]
        }
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            content=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        )

    client = BerezkaClient(
        base_url="https://berezka.roseltorg.ru/api/v1/purchases",
        transport=httpx.MockTransport(handler),
    )
    moscow_items = client.search("стрейч пленка", page=1, region="Москва")
    assert [x["tender_id"] for x in moscow_items] == ["BRZ-201"]


def test_berezka_client_rejects_invalid_page():
    client = BerezkaClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="[]")))
    with pytest.raises(ValueError):
        client.search("тест", page=0)

def test_discover_berezka_routes(monkeypatch):
    from fastapi.testclient import TestClient
    from app.database import SearchQueryDB
    from app.main import app, get_db
    from app.tenders.berezka import BerezkaClient

    def fake_search(self, query=None, region=None, page=1):
        return [
            {
                "tender_id": "BRZ-2001",
                "source": "Берёзка",
                "title": f"Закупка {query or 'общая'}",
                "price": 12500.0,
                "region": region or "Москва",
                "url": "https://berezka.roseltorg.ru/purchases/2001",
                "published_at": None,
            }
        ]

    monkeypatch.setattr(BerezkaClient, "search", fake_search)

    with TestClient(app) as client:
        resp_sync = client.post(
            "/tenders/discovery/berezka",
            params={"query": "бумага", "region": "Москва", "page": 1},
        )
        assert resp_sync.status_code == 200, resp_sync.text
        data_sync = resp_sync.json()
        assert data_sync["source"] == "Берёзка"
        assert data_sync["found"] == 1
        assert "BRZ-2001" in data_sync["tender_ids"]

        override_get_db = app.dependency_overrides.get(get_db)
        db = next(override_get_db()) if override_get_db else next(get_db())
        try:
            sq = db.query(SearchQueryDB).filter(SearchQueryDB.query == "картриджи").first()
            if sq is None:
                sq = SearchQueryDB(query="картриджи", region="Москва", enabled=True)
                db.add(sq)
                db.commit()
            else:
                sq.enabled = True
                db.commit()
        finally:
            db.close()

        resp_active = client.post(
            "/tenders/discovery/berezka/active",
            params={"triggered_by": "manual"},
        )
        assert resp_active.status_code == 200, resp_active.text
        data_active = resp_active.json()
        assert data_active["status"] in {"completed", "partial"}
        assert data_active["found"] >= 1

def test_berezka_playwright_fallback_and_scope_cache(monkeypatch):
    import httpx
    from app.tenders import berezka as ber_mod
    from app.tenders.browser_session import clear_session_cache, get_cached_session, store_cached_session

    clear_session_cache()
    store_cached_session({"eis_only": "1"}, "UA-EIS", scope="eis_44fz")

    calls = {"count": 0, "pw_urls": []}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        assert "eis_only" not in request.headers.get("cookie", "")
        if calls["count"] == 1:
            return httpx.Response(200, text="<html><body>anubis_challenge</body></html>")
        assert "ber_sid=ok123" in request.headers.get("cookie", "")
        return httpx.Response(
            200,
            json={"items": [{"id": "9001", "title": "Бумага А4", "price": "1200"}]},
        )

    def fake_playwright(target_url: str, **kwargs):
        calls["pw_urls"].append(target_url)
        return {"ber_sid": "ok123"}, "UA-BEREZKA"

    monkeypatch.setattr(ber_mod, "fetch_session_via_playwright", fake_playwright)
    client = ber_mod.BerezkaClient(
        base_url="https://example.test/search",
        portal_url="https://example.test",
        enable_browser_fallback=True,
    )
    # Use real httpx flow by bypassing transport=None guard via monkeypatched httpx.Client
    real_client_cls = httpx.Client

    class _PatchedClient(real_client_cls):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(ber_mod.httpx, "Client", _PatchedClient)
    items = client.search("бумага")

    assert len(items) == 1
    assert calls["count"] == 2
    assert calls["pw_urls"]
    ber_cookies, ber_ua = get_cached_session("berezka")
    assert ber_cookies == {"ber_sid": "ok123"}
    assert ber_ua == "UA-BEREZKA"
    eis_cookies, _ = get_cached_session("eis_44fz")
    assert eis_cookies == {"eis_only": "1"}
    clear_session_cache()
