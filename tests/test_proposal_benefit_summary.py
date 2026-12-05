from decimal import Decimal
import pytest

from app.commercial.service import build_proposal_benefit_summary


def test_build_proposal_benefit_summary_missing_proposal(monkeypatch):
    class DummyDB:
        def get(self, model, pk):
            return None

    with pytest.raises(ValueError):
        build_proposal_benefit_summary(DummyDB(), proposal_id=999)


def test_get_commercial_proposal_includes_benefit_summary(monkeypatch):
    from fastapi.testclient import TestClient
    from app import main as app_main

    class DummyProposal:
        id = 10
        version = 1

    class DummyQuery:
        def filter(self, *args, **kwargs):
            return self
        def order_by(self, *args, **kwargs):
            return self
        def all(self):
            return []

    class DummyDB:
        def get(self, model, pk):
            if model is app_main.CommercialProposalDB and pk == 10:
                return DummyProposal()
            return None
        def query(self, model):
            return DummyQuery()

    monkeypatch.setattr(app_main, "_commercial_proposal_payload", lambda db, proposal: {"id": proposal.id, "version": proposal.version})
    monkeypatch.setattr(
        app_main,
        "build_proposal_benefit_summary",
        lambda db, proposal_id, margin_percent="15", budget_limit=None: {
            "proposal_id": proposal_id,
            "version": 1,
            "benefit_summary": {"items_count": 0},
            "budget_check": None,
        },
    )

    def override_get_db():
        yield DummyDB()

    app_main.app.dependency_overrides[app_main.get_db] = override_get_db
    try:
        client = TestClient(app_main.app)
        resp = client.get("/commercial/proposals/10")
        assert resp.status_code == 200
        body = resp.json()
        assert body["benefit_summary"] == {"items_count": 0}
        assert "budget_check" in body
    finally:
        app_main.app.dependency_overrides.clear()
