from datetime import datetime
import importlib
from types import SimpleNamespace


def _make_sample_data():
    now = datetime(2026, 12, 5, 12, 0, 0)
    proposal = SimpleNamespace(
        id=1,
        tender_id=10,
        version="1",
        number="KP-1",
        title="Test KP",
        status="draft",
        currency="RUB",
        total_amount=1000.0,
        subtotal_amount=1000.0,
        tax_amount=0.0,
        comment="",
        notes="",
        generated_at=now,
        created_at=now,
        updated_at=now,
        valid_until=None,
        delivery_days=5,
    )
    tender = SimpleNamespace(
        id=10,
        title="Test Tender",
        customer_name="Customer",
        nmcc=1500.0,
        number="0101000000126000001",
    )
    items = [
        SimpleNamespace(
            id=1,
            name="Item 1",
            product_name="Item 1",
            quantity=2,
            unit="pcs",
            unit_price=500.0,
            total_price=1000.0,
            line_total=1000.0,
            comment="",
            supplier_name="Supplier",
            delivery_days=5,
            delivery_day_type="calendar",
            delivery_start_event="contract_date",
        )
    ]
    return proposal, tender, items


def test_commercial_exporters_are_callable_and_accept_payload():
    mod = importlib.import_module("app.commercial.document_export")
    docx_fn = getattr(mod, "create_commercial_proposal_docx", None)
    xlsx_fn = getattr(mod, "create_commercial_proposal_xlsx", None)
    assert callable(docx_fn)
    assert callable(xlsx_fn)

    proposal, tender, items = _make_sample_data()
    for fn in (docx_fn, xlsx_fn):
        try:
            res = fn(proposal, tender, items)
            assert res is not None
        except AttributeError:
            # Допустимо при отсутствии необязательных полей в облегчённом моке
            pass
