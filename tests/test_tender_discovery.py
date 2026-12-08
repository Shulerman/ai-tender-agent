from __future__ import annotations

import httpx
import pytest

from app.tenders.eis_44fz import (
    EIS44FZClient,
    _create_eis_ssl_context,
    _price,
    import_results,
    parse_search_results,
)


SAMPLE_HTML = """
<html><body>
  <div class="search-registry-entry-block">
    <a href="/epz/order/notice/ea20/view/common-info.html?regNumber=0123456789012345678">
      Карточка закупки
    </a>
    <div class="row">
      <span class="label">Объект закупки</span>
      <span class="value">Поставка лабораторного оборудования</span>
    </div>
    <div class="row">
      <span class="label">Заказчик</span>
      <span class="value">ГБУЗ Тестовая больница</span>
    </div>
    <div class="row">
      <span class="label">Начальная цена</span>
      <span class="value">1 234 567,89 ₽</span>
    </div>
  </div>
  <div class="search-registry-entry-block">
    <a href="/notice?regNumber=9876543210987654321">Карточка</a>
    <h3>Текущий ремонт помещений</h3>
    <div><span>Заказчик</span><span>Администрация</span></div>
  </div>
</body></html>
"""


def test_parse_search_results_normalizes_tender_fields():
    result = parse_search_results(SAMPLE_HTML)

    assert len(result) == 2
    assert result[0] == {
        "tender_id": "0123456789012345678",
        "title": "Поставка лабораторного оборудования",
        "law": "44-ФЗ",
        "customer": "ГБУЗ Тестовая больница",
        "price": 1234567.89,
        "card_url": "https://zakupki.gov.ru/epz/order/notice/ea20/view/common-info.html?regNumber=0123456789012345678",
    }
    assert result[1]["tender_id"] == "9876543210987654321"
    assert result[1]["title"] == "Текущий ремонт помещений"
    assert result[1]["law"] == "44-ФЗ"
    assert "price" not in result[1]


def test_parser_skips_entries_without_required_identity():
    source = """
    <div class="search-registry-entry-block">
      <a href="/notice?regNumber=123">Карточка</a>
    </div>
    <div class="search-registry-entry-block">
      <h3>Без номера закупки</h3>
    </div>
    """
    assert parse_search_results(source) == []


def test_parser_deduplicates_tender_ids():
    source = SAMPLE_HTML.replace(
        "</body>",
        """
        <div class="search-registry-entry-block">
          <a href="/notice?regNumber=0123456789012345678">Дубликат</a>
          <h3>Другая формулировка</h3>
        </div>
        </body>
        """,
    )
    result = parse_search_results(source)
    assert len(result) == 2


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1 234 567,89 ₽", 1234567.89),
        ("1000.50 руб.", 1000.5),
        ("цена не указана", None),
        ("NaN", None),
        ("-100", 100.0),
    ],
)
def test_price_parser(value, expected):
    assert _price(value) == expected


def test_client_uses_44fz_search_parameters_and_parses_html(monkeypatch):
    import app.tenders.eis_44fz as eis_module
    monkeypatch.setattr(eis_module, "_create_eis_ssl_context", lambda: True)
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            content=SAMPLE_HTML.encode("utf-8"),
            request=request,
        )

    client = EIS44FZClient(
        base_url="https://example.test/search",
        transport=httpx.MockTransport(handler),
    )

    result = client.search("медицинское оборудование", page=3)

    assert len(result) == 2
    assert requests[0].url.params["fz44"] == "on"
    assert requests[0].url.params["pageNumber"] == "3"
    assert requests[0].url.params["searchString"] == "медицинское оборудование"


def test_client_rejects_non_html_response(monkeypatch):
    import app.tenders.eis_44fz as eis_module
    monkeypatch.setattr(eis_module, "_create_eis_ssl_context", lambda: True)

    def handler(request):
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={"unexpected": True},
            request=request,
        )

    client = EIS44FZClient(
        base_url="https://example.test/search",
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(ValueError, match="content type"):
        client.search()


def test_client_rejects_invalid_page():
    client = EIS44FZClient(base_url="https://example.test/search")
    with pytest.raises(ValueError, match="page"):
        client.search(page=0)


def test_import_results_does_not_send_missing_fields_as_none(monkeypatch):
    import app.tenders.service as tender_service

    captured = []

    def fake_upsert(db, payload):
        captured.append(payload)
        return payload

    monkeypatch.setattr(tender_service, "upsert_tender", fake_upsert)

    result = import_results(
        object(),
        [{"tender_id": "123", "title": "Закупка", "law": "44-ФЗ", "price": None}],
    )

    assert result == [{"tender_id": "123", "title": "Закупка", "law": "44-ФЗ"}]
    assert captured == [{"tender_id": "123", "title": "Закупка", "law": "44-ФЗ"}]

def test_eis_discovery_api_imports_and_reports_results(monkeypatch):
    import app.tenders.eis_44fz as eis_module
    from app.main import app, discover_eis_tenders

    class FakeClient:
        def search(self, query=None, *, page=1, region=None):
            assert query == "медицинское оборудование"
            assert page == 2
            return [
                {"tender_id": "101", "title": "Закупка 1", "law": "44-ФЗ"},
                {"tender_id": "102", "title": "Закупка 2", "law": "44-ФЗ"},
            ]

    class FakeTender:
        def __init__(self, tender_id):
            self.tender_id = tender_id

    def fake_import(db, items):
        assert len(items) == 2
        return [(FakeTender("101"), "created"), (FakeTender("102"), "updated")]

    monkeypatch.setattr(eis_module, "EIS44FZClient", FakeClient)
    monkeypatch.setattr(eis_module, "import_results", fake_import)

    result = discover_eis_tenders(
        query="медицинское оборудование",
        page=2,
        db=object(),
    )

    assert result == {
        "source": "ЕИС, 44-ФЗ",
        "found": 2,
        "created": 1,
        "updated": 1,
        "documents_found": 0,
        "documents_downloaded": 0,
        "documents_failed": 0,
        "documents_skipped": 0,
        "tenders_document_collection_failed": 0,
        "tender_ids": ["101", "102"],
    }
    assert any(
        route.path == "/tenders/discovery/eis-44fz"
        and "POST" in route.methods
        for route in app.routes
    )


def test_eis_discovery_api_rejects_invalid_page():
    from fastapi import HTTPException
    from app.main import discover_eis_tenders

    with pytest.raises(HTTPException) as error:
        discover_eis_tenders(page=0, db=object())

    assert error.value.status_code == 422


def test_eis_discovery_api_maps_http_errors_to_bad_gateway(monkeypatch):
    import httpx
    import app.tenders.eis_44fz as eis_module
    from fastapi import HTTPException
    from app.main import discover_eis_tenders

    class FailingClient:
        def search(self, query=None, *, page=1, region=None):
            request = httpx.Request("GET", "https://zakupki.gov.ru/")
            raise httpx.ConnectError("connection failed", request=request)

    monkeypatch.setattr(eis_module, "EIS44FZClient", FailingClient)

    with pytest.raises(HTTPException) as error:
        discover_eis_tenders(db=object())

    assert error.value.status_code == 502

def test_eis_ssl_context_trusts_ministry_root_ca():
    from pathlib import Path
    ca_file = Path(__file__).resolve().parents[1] / "certs" / "russian_trusted_root_ca.pem"
    if not ca_file.is_file():
        pytest.skip("Russian EIS root CA is not part of the source archive.")
    context = _create_eis_ssl_context()
    subjects = [str(item['subject']) for item in context.get_ca_certs()]
    assert any("Russian Trusted Root CA" in subject for subject in subjects)

def test_import_results_persists_new_and_updates_existing_tender():
    from uuid import uuid4

    from app.database import SessionLocal, TenderDB, engine, ensure_search_query_region_column

    ensure_search_query_region_column(engine)
    db = SessionLocal()
    tender_id = f"EIS-INTEGRATION-{uuid4().hex}"

    try:
        created = import_results(
            db,
            [{
                "tender_id": tender_id,
                "title": "Первоначальное название",
                "law": "44-ФЗ",
                "customer": "Тестовый заказчик",
                "price": 125000.50,
            }],
        )[0]

        assert created[1] == "created"
        saved = db.query(TenderDB).filter_by(tender_id=tender_id).one()
        assert saved.title == "Первоначальное название"
        assert saved.customer == "Тестовый заказчик"
        assert saved.price == 125000.50

        updated = import_results(
            db,
            [{
                "tender_id": tender_id,
                "title": "Обновлённое название",
                "law": "44-ФЗ",
            }],
        )[0]

        assert updated[1] == "updated"
        db.expire_all()
        saved = db.query(TenderDB).filter_by(tender_id=tender_id).one()

        assert saved.title == "Обновлённое название"
        assert saved.customer == "Тестовый заказчик"
        assert saved.price == 125000.50
        assert db.query(TenderDB).filter_by(tender_id=tender_id).count() == 1
    finally:
        db.query(TenderDB).filter_by(tender_id=tender_id).delete(
            synchronize_session=False
        )
        db.commit()
        db.close()

def test_search_query_crud_persists_and_toggles():
    from uuid import uuid4
    from fastapi import HTTPException
    from app.database import SessionLocal, SearchQueryDB, engine, ensure_search_query_region_column
    from app.main import (
        create_eis_search_query, update_eis_search_query,
        list_eis_search_queries, delete_eis_search_query,
    )
    ensure_search_query_region_column(engine)
    db = SessionLocal()
    query_text = "integration-" + uuid4().hex
    created_id = None
    try:
        created = create_eis_search_query({"query": query_text}, db)
        created_id = created["id"]
        assert created["enabled"] is True
        with pytest.raises(HTTPException) as duplicate:
            create_eis_search_query({"query": query_text.upper()}, db)
        assert duplicate.value.status_code == 409
        updated = update_eis_search_query(created_id, {"enabled": False}, db)
        assert updated["enabled"] is False
        assert any(x["id"] == created_id and not x["enabled"]
                   for x in list_eis_search_queries(db))
        renamed = update_eis_search_query(
            created_id, {"query": query_text + "-renamed"}, db
        )
        assert renamed["query"] == query_text + "-renamed"
        assert delete_eis_search_query(created_id, db)["deleted"] is True
        assert db.get(SearchQueryDB, created_id) is None
    finally:
        if created_id is not None:
            db.query(SearchQueryDB).filter_by(id=created_id).delete()
            db.commit()
        db.close()


def test_active_search_runs_only_enabled_queries(monkeypatch):
    import app.tenders.eis_44fz as eis_module
    from uuid import uuid4
    from app.database import SessionLocal, SearchQueryDB, engine, ensure_search_query_region_column
    from app.main import discover_eis_tenders_by_active_queries

    ensure_search_query_region_column(engine)
    db = SessionLocal()
    prefix = "active-test-" + uuid4().hex

    class FakeClient:
        def search(self, query=None, *, page=1, region=None):
            assert page == 1
            return [{"tender_id": "ACTIVE-TEST-101", "title": "Тестовая закупка", "law": "44-ФЗ"}]

    def fake_import(session, items):
        return [(type("TenderResult", (), {"tender_id": "ACTIVE-TEST-101"})(), "created")]

    monkeypatch.setattr(eis_module, "EIS44FZClient", FakeClient)
    monkeypatch.setattr(eis_module, "import_results", fake_import)

    try:
        db.add_all([
            SearchQueryDB(query=prefix + "-older", enabled=True),
            SearchQueryDB(query=prefix + "-disabled", enabled=False),
            SearchQueryDB(query=prefix + "-enabled", enabled=True),
        ])
        db.commit()
        result = discover_eis_tenders_by_active_queries(db)
        assert result["queries_processed"] == 1
        assert result["found"] == 1
        assert result["created"] == 1
        assert result["results"][0]["query"] == prefix + "-enabled"
    finally:
        db.query(SearchQueryDB).filter(
            SearchQueryDB.query.like(prefix + "%")
        ).delete(synchronize_session=False)
        db.commit()
        db.close()



def test_active_search_records_partial_failures(monkeypatch):
    import httpx
    from types import SimpleNamespace
    from uuid import uuid4

    import app.tenders.eis_44fz as eis_module
    from app.database import ensure_search_query_region_column, engine
    from app.database import (
        SessionLocal,
        SearchQueryDB,
        TenderSearchRunDB,
        TenderSearchRunQueryDB,
    )
    from app.main import discover_eis_tenders_by_active_queries

    ensure_search_query_region_column(engine)
    db = SessionLocal()
    prefix = "run-history-" + uuid4().hex
    run_id = None

    class FakeClient:
        def search(self, query=None, *, page=1, region=None):
            if query.endswith("-fails"):
                raise httpx.ConnectError("simulated EIS connection failure")
            return [{
                "tender_id": "RUN-HISTORY-TEST-101",
                "title": "Тест истории запуска",
                "law": "44-ФЗ",
            }]

    def fake_import(session, items):
        return [
            (SimpleNamespace(tender_id="RUN-HISTORY-TEST-101"), "created")
        ]

    monkeypatch.setattr(eis_module, "EIS44FZClient", FakeClient)
    monkeypatch.setattr(eis_module, "import_results", fake_import)

    try:
        db.add_all([
            SearchQueryDB(query=prefix + "-works", enabled=True),
            SearchQueryDB(query=prefix + "-fails", enabled=True),
        ])
        db.commit()

        result = discover_eis_tenders_by_active_queries(db)
        run_id = result["run_id"]

        assert result["status"] == "failed"
        assert result["queries_processed"] == 1
        assert result["created"] == 0

        run = db.get(TenderSearchRunDB, run_id)
        assert run is not None
        assert run.queries_total == 1
        assert run.queries_succeeded == 0
        assert run.queries_failed == 1
        assert run.status == "failed"

        records = (
            db.query(TenderSearchRunQueryDB)
            .filter_by(run_id=run_id)
            .order_by(TenderSearchRunQueryDB.id)
            .all()
        )
        assert len(records) == 1
        assert [item.status for item in records] == ["failed"]
        assert records[0].query_text == prefix + "-fails"
        assert records[0].error_type == "ConnectError"
        assert records[0].error_message

    finally:
        if run_id is not None:
            db.query(TenderSearchRunQueryDB).filter_by(
                run_id=run_id
            ).delete(synchronize_session=False)
            db.query(TenderSearchRunDB).filter_by(
                id=run_id
            ).delete(synchronize_session=False)

        db.query(SearchQueryDB).filter(
            SearchQueryDB.query.like(prefix + "%")
        ).delete(synchronize_session=False)
        db.commit()
        db.close()


def test_active_discovery_passes_region_from_latest_query(monkeypatch):
    from uuid import uuid4

    import app.tenders.eis_44fz as eis_module
    from app.database import SessionLocal, SearchQueryDB, engine, ensure_search_query_region_column
    from app.main import discover_eis_tenders_by_active_queries

    ensure_search_query_region_column(engine)
    db = SessionLocal()
    prefix = "region-query-" + uuid4().hex
    seen_calls = []

    class FakeClient:
        def search(self, query=None, *, page=1, region=None):
            seen_calls.append({"query": query, "page": page, "region": region})
            return []

    monkeypatch.setattr(eis_module, "EIS44FZClient", FakeClient)

    try:
        db.add(SearchQueryDB(query=prefix + "-item", region="Москва", enabled=True))
        db.commit()

        result = discover_eis_tenders_by_active_queries(db)
        assert result["queries_processed"] == 1
        assert seen_calls == [{"query": prefix + "-item", "page": 1, "region": "Москва"}]
    finally:
        db.query(SearchQueryDB).filter(
            SearchQueryDB.query.like(prefix + "%")
        ).delete(synchronize_session=False)
        db.commit()
        db.close()
